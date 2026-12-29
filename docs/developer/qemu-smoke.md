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
  b1 --> r1[c0-c3, a0-a5, d1, bite-off, bite-listen]
  b2 --> r2[c0-c3, b1-b7, bite-on, bite-rule, bite-owner, bite-group, bite-closed]
  r2 --> c4[c4: card.img unchanged]
```

*Figure 1. The job's pieces and its two boots.*

## What it cannot test

QEMU has no USB device controller, PHY, CPSW, PTP clock, audio, PRU, M4F, watchdog or CPU frequency. Its CPUs are emulated, so no latency is measured.

The board run covers all of that. A green `qemu-smoke` says the release's userspace boots and its telemetry is fenced as designed, nothing more.

## How it works

[`run.sh`](../../tools/qemu-smoke/run.sh) is the job's only step. It checks the gate and QEMU's pin, builds the kernel and makes the check disk.

Then it runs [`smoke.py`](../../tools/qemu-smoke/smoke.py), which takes the card and drives both boots over the console.

**The gate.** The workflow asks for a self-hosted runner labelled `kl-local-ci-only`. No GitHub-hosted runner carries that label, so on GitHub the job is queued and never runs.

To stop it showing as queued, the owner can disable the workflow on GitHub with `gh workflow disable qemu-smoke.yml`. The signed local runner plans it regardless.

`run.sh` runs only with `ACT=true`. The signed local runner is given `--env ACT=true`, and its manifest records it. It is the one supported way to run the job.

act sets `ACT=true` too, but a replay needs a `-P` mapping for the label and is not tested.

Without `ACT=true`, or on a GitHub-hosted runner, `run.sh` fails. Nothing skips. The gate is in the step because the local runner refuses `if:` conditions.

**The kernel.** The board kernel cannot boot QEMU's `virt`: it has no PCI host and no virtio, and it needs the AM62's system controller.

The job builds a kernel for QEMU alone from the release's tree: [`linux.pin`](../../linux.pin), `./build-tdm8-uac2-pb2.sh shim`, then the release configuration merged with [`qemu-virt.config`](../../tools/qemu-smoke/qemu-virt.config).

It configures and builds `./linux` in place, as the release build does. A release build afterwards configures it again.

`smoke.py kernel-rules` reads the configuration parts from the release script's `config_parts()`, and the refused and required symbols from its `config()`. It fails when the fragment sets a symbol outside its list of QEMU devices.

`run.sh` then checks that every other release line survives, and applies the release's refusals and its real-time requirements. Netfilter, cgroups, PREEMPT_RT and the isolation stay the board's.

Its release name is `7.3.0-qemu-smoke-dirty`, so no board module on the card is ever loaded.

**The card.** [`card.pin`](../../tools/qemu-smoke/card.pin) names it by sha256. It comes from the runner's tool cache, or once from `CARD_URL`.

A download is kept only when its sha256 matches. A card that is missing, or whose sha256 differs, fails the job.

QEMU sees it as a 4 GiB SD card on `sdhci-pci`. An `mmc0` alias in QEMU's device tree makes it `mmcblk1`, as on the board, so `root=`, the fstab, RAUC and `fw_env.config` work unchanged.

The decompressed card is a read-only file and the backing file of a qcow2 overlay. Every write of both boots lands in the overlay; `c4` checks the card's sha256 afterwards.

**The console.** The image's console and getty are on `ttyS3`, the fourth port of a `pci-serial-4x`. `smoke.py` logs in as `root` and mounts the check disk, a read-only ext4 holding [`check.sh`](../../tools/qemu-smoke/check.sh).

The kernel's command line is the release's, with QEMU's PL011 as `earlycon` and without `rauc.slot=`. That argument arms `S04watchdog`'s A/B deadline, which would reboot a boot that is not healthy.

**QEMU's main loop.** QEMU's main thread fires the guest's timers and moves the console's bytes. It sleeps until the next timer is due, or until another thread wakes it.

QEMU 11.2 can lose such a wake-up while the guest reads its SD card. The main thread then sleeps on, past a timer that is due.

The guest idles, its console is silent, and no `login:` comes. The card's software is not at fault.

`smoke.py` therefore gives QEMU a user network named `wake` that no device uses. With it the main thread sleeps 1 s at most.

A lost wake-up then costs about 1 s instead of the boot.

The guest cannot see that network. QEMU's log says `netdev wake has no peer`, as intended. A boot without a login still fails.

**DIAG off, then on.** Boot 1 is the card as shipped: its data partition is empty, so DIAG is off. At its end, `check.sh` runs the image's own `avb-diag on`.

Boot 1 powers off cleanly before boot 2 starts from the same overlay, with DIAG on. Nothing of the release image is changed to get there.

**usb0's stand-in.** On a board the gadget makes `usb0`. In boot 2, `check.sh` renames `eth1` to `usb0` and moves its peer on a QEMU hub, `eth2`, into a namespace `host`.

It moves `eth0`'s peer `eth3` into a namespace `lan`. BusyBox `wget` then reaches the exporter over IPv6 link-local from each side.

## The checks

Each check prints one line, `qemu-smoke: PASS <id> ...` or `qemu-smoke: FAIL <id> ...`. The job ends with `qemu-smoke: PASS 2 boots, 30 lines` or a `FAIL` summary and exit 1.

A probe that cannot look, such as a failing `nft`, `ss` or `grep`, prints `QS ERROR` and fails its check. An absence, and a fault, are only reported when they were seen.

| Id | Boot | Passes when |
|---|---|---|
| `c0` | each | `login:` within 180 s, and no panic, Oops or BUG on the console, one with no login included; see a boot with no login, below |
| `c1` | each | `/run/rcS.failures` names exactly the steps of [`expected-failures`](../../tools/qemu-smoke/expected-failures), each once |
| `c2` | each | `dmesg` before the poweroff holds no panic, Oops, BUG or WARNING |
| `c3` | each | after `poweroff`, the kernel's `reboot: Power down`, the console closes, and QEMU exits 0, all within 120 s; a reset fails |
| `a0` | 1 | no `diag.env` on the data partition, and `avb-diag enabled` exits 1 |
| `a1` | 1 | no `milan-telemetryd` and no `telemetry-supervise` process |
| `a2` | 1 | no TCP listener on the telemetry port |
| `a3` | 1 | no nft table `inet telemetry` |
| `a4` | 1 | `S98telemetry start` exits 0, says `telemetry: diagnostics off`, prints nothing on stderr |
| `a5` | 1 | after `a4`, `a1` to `a3` hold still |
| `d1` | 1 | `avb-diag on` takes |
| `b1` | 2 | one `telemetry-supervise` runs as root and its one exporter as `telemetry`, every UID of both |
| `b2` | 2 | the table is exactly [`telemetry-expected.nft`](../../tools/qemu-smoke/telemetry-expected.nft), loaded in a namespace of its own: never the image's own file |
| `b3` | 2 | `GET /metrics` over `usb0` answers 200 with `milan_exporter_build_info` |
| `b4` | 2 | over `eth0` nothing answers in 3 s, and the drop counter rises |
| `b5` | 2 | the exporter is alone in the `telemetry` cgroup, on CPU 0, the supervisor is in `system`, and `avb-cgroup.sh check` exits 0 |
| `b6` | 2 | every listener on the port is the exporter's, on `usb0`'s address, never a wildcard |
| `b7` | 2 | a new page has the memory and the memory events of all four groups, `telemetry`, the exporter's own, among them, and says it read each |
| `c4` | end | the card's sha256 is the one it had before the boots |

**A boot with no login.** A boot with no `login:` within 180 s fails `c0`, and the next boot does not start.

Nothing repeats it: a hang is a defect to find, not a flake to pass.

`smoke.py` first saves QEMU's view of the guest's CPUs as `qemu-N-hang.txt`. The CPUs' PCs go into the job's log.

The console is still scanned: `c0` names its first panic, Oops or BUG line. It tells a kernel that died from a silent one.

If the guest prints nothing at all from some point on, and every CPU is idle, first ask whether QEMU's main thread slept past a timer, as above.

`c1` sees the failures `rcS` reports: a step that exits non-zero. A step that hangs keeps `login:` away, as above.

A script that exits 0 after a partial failure needs a check of its own.

`c1` lists the steps that need the board. A new failure fails it, and so does a listed step that now passes, so the list stays true.

## The bites

Each bite runs its check, plants a fault, runs the check again, puts the fault back and runs the check a third time.

A bite passes only when its check passed, failed on the planted fault, then passed.

The middle line must show that fault. A probe that could not look, or another failure, never counts.

| Bite | Boot | The fault | The check |
|---|---|---|---|
| `bite-off` | 1 | an exporter started by hand | `a1` |
| `bite-listen` | 1 | BusyBox `inetd` listening on the port | `a2` |
| `bite-on` | 2 | the table deleted | `b2` |
| `bite-rule` | 2 | an IPv4 accept rule ahead of the drop | `b2` |
| `bite-owner` | 2 | a stand-in supervisor and its exporter, both as `telemetry` | `b1` |
| `bite-group` | 2 | the supervisor moved into the exporter's group | `b5` |
| `bite-closed` | 2 | the exporter's group closed to its user, mode 0750 | `b7`, on the page's 0 for that group alone |

The bites run in every job, so each run shows that its checks still fail when they should.

[`test_qemu_smoke.py`](../../tools/test_qemu_smoke.py), in `make check`, holds the verdicts, `check.sh`'s probes on a stand-in root, the kernel's rules, the card, QEMU's lifecycle, the gate and the workflow to their rules.

## How to modify it

**A new check.** Add a probe to `check.sh`, call it from its mode, and name the id in `CHECKS` in `smoke.py`. A check that cannot fail needs a bite.

**A step that fails under QEMU.** Add it to `expected-failures` with the hardware it needs, after reading why it fails in the boot's console.

**The telemetry rule.** A change to the image's `telemetry.nft` changes `telemetry-expected.nft` in the same pull request, so a reviewer sees both.

**A QEMU device.** Add its symbol to `qemu-virt.config` and to `FRAGMENT_ALLOWED` in `smoke.py`. A symbol the release decides never goes there.

**QEMU.** [`qemu.pin`](../../tools/qemu-smoke/qemu.pin) holds the host package's version and the sha256 of `qemu-system-aarch64` and `qemu-img`. Moving it is a reviewed change, with a signed run on the new QEMU.

The network `wake` stays until a QEMU is shown to need it no more.

**The card.** The pin names the last published card until the next release has a candidate.

It moves once per release candidate, in a small pull request, not with each merge.

A candidate's card is built with `make sd` from the candidate's commit. It is placed by hand in the tool cache, as `kl-bsp-card/SHA256.img.xz`, and has no `CARD_URL`.

Once the release is published, the pin moves to the published `sdcard-VERSION.img.xz`, with its sha256 and `CARD_URL`. The [release notes template](../release-notes-template.md) lists that step.

A change to the image is tested once the pin names a card that holds it. The pull request's own kernel configuration and patches are tested at once.

## Impact

One run takes 5 to 8 minutes: the kernel 1 to 3, each boot about 2. `smoke.py` stops after 15 minutes, its setup and both boots; the job's limit is 30.

Disk: the kernel's tree and build take about 3 GB in the checkout.

Under `RUNNER_TEMP`, the sparse card copy and its overlay take under 1 GB while the job runs, and are removed at its end. The logs stay.

The tool cache keeps the 60 MB card.

The runner's host needs, on `PATH`: `qemu-system-aarch64` and `qemu-img` at the pin, `fdtput`, `mke2fs` with `-d`, Python 3, an `aarch64-linux-gnu-` cross compiler and the kernel's build tools, such as `make`, `bison`, `flex` and `bc`.

The job runs on `pull_request` only, in a workflow of its own, [`qemu-smoke.yml`](../../.github/workflows/qemu-smoke.yml).

See [Continuous integration](ci.md) and [Runtime diagnostics](../runtime-diagnostics.md).
