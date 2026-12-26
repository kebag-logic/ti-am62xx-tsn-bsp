# The evidence of a USB audio A/B run

A run plays and captures USB audio while the network load changes in steps, the phases. This page says what the run leaves behind, and when `grade.py` calls it CLEAN.

- **CLEAN:** every record is valid, and every condition [below](#what-makes-it-clean) holds.
- **DEFECT:** something failed, and the evidence shows it.
- **INCOMPLETE:** nothing failed, but the evidence does not prove the run clean.

One rule keeps the grader simple: the playback does not change during a run. It is open from before the first record to after the last, or there is none.

`grade.py` reads the files of the run directory and PLAN, the plan the run was ordered with. PLAN comes from outside the run directory. Of `events.jsonl` it reads only the dropouts [before the lead](#what-makes-it-clean). The grader opens nothing else.

Every record has exactly the keys below, and every key is required. Every integer is ≥ 0 unless said.

## Failure model

The reader, the sampler and the runner are ours, and nobody forges their files. The grader must never call a run CLEAN after any of these:

| Fault | For example |
|---|---|
| Loss | usbmon dropped events; an event, a line or a sample is missing |
| Truncation | a file is cut, at any byte; the capture reached its cap |
| Crash | the reader, the sampler, the runner or the grader stopped; the board rebooted |
| Clock | the host's clock stepped; host and board drifted apart; the runner was late |
| Real fault | a slip, a silent or off-ramp frame, an empty, odd or failed packet, a missed microframe, a failed or unlinked URB, a counter that rose, playback absent or interrupted |
| Another run | not the plan ordered, a load not found, a dose missing or short, two runs' files mixed |

`test/faults.py` has a row for each, with its verdict. A record that usbmon or our tools cannot write is outside the model.

## The files

| File | Written by | Holds |
|---|---|---|
| `sec.jsonl` | `usbiso-ramp` | a header, then one record per second, then a footer |
| `slips.jsonl` | `usbiso-ramp` | one line per ramp slip, never rate-limited |
| `evidence.pcap` | `usbiso-ramp` | every usbmon event of the device, as pcap (link type 220) |
| `evidence.drops` | `usbiso-ramp` | usbmon's lost events: a line `T N` for each record `t` = T |
| `board.jsonl` | the bridge's sampler | one line per counter sample |
| `journal.jsonl` | the runner | the plan, then each transition and what it found |

PLAN is a JSON object: `play` and `phases`, as in the journal's plan.

The grader reads `evidence.pcap` and `evidence.drops` again with the same reader (V3).

The capture is about 8 MB a second, and about 13 MB a second with playback.
- The reader stops writing the evidence at its cap (`--evidence-mb`) and exits 4.
- The run is then INCOMPLETE, and says so: the evidence cannot be read again.
- The runner sizes the cap for the run: 14 MB for each second of it, and 64 MB more.

`events.jsonl` is a diagnostic for people. The verdict reads one thing in it, and it can only make the verdict worse: a dropout [before the lead](#what-makes-it-clean).

## `sec.jsonl`

- **Header:** `rec` = `"header"`, `schema` = 4, `t0`, `dev` (the device on the bus), `ramp_bits`, `ppu_in` (the packets in each IN URB), `ppu_out` (the most in an OUT URB, at least 1), and `reader` (the hash of the reader's source, from its build).
- **Record:** `rec` = `"sec"` and `t`. The record covers [`t` − 1, `t`) in host seconds.
- **Footer:** `rec` = `"footer"`, `end`, `seconds` = `end` − `t0`, the counts, `events` and `rc`, the reader's exit status. Its counts are the sums of every record's. `events` is the number of the device's events the reader read, from the first to the last: `evidence.pcap` must hold them all.

The records follow each other, one per second:

| Record | `t` | Owner |
|---|---|---|
| the lead | `t0` | none: the second before the plan |
| the plan's seconds | `t0` + 1 to `end` | the phase that holds that second |
| the tail | `end` + 1 | none: the second after END |

The reader runs the ramp check and pairs the URBs from the device's first event, at least 0.5 s before the lead.

The tail closes once a second has passed and every URB submitted before then has ended or is lost. A URB submitted before `end` that does not end in the tail is lost.

While the tail waits, its endpoint's URBs must end less than 10 ms apart. After a longer gap, such as a clock step, the URBs still waited for are lost.

A record and the footer hold `in` and `out` (the audio IN and OUT endpoints), `other_ep_err`, `other_ep_stall`, `host_stalls`, `other_ep_stopped` and `usbmon_dropped`.

A record also holds `out_first`, `out_last` and `usbmon_stats`.

| Key | Meaning |
|---|---|
| `urbs` | URBs that ended: completed, stopped, or failed at submission (usbmon's `E`) |
| `urb_err` | of those, failed: a status other than 0 or the unlinked ones, or an `E` |
| `urb_stopped` | of those, unlinked: status −2, −104 or −108 (`ENOENT`, `ECONNRESET`, `ESHUTDOWN`) |
| `urb_lost` | URBs submitted whose end the capture lost: a later URB ended first, or none ended before the tail closed |
| `sub_lost` | of `urbs`, those whose submission the capture lost or cut, or holds with another packet count |
| `pkts` | packets |
| `pkt_5`, `pkt_6`, `pkt_7` | status 0, read, and 5, 6 or 7 whole frames |
| `pkt_empty` | status 0, length 0 |
| `pkt_err` | the host's report: a packet status other than 0, a failed URB's packet, or a URB whose own fields contradict its descriptors (more errors than its descriptors show, or another length) |
| `pkt_odd` | status 0, not 5 to 7 whole frames |
| `pkt_stopped` | the packets of the stopped URBs |
| `pkt_unread` | the capture does not hold its descriptor or payload, or its URB was lost |
| `frames` | whole frames in the status-0 packets |
| `frames_odd` | of those, the frames of `pkt_odd` |
| `checked`, `silent`, `offramp`, `unread` | IN only. Each frame continued the ramp, was all zero, carried something else, or was not in the capture. |
| `slips` | IN only: the lines of `slips.jsonl` in this record |
| `sf_skip` | IN only: packets that start-frame gaps skipped |
| `out_first`, `out_last` | the earliest and the latest time an OUT URB was submitted or ended in the record, both 0 when none was |

`other_ep_err` counts the failed packets and URBs of the device's other isochronous endpoint, the feedback. A packet of another length than 4 bytes, a feedback value's, is a failed one. `other_ep_stopped` counts its stopped URBs.
- A packet counts from its own status: the host controller can end its URB with status 0.
- Its URBs are not paired. One of its events that usbmon lost shows only in `usbmon_dropped`; one missing from `evidence.pcap`, in `events`.

`other_ep_stall` counts the feedback packets missed after a host stall. They are not in `other_ep_err`. `host_stalls` counts the stalls that missed some, each in the record of its first missed packet. All of this must hold:

- **Before:** IN, OUT and feedback URBs were all completing. Each one's last completion is less than 4,000 µs older than the newest of the three.
- **The stall:** then none of them completes for more than 4,000 µs.
- **After:** the feedback URB ends less than 4,000 µs after the first completion that follows. IN and OUT have both completed again by then, in the capture's order.
- **The packets:** each failed one in the URB is empty, with status 0 or `-EXDEV`. The URB has status 0, and no more errors counted than failed packets.

A completion dated before an earlier one ends the exception until the next stall. The times are whole microseconds, as usbmon gives them.

Such a pause points to the host. The host controller ends each isochronous URB on its own schedule, also when the device is silent:

- An IN packet with no answer ends with an error, as a rule `-EPROTO`: "no response packet received within the prescribed bus turn-around time" (Linux 7.3, [USB error codes](https://docs.kernel.org/driver-api/usb/error-codes.html)). It counts in `pkt_err` or `other_ep_err`.
- `-EXDEV` is the driver's status for a service interval the host controller missed (`COMP_MISSED_SERVICE_ERROR` in `drivers/usb/host/xhci-ring.c`).
- The host's sound driver keeps 4 feedback URBs queued (`SYNC_URBS` in `sound/usb/card.h`), of 1 ms each on the bench. A longer stall can run that queue dry. IN and OUT have more queued, so they may lose nothing.

What it does not prove: usbmon dates a URB when the host's software hands it back, not when its packets were on the bus. A device that sends an empty feedback packet just as the host stalls looks the same. So the exception only turns DEFECT into INCOMPLETE, never into CLEAN. A run in which it happens again and again needs a look at the host before another try.

A bench run showed it: none of the three completed for 7,965 µs, then 5 feedback packets ended `-EXDEV` and 1 empty, within 1.9 ms. No IN or OUT packet was lost.

`usbmon_dropped` is the count usbmon's statistics gave when the record closed: lost since the previous read, possibly in the second before. `usbmon_stats` is `"read"`: the count is known.

After an unread packet or a lost URB, the ramp starts again at the next frame with no slip.

The reader refuses a capture it cannot read as the bench's, and exits 3 (the capture is malformed):
- an IN URB of another packet count than `ppu_in`, or an OUT URB of none or more than `ppu_out`, at submission or at completion;
- an error count below 0 or above the descriptor count;
- a pcap record cut or with a wrong length, up to the end of the file;
- a capture that ends before the tail closes.

## Relations

Each holds in every record. Each is one function in `grade.py` with the same name. The first four hold on the footer's sums too.

| Name | Relation |
|---|---|
| `packets_add_up` | `pkts` = `pkt_5` + `pkt_6` + `pkt_7` + `pkt_empty` + `pkt_err` + `pkt_odd` + `pkt_stopped` + `pkt_unread` |
| `urbs_hold_packets` | IN: `pkts` = `ppu_in` × (`urbs` + `urb_lost`) and `pkt_stopped` = `ppu_in` × `urb_stopped`. OUT: `pkts` is 1 to `ppu_out` times `urbs` + `urb_lost`, and `pkt_stopped` 1 to `ppu_out` times `urb_stopped`. Both: `urb_err` + `urb_stopped` ≤ `urbs`; `sub_lost` ≤ `urbs` |
| `frames_come_from_packets` | `frames` = 5 `pkt_5` + 6 `pkt_6` + 7 `pkt_7` + `frames_odd` + `unread` (IN), `frames_odd` ≤ 24 `pkt_odd` |
| `ramp_adds_up` | IN `frames` = `checked` + `silent` + `offramp` + `unread` |
| `out_times_in_record` | `t` − 1 ≤ `out_first` ≤ `out_last` < `t`, or both times 0 and no OUT URB ended |
| `slips_counted` | `slips` = the lines of `slips.jsonl` whose `t` lies in the record |
| `gap_in_records` | each slip's `silent_in_gap` ≤ the IN `silent`, `empty_in_gap` ≤ `pkt_empty` and `host_pkts` ≤ `pkt_err` + `sf_skip`, summed over the records of its gap |

The footer's sums and the replay (V3) are integrity checks. The relations do not rely on them.

## `slips.jsonl`

Each slip is a frame that did not continue the ramp. Its gap runs from the last frame that did.

| Key | Meaning |
|---|---|
| `t` | the slip's completion time, a number |
| `gap_from` | the completion time of the gap's first frame, ≤ `t` |
| `step` | the frames the ramp moved by, not 0, may be negative |
| `silent_in_gap` | all-zero frames in the gap |
| `empty_in_gap` | status-0 empty packets in the gap |
| `host_pkts` | packets the host reported lost in the gap: `pkt_err` and `sf_skip`, a failed URB's packets once. A URB whose fields contradict its descriptors adds none. |
| `host_flags` | the host's evidence in the gap: 2 a URB error, 4 a start-frame gap, 8 a completion after the host's ring ran dry, 16 the start-frame step not known yet, 32 a URB whose fields contradict its descriptors |

## `board.jsonl`

`seq` (0, then + 1), `uptime` (a number: the bridge's seconds since boot), `boot_id` (a UUID) and 10 counters: `playout_underruns`, `playout_placements`, `playout_jumps`, `usb_in_missed`, `usb_out_missed`, `listener1_seq_mismatch`, `listener1_stream_interrupted`, `listener1_media_unlocked`, `listener1_late_timestamp`, `listener1_underruns`.

The sampler reads once in each second of uptime: sample `seq` n lies in second ⌊`uptime` of sample 0⌋ + n.

## `journal.jsonl`

Every record has `seq` (0, then + 1) and `rec`.

- **`plan`**, record 0: `schema` = 4, `play` and `phases`, a list. Each phase has `name`, `secs`, `load`, `bursts` and `dose_us`.
  - `play` is `"held"` (playback open throughout the run) or `"none"`.
  - `load` is `"none"`, `"full"` or `"quiet"`.
  - `bursts` and `dose_us` are the burst count and length.
- **`intent`:** `from`, `to`, `at` and `time` (a number). The runner makes each transition in the whole second `at`: `at` ≤ `time` < `at` + 1.
- **`result`:** `to` and `readback`: `"yes"`, `"no"` or `"unknown"`. It follows its intent.
- **`anchor`:** `host_before`, `uptime`, `host_after` (numbers) and `boot_id`: the bridge's uptime, read between two host times.
- **`probe`:** `phase`, `time` and `load`, the load the runner found: one of the plan's values, or `"unknown"`.
- **`dose`:** `phase`, `bursts` and `dose_us`, from the burst's own end line.

The transitions go to `READY`, `CAPTURE`, each phase of the plan in order, `END` and `SAVED`. Each `from` is the previous `to`; the first is `"START"`.

`SAVED` says that nothing stopped the run and that both boards' evidence is saved whole. A journal that ends before is one of a stopped run, or one cut short.

## What validates

- **V1 Lines.** Every line is complete and is a JSON object with exactly its keys and types. A null, a repeated key or a NaN is refused.
- **V2 Records.** The header comes first, then the records `t0` to `end` + 1, one per second, then the footer with `rc` 0. Another `rc` is named with its reason, such as 3 (a malformed capture) or 4 (the evidence's cap). `ppu_in` and `ppu_out` are 8, the bench's. The host sends its playback in URBs of 7 packets and of 1. Every relation holds in every record.
- **V3 Integrity.** The footer's counts are the records' sums. `usbiso-ramp` reads `evidence.pcap` and `evidence.drops` again, with the header's `dev`, `ramp_bits` and packets per URB, `t0` and `end`. It must exit 0, be the same reader (its `reader`), and write `sec.jsonl` and `slips.jsonl` byte for byte.
- **V4 Slips.** In time order, each in a record, `step` not 0, only known flags, `gap_from` ≤ `t`. When its gap starts in the records, `gap_in_records` holds.
- **V5 Samples.** `seq` and the uptime seconds as above, one `boot_id`, no counter decreasing.
- **V6 Journal.** The transitions are in order up to `SAVED`, each in its second, each read back `yes`. No time in the journal is before one in the lines above it.
  - The second of `READY`, `CAPTURE` and `SAVED` is not fixed by anything else. If its `at` and `time` both move by a second and the order holds, the run is as valid.
- **V7 Anchors.** Both read the samples' boot, at most 0.4 s between their host times. Their offsets (host time minus uptime) differ by at most 0.4 s.
  - The first comes after CAPTURE and before the first phase.
  - The last comes right after END.
- **V8 Seconds.** The first phase starts at `t0`, each lasts its planned `secs`, and END comes at `end`. So the lead, each phase and the tail own the records' seconds, one owner each.
- **V9 Sample span.** The samples span the run whatever the anchors' offset: from the last sample before the first phase to the first after END's intent.
- **V10 Plan.** The journal's plan is PLAN. Phase names are unique and are not state names, and `secs` > 0. `bursts` > 0 exactly when `dose_us` > 0.
- **V11 Probes.** Each with the plan's load.
  - Probe 0 of the phase from `a` is made after the phase's intent, before `a` + 5 s and before the phase's end.
  - Probe n ≥ 1 is made in the second `a` + 5 n, for each such second.
  - The phase's load counts from probe 0. Its seconds before probe 0 are graded for audio as all others.
- **V12 Dose.** A phase with bursts has one dose, equal to the plan's, after its probe 0. A phase without has none.

## What makes it CLEAN

- **C1** In every record and the footer: no IN URB error, stop, lost URB or lost submission, and no IN packet other than `pkt_5`, `pkt_6` or `pkt_7`.
  - No silent, off-ramp or unread frame, no slip and no start-frame skip.
- **C2** In every record and the footer: no OUT URB error, stop, lost URB or lost submission, and no OUT packet other than `pkt_5`, `pkt_6` or `pkt_7`.
- **C3** In every record and the footer: no other endpoint's error or stop, no feedback packet missed after a host stall, and no usbmon drop.
- **C4** In every record: `checked` less than 480 (1 %) from 48000, and the IN `pkts` less than 80 from 8000 (one a microframe). In every two records in a row: less than 480 from 96000, and less than 80 from 16000.
- **C5** With `play` = `"held"`: OUT `frames` and `pkts` as C4's. With `"none"`: no OUT URB submitted or ended in any record.
- **C6** No counter rose between the first sample and the last.

"Every record" includes the lead and the tail. The 1 % lets a second hold a few packets more or fewer. So C4 and C5 alone do not see a playback gap or a step of the host's clock shorter than 10 ms. Two records in a row have the same margin as one, so a longer gap cannot hide where they meet.

Otherwise the run is DEFECT when anything shows a failure, and INCOMPLETE when nothing does. A grader exception is INCOMPLETE.

"Anything" is every line of the four files, read or not, whatever their spacing:

- the records' and the footer's failures and stopped URBs, and a partial line's;
- every line of `slips.jsonl`;
- each counter's rises across the samples that hold it.

A dropout before the lead counts as well. No record holds it, so it is read from `events.jsonl`: each silent run, slip, off-ramp frame, and empty, odd or failed packet or URB between the first ramp frame and the lead. Without that file, or with it cut short, the run is INCOMPLETE.

`other_ep_stall` is not a failure of the bridge. Alone it makes the run INCOMPLETE, to be repeated, however often it happens. With any failure the run is DEFECT. The report gives the stalls and the packets missed after them, for each phase and for the run.

## Attribution

Each slip gets a class, from the evidence in its gap. The class never changes the verdict.

- **HOST:** the host reported lost packets there, and at 5 to 7 frames each they make the step.
  - The step is positive, with no silent frame or empty packet in the gap. The start-frame step is known, and no URB contradicts its descriptors.
- **BRIDGE:** the bridge's own: the host reported nothing there, and no flag is set.
- **UNRESOLVED:** anything else, such as mixed evidence or a dry ring.

HOST and BRIDGE also need the capture whole around the gap. Every record from the one before the gap's first to the one after the slip's must exist.

None of them may hold a usbmon drop, a lost URB or submission, or an unread packet or frame.

## Live

`grade.py live` grades the run so far while it is written. It runs V1 to V12 and C1 to C6 on what is written, the current phase included.

A check that needs the phase or the run to end waits for that: the footer, the replay, the probe count and the dose.

A line still being written and a transition not yet read back wait too.

Once a phase has begun, the first anchor must be there. Without it, the samples cannot be placed.

It stops the run on anything that does not hold, and on evidence more than 5 s old. Before the first phase it goes on.
