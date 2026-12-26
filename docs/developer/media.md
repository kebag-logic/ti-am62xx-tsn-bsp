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

With DIAG on, the talker and the listener run second builds of their threads. These keep timing windows and the first and last faults for the [telemetry exporter](../../milan-linux/telemetry/README.md#the-timing-windows).

```text
 talker.c, listener.c --+--> .o      the release's threads: none of the measuring code
                        +--> _tm.o   the same sources with MEDIA_TM 1, started with DIAG on
                               |
                               |  each slot: slack, wake, FIFO, work
                               |  each packet: slack; each pass: its delay, its work
                               v                        no lock, no system call added
                open bucket --50 ms--> ring of 128 --> main thread, CPU 0, every 100 ms
                                                           |
                                     /dev/shm/milan-media-tm: windows, counts, faults
```

Each thread has its own buckets and its own ring, also when one loop runs both.

A release has DIAG off, so it runs `talker.o` and `listener.o`. The measuring code is inside `#if MEDIA_TM`, and the compiler gives the same objects as without it.

With DIAG off the main thread logs that one line and removes an earlier run's block. Every 100 ms it tests one flag for this, and does nothing more.

Samples go into the thread's own memory. A full ring loses a bucket, never time: the totals go on, and the bucket's number shows the gap.

The main thread gets a copy of the counts, made in a pass of its own after a report's buckets.

The copy also says up to where the ring belongs to it.

Of the telemetry's own counts, the main thread reads that copy only, never those that a slot or a pass writes.

**Measuring decides nothing.** No reading that only `MEDIA_TM` takes may replace one that the audio path uses.

`check-listener-same` runs the listener's loop in both builds on the same packets and compares every write and counter.

**What ends the windows.** `talker.c` calls `mtm_restart`, and `listener.c` `mtm_cut`, when what comes before and after is not one series:

| Seen | Restarts |
|---|---|
| a step of gPTP time since the slot before, in the wait or in the send | slack, wake |
| an output that starts, stops or moves, a new media clock epoch, the loop taking or leaving its core | all of them |
| the USB host starts or stops | FIFO |
| at the listener: a step of gPTP time between two receive readings | every input's slack |
| at the listener: another binding, or a toggled `mr` | that input's slack |
| at the listener: its loop taking or leaving its core | all of its own |

Most slots and passes cut nothing. The listener's cuts between two waits or reads of the ring share one reading of `CLOCK_MONOTONIC`.

All but the first of them came later than it says. So no window counts the bucket that such a cut ends, nor the one it opens.

A series closes one bucket for its cuts before a report of the same pass, and one for those after it.

What comes between two such cuts is left out, and counted as such.

At most, a listener pass with four inputs does this:

| What | At most | Which |
|---|---|---|
| buckets closed | 14 | 4 before the report, 6 at it, 4 after it |
| entries for the ring | 16 | 6 buckets that wait from before, the first 8 of these, 2 faults |
| own readings of `CLOCK_MONOTONIC` | 5, and 1 for each read of the ring | new bindings, their backlog, the loop's core, the socket's packets, the delay |

A read of the ring takes up to 64 packets. The backlog of new bindings also takes one reading of gPTP time.

A report uses the reading that the plain build takes too.

A slot with neither a cut nor a report reads no clock for them: `mono_raw` in a `gptp_reading` is another clock and never a bucket's time.

With no output left the talker is held: its slots run on with `-U`, but give no sample and no fault.

| File in `milan-linux/src` | What it holds |
|---|---|
| `media_tm.h` | the block's layout, which the exporter reads |
| `media_tm_thread.h` | the media thread's side: samples, buckets, the ring |
| `media_tm.c` | the main thread's side: windows, faults, the block |
| `talker_tm.c`, `talker_tm_stats.c` | the talker's second builds, without and with `AVB_LOOP_STATS=1` |
| `listener_tm.c`, `listener_tm_stats.c` | the listener's |
| `media_tm_names.h` | the names of the sources, kinds and tests, for both readers |
| `media_tm_read.h` | which of the block's figures are readings of now, one rule for both readers |
| `media_tm_print.c` | the block as text, for `milan-dp -t` |

**How to modify.** Add a source to `enum mtm_source`, sample it in `talker.c` or `listener.c` inside `#if MEDIA_TM`, and give it a name in `media_tm_names.h` and a family in `tm_timing.c`.

A changed offset, unit or meaning needs a new `MEDIA_TM_VERSION`: an exporter that expects another one shows the source as down.

Then run the tests below. `check-loop-syscalls` runs the loops' threads under a filter that catches every system call:

```sh
make -C milan-linux check-media-tm check-talker-step check-listener-tm check-listener-same check-listener-rx \
	check-loop-syscalls
milan-linux/tests/run-netns-media-tm.sh milan-linux/build
milan-linux/tests/run-netns-media-tm-listener.sh milan-linux/build
make -C milan-linux/telemetry check
```

**Impact.** With DIAG on, the sampling runs in each of the 8000 slots a second on the media threads' cores, in the listener once more for each input.

A change also needs `talker.o` and `listener.o` compared with the ones before it: they must be equal.

## How to change it

| Setting | Default | What it is |
|---|---|---|
| `AVB_TALKER_LEVEL` (`-L`) | 144 frames in the board profile, 3 ms | the level the servo holds: the bridge's own delay from USB to the packet |
| `AVB_PTO_NS` (`-o`) | 2 000 000 | the outputs' default presentation time offset; a controller can set one output's |
| `AVB_RT_CPU` (`-a`) | CPU 3 | the talker thread's CPU ([CPU layout](../integrator/invariants.md)) |
| `AVB_MEDIA_TELEMETRY` | on with DIAG | `0` keeps the release's media threads with DIAG on |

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
