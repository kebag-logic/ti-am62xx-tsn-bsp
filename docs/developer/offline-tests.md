# Offline tests

**Level: Developer**

Every test here runs on a [build host](host.md). None needs a board or a network, once the inputs are fetched.

Run the smallest suite that covers your change first. Run the whole branch before a pull request.

```mermaid
flowchart LR
    Prep[Prepare once, online] --> Quick[Quick checks]
    Quick --> Suite[The suite of the changed part]
    Suite --> Branch[Whole branch: local-ci.sh]
    Branch --> Signed[Signed CI, for a pull request]
```

*Four tiers, run in this order. The signed CI runs `tools/local-ci.sh`; the table below marks what that covers.*

## Prepare once

Five things come from the network. Fetch them while online, from the repository root.

The documentation checkers' parser, pinned by hash, and PyYAML for the profile generator.

They go into a Python virtual environment beside the checkout, as many Linux systems refuse a `pip install` into their own Python:

```sh
python3 -m venv ../bsp-venv
. ../bsp-venv/bin/activate
python3 -m pip install --require-hashes -r tools/requirements.txt
python3 -m pip install pyyaml
```

In each new shell, activate it again before the tests: `. ../bsp-venv/bin/activate`, from the repository root.

The milan-linux sources, with the generator submodules. Without the submodules, `check-config` fails on the missing generator:

```sh
(cd milan-linux && tools/fetch-milan-fpga.sh --with-submodules && make)
```

The flexPTP fork at its pinned commit, beside the BSP:

```sh
. br2-external/package/flexptp-gptp/flexptp.pin
git clone "$FLEXPTP_REPO" ../flexptp
git -C ../flexptp checkout "$FLEXPTP_REV"
```

The Go toolchain of the telemetry launcher's checks: `sh tools/go-toolchain.sh`. Without it they fetch Go from go.dev, and say so first.

