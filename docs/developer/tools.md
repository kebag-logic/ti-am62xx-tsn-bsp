# Tools and logs

**Level: Developer**

Each observability tool in the image, with its command.

## Overview

| Tool or log | Shows | Command | Needs DIAG | Source |
|---|---|---|---|---|
| `S95avb status` | interrupts, shaper, traffic order, link, gPTP, stack and a [log request](#request-a-daemon-log-snapshot) | `/etc/init.d/S95avb status` | no | [`S95avb`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L247) |
| Boot state | where the AVB start is | `cat /run/avb.boot` | no | [`S95avb`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L10) |
| udev events | each port reopen to admit | `udevadm monitor --kernel --property --subsystem-match=net` | no | [`81-avb-resume.rules`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/udev/rules.d/81-avb-resume.rules) |
| `milan-dp` | control-to-media handover, stream state, counters | `milan-dp` | no | [`milan_dp.c`](../../milan-linux/src/milan_dp.c#L298) |
| `milan-dp -t` | what the media threads measured of themselves | `milan-dp -t` | no, [audio tracing](../audio-tracing.md) | [`milan_dp.c`](../../milan-linux/src/milan_dp.c#L144) |
| `milan-dp -g` | gPTP status block | `milan-dp -g` | no | [`milan_dp.c`](../../milan-linux/src/milan_dp.c#L65) |
| `flexptpd-status` | the same block, flexPTP's names | `flexptpd-status flexptpd.eth0` | no | [flexptpd README](https://github.com/kebag-logic/flexPTP/blob/a5abe9d953ce4e17b974e1460eadcf5ea7ce7fe5/linux/README.md#the-status-block) |
| flexptpd log | with diagnostics on: lock changes, grandmaster changes. With them off its optional channels, `locked` and `bmca` among them, are silent: read `milan-dp -g` first. The [steps of the clock](#flexptpds-log-a-step-of-the-clock) are always there | `tail -f /var/log/flexptpd.log` | for lock and grandmaster events | [`AVB_GPTP_LOG`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env#L24), [`avb-gptp.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-gptp.sh) |
| `milan-gptp-watch` | PHC offset judged from the wire | `milan-gptp-watch -i eth0` | no | [`gptp_watch.c`](../../milan-linux/src/gptp_watch.c#L246) |
| syslog | `S95avb` refusals and stops | `grep S95avb /var/log/messages` | no | [`S95avb`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L398) |
| Slot verdict | `good`, `unhealthy` or `uncommitted` | `cat /run/bootgood` | no | [`S99bootgood`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S99bootgood) |
| `avb-trace.sh` | persistent record across reboots | `tail -f /var/lib/avb-trace/trace.log` | yes | [`avb-trace.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-trace.sh#L6) |
| Media diagnostics | `MEDIA_DIAG` rows, `DIAG_CLOCK` | `milan-dp` | yes | [Media diagnostics](../media-diagnostics.md) |
| UAC2 completions (developer kernel) | USB request errors | `cat /sys/kernel/debug/uac2-card*/completions` | yes | [Media diagnostics](../media-diagnostics.md) |
| `milan-obs` | outside view of the A53 cores | `milan-obs summary`, `milan-obs dump` | yes | [milan-obs README](../../milan-obs/README.md) |

## Request a daemon log snapshot

Both commands send SIGUSR1 through [milan-bridge.sh](../../milan-linux/scripts/milan-bridge.sh) to request syslog output. Choose one once per incident. Skip both during passive monitoring.

| Board command | Example output | Normal | Investigate |
|---|---|---|---|
| `milan-bridge.sh status` | `milan-mediad: running` | Both daemons running. Requests a syslog snapshot from each via SIGUSR1. | `milan-ctrld: not running` or missing media process. |
| `/etc/init.d/S95avb status` | `--- gPTP ---` | Admitted link, time service and stack present. Includes the bridge request. | Missing port or stopped service. Check the first failed section. |

## Boot state: `/run/avb.boot`

| Value | Meaning | Written by |
|---|---|---|
| `deferred` | eth0 waits for its ifup | [`S05avb-link`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S05avb-link) |
| `prepared` | queues, classifiers and PHY policy set; training | [`S95avb prepare-boot`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L162) |
| `admitted` | the port admitted before the stack started | [`S07avb-early`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S07avb-early) |
| `starting`, `started` | early stack start in progress, done | [`S07avb-early`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S07avb-early) |
| `ifup`, `manual-ifup` | an ifup stanza owns the port | [`S95avb`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L309) |
| `failed` | a step failed; see the boot log | [`S95avb`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L162) |
| file absent | `S95avb start` completed | [`S95avb`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L10) |

Beside it, `/run/avb.stopped` marks a deliberate `S95avb stop`.

`/run/avb.admit` is the admission lock.

## udev: `AVB_OPEN_ID` events

The patched driver raises a `change` event on each held reopen.

The rule runs `S95avb resume-port` for it.

```text
KERNEL[512.034] change   /devices/platform/bus@f0000/8000000.ethernet/net/eth0 (net)
ACTION=change
SUBSYSTEM=net
AVB_OPEN_ID=7
```

Values are made up. Each reopen raises the ID by one.

Sources: [kernel patch 0037](../../res/tdm8-pb2/ethcap-patches/0037-am65-cpsw-hold-strict-port-until-policy-admission.patch#L312) and [the udev rule](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/udev/rules.d/81-avb-resume.rules).

## `milan-dp`: the media handover

A page is whole or not printed. If a block is there but cannot be read whole within 100 ms, `milan-dp` names it on stderr and exits with status 1.

Before the first start of `milan-mediad` the page holds the control plane's lines only, as it does for `milan-dp BLOCK`. A counter that is not there is not a zero.

| Field | Meaning | Source |
|---|---|---|
| `link_up`, `gm_id` | what `milan-ctrld` told the media plane | [`milan_dp.c`](../../milan-linux/src/milan_dp.c#L201) |
| `source<k>=`, `sink<k>=` | each stream's ID, address, VLAN, state | [`milan_dp.c`](../../milan-linux/src/milan_dp.c#L201) |
| `clock_source`, `clock_locked` | the media clock and its lock | [`milan_dp.c`](../../milan-linux/src/milan_dp.c#L298) |
| `talker_*`, `listener_*`, `crf_*` | stream health counters | [`milan_dp.c`](../../milan-linux/src/milan_dp.c#L298) |
| `talker_late_worst_ns`, `_late_worst_wake_ns`, `_late_last_ns` | with diagnostics on: the worst send delay since start, that slot's late wake, the time of the last late slot | [`milan_dp.c`](../../milan-linux/src/milan_dp.c#L310) |
| `milan_stream_input<k>=` | counters as GET_COUNTERS serves them | [Milan counters](../manager/milan-counters.md) |

## `milan-dp -t`: the media threads' timing

It prints the windows, counts and fault records of the telemetry page, on the board itself.

It needs [audio tracing](../audio-tracing.md) on. `milan-mediad` keeps this block only then.

Times are nanoseconds. `covered_us` is in microseconds, `talker_fifo` counts frames, and `listener_drain` counts packets.

| Line | Meaning |
|---|---|
| `talker_slack_5s`, `listener_slack_<k>_5s` | the time left over the last 5 s: `min`, `avg`, `max`; negative: that time was past |
| `talker_wake_5s` | how late the talker woke at most over the last 5 s |
| `talker_work_5s`, `listener_work_5s` | a loop's work in a pass, in steps of 1 us; a `max` of 256000 is 255 us or more, and how much more is not known |
| `input<k>` | an input's missing, out of order and late packets, and which tests found the late ones |
| `talker_faults`, `listener_faults` | how many of each kind, and how many records |
| `talker_fault_first_1` to `listener_fault_last_4` | the first four and the last four faults of each side |
| `timing_age_ns` | how long ago `milan-mediad` wrote the block |
| `age_ns` | how long ago a source closed its newest report, or a fault was taken |
| `covered_us`, `reports_left_out` | how much time a window's records are of, and the reports of it that are not in it |

What counts as late is said by `late_ns` and `guard_ns` in the `_settings` lines.

A send may be a little past its slot, and a packet can be late with time left.

What this run does not have, or did not measure, is not there: a loop, an input, a packet count without a tick.

The talker's slack and both `_work` lines need `AVB_LOOPS=1`, the default. Without it the slack says `samples:0`, and the others are not there.

A source that stood still for 2 s keeps its totals and has no windows.

A window whose records cover under half of it has no figures. Its line then says `samples:0 covered_us:0`.

What each figure says, and does not say: [the timing windows](../../milan-linux/telemetry/README.md#the-timing-windows).

Without a block of now it prints a reason on stderr, nothing on stdout, and ends with status 1.

The block outlives its writer: after a stop or a crash the reason is that `milan-mediad` has ended.

If it died in the middle of a write, the block cannot be read, and the reason names that too.

The figures of a run that has ended are in Prometheus, if it scraped the board.

## `milan-dp -g` and `flexptpd-status`

| `milan-dp -g` | `flexptpd-status` | Meaning |
|---|---|---|
| `port_state` | `portState` | `SLAVE`, `MASTER`, `DISABLED` and others |
| `as_capable` | `asCapable` | the neighbour runs gPTP |
| `locked` | `locked` | filtered absolute error under 100 ns, with a grandmaster |
| `gm_identity` | `gmIdentity` | the grandmaster's clock identity |
| `gm_changes` | `gmChanges` | grandmaster changes since start |
| (none) | `firstGm` | the first grandmaster since start: 0 none yet, 1 this clock, 2 another |
| `time_error_ns` | `timeError_ns` | the last measured error |
| `sync_timeouts` | `syncTimeouts` | Syncs not received in time |
| (none) | `steps` | clock steps since start |

Sources: [`milan_dp.c`](../../milan-linux/src/milan_dp.c#L65), [`flexptpd_status.c`](https://github.com/kebag-logic/flexPTP/blob/a5abe9d953ce4e17b974e1460eadcf5ea7ce7fe5/linux/flexptpd_status.c#L58), [lock limit](https://github.com/kebag-logic/flexPTP/blob/a5abe9d953ce4e17b974e1460eadcf5ea7ce7fe5/src/flexptp/ptp_defs.h#L144).

## flexptpd's log: a step of the clock

A step of the clock is one line in `/var/log/flexptpd.log`, with the diagnostics on or off:

```text
Clock step 3: -1.500000000 s, a time error of 1 s or more (Sync 9: T1 1001.125000000, T2 1002.625000000)
```

Values are made up.

| Part | Meaning |
|---|---|
| `step 3` | the third since flexptpd started. A gap in the numbers: so many steps were not written. A step that the clock refused has no number |
| `-1.500000000 s` | how far our clock was moved: it was 1.5 s ahead at that Sync. With `+` it was behind, and went forward |
| the reason | `a time error of 1 s or more`, `the coarse correction` (over 20 ms), or `a new grandmaster` (over 100 us, unless `ptp gmstep` sets another limit) |
| `Sync`, `T1`, `T2` | the Sync whose time error was used: when it was sent, and when we received it by our clock before the step |

A step after the start, or at a new grandmaster, is normal. Look into any other.

T2 - T1 is not exactly the step: it also holds the link delay, the correction fields and the offset of the hardware.

The coarse correction steps some Syncs after the one that started it. If the error was gone by then, the step is 0.

T1 and T2 of one line do not tell which clock jumped. Take two lines from Syncs close together, and compare how far T1 and T2 moved.

Our own step between the two is part of T2's move.

**The lines are limited, also with the diagnostics on:** ten may come at once, then one a minute.

The log is in memory: save it before a restart of the board.

## `avb-trace.sh`: the persistent record

Each line holds the uptime, a kind and the text.

| Kind | Records | Source |
|---|---|---|
| `gptp` | each change of port state, lock, grandmaster, steps | [`avb-trace.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-trace.sh#L190) |
| `wait` | a daemon thread runnable but not run for over 20 ms | [`avb-trace.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-trace.sh#L6) |
| `probe` | worst `cyclictest` wake latency per 10 s | [`avb-trace.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-trace.sh#L6) |
| `daemon` | a daemon's PID change: restart or stop | [`avb-trace.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-trace.sh#L6) |
| `log` | syslog and flexptpd lines | [`avb-trace.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-trace.sh#L6) |
| `clock` | the wall clock at each flush | [`avb-trace.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-trace.sh#L6) |
| `obs` | the observer summary and saved recordings | [`avb-trace.sh`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-trace.sh#L6) |

Lines are flushed every 5 s to `/var/lib/avb-trace/trace.log`.

A reboot loses at most the last 5 s.

See [Debug audio](audio-debug.md) for examples and fault isolation.

## Saved state

`milan-ctrld` keeps bindings in a journal on the data partition.

Sources: [the journal setting](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/avb.env#L91) and [saved state](../../milan-linux/README.md#saved-state-13).

## References

| Source |
|---|
| [`S95avb`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb#L247) |
| [`avb-trace.sh` header](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-trace.sh#L6) |
| [milan-dp source](../../milan-linux/src/milan_dp.c#L298) |
| [flexptpd README: the status block](https://github.com/kebag-logic/flexPTP/blob/a5abe9d953ce4e17b974e1460eadcf5ea7ce7fe5/linux/README.md#the-status-block) |
| [kernel patch 0037: open IDs and events](../../res/tdm8-pb2/ethcap-patches/0037-am65-cpsw-hold-strict-port-until-policy-admission.patch#L312) |
| [Runtime diagnostics](../runtime-diagnostics.md) |
| [USB discontinuity diagnostics](../media-diagnostics.md) |
| [milan-obs README](../../milan-obs/README.md) |
