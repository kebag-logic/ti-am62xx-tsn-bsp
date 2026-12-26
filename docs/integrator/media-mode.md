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

### The CPUs `milan-mediad` starts on

The `socket-checks` refuse the loops when another thread of `milan-mediad` may run on a loop's CPU. Its helper threads keep the CPUs it was started on.

With the loops on, `S95avb` starts it on every online CPU but `AVB_RT_CPU`, `AVB_RX_CPU` and `AVB_PLAYOUT_CPU`. On both boards that is CPU 0.

- It does not depend on `isolcpus`: an image also gets its loops under a boot loader that isolates other CPUs.
- The released boot loaders isolate CPUs 1 to 3, so the daemons started on CPU 0 before too.
- `S95avb restart` does the same. When `milan-mediad` starts again by itself, it is the same process and keeps its CPUs.
- `milan-ctrld` starts on the same CPUs. Its file writers can be time-shared, and the kernel would give one up to 50 ms a second on a loop's CPU.
- `flexptpd` starts as before: all its threads are SCHED_FIFO below the loops, so none can take a loop's CPU.
- With the loops off, or no CPU left over, the daemons start on the CPUs `S95avb` itself has.

To change it, move the three CPUs in `/data/etc/avb/local.env`; there is no setting of its own. `taskset -p $(pidof milan-mediad)` prints the result as a mask, `1` for CPU 0.

## Where to read it

The same state is in the media block. `milan-dp` prints it, and the [telemetry exporter](../../milan-linux/telemetry/README.md) reads it from there.

