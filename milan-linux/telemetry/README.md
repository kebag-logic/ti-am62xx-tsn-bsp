# milan-telemetryd, the board's telemetry exporter

**Level: Developer**

`milan-telemetryd` serves the board's state as one Prometheus page, `GET /metrics`, on usb0 only. The USB host's Prometheus scrapes it; Grafana shows it there, never on the board.

It runs with DIAG on, or with `AVB_MEDIA_TELEMETRY=1` alone, and is off by default. This directory holds the daemon and its board integration, `init/`. The `milan-telemetry` package installs both in the PocketBeagle 2 image, the only one that selects it.

On the board: `/usr/sbin/milan-telemetryd`, `/usr/sbin/telemetry-supervise`, `/etc/init.d/S98telemetry` and the nft table `/etc/avb/telemetry.nft`.

It is read-only. It never signals, waits for or reconfigures a Milan daemon, and it adds nothing to their threads.

The media threads' timing windows come from `milan-mediad` itself, with `AVB_MEDIA_TELEMETRY=1` and DIAG off: [The timing windows](#the-timing-windows).

The media counters are on the page in both. The rest depends on what `milan-mediad` measures:

| Figures | DIAG on | the telemetry alone |
|---|---|---|
| late slots: `milan_talker_late_total`, `milan_talker_late_seconds` | yes | `milan_talker_fault_slots_total{kind="late_send"}`, `milan_talker_wake_late_seconds` |
| `milan_media_events_total` | yes | absent |
| a report's figures of the talker's FIFO: `milan_talker_fifo_frames` | yes | its target; the rest in `milan_talker_fifo_window_frames` |
| a report's other figures: `milan_listener_align_seconds` and the like | yes | absent |
| the timing windows and the kept faults | absent | yes |

A report's least and greatest are measured with DIAG on only. Without them the page leaves out their mean too. A 0 there would read as a measured value.

A path that never started has no `milan_usb_rate_ratio`; one that stopped shows 1. `milan_crf_rate_ppb` is there only while the CRF input is locked.

`milan_media_hold{descriptor,index,reason}` is an input's [hold](../../docs/developer/media.md#through-a-change-of-the-grandmaster): 0 none, 1 holding, 2 lost and unlocked. `milan_media_clock_rate_held` is 1 while the media clock's rate is not measured.

## The data path

```text
 milan-mediad main thread --> /dev/shm/milan-media    --+
              the same    --> /dev/shm/milan-media-tm --+
 milan-ctrld              --> /dev/shm/milan-datapath --+  copied, checked,
 flexptpd                 --> /dev/shm/flexptpd.eth0  --+  closed at each build
                                                         |
 eth0's driver counters (ethtool) ----------------------+
 /proc, /sys, /run, /etc  ------------------------------+--> tm_snap --> collectors --> page
                                                                                          |
 USB host: Prometheus <-- usb0 (IPv6 link-local, port 9101) <-- one answer at a time <---+
```

Each block is opened, copied under its sequence counter and closed again. No mapping is kept, so a restarted daemon is seen at the next build.

One exception: a `milan-mediad` that restarts itself keeps its process number. Until its first new report the page can show the old one, for 3 s at most: a report counts for 2 s, and a page is served again for 1 s.

A writer never waits for the exporter. A copy that meets an update is tried again after 1 ms, four outer tries at most.

`milan_exporter_read_retries_total` counts those outer tries. The shared readers (`shmblk_read`, `gptp_shm_read`) also retry inside each one, uncounted.

## Sources and freshness

| Source | Up while | Left out when stale |
|---|---|---|
| `gptp` | flexptpd's update counter moved in the last 15 s | every `milan_gptp_*` family but the PHC model |
| `media` | its writer is milan-mediad and its report is under 2 s old | counters, talkers, listeners, playout, events, PHC model |
| `timing` | as `media`, for the block of the timing windows | every `milan_timing_*` and `milan_fault_*` family, the windows, the listener's counts below |
| `datapath` | its writer is milan-ctrld | binding, format, SRP, MAAP, clock source |
| `system` | `/proc/stat` reads | nothing: each file is optional |
| `net` | one interface statistic reads | nothing |

A stale source's families are absent, never zero. Prometheus then marks them stale at once, so a dashboard shows a gap instead of a flat line.

A media report with no time, as before a new `milan-mediad`'s first one, or one dated after the build, is stale too.

