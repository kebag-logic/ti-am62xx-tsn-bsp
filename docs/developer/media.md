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

`milan-dp` reports the state as `clock_source`, `clock_locked`, `clock_rate_ppb`, `clock_rate_held` and `clock_restarts` ([Live numbers](../manager/live-numbers.md)).

## Through a change of the grandmaster

At a change, the talker and the board take the new time one after the other. Until both have it, timestamps can be far off, though the sound runs on.

A locked input then *holds*: it stays locked and goes by the count of the packets, not by their timestamps.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Timestamps: the input locks
    Timestamps --> Hold: time is uncertain
    Hold --> Timestamps: 5 s after the last uncertain moment
    Hold --> Lost: 15 s in the hold
    Lost --> Timestamps: 5 s after the last uncertain moment
```

*Timestamps and Hold play locked. Lost plays on, but shows as unlocked.*

Time is uncertain while the talker sets `tu` in its packets, and for 2 s after a step or a new grandmaster on the board itself ([`uncertain.h`](../../milan-linux/src/uncertain.h)).

| In a hold | What happens |
|---|---|
| a packet comes | its frames follow the last one's, plus the ones of the packets lost between |
| a packet comes twice | it is dropped |
| the talker numbers its packets from 0 again | they can look like old ones: up to 11 ms silent, once |
| a timestamp is late or early | it is not judged, and does not count |
| the board's own time steps | the streams move with it: one interruption, about 2 ms |
| nothing comes for more than 10 ms | the input unlocks, as at any other time; packets that come back in the hold go by count again. The end of the hold counts a second interruption |
| the same, to a CRF input or the AAF input the media clock follows | it also stays unlocked until the hold ends; the clock domain stays locked |
| the media clock follows this input | it keeps its rate, locked, until it can follow again; at most one restart then |
| the input is unbound | the hold ends: the input unlocks, as at any other time |
| the hold ends | the timestamps place the stream again, with one slip if they differ |

Only a change starts a hold. A talker that sets `tu` in every packet from the first one on is played by count, with no hold.

**Known limit.** With two inputs, both times stepping -1.1 ms at once count three interruptions, not one. 1.6 ms are silent. One test case pins this.

`milan-dp` shows it as `listener_hold` and `crf_hold`: `none`, `hold` or `lost`. `listener_hold_reason` says whose time it is.

**How to modify.** The three times are in `uncertain.h`. A new rule needs its row in `test_uncertain.c`, and one in `test_listener_hold.c` or `test_crf_hold.c`; run `check-hold`.

**Impact.** A hold too short brings back the silence of up to 2.5 s. One too long hides a talker whose time is really lost.

## The sample decode

A packet carries each sample high byte first. The listener swaps the bytes in `aaf_samples_to_host()` ([`aaf.c`](../../milan-linux/src/aaf.c)), once for each input the packet plays on.

It takes four samples at a time, then the rest one by one. It is plain C: the compiler turns each block into one vector load, swap and store.

A compiler that stops doing so gives the same sound, but the listener loses time in every slot.

So an arm64 build runs [`check-decode-vector.sh`](../../milan-linux/scripts/check-decode-vector.sh) on the object, and stops if its loop does not decode four samples at a time.

**How to modify.** Keep the block a fixed size. Then run `check-aaf-decode`, `check-aaf-decode-arm64` and `check-aaf-decode-mutants`.

**Impact.** A mistake here is wrong samples on every input.

The real-time threads see no change: they already use the vector registers to copy samples, and the kernel saves those registers for each thread.

## The threads that measure themselves

With the [audio tracing](../audio-tracing.md) on (`AVB_MEDIA_TELEMETRY=1`) and DIAG off, the talker and the listener run second builds of their threads. These store one raw record of every pass.

The main thread makes all figures of them, on CPU 0: the timing windows and the first and last faults for the [telemetry exporter](../../milan-linux/telemetry/README.md#the-timing-windows).

```text
 talker.c, listener.c --+--> .o      the release's threads: none of the recording code
                        +--> _tm.o   the same sources with MEDIA_TM 1, started when asked for
                               |
                               |  every pass: one record of raw values, nothing judged, nothing added up
                               v
                a ring of 65536 records, 8 s at 8000 passes a second, for each thread   /dev/shm/milan-media-tm-talker, -tm-listener
                               |
                               v  every 100 ms, on CPU 0
                main thread: windows, counts, faults, the log --> /dev/shm/milan-media-tm --> exporter
```

It is off by default. A release then runs `talker.o` and `listener.o`: the recording code is inside `#if MEDIA_TM`, and the compiler gives the same objects as without it.

Not asked for, the main thread logs that in one line and removes what an earlier run left.

Every 100 ms it tests one flag for this, and does nothing more.

DIAG goes first: with DIAG on the plain threads run, and one line in the log says why. The second builds leave out the code of the diagnostics.

**Why every pass does the same work.** A fault comes rarely, so code only for faults is not in the caches when it is needed.

It would run slowest in the pass that is already late.

So the record is the same store of the same values each time, with a fault or without.

The work grows with the packets alone: two stores for each that an input takes, one if it is not played.

Past the twelfth they go to a spare place, at the same cost.

The lines of a record are fetched two passes before.

| Record | Size | Holds |
|---|---|---|
| a talker's slot | 32 bytes | the slot's time, the wake after it was due, the work, the FIFO's level, slots skipped just before it, PDUs made and sent |
| a listener's pass | 64 bytes, and 64 more past four PDUs | the read's gPTP and raw time, the wake, the drain, and of each PDU its margin, sequence number and what the playout took |

