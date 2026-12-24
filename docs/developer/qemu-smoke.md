# QEMU smoke test of the release card

**Level: Developer**

The job `qemu-smoke` boots the release card on `qemu-system-aarch64` twice: with the diagnostics switch (DIAG) off, then on. It checks the telemetry and the init scripts.

It runs in the signed local CI only, never on GitHub. It complements the board run and never replaces it.

```mermaid
flowchart LR
  pin[card.pin: the card and its sha256] --> cache[RUNNER_TOOL_CACHE/kl-bsp-card] --> raw[card.img, read-only backing file]
  raw --> ov[qcow2 overlay: every write lands here]
  k[linux.pin, shim patches, release configs + qemu-virt.config] --> img[Image -qemu-smoke]
  img --> b1[boot 1: the card as shipped, DIAG off]
  ov --> b1
  b1 -- avb-diag on, poweroff --> b2[boot 2: the same overlay, DIAG on]
  b1 --> r1[c0 c1 a1-a4, bite-off]
  b2 --> r2[c0 c1 b1-b5, bite-on]
```

*Figure 1. The job's pieces and its two boots.*

## What it cannot test

QEMU has no USB device controller, PHY, CPSW, PTP clock, audio, PRU, M4F, watchdog or CPU frequency. Its CPUs are emulated, so no time is measured.

The board run covers all of that. A green `qemu-smoke` says the release's userspace boots and its telemetry is fenced as designed, nothing more.

## How it works

[`run.sh`](../../tools/qemu-smoke/run.sh) is the job's only step. It checks the gate, QEMU's pin, builds the kernel, takes the card and makes the check disk.

Then it runs [`smoke.py`](../../tools/qemu-smoke/smoke.py), which drives both boots over the console.

**The gate.** With `ACT=true` the job runs. The signed local runner sets it with `--env ACT=true`, as act does, and the manifest records it.

On a GitHub-hosted runner without `ACT`, the job prints `qemu-smoke: skipped: GitHub-hosted runner` and exits 0. Anything else fails, so the local run can never skip.

The gate is in the step, not in an `if:`, because the local runner refuses `if:` conditions.

**The kernel.** The board kernel cannot boot QEMU's `virt`: it has no PCI host and no virtio, and it needs the AM62's system controller.

The job builds a kernel for QEMU alone from the release's tree: [`linux.pin`](../../linux.pin), `./build-tdm8-uac2-pb2.sh shim`, then the release configuration merged with [`qemu-virt.config`](../../tools/qemu-smoke/qemu-virt.config).

That fragment only adds QEMU's devices. `run.sh` checks that every other line of the release configuration survives, so netfilter, cgroups, PREEMPT_RT and the isolation stay the board's.

Its release name is `7.3.0-qemu-smoke`, so no board module on the card is ever loaded.

**The card.** [`card.pin`](../../tools/qemu-smoke/card.pin) names it by sha256. It comes from the runner's tool cache, or once from `CARD_URL`, and a sha256 that differs fails the job.

QEMU sees it as a 4 GiB SD card on `sdhci-pci`. An `mmc0` alias in QEMU's device tree makes it `mmcblk1`, as on the board, so `root=`, the fstab, RAUC and `fw_env.config` work unchanged.

The decompressed card is the read-only backing file of a qcow2 overlay. Every write of both boots lands in the overlay.

**The console.** The image's console and getty are on `ttyS3`, the fourth port of a `pci-serial-4x`. `smoke.py` logs in as `root` and mounts the check disk, a read-only ext4 holding [`check.sh`](../../tools/qemu-smoke/check.sh).

The kernel's command line is the release's, with QEMU's PL011 as `earlycon` and without `rauc.slot=`. That argument arms `S04watchdog`'s A/B deadline, which would reboot a boot that is not healthy.

**DIAG off, then on.** Boot 1 is the card as shipped: its data partition is empty, so DIAG is off. At its end, `check.sh` runs the image's own `avb-diag on`.

