# USB discontinuity diagnostics

**Level: Developer**

This page finds where USB audio lost its continuity. Three sources tell more and more, and each costs more to turn on.

```mermaid
flowchart LR
    Stock[Every image: missed USB requests] --> Diag[Diagnostics mode: MEDIA_DIAG rows, after a reboot]
    Diag --> Dev[Developer kernel: USB completion errors]
```

*Start on the left. Go right only when the left side does not explain the gap.*

## Missed USB packets, in every image

The kernel counts the USB audio requests that missed their interval, since the gadget was bound.

A request missed its interval when it completed with `-EXDEV`: the interval passed before its packet was sent or received.

Either the board queued the request late, or the host did not service that interval. The count does not say which.

`usb_in_missed`: requests to the host (the board's playback). While the playback runs, their frames do not reach the host.

It grows by some 40 each time the computer closes a recording: no audio is lost. Growth while a recording runs is lost audio.

`usb_out_missed`: requests from the host (the board's capture). What such a request reports received is taken as usual, normally nothing.

It is not a count of empty packets. An interval with no request queued completes nothing and is not counted.

So a zero does not show that the audio was continuous. Compare with what the host recorded.

Requests differ in size, and a missed one may carry no audio at all. No number of lost frames follows from the count.

Read them in `milan-dp`, or in `/sys/class/sound/card*/usb_in_missed` and `usb_out_missed`.

The kernel log says `isochronous request missed its interval` with the total, at most once every 10 s per direction.

The kernel's rate limiter adds lines of its own, `callbacks suppressed`, so count the counters, not the log lines.

They come from [UAC2 patch 0010](../res/tdm8-pb2/uac2-patches). A kernel without it prints no such line.

## With diagnostics on

Turn on the diagnostics mode and reboot before collecting a trace ([Runtime diagnostics](runtime-diagnostics.md)).

Read `milan-dp` for `MEDIA_DIAG v=1` rows and `DIAG_CLOCK`.

SIGUSR1 also asks mediad to log its counters from the housekeeping thread.

It also prints the receive trace to standard error, a line `RX_TRACE` each: the last 32768 packets of each input. With `AVB_MEDIA_TELEMETRY=1` no audio packets are in it.

The listener that [measures itself](developer/media.md#the-threads-that-measure-themselves) keeps no such record: writing it is more work than all the measuring.

A stop prints no trace, and ends one that still runs. Ask for the trace before the stop.

Check [MILAN_MEDIA_VERSION](../milan-linux/src/media.h) for the block version. Install milan-ctrld, milan-mediad and milan-dp together.

Older readers reject the new layout.

The media mode fields, `mode`, `mode_why` and `pto_short`, take version 11's last four bytes, which were padding. The size, the offsets and the version stay.

No Milan observation-interval counter is changed.

Counts persist across binds, stops, format and clock changes; they restart with mediad.

Identify the epoch by boot ID, PID and start_ns.

mono_ns marks the start of sampling (normally every 100 ms); last_ns is the last
event's CLOCK_MONOTONIC time, zero if none.

Each count/timestamp pair is coherent; the complete set is not one atomic snapshot.

No audio sample, servo or reset decision depends on them.

| Event | Unit and meaning |
|---|---|
| rx_ring_under | Frames absent when consuming a primed input path. Initial silence and stopped/unbound inputs excluded. A frame played while its write still stores the diagnostics' tags, which come after the run's own, counts here too; that write counts it late. |
| rx_ring_over | Frames rejected beyond the ring's far edge. |
| rx_seq_gap | PDUs with a nonconsecutive sequence number, including duplicates/reordering; not inferred packet loss. |
| rx_late_drop | Frames rejected behind the playout guard, actually discarded. |
| tx_ring_under | Running/repriming FIFO dry frames, including a host stop's tail; intentional idle silence excluded. |
| tx_ring_over | Capture frames discarded beyond the cushion maximum. |
| capture_xrun | Negative capture availability results, per active output. |
| playback_xrun | PCM EPIPE/ESTRPIPE results, per primed input. |

Path k is STREAM_INPUT k for rx/playback, STREAM_OUTPUT k for tx/capture.

The CRF input follows the configured AAF inputs (default index 4); it publishes
rx_seq_gap only, with ring and late-drop fields unused.

Default 8/8/8/8 channels are 0–7, 8–15, 16–23, 24–31.

Retain milan-dp mapping rows for dynamic maps: counters follow logical streams,
including fanout.

Shared capture/PCM incidents repeat on affected paths and are not independent physical
faults.

Frame tags are diagnostic only; audio never depends on them.

## Completion errors, developer kernel

Read `/sys/kernel/debug/uac2-card*/completions` on a [developer kernel](developer/trace-kernel.md) with debugfs mounted. A release kernel has no debugfs.

It has an epoch start_ns, monotonic sample time and sparse error bins for USB IN, OUT
and feedback.

Negative errno statuses 1–4095 each have independent counts and last timestamps.

Status zero rows mark coverage, not successful packet counts.

Invalid statuses are explicitly aggregated with the last invalid status.

ESHUTDOWN/ECONNRESET and disabled-endpoint callbacks are counted before early returns:
interpret expected teardown errors with gadget lifecycle evidence.

Counts survive altsettings and reset on card recreation.

Missing debugfs is missing evidence.

Successful completions add a branch, no clock read or lock.

Only errors take a short diagnostic lock; no callback allocates.

Three tables use about 192 KiB.

Media ring tags add 32 KiB at 1024 frames; atomics must be lock-free.

Audio threads never format or emit diagnostic logs.

Host fixtures cover status indexing, actual callback prefixes through their early
returns, listener dispatch, actual ring writes/consumption, path isolation and
concurrent snapshots.

Host tests cannot qualify UAC2/DWC3 or physical USB.

Each diagnostic COUNTER_SAMPLE includes the producer’s monotonic time in nanoseconds, stream identity, counter validity and generation.

## Back to normal, and what to retest

Turn the diagnostics mode off with `avb-diag off`, then reboot ([Runtime diagnostics](runtime-diagnostics.md)). A developer kernel goes back as in [Developer kernel](developer/trace-kernel.md#back-to-a-release-kernel).

**Impact.** The counters cost little, but the diagnostics mode and the developer kernel are not what a release runs.

Compare a gap seen with them on against the same load with them off.

**Retest.** After a fix, the same load and the same reading, then [First sound](entry/first-sound.md) and a recording on the host.