| Key | Values |
|---|---|
| `media_writer_pid` | the `milan-mediad` that wrote the block |
| `media_mode` | `loops`, `threads`, `unset` before the first report, or `unknown` from a newer `milan-mediad` |
| `media_mode_why` | `none`, `one-role`, a reason from the table above, or `unset` while the mode is |
| `media_pto_short` | `1` while the threads run with a presentation time offset under 2 ms |
| `media_fault_napi` | `1` while the talker's streams are held: class A's fallback NAPI thread is not found placed; see [Faults](#faults) |
| `media_fault_talker_xsk` | `1` when the talker asked for AF_XDP (`-x`) and sends on its packet socket |
| `media_fault_listener_xsk` | `1` when the listener asked for AF_XDP (`-x`) and receives on its packet socket |

On the exporter's page the faults are `milan_media_fault{fault="napi"}`, `"talker_xsk"` and `"listener_xsk"`: `1` while it lasts, else `0`.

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

## Faults

A fault is a state in which the streams cannot run as configured. Each one is a key in the media block and an ERROR line in `S95avb status`.

The log names the cause in an error line when the check could read it.

### Class A's fallback NAPI thread not placed

With the loops, the talker's loop polls class A's queue itself. When the loop is away for 2 ms, the queue's NAPI thread takes it: that thread is the fallback.

`avb-irq.sh napi` places it on CPU 0 at class A's priority. `S95avb start` does so before `milan-mediad` starts: at the port's admission (`admit_port`), or with `avb-irq.sh napi-verify` when already admitted.

The driver makes a NAPI thread anew at SCHED_OTHER when it deletes and adds its NAPIs again, for example after `ethtool -L` or a change of threaded NAPI.

On CPU 0 at SCHED_OTHER, any time-shared task holds class A's queue for one scheduler slice, 2.1 ms on the board.

`milan-mediad` checks the thread at the start and every second after. A check reads the NAPI on class A's queue, its thread, and that thread's priority against the listener's.

The talker's streams follow the last check:

- The talker starts held. The first check that finds the thread placed releases it.
- A check that finds it not placed holds the streams: each running output stops, as one a controller takes away does. The talker is held before the line is logged.
- When the checks can read the thread, a loss is found and the streams stopped within about 1 s. The log gets one error line, `media_fault_napi` is `1`, and `S95avb status` prints:

  ```text
  milan-mediad: ERROR the talker's streams are held: class A's fallback NAPI thread's placement unconfirmed (/etc/init.d/S95avb restart places it)
  ```

- A check that finds it placed again releases them. The log gets one notice line, `placed again, the talker's streams run`.
- A check that cannot read the thread, or finds no NAPI on the queue because the port is closed, changes nothing.
- When no check has read the thread 5 s after the start, the log gets one error line that names the read that failed. The streams stay held.
- A placement needs both NAPIs threaded. When the listener's NAPI has no thread, the talker's thread is not placed.
- A port closed at the start: the start finds no NAPI on class A's queue and refuses the loops. `S95avb status` prints the FALLBACK mode line, not this fault.

`milan-mediad` does not place the thread itself. To place it, and see the streams run:

```sh
ssh TARGET
/etc/init.d/S95avb restart
grep "talker NAPI thread" /var/log/messages | tail -n 1
```

### AF_XDP asked for and not opened

With `-x` (`AVB_XSK`), the talker and the listener open AF_XDP sockets on class A's queues. When one does not open, that side runs on its packet socket.

A talker's frames then pass the qdisc, the shaper and the driver's queue limits, and wait behind whatever holds them.

Each side logs one error line that names the queue, the step that failed and the key. For example:

```text
talker: AF_XDP on eth0 queue 3 failed at bind: Invalid argument; the packet socket sends, every frame through the qdisc (media_fault_talker_xsk)
```

`media_fault_talker_xsk` or `media_fault_listener_xsk` is `1`, `talker_transport` or `listener_transport` is `0`, and `S95avb status` prints an ERROR line. The packet socket keeps the audio running; restart the stack once the cause is fixed.

An empty `AVB_XSK` asks for no AF_XDP: the packet sockets are then the configuration, and no fault.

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

## Other software on the board

Class A's queue is the talker's alone. Run no other sender of class A's frames on the board.

A program that sends with socket priority 3 (`SO_PRIORITY`, no privilege needed), tagged with PCP 3, for example on the stream VLAN's interface, goes to class A's queue.

It then shares the shaper's credit and the driver's queue with the talker's PDUs.

NTP leaves the streams alone:

- `NTP_SERVERS` in `etc/avb/local.env` starts BusyBox `ntpd` (`S49ntp`); empty, the default, runs none. It runs at SCHED_IDLE and nice 19, below every other task.
- It steers the wall clock, CLOCK_REALTIME, only: the log's times and file times. `flexptpd` alone steers the port's hardware clock, which is gPTP time.
- Each PDU's sending time and presentation time is a gPTP time. No media path reads the wall clock.
- On a port without a hardware clock, gPTP time falls back to CLOCK_TAI, which NTP moves. Both supported boards have the hardware clock.

## Impact

- With threads, class A is sent and received as with `AVB_LOOPS=0`. `S95avb loops-refused` places the NAPI threads for them.
- The mode, the reason and the PTO check run on `milan-mediad`'s main thread, at its existing report. No media thread does any of it.
- The loops' threads, their CPUs and their priorities are unchanged.
- The media block keeps its size and version: the mode keys and the faults use bytes that were padding.
- The fallback's check runs on `milan-mediad`'s main thread, once a second.
- The talker reads its hold in its existing read of the datapath block, every 80th slot (10 ms) and at the block's updates. Its other slots are unchanged.

## References

| Source |
|---|
| [`media_mode.h`](../../milan-linux/src/media_mode.h): the names, reasons and log lines |
| [`milan_mediad.c`](../../milan-linux/src/milan_mediad.c): the start-up checks and the start again without the loops |
| [`milan-bridge.sh`](../../milan-linux/scripts/milan-bridge.sh): the status line and the earlier refusal |
| [`S95avb`](../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/init.d/S95avb): the CPUs the daemons start on (`housekeeping_cpus`) |
| [`rtc_poll.h`](../../milan-linux/src/rtc_poll.h): the fallback's check and the talker's hold |
| [Traffic priority](../traffic-priority.md): the CPU layout of each mode |