Boot 2 starts from the same overlay, with DIAG on. Nothing of the release image is changed to get there.

**usb0's stand-in.** On a board the gadget makes `usb0`. In boot 2, `check.sh` renames `eth1` to `usb0` and moves its peer on a QEMU hub, `eth2`, into a namespace `host`.

It moves `eth0`'s peer `eth3` into a namespace `lan`. BusyBox `wget` then reaches the exporter over IPv6 link-local from each side.

## The checks

Each check prints one line, `qemu-smoke: PASS <id> ...` or `qemu-smoke: FAIL <id> ...`. The job ends with `qemu-smoke: PASS 2 boots, N lines` or a `FAIL` summary and exit 1.

| Id | Boot | Passes when |
|---|---|---|
| `c0` | each | `login:` within 240 s, and no panic, Oops or BUG on the console |
| `c1` | each | `/run/rcS.failures` names exactly the steps of [`expected-failures`](../../tools/qemu-smoke/expected-failures) |
| `a1` | 1 | no `milan-telemetryd` and no `telemetry-supervise` process |
| `a2` | 1 | no TCP listener on the telemetry port |
| `a3` | 1 | no nft table `inet telemetry` |
| `a4` | 1 | `S98telemetry start` exits 0, says `telemetry: diagnostics off`, prints nothing on stderr |
| `bite-off` | 1 | with an exporter started by hand, `a1` fails |
| `d1` | 1 | `avb-diag on` takes |
| `b1` | 2 | the supervisor of `supervise.pid` and its one exporter run as `telemetry` |
| `b2` | 2 | the table holds the shipped rule: the port dropped and counted on all but `usb0` |
| `b3` | 2 | `GET /metrics` over `usb0` answers 200 with `milan_exporter_build_info` |
| `b4` | 2 | over `eth0` nothing answers in 3 s, and the drop counter rises |
| `b5` | 2 | both PIDs are in the `telemetry` cgroup, on CPU 0, and `avb-cgroup.sh check` exits 0 |
| `bite-on` | 2 | with the table deleted, `b2` fails |

The two bites run in every job, so each run shows that its checks still fail when they should. Each puts back what it changed.

`c1` lists the steps that need the board. A new failure fails it, and so does a listed step that now passes, so the list stays true.

[`test_qemu_smoke.py`](../../tools/test_qemu_smoke.py), in `make check`, holds the verdicts, the expected list's format, the command line and the gate to their rules.

## How to modify it

**A new check.** Add a `check_<id>` to `check.sh`, call it from its mode, and name the id in `CHECKS` in `smoke.py`. A check that cannot fail needs a bite.

**A step that fails under QEMU.** Add it to `expected-failures` with the hardware it needs, after reading why it fails in the boot's console.

**QEMU.** [`qemu.pin`](../../tools/qemu-smoke/qemu.pin) holds the host package's version and the sha256 of `qemu-system-aarch64` and `qemu-img`. Moving it is a reviewed change, with a signed run on the new QEMU.

**The card.** Until a release publishes it, the pin names a candidate card built with `make sd` and placed by hand in the tool cache, as `kl-bsp-card/SHA256.img.xz`.

At the release, the pin moves to the published `sdcard-VERSION.img.xz`, with its sha256 and `CARD_URL`. The [release notes template](../release-notes-template.md) lists that step.

A change to the image is tested once the pin names a card that holds it. The pull request's own kernel configuration and patches are tested at once.

## Impact

One run takes 5 to 8 minutes: the kernel 1 to 3, each boot about 2.

Disk: the kernel's tree and build take about 3 GB in the checkout.

Under `RUNNER_TEMP`, the sparse card copy and its overlay take under 1 GB. The tool cache keeps the 60 MB card.

The job runs on `pull_request` only, in a workflow of its own, [`qemu-smoke.yml`](../../.github/workflows/qemu-smoke.yml).

See [Continuous integration](ci.md) and [Runtime diagnostics](../runtime-diagnostics.md).
