# Media mode: loops or threads

**Level: Medium**

`milan-mediad` runs the class A streams in one of two modes. The loops are the release mode.

The threads are the loops' start-up fallback, and the one mode for a talker or a listener alone.

The board always says which mode runs, and why. A fallback is never silent.

## How it works

- Loops, `AVB_LOOPS=1` (the default): the talker and the listener each own a CPU and poll their AF_XDP socket. [The two loops](../traffic-priority.md#the-two-loops) has the layout.
- Threads: the same work in threads that sleep between slots, with the priorities of 4.0.3.

At start-up `milan-mediad` checks that the loops can run. When a check fails, it logs why and starts again on threads, in the same process.

The threads then stay until the next `S95avb restart` or boot. While `/run/avb/loops-refused` exists, a start leaves the loops out and tells `milan-mediad` so.

Once per start, `milan-mediad` writes one line to the system log, `/var/log/messages`. The line starts with `media-mode:`, so one search finds it.

A parser can rely on the `media-mode:` prefix and the `mode=`, `why=` and `pto_ns=` tokens. The text after them is for people and may change.

| Line | Level | Meaning |
|---|---|---|
| `media-mode: mode=loops why=none` | info | the loops run |
| `media-mode: mode=threads why=none` | notice | threads as configured: `AVB_LOOPS=0`, or an empty `AVB_XSK` |
| `media-mode: mode=threads why=one-role` | notice | `-Z` without both a talker and a listener |
| `media-mode: mode=threads why=REASON` | warning | the loops' fallback, for one of the reasons below |
| `media-mode: mode=threads pto_ns=N` | warning, then notice | a PTO under 2 ms while the threads run, then back at 2 ms or more; see below |

| Reason | The check that failed |
|---|---|
| `options` | `-Z` needs `-x`, three different CPUs, a SCHED_FIFO priority of 2 or more, and no `-Y`. `AVB_LOOPS=1` with `AVB_RTC_POLL_CPU` set is this case |
| `shared-poll` | the interface's shared poll could not be set up |
| `bind` | a loop thread did not bind its socket within 2 s |
| `socket-checks` | the socket mode's checks failed; the lines before say which |
| `busy-mode` | a loop's socket did not go into busy mode |
| `earlier` | the loops failed at an earlier start since boot; that start's line says why |
| `unknown` | a reason this build has no name for |

## Where to read it

The same state is in the media block. `milan-dp` prints it, and the telemetry exporter is to read it from there.

| Key | Values |
|---|---|
| `media_writer_pid` | the `milan-mediad` that wrote the block |
| `media_mode` | `loops`, `threads`, `unset` before the first report, or `unknown` from a newer `milan-mediad` |
| `media_mode_why` | `none`, `one-role`, a reason from the table above, or `unset` while the mode is |
| `media_pto_short` | `1` while the threads run with a presentation time offset under 2 ms |

The block stays after `milan-mediad` stops. Its mode is the board's only while `media_writer_pid` is the running `milan-mediad`.

`/etc/init.d/S95avb status` prints one line from these keys, under `--- stack: native ---`. It prints none while `milan-mediad` is stopped, and "not reported yet" for another writer's block:

```text
milan-mediad: mode threads, FALLBACK (bind): the loops did not start; the log's media-mode line says why
```

Find the reason in the log:

```sh
ssh TARGET
grep 'media-mode:' /var/log/messages
```

## Presentation time offset on threads

The threads run with the board's default presentation time offset (PTO), 2 ms, Milan's maximum. A thread wakes later than a loop polls, so a shorter PTO leaves less margin.

With threads and a PTO under 2 ms, remote listeners may count late PDUs (LATE_TIMESTAMP). `milan-mediad` warns of it, and does not refuse it:

- The log gets `media-mode: mode=threads pto_ns=N` at warning level, once for each new shortest PTO, 0 ns included.
- Back at 2 ms or more, it gets one notice line, `media-mode: mode=threads pto_ns=N: every output's presentation time offset is 2000000 ns or more again`.
- `media_pto_short` is `1`, and `S95avb status` prints a WARNING line.
- The check covers the start-up PTO, `AVB_PTO_NS`, and one a controller sets with SET_STREAM_INFO.

It warns because a refusal could only stop the audio or change a latency the controller set. Either would be worse than a late PDU that is counted and logged.

## How to change it

Back to the loops after a fallback: fix the reason the log names, then restart the stack.

```sh
ssh TARGET
/etc/init.d/S95avb restart
grep 'media-mode: mode=.* why=' /var/log/messages | tail -n 1
/etc/init.d/S95avb status | grep 'milan-mediad: mode'
```

Threads on purpose: set `AVB_LOOPS=0` in `/data/etc/avb/local.env`, then restart the stack or reboot.

The PTO: set `AVB_PTO_NS` in `/data/etc/avb/local.env`, or have the controller set one stream's with SET_STREAM_INFO.

## Impact

- With threads, class A is sent and received as with `AVB_LOOPS=0`. `S95avb loops-refused` places the NAPI threads for them.
- The mode, the reason and the PTO check run on `milan-mediad`'s main thread, at its existing report. No media thread does any of it.
- The loops' threads, their CPUs and their priorities are unchanged.
- The media block keeps its size and version: the three keys use bytes that were padding.

## References

| Source |
|---|
| [`media_mode.h`](../../milan-linux/src/media_mode.h): the names, reasons and log lines |
| [`milan_mediad.c`](../../milan-linux/src/milan_mediad.c): the start-up checks and the start again without the loops |
| [`milan-bridge.sh`](../../milan-linux/scripts/milan-bridge.sh): the status line and the earlier refusal |
| [Traffic priority](../traffic-priority.md): the CPU layout of each mode |