A pass records twelve PDUs one by one. Any more come after a stall: they are only counted, as `unseen`.

A PDU's margin is against its own read. A pass that read more than once says so, and the main thread then gives none of its PDUs a time.

A thread never waits for the main thread, nor looks at it. A record not taken within 65536 passes is written over, and the reader counts it as lost.

**Recording decides nothing.** No reading that only `MEDIA_TM` takes may replace one that the audio path uses.

`check-listener-same` runs the listener's loop in both builds on the same packets, and compares every write and counter.

**What the main thread leaves out.** What it takes at one 100 ms tick is a report.

A report whose records are not one series is left out of the windows:

| Seen | Left out |
|---|---|
| gPTP time stepped between two records | slack, wake and delay; the talker's for 1 s more |
| records were lost | the time that they would have covered |
| no record at all | that tick gives no report, and the source's age grows |

What a record says of itself, a refused PDU too, is counted even when the one before it is lost.

The rings are shared memory, for root only. Another program can copy them while the threads run, as `mtm_take_slot` and `mtm_take_pass` do.

On a computer, [`record.sh`](../../host/telemetry/trace/README.md) makes a file of them for a trace viewer.

The board can also keep them itself [when a fault comes](../../milan-linux/telemetry/README.md#a-file-at-a-fault).

| File in `milan-linux/src` | What it holds |
|---|---|
| `media_tm.h` | the block's layout, which the exporter reads |
| `media_tm_thread.h` | the records, the rings, the writer, and how to read one record |
| `media_tm_roll.h` | what the main thread calls every 100 ms |
| `media_tm.c` | the main thread's side: windows, faults, the block, the log |
| `tm_save.h`, `tm_save_*.c`, `avb_tm_save.c` | the program that keeps the records at a fault |
| `talker_tm.c`, `talker_tm_stats.c` | the talker's second builds, without and with `AVB_LOOP_STATS=1` |
| `listener_tm.c`, `listener_tm_stats.c` | the listener's |
| `media_tm_names.h` | the names of the sources, kinds and tests, for both readers |
| `media_tm_read.h` | which of the block's figures are readings of now, one rule for both readers |
| `media_tm_print.c` | the block as text, for `milan-dp -t` |

**How to modify.** First see whether the main thread can work the figure out from what a record holds. Then only `media_tm.c` changes, and no media thread.

A new raw value goes into the record in `media_tm_thread.h`, and is given in `talker.c` or `listener.c` inside `#if MEDIA_TM`. Never add a branch that only a fault takes.

A new source goes into `enum mtm_source`, with a name in `tm_timing.c`. A changed offset, unit or meaning needs a new `MEDIA_TM_VERSION`: an exporter that expects another one shows the source as down.

Then run the tests:

```sh
make -C milan-linux check-media-tm check-tm-ring check-tm-writer check-talker-step check-listener-tm \
	check-listener-same check-listener-rx check-loop-syscalls check-media-tm-live
milan-linux/tests/run-netns-media-tm-listener.sh milan-linux/build
make -C milan-linux/telemetry check
```

`check-tm-writer` counts the instructions of the writer: it limits the largest number and allows a spread of eight. A small increase can pass.

`check-loop-syscalls` runs the threads under a filter that catches every system call.

A change also needs `talker.o` and `listener.o` compared with the ones before it: they must be equal.

**Impact.** The limit is on the longest pass, from its wake to its end, without the talker's pacing wait.

With the records on, it may be at most 20 % longer than the longest pass without them, in windows of the same load and length.

Only a board can show this: an instruction count says nothing of the caches. Measure it again after a change of the writer.

Measured on 27 December 2026 with commit `c29f6f18`, three windows of 60 s each way, in turns.

Both builds timed the pass between waits, with clock readings of their own, and excluded the talker's pacing wait.

The load was 32 channels and four streams each way. The target was 3700 small USB network packets a second each way.

| Loop | Longest pass without the records | With them | Change |
|---|---|---|---|
| talker | 47.7 us | 45.1 us | -5.5 % |
| listener | 59.9 us | 61.5 us | +2.7 % |

The three windows without them already differ by 12 % for the talker, and by 16 % for the listener. Both changes are smaller than that.

Two windows more each way, on the next commit, `e1d0ce9f`: -10.1 % for the talker and +8.7 % for the listener.

While it is on, the listener's ring takes 8 MB of locked memory and the talker's 2 MB. Off, there is no ring.

## How to change it

| Setting | Default | What it is |
|---|---|---|
| `AVB_TALKER_LEVEL` (`-L`) | 144 frames in the board profile, 3 ms | the level the servo holds: the bridge's own delay from USB to the packet |
| `AVB_PTO_NS` (`-o`) | 2 000 000 | the outputs' default presentation time offset; a controller can set one output's |
| `AVB_RT_CPU` (`-a`) | CPU 3 | the talker thread's CPU ([CPU layout](../integrator/invariants.md)) |
| `AVB_MEDIA_TELEMETRY` | off | `1` runs the media threads that measure themselves; only with DIAG off. [`avb-tracing`](../audio-tracing.md) alone sets it |

The first three are set in [`avb.env`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env) and changed for a board in `local.env` ([Settings files](../medium/settings.md)). They take effect at the next boot.

The last one is set in `avb.env` itself, then the board is rebooted.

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
