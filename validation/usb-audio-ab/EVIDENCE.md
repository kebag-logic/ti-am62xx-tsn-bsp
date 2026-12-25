# The evidence of a USB audio A/B run

`grade.py` grades a run from the files of its run directory, and opens nothing else.

Every record has exactly the keys below, and every key is required. Every integer is ≥ 0 unless said.

A run is CLEAN only when every record validates and the positive conditions at the end all hold.

## The files

| File | Written by | Holds |
|---|---|---|
| `sec.jsonl` | `usbiso-ramp` | a header, then one record per second, then a footer |
| `slips.jsonl` | `usbiso-ramp` | one line per ramp slip, never rate-limited |
| `evidence.pcap` | `usbiso-ramp` | every usbmon event of the device, as pcap (link type 220) |
| `evidence.drops` | `usbiso-ramp` | usbmon's lost events: a line `T N` for each record `t` = T |
| `board.jsonl` | the bridge's sampler | one line per counter sample |
| `journal.jsonl` | the runner | the plan, then each transition and what it found |

The grader reads `evidence.pcap` and `evidence.drops` again with the same reader (V3). The capture is about 8 MB a second.

`events.jsonl` is a diagnostic for people. No verdict reads it.

## `sec.jsonl`

- **Header:** `rec` = `"header"`, `schema` = 2, `t0`, `dev` (the device on the bus), `ramp_bits`, `ppu_in` and `ppu_out` (the packets in each IN and OUT URB).
- **Record:** `rec` = `"sec"` and `t`. The record covers [`t` − 1, `t`) in host seconds.
- **Footer:** `rec` = `"footer"`, `end`, `seconds` = `end` − `t0`, the counts and `rc` = 0. Its counts are the sums of every record's.

The records follow each other, one per second:

| Record | `t` | Owner |
|---|---|---|
| the lead | `t0` | none: the second before the plan |
| the plan's seconds | `t0` + 1 to `end` | the phase that holds that second |
| the tail | `end` + 1 | none: the second after END |

The reader runs the ramp check and pairs the URBs from the device's first event, at least 0.5 s before the lead.

A URB submitted before `end` and not completed in the tail is lost.

A record and the footer hold `in` and `out` (the audio IN and OUT endpoints), `other_ep_err` and `usbmon_dropped`. A record also holds `out_first`, `out_last` and `usbmon_stats`.