A Go on `PATH` is never taken. With `KL_GO_FETCH=0`, a missing Go fails instead ([the Go toolchain](../../host/telemetry/README.md#the-go-toolchain)).

The device tree schema checker: `sh tools/dt-schema.sh` fetches the [pinned files](../../tools/dt-schema/requirements.txt) from PyPI once. With `KL_DTSCHEMA_FETCH=0`, a missing checker fails instead.

The kernel suites also need a patched kernel tree: `make kernel` patches `linux/`, or point `PATCHED_KERNEL` at another.

The subshell and `git -C` keep your shell in the repository root, so the next command still finds its paths.

## Quick checks

These are the shortest checks. The documentation checks need the parser from [Prepare once](#prepare-once).

| You changed | Run |
|---|---|
| a page under `docs/` | `python3 tools/check_doc_links.py`, `python3 tools/check_doc_style.py` and `python3 tools/check_doc_placeholders.py`, then `python3 tools/test_doc_checks.py` |
| a board script | `sh validation/pb2-tsn/selftest.sh --skip-v13` |
| a commit message or any text | `python3 tools/check_privacy.py --commits origin/main..HEAD`, with the branch your pull request targets in place of `main` |

The three checkers read the live pages; `test_doc_checks.py` tests the checkers on fixtures only. Run both ([Documentation checks](../testing/documentation.md)).

A pass looks like this: each checker prints `OK` and its document count, `test_doc_checks.py` ends with `OK`, and `selftest.sh` exits 0.

## The suites

| Suite | Command | In `make check` | Covers | Source |
|---|---|---|---|---|
| Board observer | `make -C milan-obs test` | yes | the observer's block, its readers and its start script | [milan-obs](../../milan-obs/README.md) |
| Whole branch | `PATCHED_KERNEL=KERNEL_DIR FLEXPTP_TREE=FLEXPTP_DIR BR_SRC=BUILDROOT_DIR tools/local-ci.sh` | it is `make check` | every row marked yes below, with the version gate and the board configuration checks | [`local-ci.sh`](../../tools/local-ci.sh) |
| Board scripts | `sh validation/pb2-tsn/selftest.sh` | yes | init, admission, shaper, link, trace, IRQ placement | [`selftest.sh`](../../validation/pb2-tsn/selftest.sh) |
| Quick board scripts | `sh validation/pb2-tsn/selftest.sh --skip-v13` | no, a part of the above | the same, without the check of a generated 10-minute ramp | [`selftest.sh`](../../validation/pb2-tsn/selftest.sh#L16) |
| Kernel policy | `python3 validation/pb2-tsn/test-cpsw-strict.py KERNEL_DIR` | yes | the strict CPSW patches in a patched tree | [`local-ci.sh`](../../tools/local-ci.sh#L112) |
| PHY device trees | `python3 validation/pb2-tsn/test-phy-dt.py NEWDIR` | yes | each Ethernet Cap's tree against its table: known mistakes, a change to every property, a change on purpose | [two PHYs](../network/two-phys.md#what-the-build-checks) |
| Cap choice | `bash res/ab/test-cap-choice.sh`, with `SANDBOX=BUILD_DIR` in front for U-Boot's own shell too | yes, without `SANDBOX` | the boot script's device tree on a model of the MDIO bus: each cap, wrong reads, a user's setting, a missing or damaged file, a full environment, both slots; no board | [two PHYs](../network/two-phys.md#how-the-boot-script-finds-the-cap) |
| PHY schema | `python3 validation/pb2-tsn/test-dt-schema.py KERNEL_DIR NEWDIR` | yes | each Ethernet Cap's PHY node against the kernel's own bindings, then on copies with a mistake or without the node, which must be refused | [port a board](../integrator/porting-rtl8211f.md#check-the-tree-against-the-kernels-binding) |
| PHY training at probe | `python3 validation/pb2-tsn/test-boot-training.py KERNEL_DIR` | yes | one bad read of register 9 never gets back into the DP83867, and training starts as before; the first opening sees each changed bit | [the training at probe](../link-policy.md#the-training-at-probe-and-register-9) |
| PHY ID check | `python3 validation/pb2-tsn/test-dp83867-id-check.py KERNEL_DIR NEWDIR` | yes | the DP83867 driver writes nothing to another chip, and the same as before to its own | [the PHY ID check](../network/phy-id-check.md) |
| RTL8211F model | `python3 validation/pb2-tsn/test-rtl8211f.py KERNEL_DIR NEWDIR` | yes | the RTL8211F driver on a register model: EEE and ALDPS off and read back, nothing written to another chip; no board | [port a board](../integrator/porting-rtl8211f.md) |
| RTL8211F polls | `python3 validation/pb2-tsn/test-rtl8211f-poll.py KERNEL_DIR NEWDIR` | yes | each read of a poll wrong in each way, from each state of the link; from five states also two bad reads, or one beside a real change: the link is right again after two good polls; mainline beside it; no board | [port a board](../integrator/porting-rtl8211f.md#a-bad-read-does-not-change-the-link) |
| Port admission | `python3 validation/pb2-tsn/test-avb-policy.py KERNEL_DIR NEWDIR` | no: the image build runs it | the driver's open, replay, admission and link-up code | [validation README](../../validation/pb2-tsn/README.md#samples) |
| Packet filters | `python3 validation/pb2-tsn/test-prio-bpf.py` | yes | each shipped BPF string and `.bpf` file is the `prio_bpf.py` program it names | [reading the filters](../traffic-priority.md#reading-and-debugging-the-filters) |
| Control relay | `sudo unshare -nm python3 validation/control-relay/test_netns.py --output NEWDIR` | yes | relay rules on veth pairs, including board frames | [`test_netns.py`](../../validation/control-relay/test_netns.py#L4) |
| flexptpd as built | `python3 tools/test_flexptp.py FLEXPTP_DIR NEWDIR` | yes | the fork's unit tests on the patched source; the servo replayed through five recorded load onsets; a new grandmaster up to 150 ms off, stepped to or slewed, on a clock with a frequency limit | [`test_flexptp.py`](../../tools/test_flexptp.py) |
| Documentation | `python3 tools/test_doc_checks.py` | yes | the link, style and placeholder checks | [`test_doc_checks.py`](../../tools/test_doc_checks.py) |
| Privacy scan | `python3 tools/check_privacy.py --commits origin/main..HEAD`, with the branch your pull request targets in place of `main` | no: a CI job of its own | the shapes and listed words in each commit, as [CI](ci.md) runs it | [`check_privacy.py`](../../tools/check_privacy.py) |
| Playout | `make -C milan-linux REQUIRE_TSAN=1 check-playout-attach-race` and the other `check-playout-*` targets | yes, with `REQUIRE_TSAN=1` | the USB playout on a virtual clock, its retry after a failure, its reset's gate at each step of a write, each frame whole or silent at each step of a write and of the take, [which frames a write stores](playout-horizons.md), a write by an input's prepared map against the routed write, the listener's receive path and its maps after each change (`check-listener-rx`), and its handover, gate and commits on real threads under ThreadSanitizer, which must be present | [`local-ci.sh`](../../tools/local-ci.sh) |
| Playout mutants | `make -C milan-linux check-playout-mutants` | yes | each mutant of the playout's reset, commits, horizons and measured latency fails its own case, or is reported by ThreadSanitizer between the two functions named (`tests/playout-mutants.sh`); the runner first checks it counts its own bad mutants as failed | [`playout-mutants.sh`](../../milan-linux/tests/playout-mutants.sh) |
| Playout instructions | `make -C milan-linux check-playout-asm` | yes | on an ARMv8.3 core the gate's check and quiet loads are LDAR, a write's tags follow one release fence and the take acquires each tag, with no exclusive pair; in the product's `-O2 -mcpu=cortex-a53` build each writer stores its cells and outputs, then the fence, then its tags; skipped without `aarch64-linux-gnu-gcc` | [`local-ci.sh`](../../tools/local-ci.sh) |
| Sample decode | `make -C milan-linux check-aaf-decode check-aaf-decode-arm64` | yes | received samples against the plain rule for every count, start and end, inside guard pages; the arm64 object is vectorized, and is run where `qemu-aarch64` is installed; a change to each rule must be found: `check-aaf-decode-mutants` | [the sample decode](media.md#the-sample-decode) |
| Received streams | `make -C milan-linux check-listener-rx check-listener-lock check-listener-isolation check-receive-trace` | yes | the receive path bit for bit; when an input counts as locked; a change to one stream leaves the others' samples intact; the trace of late packets | [media tests](../testing/media.md) |
| Saved state and Identify button | `make -C milan-linux check-journal check-identify`, after `milan-linux/tools/fetch-milan-fpga.sh` | yes | other models' journals named and left as they are; one press, held 50 ms, toggles Identify | [saved state](state.md), [Identify](../../milan-linux/IDENTIFY.md) |
| Media telemetry, live | `make -C milan-linux check-media-tm-live`, after `milan-linux/tools/fetch-milan-fpga.sh` | yes | `milan-mediad` on a veth pair, stopped for some ms at a time: its timing block against the wire, `milan-dp -t`, and the telemetry page with the diagnostics, the audio tracing or neither | [the threads that measure themselves](media.md#the-threads-that-measure-themselves) |
| Older Linux headers | `make -C milan-linux check-gptp-headers` | yes | the PHC's measurement builds with the headers before and since Linux 6.12, and each asks for the same clock in the same word | [`old-ptp-header.sh`](../../milan-linux/tests/old-ptp-header.sh) |
| The board's date | `make -C milan-linux/board-clock check` | yes | which date is taken, the token, the start script, and the service between two network namespaces on a clock of its own | [the board's date](../../milan-linux/board-clock/README.md) |
| USB audio A/B grader and runner | `bash validation/usb-audio-ab/test/run.sh NEWDIR` | yes | each fault of the grader's failure model gets its verdict; a CLEAN run with any line, key or byte damaged, or any capture damage, is never CLEAN; nor is any earlier counterexample; each slip's class; a run stops at its first anomaly, starts nothing after it and saves both boards' evidence first | [desk tests](../../validation/usb-audio-ab/README.md#desk-tests) |
| Control and media | `make -C milan-linux check` | yes, in four parts: [`programs`, `control`, `streams` and `timing`](ci.md#the-parts-of-make-check) | `milan-ctrld`, `milan-mediad`, ADP at link return | [milan-linux: build and test](../../milan-linux/README.md#build-and-test-on-the-host) |
| gPTP | `make -C ../flexptp/tests/linux unit` | yes, inside flexptpd as built | timestamps, servo, lock across a grandmaster change | [flexPTP: tests](https://github.com/kebag-logic/flexPTP/blob/acdd45ff69c4454a930062cacaf52e5dbaa95186/linux/README.md#tests) |
| gPTP conformance | `(cd ../flexptp && tests/conformance/run.sh --selftest-only)` | no | the conformance harness itself | [flexPTP pin](../../br2-external/package/flexptp-gptp/flexptp.pin) |

`KERNEL_DIR`, `FLEXPTP_DIR` and `NEWDIR` are in the [placeholders table](../README.md#placeholders); `NEWDIR` must not exist yet, the test creates it.

## Pass markers

`tools/local-ci.sh` stops at the first failing step, with that step's output last. It exits 0 only when every step passed.

Its receipts go to a new folder that it names first: `Local CI receipts: DIR`. Keep that folder with a test report.

Some fixtures need root. They run through `sudo -n`, which never asks for a password, so they fail on a host without passwordless sudo.

`make check` takes `../flexptp` unless `FLEXPTP_TREE` names another clone. The test applies this tree's patches to the pinned revision itself.

It takes `../buildroot` unless `BR_SRC` names another checkout at `buildroot.pin`. Only its Kconfig runs, once per defconfig, so nothing is built there.

## Tests behind the classic issues

| Issue | Test | Command |
|---|---|---|
| Link restart not admitted | port admission | `python3 validation/pb2-tsn/test-avb-policy.py KERNEL_DIR NEWDIR` |
| No ADP at link return | ADP link return | `make -C milan-linux check-adp-link-return` |
| Board frames relayed to Ethernet | board addressed | the relay `test_netns.py` above |
| Rapid reopen stops services | resume burst | `selftest.sh`, line "resume-port under a burst" |
| Lock kept across a grandmaster change | lock reacquisition | `make -C ../flexptp/tests/linux unit` |

See [Reproducing the classic issues](classic-issues.md) for the board side.

## Adding a regression test

Pick the suite that owns the changed file. Then follow its row.

| Changed area | Add | Wire it in |
|---|---|---|
| A board script | a `test-*.sh` beside `selftest.sh`, faking tools | one `expect 0 "what it proves" ...` line |
| A kernel patch | a `test-*.py` reading the patched tree | one line in `part_kernel` of `tools/local-ci.sh` |
| milan-linux | a `test_*.c`, or a `run-netns-*.sh` for whole daemons | `check-programs: check-NAME`, or a line of `check-control` or `check-streams`, in its Makefile |
| The control relay | a `check_*` function | call it from `test_netns.py` |
| flexPTP | a `tests/linux/test_*.c` program | add it to the `unit` target, in the same patch; `tools/test_flexptp.py` runs it on the patched source |

Each test must fail on the old code. Run it once before the fix to prove that.

Give the `expect` label a sentence a reader can act on.

```sh
expect 0 "resume-port under a burst of reopens: superseded events leave quietly, the stack is never stopped" $SHB "$HERE/test-avb-resume-burst.sh"
```

## References

| Source |
|---|
| [Local CI script](../../tools/local-ci.sh) |
| [Board script self-test: the expect helper](../../validation/pb2-tsn/selftest.sh#L36) |
| [Board script self-test: the resume burst line](../../validation/pb2-tsn/selftest.sh#L180) |
| [Relay test: the board-addressed check](../../validation/control-relay/test_netns.py#L308) |
| [milan-linux Makefile: ADP link return](../../milan-linux/Makefile#L1476) |
| [Image build: the admission test runs here](../../build-tdm8-uac2-pb2.sh#L175) |
| [flexPTP: the unit target](https://github.com/kebag-logic/flexPTP/blob/acdd45ff69c4454a930062cacaf52e5dbaa95186/tests/linux/Makefile#L33) |
| [flexPTP pin](../../br2-external/package/flexptp-gptp/flexptp.pin) |
