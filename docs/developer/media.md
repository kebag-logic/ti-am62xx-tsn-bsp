# Media path

**Level: Developer**

The media path carries the audio: from USB to the network as a *talker*, and from the network to USB as a *listener*. On the board it is one program, `milan-mediad`.

The full design is in the [milan-linux README: the talker](../../milan-linux/README.md#the-talker-usb-to-milan-10-11) and [the listener](../../milan-linux/README.md#the-listener-milan-to-usb-12).

## How it works

```mermaid
flowchart LR
    Host[USB host playback] --> Gadget[UAC2 gadget]
    Gadget --> Talker[Talker: one PDU per stream per slot]
    Clock[Media clock] --> Talker
    Talker --> Eth[eth0]
    Eth --> Listener[Listener]
    Listener --> Playout[Playout ring]
    Clock --> Playout
    Playout --> Capture[USB host capture]
    Talker --> Servo[Servo: USB feedback]
    Servo --> Host
```

*Both directions run on one media clock. The servo keeps the USB host at its pace.*

The *media clock* is the board's timeline of 48 kHz frames, on gPTP time. Every six frames is a *slot*: 125 µs.

At each slot the talker reads six frames of each USB channel.

Each running output stream sends one AAF packet with its run of channels, stamped with the slot's time plus the *presentation time offset* (PTO).

Every 96th frame it also sends one CRF packet, the clock reference stream.

The default layout is four AAF streams of eight channels each way, with the CRF stream after them, index 4.

The USB host's clock is not the media clock.

A *servo* watches the talker's buffer level and steers the host's rate through the gadget's feedback. While it holds the level, no sample is resampled, dropped or repeated.

A host that runs too far ahead is the exception. Frames past `AVB_TALKER_LEVEL_MAX`, 288 in the shipped `avb.env`, are dropped, and the talker's `overruns` line in `milan-dp` counts them.

The listener writes each packet's frames into the *playout*, one ring of the USB capture channels. Each frame lands at the media clock frame its presentation time names.

A packet more than one frame from where the stream should continue places the stream again. That counts as `STREAM_INTERRUPTED`.

The maps decide which USB channel goes in which stream channel ([Channel routing](../medium/routing.md)). The talker reads them every 10 ms and takes a new map from the next slot.

The listener works out an input's outputs once a change, not at every packet.

**The rule.** Code that changes an input's routes or channels calls `prepare_maps()` after it. Without that, the old outputs play on. `check-listener-rx` tests it.

## The clock source

| Clock source | The media clock follows |
|---|---|
| 0, internal | gPTP time itself: frame *f* at *f* × 1e9 / 48 000 ns |
| 1, the CRF input | the timestamps of the clock reference stream it receives |
| 2 + *k*, AAF input *k* | the timestamps of that input's talker |

When the source's input is lost, the timeline holds at the last period, unlocked.

A new source, or a new run of the input, restarts the media clock: each stream marks it with the `mr` bit.

`milan-dp` reports the state as `clock_source`, `clock_locked`, `clock_rate_ppb` and `clock_restarts` ([Live numbers](../manager/live-numbers.md)).

## The sample decode

A packet carries each sample high byte first. The listener swaps the bytes in `aaf_samples_to_host()` ([`aaf.c`](../../milan-linux/src/aaf.c)), once for each input the packet plays on.

It takes four samples at a time, then the rest one by one. It is plain C: the compiler turns each block into one vector load, swap and store.

A compiler that stops doing so gives the same sound, but the listener loses time in every slot.

So an arm64 build runs [`check-decode-vector.sh`](../../milan-linux/scripts/check-decode-vector.sh) on the object, and stops if its loop does not decode four samples at a time.

**How to modify.** Keep the block a fixed size. Then run `check-aaf-decode`, `check-aaf-decode-arm64` and `check-aaf-decode-mutants`.

**Impact.** A mistake here is wrong samples on every input.

The real-time threads see no change: they already use the vector registers to copy samples, and the kernel saves those registers for each thread.

## The threads that measure themselves

With DIAG on and `AVB_MEDIA_TELEMETRY=1`, the talker and the listener run second builds of their threads. These keep timing windows and the first and last faults for the [telemetry exporter](../../milan-linux/telemetry/README.md#the-timing-windows).

```text
 talker.c, listener.c --+--> .o      the release's threads: none of the measuring code
                        +--> _tm.o   the same sources with MEDIA_TM 1, started when asked for
                               |
                               |  each slot, each packet: a sum, a least, a greatest, a count
                               v                           in memory the pass writes anyway
                every 50 ms one report --> ring of 128 --> main thread, CPU 0, every 100 ms
                a fault: one record    --> ring of 64  -->     |
                                                               v
                                     /dev/shm/milan-media-tm: windows, counts, faults
```

Each thread has its own sums and its own rings, also when one loop runs both.

A release has DIAG off, so it runs `talker.o` and `listener.o`. The measuring code is inside `#if MEDIA_TM`, and the compiler gives the same objects as without it.

Not asked for, the main thread logs that in one line and removes an earlier run's block. Every 100 ms it tests one flag for this, and does nothing more.

**Where the work is done.** Three places, by what they cost the audio:

| Place | What it does |
|---|---|
| the pass or slot | adds to sums and extremes; a listener's fault is only noted |
| after it, in the time until the next tick | the listener counts its noted faults and makes the record; the talker does both after its send; each thread's report, made in one pass and handed over in the next |
| the main thread | windows, causes of late packets, clock steps, the block and the log |

**What it leaves out.** For the diagnostics the plain listener records every packet (`RX_TRACE`) and works out each input's presentation error. The one that measures itself does neither.

The records go to memory that no cache holds, and each error takes two divisions. Together they are more work than the measuring.

So `milan-dp` has no `listener_align_*` then, the log says `not measured`, and the exporter's page has no such figure. To see both, take two runs.

No sample takes a clock reading, a lock or a system call of its own. A report reads `CLOCK_MONOTONIC` once.

A report never waits for the main thread, nor looks at it. One not taken in 6.3 s is written over.

The next one's number shows the gap. The totals of the faults do not suffer.

A fault's record is not written over, as the first ones tell most. With no place left it is dropped and counted.

A listener's pass notes up to sixteen faults (`TM_NOTES`) and only counts the others, which come after a stall. Looking into more would delay the packets behind them.

**Measuring decides nothing.** No reading that only `MEDIA_TM` takes may replace one that the audio path uses.

`check-listener-same` runs the listener's loop in both builds on the same packets and compares every write and counter.

**What a report says of itself.** A report whose samples are not one series carries a mark, and the main thread leaves it out of the windows:

| Seen | Left out |
|---|---|
| an output that starts, stops or moves, a new media clock epoch, a step that rebased the slots | the talker's slack and wake |
| the USB host did not play in every slot | the FIFO |
| another binding, or a toggled `mr` | that input's slack |
| the loop took or left its core | all of the thread's |
| gPTP time stepped between two reports: the main thread finds it | slack, wake and delay; the talker's for 1 s more |

With no output left the talker is held: its slots run on with `-U`, but give no sample and no fault.

| File in `milan-linux/src` | What it holds |
|---|---|
| `media_tm.h` | the block's layout, which the exporter reads |
| `media_tm_thread.h` | the media thread's side: the sums, the report, the rings |
| `media_tm_roll.h` | what the main thread calls every 100 ms |
| `media_tm.c` | the main thread's side: windows, faults, the block |
| `talker_tm.c`, `talker_tm_stats.c` | the talker's second builds, without and with `AVB_LOOP_STATS=1` |
| `listener_tm.c`, `listener_tm_stats.c` | the listener's |

**How to modify.** Add a source to `enum mtm_source`, and its sum to the thread's report. Add to it in `talker.c` or `listener.c` inside `#if MEDIA_TM`, and give it a name in `tm_timing.c`.

A report has three cache lines and is full. A fourth costs its fetch: measure it first.

A changed offset, unit or meaning needs a new `MEDIA_TM_VERSION`: an exporter that expects another one shows the source as down.

Then run the tests below. `check-loop-syscalls` runs the loops' threads under a filter that catches every system call:

```sh
make -C milan-linux check-media-tm check-talker-step check-listener-tm check-listener-same check-listener-rx \
	check-loop-syscalls
milan-linux/tests/run-netns-media-tm.sh milan-linux/build
milan-linux/tests/run-netns-media-tm-listener.sh milan-linux/build
make -C milan-linux/telemetry check
```

**Impact.** With DIAG on, the sums are added in each of the 8000 slots a second on the media threads' cores, in the listener once for each packet.

On arm64 this is about 80 instructions more in a talker's slot, against the release's own build under DIAG.

A listener's pass of four packets has about 50 fewer, because the measuring build keeps no trace of each packet.

Both figures are of the whole pass, from one wait to the next.

`make -C milan-linux tm-cost` counts them again, with an arm64 compiler and `qemu-aarch64` ([`run-tm-cost.sh`](../../milan-linux/tests/run-tm-cost.sh)).

A change also needs `talker.o` and `listener.o` compared with the ones before it: they must be equal.

## How to change it

| Setting | Default | What it is |
|---|---|---|
| `AVB_TALKER_LEVEL` (`-L`) | 144 frames in the board profile, 3 ms | the level the servo holds: the bridge's own delay from USB to the packet |
| `AVB_PTO_NS` (`-o`) | 2 000 000 | the outputs' default presentation time offset; a controller can set one output's |
| `AVB_RT_CPU` (`-a`) | CPU 3 | the talker thread's CPU ([CPU layout](../integrator/invariants.md)) |
| `AVB_MEDIA_TELEMETRY` | off | `1` runs the media threads that measure themselves, with DIAG on |

These are set in [`avb.env`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env) and changed for a board in `local.env` ([Settings files](../medium/settings.md)). They take effect at the next boot.

[Latency](../medium/latency.md) changes the USB side's buffer depth, the Medium way. A code change is in [`milan-linux/src`](../../milan-linux/src): `talker.c`, `listener.c`, `playout.c`, `servo.c` and `media_clock.h`.

## Impact

**What can break.** Silence, from a stream that never starts or a wrong map.

Late packets, from a PTO or level too small for the network. Drift or clicks, from a servo or clock change.

**What to retest.** On the host, after [Prepare once](offline-tests.md#prepare-once), the loop and the clock change:

```sh
make sim
milan-linux/tests/run-netns-clock.sh milan-linux/build
make -C milan-linux check
```

`make sim` checks a 32-channel ramp bit for bit. The [media tests](../testing/media.md) say which target covers which part.

On a board: [First sound](../entry/first-sound.md), then compare `milan-dp` before and after under the same load. Listen too: a host test cannot show real-time timing on a board.

**How to undo.** Revert the setting in `local.env` and reboot, or revert the code and redeploy the [three programs](build-one-piece.md#example-2-daemon-code).