A run without the timing block is not one with a source down: `milan_exporter_source_up` then has no `timing` line, so no dashboard reports it missing.

A block that is there and cannot be opened is a source that is down. `milan-mediad` and `milan-ctrld` make theirs readable by every user, whatever the umask they are started with. flexptpd's block still follows the umask.

`milan_gptp_phc_steps_total` is half the block's step counter. flexptpd can take a refused step back, so it may fall by one: Prometheus reads that as a counter reset.

## The memory groups

`board_cgroup_memory_bytes` and `board_cgroup_memory_events_total` show what each group of `avb-cgroup.sh` holds, and how often it met a limit: `sessions`, `system`, `bulk` and the exporter's own, `telemetry`.

`board_cgroup_memory_up{group}` has a row for each of the four, always. 0 says that a file of the group could not be read: the group is missing, or closed to user `telemetry`. The rows that file would give are then absent.

`avb-cgroup.sh` therefore makes each group with mode 0755, whatever the umask it is called with. `S98telemetry` keeps its umask of 027, for the PID file and the token's copy.

## Readings to leave out

A figure nothing measured is left out, never shown as 0. Each has its own evidence:

| Left out | When |
|---|---|
| a minimum, maximum and average | the minimum is still `INT32_MAX`, where a media thread starts each report interval |
| the talker's FIFO levels and interval lateness | its slots never ran: no output streams, no slot was late, the levels are all 0. Or its last report is over 2 s old |
| the FIFO's average | it is 0 below a maximum that is not: the FIFO ran dry as the interval ended |
| the worst slot's wake | no slot was late yet |
| listener, CRF input and playout figures | that path is not active: the block keeps its last interval |
| the playout's time after the presentation time | it is 0: the playout never ran |
| the late packets of an input, the CRF output's send errors | the program does not count them: the counters' valid bits |
| how the streams run, and their faults | milan-mediad has not said its mode yet, or predates it |
| the CRF input's step error of 0 | in a [hold](../../docs/developer/media.md#through-a-change-of-the-grandmaster): no step is judged |
| the link's speed | no carrier: the PHY driver then still gives one |

The fault readings need a `milan-mediad` of 4.1.0-rc1 or later: an earlier development build that says its mode reads 0 for each.

A CRF step error of 0 is left out when uncertain timestamps came since the page before, as it can mean that none was measured: the first page after them can miss a real 0.

A report interval is 50 or 100 ms and a scrape comes every 5 s. A minimum or maximum on the page is one interval's: it can miss a rare event.

## The timing windows