| Key | Meaning |
|---|---|
| `urbs` | URBs that ended: completed, or failed at submission (usbmon's `E`) |
| `urb_err` | of those, failed: a status other than 0, or an `E` |
| `urb_lost` | URBs submitted whose end the capture lost: a later URB ended first, or none ended before the tail closed |
| `sub_lost` | of `urbs`, those whose submission the capture lost or cut |
| `pkts` | packets |
| `pkt_5`, `pkt_6`, `pkt_7` | status 0, read, and 5, 6 or 7 whole frames |
| `pkt_empty` | status 0, length 0 |
| `pkt_err` | the host's report: a packet status other than 0, a failed URB's packet, or a URB whose own fields contradict its descriptors (more errors than its descriptors show, or another length) |
| `pkt_odd` | status 0, not 5 to 7 whole frames |
| `pkt_unread` | the capture does not hold its descriptor or payload, or its URB was lost |
| `frames` | whole frames in the status-0 packets |
| `frames_odd` | of those, the frames of `pkt_odd` |
| `checked`, `silent`, `offramp`, `unread` | IN only. Each frame continued the ramp, was all zero, carried something else, or was not in the capture. |
| `slips` | IN only: the lines of `slips.jsonl` in this record |
| `sf_skip` | IN only: packets that start-frame gaps skipped |
| `out_first`, `out_last` | the time the first and last OUT URB of the record ended, both 0 when none did |

`other_ep_err` counts the error packets and failed URBs of the device's other isochronous endpoints.

`usbmon_dropped` is the count usbmon's statistics gave when the record closed: lost since the previous read, possibly in the second before. `usbmon_stats` is `"read"`: the count is known.

After an unread packet or a lost URB, the ramp starts again at the next frame with no slip.

## Relations

Each holds in every record. Each is one function in `grade.py` with the same name.

| Name | Relation |
|---|---|
| `packets_add_up` | `pkts` = `pkt_5` + `pkt_6` + `pkt_7` + `pkt_empty` + `pkt_err` + `pkt_odd` + `pkt_unread` |
| `urbs_hold_packets` | `pkts` = ppu × (`urbs` + `urb_lost`), with `ppu_in` or `ppu_out`; `urb_err` ≤ `urbs`; `sub_lost` ≤ `urbs` |
| `frames_come_from_packets` | `frames` = 5 `pkt_5` + 6 `pkt_6` + 7 `pkt_7` + `frames_odd` + `unread` (IN), `frames_odd` ≤ 24 `pkt_odd` |
| `ramp_adds_up` | IN `frames` = `checked` + `silent` + `offramp` + `unread` |
| `out_times_in_record` | OUT `urbs` = 0 and both times 0, or `t` − 1 ≤ `out_first` ≤ `out_last` < `t` |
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
| `host_pkts` | packets the host reported lost in the gap: `pkt_err` and `sf_skip`, a failed URB's packets once |
| `host_flags` | the host's evidence in the gap: 2 a URB error, 4 a start-frame gap, 8 a completion after the host's ring ran dry, 16 the start-frame step not known yet |

## `board.jsonl`

`seq` (0, then + 1), `uptime` (a number: the bridge's seconds since boot), `boot_id` (a UUID) and 8 counters: `playout_underruns`, `playout_placements`, `playout_jumps`, `usb_in_missed`, `usb_out_missed`, `listener1_seq_mismatch`, `listener1_stream_interrupted`, `listener1_media_unlocked`.

The sampler reads once in each second of uptime: sample `seq` n lies in second ⌊`uptime` of sample 0⌋ + n.

## `journal.jsonl`

Every record has `seq` (0, then + 1) and `rec`.

- **`plan`**, record 0: `schema` = 2, `toggle_secs`, and `phases`, a list. Each phase has `name`, `secs`, `play`, `load`, `bursts`, `dose_us` and `toggles`.
  - `play` is `"held"` (playback open throughout), `"none"` or `"toggles"`.
  - `load` is `"none"`, `"full"` or `"quiet"`.
  - `bursts` and `dose_us` are the burst count and length. `toggles` is the count of opens.
- **`intent`:** `from`, `to`, `at` and `time` (a number), and `undo` (a string the runner restores from). The runner makes each transition in the whole second `at`: `at` ≤ `time` < `at` + 1.
- **`result`:** `to`, `guard` and `readback`, each `"yes"`, `"no"` or `"unknown"`. It follows its intent.
- **`anchor`:** `host_before`, `uptime`, `host_after` (numbers) and `boot_id`: the bridge's uptime, read between two host times.
- **`probe`:** `phase`, `time` and `load`, the load the runner found: one of the plan's values, or `"unknown"`.
- **`dose`:** `phase`, `bursts` and `dose_us`, from the burst's own end line.
- **`toggle`:** `phase`, `n` (0, then + 1), `open` and `close` (host times) and `rc`, the playback's exit status.

The transitions go to `RESERVED`, `SNAPSHOT`, `STAGED`, `STACK`, `SIM`, `FORMAT`, `BOUND`, `CAPTURE`, each phase of the plan in order, and `END`, then possibly `RESTORED`. Each `from` is the previous `to`; the first is `"START"`.

## What validates

- **V1 Lines.** Every line is complete and is a JSON object with exactly its keys and types. A null, a repeated key or a NaN is refused.
- **V2 Records.** The header comes first, then the records `t0` to `end` + 1, one per second, then the footer with `rc` 0. Every relation holds in every record.
- **V3 Integrity.** The footer's counts are the records' sums. `usbiso-ramp` reads `evidence.pcap` and `evidence.drops` again, with the header's `dev`, `ramp_bits` and packets per URB, `t0` and `end`. It must write `sec.jsonl` and `slips.jsonl` byte for byte.
- **V4 Slips.** In time order, each in a record, `step` not 0, only known flags, `gap_from` ≤ `t`. When its gap starts in the records, `gap_in_records` holds.
- **V5 Samples.** `seq` and the uptime seconds as above, one `boot_id`, no counter decreasing.
- **V6 Transitions.** In order, each in its second and later than the last, each read back `yes` twice.
- **V7 Anchors.** Both read the samples' boot, at most 0.4 s between their host times. Their offsets (host time minus uptime) differ by at most 0.4 s.
  - The first comes after CAPTURE and before the first phase. Its host times lie between those two intents.
  - The last comes right after END. It starts after END's intent and ends before RESTORED's, if any.
- **V8 Seconds.** The first phase starts at `t0`, each lasts its planned `secs`, and END comes at `end`. So the lead, each phase and the tail own the records' seconds, one owner each.
- **V9 Sample span.** The samples span the run whatever the anchors' offset: from the last sample before the first phase to the first after END.
- **V10 Plan.** Phase names are unique and are not state names, `secs` > 0, and `toggles` > 0 exactly when `play` is `"toggles"`. `bursts` > 0 exactly when `dose_us` > 0. `toggle_secs` > 0 exactly when a phase has toggles.
- **V11 Probes.** Probe n of the phase from `a` is made in the second `a` + 5 n, for each such second, with the plan's load and after the phase's intent.
- **V12 Dose.** A phase with bursts has one dose, equal to the plan's. A phase without has none.
- **V13 Toggles.** The plan's count, in order, `rc` 0, each `toggle_secs` to `toggle_secs` + 1 s long. Each lies between two intents and opens in a later second than the last close.

## What makes it CLEAN

- **C1** In every record: no IN URB error, lost URB or lost submission, and no IN packet other than `pkt_5`, `pkt_6` or `pkt_7`.
  - No silent, off-ramp or unread frame, no slip and no start-frame skip.
- **C2** In every record: no OUT URB error, lost URB or lost submission, and no OUT packet other than `pkt_5`, `pkt_6` or `pkt_7`.
- **C3** In every record: no other endpoint's error and no usbmon drop.
- **C4** In every record: `checked` within 1 % of 48000, and the IN `pkts` within 1 % of 8000 (one a microframe).
- **C5** In every record of a `held` phase: OUT `frames` within 1 % of 48000, and OUT `pkts` within 1 % of 8000.
- **C6** In a `toggles` or `none` phase, every record's OUT URBs end inside one toggle's open interval.
  - Each toggle's OUT runs from `out_first` to `out_last` of its records: at least `toggle_secs` − 0.1 s long.
  - It plays at least 99 % of 48000 frames for each second of that span.
- **C7** No counter rose between the first sample and the last.

Otherwise the run is DEFECT when anything shows a failure, and INCOMPLETE when nothing does. A grader exception is INCOMPLETE.

"Anything" is every line of the four files, read or not:

- the records' and the footer's failures, and a partial line's failed counts;
- every line of `slips.jsonl`;
- each counter's rises across the samples that hold it.

## Attribution

Each slip gets a class, from the evidence in its gap. The class never changes the verdict.

- **HOST:** the host reported lost packets there, and at 5 to 7 frames each they make the step.
  - The step is positive, with no silent frame or empty packet in the gap. The start-frame step is known.
- **BRIDGE:** the bridge's own: the host reported nothing there, and no flag is set.
- **UNRESOLVED:** anything else, such as mixed evidence or a dry ring.

HOST and BRIDGE also need the capture whole around the gap. Every record from the one before the gap's first to the one after the slip's must exist.

None of them may hold a usbmon drop, a lost URB or submission, or an unread packet or frame.

## Live

`grade.py live` grades the run so far while it is written. It runs V1 to V13 and C1 to C7 on what is written, the current phase included.

A check that needs the phase or the run to end waits for that: the footer, the replay, the probe count and the dose.

A line still being written and a transition not yet read back wait too.

It stops the run on anything that does not hold, and on evidence more than 5 s old. Before the first phase it goes on.
