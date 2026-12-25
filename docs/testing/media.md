# Media tests

**Level: Developer**

This page picks the host test for a change to the daemons in `milan-linux`. All of them run on a [build host](../developer/host.md), without a board.

Prepare the host once first, as in [Prepare once](../developer/offline-tests.md#prepare-once): `check-config` needs the generator submodules and PyYAML.

`make -C milan-linux check` runs most targets below, but not `check-adp-ready`: run that one by name. A single target runs one part, which is faster while you work.

## Pick a target

| You changed | Run | It checks |
|---|---|---|
| the talker or its servo | `make -C milan-linux check-talker-step check-talker-recovery` | the talker across steps of gPTP time on a simulated clock, and its recovery tests |
| the playout, the listener's ring | `make -C milan-linux REQUIRE_TSAN=1 check-playout-sampling check-playout-drain check-playout-retry check-playout-gate check-playout-horizon check-playout-map check-playout-attach-race check-playout-gate-race` | the playout on a virtual clock, its retry, its reset gate and [which frames a write stores](../developer/playout-horizons.md); a write by a prepared map against the routed write; the last two on real threads, under ThreadSanitizer |
| the clock reference stream | `make -C milan-linux check-crf-handoff check-crf-unbind check-crf-bind-setup` | the CRF input's handover, unbinding and binding setup |
| the listener's separation of streams | `make -C milan-linux check-listener-isolation` | that a change to one binding leaves the samples of the others intact |
| saved state | `make -C milan-linux check-journal check-nvm-file check-binding-burst` | journals per model, the writer, a burst of bindings ([Saved state](../developer/state.md)) |
| the entity profile | `make -C milan-linux check-config` | that the generated files match both profiles ([Control path](../developer/control.md)) |
| USB channel names | `make -C milan-linux check-cluster-names` | the names file the USB channel names come from |
| discovery at link-up | `make -C milan-linux check-adp-link-return check-adp-ready` | announcements at link return, late peers, contention |

The two race targets need ThreadSanitizer in the compiler. Without it, `check-playout-gate-race` fails, and so does `check-playout-attach-race` under `REQUIRE_TSAN=1`.

## The loop tests

These run whole daemons in private network namespaces, with a simulated USB host. Run them from the repository root after `make sim` built the programs.

| Command | What changes |
|---|---|
| `make sim` | one bridge, a 32-channel ramp, checked bit for bit |
| `milan-linux/tests/run-netns-4x4.sh milan-linux/build 10` | two bridges, four eight-channel streams and CRF, separate USB clocks |
| `milan-linux/tests/run-netns-clock.sh milan-linux/build` | a controller and a slow peer change the media clock source |

[Run the bridge without a board](../developer/simulation.md) lists the other runners, by question.

## What a pass means

A unit target prints its checks and exits 0. `make sim` ends with `RESULT: PASS` from the ramp checker, then `loop: PASS`.

The other two runs end with `4x4: PASS` and `clock: PASS`. Check the exit status too. On a failure, read the first `[FAIL]` line before the verdict.

A host pass shows the logic, not the timing. Real-time behavior, USB enumeration, PHY timestamps and audio hardware need a board: repeat [First sound](../entry/first-sound.md) after the change.

## Add a test

Add a `tests/test_*.c` program with a build rule and a `check-*` target, and add that target to `check` ([Adding a regression test](../developer/offline-tests.md#adding-a-regression-test)).

The test must fail on the code before your fix: run it once to prove that.