`milan-mediad`'s talker and listener store one raw record of every pass. Its main thread takes them every 100 ms and makes all of this section's figures: [Media path](../../docs/developer/media.md#the-threads-that-measure-themselves).

What it takes at one tick is a report. The newest reports that reach back 1 s and 5 s are the windows.

```text
 pass 125 us         report 100 ms          window 1 s and 5 s           page
 raw record --ring--> min, max, sum -------> min, max, avg, covered --> {window="1s",stat="min"}
 media thread         main thread, CPU 0     main thread                this exporter
```

Windows do not join: a scrape comes every 5 s, and one that comes late misses what lies between. The totals run on.

| Family | Says |
|---|---|
| `milan_talker_slack_seconds` | from the end of a slot's send to the slot's time; negative is after it (loops only) |
| `milan_talker_wake_late_seconds` | how late the thread woke for a slot, the latest; a slot after skipped ones is not in it |
| `milan_talker_fifo_window_frames` | the host's frames waiting, while it plays |
| `milan_listener_slack_seconds` | an input's packets: presentation time less the time they were read; negative: that time was past |
| `milan_listener_tick_to_drain_seconds` | from the slot's tick to the listener's first receive reading after it; none on the packet socket, which has no tick |
| `milan_listener_drain_pdus` | the packets the inputs took in one pass |
| `milan_media_clock_error_seconds` | how far each 100 ms step moved the clock while it follows a stream |
| `milan_loop_work_seconds`, `milan_loop_passes_over_total` | a pass from its wake to its accounting; passes over a threshold of lateness and work together (loops only) |

Beside each window stands what it is made of:

| Family | Says |
|---|---|
| `milan_timing_window_covered_seconds` | how much time its records are of; 0 when that is under half of the window or over 71 minutes, and there is none |
| `milan_timing_window_reports_left_out` | the reports of that time that are not in it |
| `milan_timing_window_samples` | its slots, packets, passes or steps |
| `milan_timing_age_seconds` | the age of the source's newest report; it grows while the thread gives no record |
| `milan_timing_side_reports` | 1 while the talker's or the listener's thread gives reports, 0 when it stood still for 2 s |
| `milan_timing_reports_left_out_total` | the reports left out since the start |
| `milan_timing_records_lost_total` | the records written over because the main thread came too late: after 8 s at 8000 passes a second |

A window is absent when its records cover under half of it, when it held no sample, or when its source stood still for 2 s.

**A thread that stands still.** Its totals stay on the page and stand still too, so their rates read 0. That is no sign of health.

Read a rate beside `milan_timing_side_reports` of the same side. The dashboard "5. Timing" draws no rate where it is 0.

That dashboard shows a series only if the newest scrape has it. Its rates and hour increases can still count earlier runs.

On the packet socket a listener reports only when a packet comes, so without packets it is 0 as well.

**Reports left out.** A report is left out of the slack, the wake and the delay when gPTP time stepped in it. The talker's are left out for 1 s more, while its slots catch up.

A change of tracking, source or input run, or a media clock restart, leaves the media clock's report out. On the internal clock it adds no samples, and the old ones run out of the window.

A step of gPTP time is seen when flexptpd counts one. Each side also looks for one that nobody counted:

- the listener, when gPTP and the raw clock moved apart by over 1.5 ms plus 0.1 % between two passes, each pass reading both at once;
- the talker, when a slot does not come 125 us after the last one, and it says it skipped none.

A smaller step shifts the slack by its own size.

**What the totals count.** Every count of faults, packets and steps here is of the records that the main thread read. A record written over is in none of them.

So look at `milan_timing_records_lost_total` over the same time first. A thread's records feed several sources, and each shows the same loss: do not add them up.

**Reading them.** The slack ends after the send call. It is not the time on the wire. Only a slot that sent a packet has one.

A send is `late_send` once it is more than `milan_talker_late_limit_seconds` after the slot's time, 50 us by default. A slack just below zero is not yet a late send.

A packet can be late at the listener with some slack left. If the playout could not take all its samples, a slack under `milan_listener_guard_seconds` makes it late.

Late wakes with little slack point at the CPU. Wakes in time with little slack point at slow work, or at the send.

The loops count their work in steps of 1 us. So the least and the greatest are a step's edges, and the mean takes each step's middle.

The last step holds every pass of 255 us or more. A greatest of 256 us says so much and no more: how long the pass took is not known.

After a late wake the talker spaces its packets out. Its `milan_loop_work_seconds` holds that wait too: beside late wakes a high value can be the spacing, slow work, or both.

**What the listener counts.** Each input has its own counts, by `index`:

| Family | Says |
|---|---|
| `milan_listener_missing_sequence_numbers_total` | sequence numbers skipped, by steps of 2 to 127 forward, modulo 256 |
| `milan_listener_sequence_back_total` | any other step: a repeated or older number, or 127 to 255 skipped |
| `milan_listener_late_by_delay_total{delay}` | late packets, by the listener's own delay |
| `milan_listener_late_by_test_total{test}` | late packets, by how each was found; one can be in several |

A record has places for twelve packets. The others of a pass, which come after a stall, are in `milan_listener_unseen_pdus_total` and in none of the counts above. Records that were lost are not in it either.

A skipped number is not always a lost packet: one that changed places with the next adds two numbers and a step back.

Nor is every loss in it. The numbers start again after 256, and an input that stopped begins a new sequence.

A packet of another subtype moves the sequence on without a record here. `SEQ_NUM_MISMATCH` counts a step at it, these families do not.

These counts run on over a new binding. The Milan counters start again there.

`covers` means that the listener's own delay after its tick was as long as what the packet was short of, or longer. It does not prove that the packet was there at the tick.

`short` means it was shorter by over 1 us, so the listener's delay alone does not explain it. It does not say where else the time went.

The 1 us is on this side only: a delay can be measured a little too short, never too long.

`unknown` is between the two, or has no sure delay: a clock step in that pass, the packet socket, or a pass that read more than once.

**The first and last faults.** A slot sent late, slots skipped and a refused packet each make a fault: `milan_talker_fault_slots_total` counts the slots by kind.

At the listener these are a gap, a step back, and a late or early packet: `milan_listener_faults_total`. The label `side` tells whose record it is.

The page keeps each side's first four faults since the start, and its last four: `rank` `first_1` to `last_4`. `milan_fault_records_total` says how many are `kept`, or `left_out` between them. Those were seen and counted, unlike lost records.

The board's log names up to eight faults in a span of 10 s, which begins with a fault. How many more there were it says with the first fault after that span.

A listener's record names its packet: `milan_fault_input`, `milan_fault_sequence` and the presentation time in seconds and nanoseconds.

A talker's record names its slot by the time alone: the presentation time without any output's offset. Add the output's presentation time offset, and it is the time in the packet.

`milan_fault_skipped_slots` counts the slots left out just before it. 4294967295 means at least that many.

That count tells how long the talker did not run, 125 us a slot. Such a record has no wake.

With a step of gPTP time in a stall the count can be missing: look at the reports left out.

A step forward that flexptpd did not count can look like skipped slots.

A listener's record of a late packet adds how much it was short of, the tests that found it, and the listener's own delay.

`milan_fault_frames_taken` is how many of its samples a channel the playout still took, -1 when it was idle.

`milan_fault_after_time_step` is 1 when gPTP time stepped just before, or the talker still catches up. `milan_fault_time_sure` is 0 then, and for a packet whose sender was not sure of its time.

The listener can read twice in one pass: after a stall, for a packet from the packet socket, or while a binding changes. No packet of that pass has a presentation time in its record.

Two boards' records can be of the same packet when the times match with the offset added, and both are sure of their time.

**Turning it on.** Run `avb-tracing on` on the board, or hold its USER button for 5 s, with DIAG off ([audio tracing](../../docs/audio-tracing.md)). It works at once; the sound stops for a moment. Without it the media threads are a release's own, and the page has none of these figures.

## A file at a fault

The page says that a packet was late. A file shows what the threads did around it, pass by pass: about 6.5 s before the fault, and a second after. It is less before when a recording by hand ran at that moment.

`avb-tm-save` makes it: a program of its own on CPU 0, at the lowest priority. No media thread waits for it.

```text
 a count of faults moved --> 1 s more --> /run/avb-traces --> /data/log/avb-traces --> record.sh, on a computer
                                          1.5 MB/s, in RAM    0.85 MB/s, on the card
```

It runs with the [audio tracing](../../docs/audio-tracing.md) on. What it keeps is a [setting](#on-the-board), read at boot:

| `AVB_MEDIA_TELEMETRY_SAVE` | Keeps |
|---|---|
| `card` | the last 5 files, over a restart too |
| `ram` | the last 2, until the board stops. The card is not written |
| empty | nothing: the program is not started |

To see a file, use [`record.sh --faults`](../../host/telemetry/trace/README.md#what-the-board-kept-at-its-faults). Wait half a minute after a fault before you reboot: the file is on its way to the card.

**What counts as a fault**

- A slot sent late, skipped or refused by the kernel.
- A packet that was missing, out of order, late or too early.
- Too few frames from the USB host.
- An input that lost its media lock, or its stream.
- A USB audio packet that the board missed.

Nothing counts in the first 10 s after `milan-mediad` starts. When `milan-mediad` itself ends and starts again, its last seconds are lost.

**Many faults.** After a file the next one waits a minute, then 2, 4 and up to 60. An hour without a fault brings the minute back.

Faults in the wait make no file and no line in the log. The next file says how many they were.

**Its limits**

- `/run/avb-traces` is a file system of its own of 40 MB, in RAM.
- With less than 64 MB of memory available, no file is made.
- A tenth of `/data` stays free, and 50 MB at least. Without that room the file stays in RAM.
- RAM holds two. Each save, a start and a stop move them to the card. A third takes the place of the oldest, and the log names it.
- A fault that waits over 6 s for its file has none: the recording may no longer hold it.
- Out of memory, the kernel ends this program among the first.

The log says where each file is, and why there is none. `S98telemetry status` says whether the program runs. It is not started again when it dies.

It starts after the exporter: when that does not start, there are no files either.

**How to modify.** In `milan-linux/src`: a cause goes into `tm_save_watch.c`, the paces and the waits are in `avb_tm_save.c`. A changed file needs a new `SAVE_FORMAT` in `tm_save.h`, and the same in `media-trace.py`.

Then run `make -C milan-linux check-tm-save`, the [trace's test](../../host/telemetry/trace/README.md#how-to-modify) and `validation/pb2-tsn/test-telemetry.sh`.

**Impact.** The copy reads memory that the audio threads write. A faster one can cost them time, or USB packets.

Before you raise a pace, measure it on a board with audio on USB. `avb-tm-save -T 600 -R 8000000` copies to RAM for ten minutes, and says which pace it reached. `-D -C` does the same for the card.

## Where a packet was late or lost

Read the counters along its path, on both boards, over the same time:

```text
 talker thread --> eth0 "host" port --> "wire" port ==network==> "wire" port --> "host" port --> listener
 late, skipped,     from the CPU         priority frames          losses         priority drops   late packets,
 send errors                             and drops                                                sequence gaps
```

| Family | Says |
|---|---|
| `milan_talker_late_total`, `_skipped_total`, `_send_errors_total` | the talker sent late, left a slot out, or was refused by the kernel. With the audio tracing on, late slots are in `milan_talker_fault_slots_total{kind="late_send"}` |
| `board_eth_port_priority_frames_total`, `_drops_total` | what each port of eth0's switch sent, or dropped, by priority |
| `board_eth_port_losses_total` | frames a port lost to damage or for want of room, by the driver's name for it |
| `milan_listener_late_pdus_total` | every packet the listener judged late: its time was past, or too near for the playout |
| `milan_stream_input_counter_total{counter="SEQ_NUM_MISMATCH"}` | intervals with a jump in the sequence |

The Milan counters `LATE_TIMESTAMP` and `SEQ_NUM_MISMATCH` count class measurement intervals of 125 us, not packets (Milan v1.2 Table 5.6). Ten in one interval read as one. `milan_listener_late_pdus_total` counts all ten.

Do not add up the losses of the two ports. Each counts by itself, and the driver does not say which frame it lost.

The switch's counters hold 32 bits. Prometheus reads a wrap as a reset: the count from the last scrape up to the wrap is lost, what follows it counts.

## The answers

| Request | Answer |
|---|---|
| `GET /metrics`, page under 1 s old | that page, with its age as the last line |
| `GET /metrics`, page older | a new build, then the page |
| `GET /metrics` inside the limiter's wait | 429, no body |
| `GET /metrics` when the page hits its cap | 503, no body: never a cut page |
| a ninth connection | 503 at once from a spare slot, no body |
| one more while the spare slots are busy too | closed, nothing said, counted as `full` |
| no whole request in 2 s | closed |
| a request over 1 kB | 400, then closed |
| an answer not taken in its paced time plus 1 s | reset |
| a client that leaves before its answer is all taken | closed, counted as `gone` |
| another path, method or no token | 404, 405 or 401, no body |

Every page ends with `milan_exporter_snapshot_age_seconds`. A body shorter than its `Content-Length`, or one that does not end with that line, is not whole.

A client that shuts its sending side while its request waits its turn counts as gone. Once its answer has started, it is served to the end.

HTTP/1.x scrapers keep their side open. A test client that half-closes, as `nc -N` does, gets its page only when no other answer is in flight.

Each refusal is held in its connection's slot until the kernel has all of it. Four spare slots hold the refusals of a full table.

## Pacing and CPU

```text
 answers  --> pacer 225000 B/s --+
                                  +--> at most 2 Mbit/s on usb0, all clients together
 refusals --> pacer  25000 B/s --+
```

Every byte that leaves goes through a pacer, the HTTP head included. A new connection earns no burst of its own: the burst, 40 ms of the rate, is shared.

After a build that cost c seconds of CPU, the next build waits 50 x c. Builds alone thus stay under 2 % of CPU 0.

The whole process has its own budget: 2 % of CPU 0, the design's ceiling, with 50 ms of CPU at once. Accepts, refusals, cached pages and builds all count.

Over it, the loop pauses until it has earned 1 ms of CPU back. The pause's end is set when it starts: a wake-up cannot push it further.

That arithmetic is in `tm_budget.c`, apart from the loop, so `test_units` checks it on a made-up clock, whatever the machine's speed.

```text
 in a pause:   accept  read  build  send  beat       stopped
               a silent client's 2 s                 kept: closed on time
               a request cut short                   kept: closed on time
               a draining answer                     kept: the kernel sends it
               a whole unread request, an answer     their deadlines move by the pause
               or a refusal
               new connections                       wait in the kernel's backlog; their 2 s start when taken
```

During a pause, and at its end, the loop peeks at a reading client's queued bytes, bounded, together with what it read already.

A request whole when the loop looks waits for the resume and is served, even after a late look: telemetry served late does no harm. A fragment is closed at its 2 s, or at the first look after them.

Bytes after a whole request never undo it: the parse ends at the first request's end.

Each turn looks at the budget first, then at every reading client, before any deadline or build. Outside a pause the look reads, so a whole request is taken however late the wake-up.

That look is a reading client's only read in a turn. Bytes that come after it wait in the kernel for the next look, even when poll reports them.

A look decides by the clock after its peek or read. In a pause, what it saw whole stays so until the resume reads it.

`milan_exporter_cpu_pauses_total` and `milan_exporter_cpu_paused_seconds_total` show when the budget binds. Under a flood the backlog's wait adds to a client's time.

At most four connections are taken per turn, all listeners together, and the first listener changes each turn. Out of memory or files, `accept` rests 100 ms, counted in `milan_exporter_accept_pauses_total`.

## On the board

`S98telemetry start` leaves at once unless `AVB_TELEMETRY` is yes, and DIAG is on or `AVB_MEDIA_TELEMETRY` is 1. Then it fails closed, one step after the other:

```text
 S98telemetry start
   0. both programs installed; an earlier run's tasks stopped first
   1. avb-cgroup.sh telemetry make   group "telemetry": CPU 0, cpu.weight 10, 8 MiB, 8 tasks
   2. nft -f telemetry.nft           table "telemetry": the port dropped on all but usb0
   3. /run/telemetry, root:telemetry 0750; the token copied in, 255 bytes at most, 0440
   4. avb-cgroup.sh exec-required system
        chrt -o 0, start-stop-daemon -N 19, PID file /run/telemetry-supervise.pid
        telemetry-supervise          root, in group "system", on CPU 0
   5. the supervisor seen there within 2 s

 telemetry-supervise, for each run
   avb-cgroup.sh telemetry exec      in the group "telemetry", on CPU 0, or not at all
     chrt -o 0, start-stop-daemon -c telemetry -N 19
     milan-telemetryd -b             user telemetry, oom_score_adj 1000, -n <restarts>
          | an empty line every 5 s
          v
   /run/telemetry/beats --> exit, or 30 s of silence and none in a last look of 6 s
   the group removed --> 2, 4 ... 60 s --> a new group, the next run
```

A failed step undoes the earlier ones and starts nothing. The exporter never writes to `/run/telemetry`, and root trusts no file the exporter's user can write.

Last, with `AVB_MEDIA_TELEMETRY_SAVE` set, `start` mounts `/run/avb-traces` and starts `avb-tm-save` in the group `system`. The exporter runs on when that fails.

`S98telemetry stop` ends `avb-tm-save` first, and waits up to 22 s for a file on its way. Then it ends the supervisor: it would make the group again. The supervisor kills its own child, which may not be in the group yet.

Then `stop` sends SIGTERM to what is left in the group, writes `cgroup.kill` after 2 s, and removes the group and the table.

When the supervisor or a task is left, stop fails and keeps the table, so the port stays closed off usb0. `restart` is `stop`, then `start`.

**After a change of DIAG, reboot.** The exporter and every source it reads take DIAG at boot. The audio tracing needs no reboot: `avb-tracing` starts `milan-mediad` and the exporter again.

`S98telemetry stop` ends the exporter at once. A `start` with DIAG on but no reboot serves without the media and datapath blocks: the bridge makes them only when it starts.

The settings live in `/etc/avb/avb.env`. A board changes them in `/data/etc/avb/local.env`.

`AVB_MEDIA_TELEMETRY` is the exception: [`avb-tracing`](../../docs/audio-tracing.md) alone sets it, in `/data/etc/avb/tracing.env`. A line in `local.env` has no effect.

| Setting | Default | Effect |
|---|---|---|
| `AVB_TELEMETRY` | `yes` | `no` keeps the exporter off in any case |
| `AVB_MEDIA_TELEMETRY` | `0` | set by `avb-tracing`; `1` with DIAG off: the exporter runs, and the page has [the timing windows](#the-timing-windows) |
| `AVB_MEDIA_TELEMETRY_SAVE` | `card` | with the one above, `card` or `ram`; empty for none: [a file at a fault](#a-file-at-a-fault) |
| `AVB_TELEMETRY_PORT` | `9101` | the port, in the socket and the nft table |
| `AVB_TELEMETRY_IDENTITY` | `0` | `1` exports full IDs instead of tokens (`-I`) |
| `TDM8_USB0_IP` | empty | when set, the exporter also listens on this IPv4 address of usb0 |
| `/data/etc/avb/telemetry.token` | absent | when present, its content is a required bearer token |

The group's limits are constants in `avb-cgroup.sh` (`TELEMETRY_*`). Raising one gives the exporter more room on CPU 0, where the logins and the best-effort NAPI threads run. Check it with `avb-cgroup.sh check`.

A crash loop costs one start a minute. A run of 10 minutes or more is healthy and takes the wait back to 2 s.

### An exporter that does not answer

With `-b` the poll loop writes an empty line to its stdout every 5 s while its loop turns, idle or not. A loop held inside a turn, or in a CPU pause, answers nobody and writes none.

A beat does not say that a socket is open: with usb0 down there is none, and the exporter goes on looking for it.

A CPU pause is normally short. One of 30 s follows a turn that took over 0.6 s of CPU: the kernel searching the full group for memory, on the exporter's account.

After 30 s of silence the supervisor takes a last look of 6 s. With no beat in it either, it kills the exporter, removes the group and starts the next run in a new one.

The last look is for a machine that stood still. It wakes with the 30 s over, and the exporter's beat comes a moment later.

The limit is on one turn and the pause after it. An exporter that is slow but serves again within 30 s is left alone, even when a client gives up before its answer.

| How long the port has no exporter that answers | Time from the last beat |
|---|---|
| the verdict | 37 s |
| the next run, after a first silence | about 40 s |
| the same, when the killed exporter takes 15 s to die | about 55 s |
| after more silences in a row | up to 60 s more: the wait grows as in a crash loop |

A group that does not go is tried again after 2, 5, 10 ... 60 s.

The exporter's user can write anything to that pipe. More than 50 beats in a second end the run too, so a flood is no work for the supervisor. The normal rate is one in 5 s.

| The log's reason | What happened |
|---|---|
| `exited (137) after 912 s` | it ended, here by SIGKILL, or closed its pipe |
| `silent for 37 s, killed after 912 s` | no beat in the limit and the last look |
| `wrote over 50 beats in a second, killed after 912 s` | a flood on the pipe |
| `its group removed`, or `its group not removed yet` | the end of the same line: whether the group is gone |

A new process in the old group would not do. The group's memory account can be what holds the exporter, and a process inherits it.

The kernel had such a fault: under load on CPU 0 it left memory charged to the group that nobody used. Past `memory.high` it then slowed every allocation of the exporter, for good.

[`res/tdm8/patches/0002`](../../res/tdm8/patches/0002-memcg-flush-nr_charged_bytes-when-the-obj-stock-trylock-fails.patch) is the upstream fix. In `memory.stat`, the fault shows as a `kernel` far above the sum of `slab`, `kernel_stack`, `pagetables` and `percpu`.

To change the times, edit `TM_BEAT_NS` in `tm_server.h`, and `SILENCE_S` and `LAST_LOOK_S` in `telemetry-supervise`, together: case C15 of the host test holds them to each other. A limit under one page build on a loaded CPU 0 kills a healthy exporter.

The supervisor holds 0.4 MB of memory of its own, 0.6 MB with its share of the shell's pages. It lives in the group `system`, not in the exporter's.

In QEMU, over 11 minutes with three forced deaths, it took 0.5 s of CPU time and its short helpers at most 1.8 s: together under 0.5 % of CPU 0.

### Out of memory

The exporter is the group's only task, so a group OOM ends the exporter and nothing else. The supervisor, outside the group, starts it again in a new one.

`oom_score_adj` 1000 makes the exporter the first choice of a system-wide OOM too.

Host cases C5 to C15 of `validation/pb2-tsn/test-telemetry.sh` cover a kill, a silence, a flood, a group that cannot be made or removed, and a stop or restart in the middle of a start. They do not fill the group's memory: that is part of the board run.

## Files

| File | What it holds |
|---|---|
| `init/S98telemetry` | the init script: switch, cgroup, nft table, supervisor |
| `init/telemetry-supervise` | the restart loop, its backoff and the silence limit |
| `init/telemetry.nft` | the nft table that keeps the port off eth0 |
| `milan_telemetryd.c` | options, the token file, the privilege check |
| `tm_server.c` | the poll loop, the table of 8 and its 4 spare slots, deadlines |
| `tm_pace.c` | the pacers of the bytes and of the CPU, pure |
| `tm_listen.c` | usb0's addresses and the bound sockets |
| `tm_request.c`, `tm_limit.c` | the request parser and the limiter, both pure |
| `tm_snap.c` | the shared-memory snapshot and the freshness rules |
| `tm_sys.c`, `tm_boot.c`, `tm_daemons.c` | the board's system families |
| `tm_gptp.c`, `tm_streams.c`, `tm_media.c`, `tm_net.c` | the Milan and network families |
| `tm_timing.c` | the timing windows and the fault records |
| `tm_ethtool.c` | eth0's driver counters, by name |
| `tm_self.c`, `tm_page.c` | the exporter's own families and the per-answer tail |
| `tm_body.c`, `tm_token.c`, `tm_read.c` | the page writer, identity tokens, file reads |

## Build and test on a host

```sh
make -C milan-linux/telemetry check
```

The check builds the daemon under the address and undefined-behaviour sanitizers. It writes fixture blocks and a fixture `/proc` tree, then runs the daemon on `lo`.

A second build, `milan-telemetryd-short`, sends less than it is asked to (`tests/short_send.c`). It proves every answer arrives whole over a slow link.

The same build can script what a drain's reads find, read by read. A race between two reads then goes the same way each run.

One such test lands a client's last ACK and FIN between the drain's two reads: a clean close must not count as `gone`.

It can answer for a network driver (`TM_SHORT_ETHTOOL`): no build host has the board's switch.

It can also give each socket a small send buffer (`TM_SHORT_SNDBUF`). An answer then stays in the middle of its sending while its client reads nothing.

The tests wait on the daemon's own sockets, as the kernel holds them: one `sock_diag` lookup per connection, by its four numbers, whatever else the host holds.

A setup that queues requests for one turn has one deadline, from its first connection. A host stall past it fails the test with `HARNESS TIMEOUT`: the daemon is not judged, and nothing is tried again.

`tests/test_listen_netns.py` runs the board's listening path between two network namespaces. Where none can be made, the check says it skipped it.

To see one page from the fixtures without the server:

```sh
sh milan-linux/telemetry/tests/make-fixture-root.sh /tmp/tm-root
milan-linux/telemetry/build/fixture-blocks /tm- fresh
milan-linux/telemetry/build/milan-telemetryd-test -P -r /tmp/tm-root -s /tm-
```

`-i`, `-r`, `-s`, `-F`, `-G`, `-M`, `-D` and `-C` exist only in the host test build. The board's binary lacks them: it reads `/`, listens on usb0 and refuses root.

## How to add a family

Add it to the collector of its area, with `tm_family()` and one sample call per series. Keep its unit in the name: `_seconds`, `_bytes`, `_total` for a counter.

Then extend `tests/make-fixture-root.sh` or `tests/fixture_blocks.c` with a known value, and assert it in `tests/test_exporter.py`.

Impact to check before merging:

- The page cap is 256 KiB and 2000 lines, the tail's share kept free. The tests' full page, with three inputs, is about 58 kB and 1020 lines.
- A page over its cap is a 503, never a cut page.
- Each file read costs CPU 0 time at every build. The limiter absorbs it, but the scrape rate it allows falls.
- A measured figure needs its evidence, as in the table above: `tm_media.c` has the tests. Add its idle state to `tests/fixture_blocks.c`.
- A new label must hold no identity. Use `tm_identity_text()`: a token by default, the full value only with `-I`.
- A dashboard query names the family. Renaming one breaks the USB host's dashboards.

Never read a Milan daemon's `maps`, `smaps`, `cmdline` or `environ`: they take its memory-map lock. Never add code to a media thread for a metric: its measuring build has a budget and tests of its own.

## Limits

| Limit | Value | Where |
|---|---|---|
| connections waiting | 8, and 4 spare slots for refusals | `TM_CONN_SLOTS`, `TM_SPARE_SLOTS` |
| request | 2 s, 1 kB | `TM_REQUEST_NS`, `TM_REQUEST_MAX` |
| pacing | 2 Mbit/s in all, 4 % of usb0's cap | `TM_PACE_*` |
| builds | one a second, then 50 x their CPU cost: 2 % | `tm_limit.h` |
| process CPU | 2 % of CPU 0, 50 ms at once | `TM_CPU_*` |
| page | 256 KiB, 2000 lines, body and tail | `tm_page.h` |
| log | one line a minute, the last dropped one kept | `tm_log.c` |
