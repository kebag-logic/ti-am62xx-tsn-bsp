# Runtime diagnostics

**Level: Medium**

The board has one switch for extra diagnostics, called DIAG, off in every release.

Turn it on only when the normal numbers cannot explain a problem, and turn it off afterwards.

## How it works

```mermaid
flowchart LR
    Stock[Normal counters] --> Need{More evidence needed?}
    Need -->|no| Compare[Compare readings]
    Need -->|yes| On[avb-diag on, reboot]
    On --> Trace[Collect during the same boot]
    Trace --> Off[avb-diag off, reboot]
    Off --> Compare
```

*Diagnostics add load, so a reading taken with them on is not a release reading.*

`avb-diag on` writes `DIAG=1` to `/data/etc/avb/diag.env`, and `avb-diag off` writes `DIAG=0`. A missing file means off.

Each program reads the switch when it starts, so a change acts at the next boot. The file is on `/data`, so the setting survives reboots and updates.

The normal counters run in both modes: protocol counters, presentation times, clock servos, retries, admission checks, the watchdog and the boot health checks. Read them first, in [Live numbers](manager/live-numbers.md).

## Commands

On the **board**. The `on` and `off` commands print nothing when they work. Each example runs `reboot` after the setting is saved. Run it over SSH, or on the SK's J15 console.

On a PB2, disconnect TX and any pulled-up RX before you apply or undo the change. Keep ground on until power is off ([why](entry/first-boot.md#the-serial-adapter-optional)).

| Task | Command |
|---|---|
| Read the setting | `avb-diag enabled && echo on \|\| echo off` |
| Turn it on | `avb-diag on && reboot`, then read the setting: it prints `on` |
| Turn it off | `avb-diag off && reboot` |

Before a change, note the current setting: the undo puts it back.

To run one test with diagnostics on, from a build host with sole use of the board: `validation/pb2-tsn/with-board-diagnostics.sh HOST COMMAND`.

It needs SSH to `HOST` without a password prompt, with a key: it uses `ssh -o BatchMode=yes`.

It turns DIAG on, waits for a healthy boot and checks that the diagnostics run. Then it runs the command on the host.

It always ends by turning DIAG off and checking it, even when DIAG was on before. Turn it on again yourself if you need it.

## What it turns on

| Part | Turned on | Cost |
|---|---|---|
| Boot scripts | start and end times in the boot event log | a few log lines |
| `avb-trace.sh` | scheduling probes, scheduler delay and blocked-thread samples, a saved trace record | nice 19 and idle I/O; the record moves to a second file once it passes 4096 KiB, replacing the older one |
| `milan-obs` | the outside observer on the PRU and M4F cores; a per-core task publisher | those cores; a publisher on CPU 0 |
| `milan-mediad` | AAF and CRF receive histories, timestamp jumps, `MEDIA_DIAG` rows | 32 KiB of ring tags |
| `milan-mediad`'s talker and listener | [builds that measure their timing](developer/media.md#the-threads-that-measure-themselves) for the telemetry exporter | on the media threads' CPUs, a clock reading a slot and a pass of the ring, and sums for each packet at each input it reaches; a change of the streams reads the clock again, in one pass at most four times and once for each read of the ring; every 50 ms closes the buckets and copies the counts; a fault can write a record |
| USB audio gadget | completion-error tables in debugfs | about 192 KiB |
| `milan-ctrld` | saved-state and binding timings, shutdown phases | log lines |
| Time sync | the diagnostic log settings | log lines |

Some of these need a developer kernel, built with [`KL_DEVELOPER=1`](build/config-map.md#kernel-configuration): the scheduler delay, the task publisher and the debugfs tables.

A release kernel has no perf events, debugfs or `schedstat`, so those parts stay off there. [USB discontinuity diagnostics](media-diagnostics.md) reads the USB tables.

The image has no dashboard, web server or metrics exporter.

## What can break

DIAG adds CPU load and writes to the card. Timing measured with it on is not the release's timing, and the extra writes wear the card.

The setting outlives updates. A board left in DIAG runs the next release in DIAG too, and its release checks measure the wrong mode.

Retest after turning it off: `avb-diag enabled` fails, and [Live numbers](manager/live-numbers.md) look as in your baseline.

## Undo

Put back the setting you noted, then reboot, as in [Commands](#commands): over SSH or the SK's J15 console, with no TX or pulled-up RX on a PB2's header.

For the usual case, on the **board**:

```sh
avb-diag off && reboot
```

Check after the reboot that `avb-diag enabled && echo on || echo off` prints `off`.

The switch's source is [`avb-diag`](../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-diag); `AVB_DIAG_FILE` points it at another file for tests.
