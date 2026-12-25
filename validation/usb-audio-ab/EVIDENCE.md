# The evidence of a USB audio A/B run

`grade.py` grades a run from four files in its run directory and opens nothing else.

Every record has exactly the keys below, and every key is required. Every integer is ≥ 0 unless said.

A run is CLEAN only when every record validates and the positive conditions at the end all hold.

## The files

| File | Written by | One line per |
|---|---|---|
| `sec.jsonl` | `usbiso-ramp` | a header, then each capture second, then a footer |
| `slips.jsonl` | `usbiso-ramp` | each ramp slip, never rate-limited |
| `board.jsonl` | the bridge's sampler | each counter sample |
| `journal.jsonl` | the runner | the plan, then each transition and what it found |

`events.jsonl` and `evidence.pcap` are diagnostics for people. No verdict reads them.

## `sec.jsonl`

- **Header:** `rec` = `"header"`, `schema` = 1, `t0`: the reader accounts from the whole second `t0`. Events before it are not counted.
- **Second:** `rec` = `"sec"`, `t`: the record covers [`t` − 1, `t`) in host seconds. The first is `t0` + 1, each next one + 1.
- **Footer:** `rec` = `"footer"`, `end` = the last record's `t`, `seconds` = the count of seconds, `rc` = 0. Its counts are the sums of the seconds'.

A second and the footer hold `in` and `out` (the audio IN and OUT endpoints), `other_ep_err` and `usbmon_dropped`. A second also holds `usbmon_stats`.

| Key | Meaning |
|---|---|
| `urbs` | URBs completed |
| `urb_err` | of those, completed with a status other than 0 |
| `urb_lost` | URBs the capture lost: submitted with no completion before a later one, or completed with no submission once pairing holds |
| `pkts` | packets: = `pkt_ok` + `pkt_empty` + `pkt_err` + `pkt_odd` + `pkt_unread` |
| `pkt_ok` | status 0, 5 to 7 whole frames, all read |
| `pkt_empty` | status 0, length 0 |
| `pkt_err` | a packet status other than 0, or a packet of a URB in error |
| `pkt_odd` | status 0, not 5 to 7 whole frames |
| `pkt_unread` | a packet whose descriptor or payload the capture does not hold, or a packet of a lost URB |
| `frames` | whole frames in the status-0 packets |
| `checked`, `silent`, `offramp`, `unread` | IN only: `frames` = their sum. A frame continued the ramp, was all zero, carried something else, or was not in the capture. |
| `slips` | IN only: the lines of `slips.jsonl` in this second |

`other_ep_err` counts the error packets and failed URBs of the device's other isochronous endpoints.

`usbmon_dropped` is the events usbmon lost in that second: the kernel clears the count on each read. `usbmon_stats` says how it is known: `"read"` live, or `"file"` from a capture's drop file.

After an unread packet or a lost URB the ramp starts again at the next frame, with no slip.

## `slips.jsonl`

Each slip is a frame that did not continue the ramp, after the last one that did (the gap).

| Key | Meaning |
|---|---|
| `t` | the packet's completion time, a number |
| `step` | the frames the ramp moved by, not 0; may be negative |
| `silent_in_gap` | all-zero frames in the gap |
| `empty_in_gap` | status-0 empty packets in the gap |
| `host_pkts` | packets the host reported lost in the gap: error packets, packets of failed URBs, and microframes a start-frame gap skipped |
| `host_flags` | the host's evidence in the gap: 2 a URB error, 4 a start-frame gap, 8 a completion after the host's ring ran dry |

## `board.jsonl`

`seq` (0, then + 1), `uptime` (a number: the bridge's seconds since boot), `boot_id` (a string) and 8 counters: `playout_underruns`, `playout_placements`, `playout_jumps`, `usb_in_missed`, `usb_out_missed`, `listener1_seq_mismatch`, `listener1_stream_interrupted`, `listener1_media_unlocked`.

The sampler reads once in each second of uptime: sample `seq` n lies in second ⌊`uptime` of sample 0⌋ + n.

The file spans the run exactly, whatever the anchors' offset: from the last sample before the first phase to the first after END.

## `journal.jsonl`

Every record has `seq` (0, then + 1) and `rec`.

- **`plan`**, record 0: `schema` = 1, `label`, `toggle_secs`, and `phases`, a list. Each phase has `name`, `secs`, `play`, `load`, `bursts`, `dose_us` and `toggles`.
  - `play` is `"held"` (playback open throughout), `"none"` or `"toggles"`.
  - `load` is `"none"`, `"full"` or `"quiet"`. `bursts` and `dose_us` are the burst count and length, both 0 without bursts. `toggles` is the count of opens, > 0 exactly when `play` is `"toggles"`.
- **`intent`:** `from`, `to`, `at` and `time` (a number), and `undo` (a string the runner restores from). The runner makes each transition in the whole second `at`: `at` ≤ `time` < `at` + 1.
- **`result`:** `to`, `guard` and `readback`, each `"yes"`, `"no"` or `"unknown"`. It follows its intent.
- **`anchor`:** `host_before`, `uptime`, `host_after` (numbers) and `boot_id`. The bridge's uptime read between two host times, at most 0.4 s apart. One comes right before the first phase, one right after END.
- **`probe`:** `phase` and `load`, the load the runner found: one of the plan's values, or `"unknown"`.
- **`dose`:** `phase`, `bursts` and `dose_us`, from the burst's own end line.
- **`toggle`:** `phase`, `n` (0, then + 1), `open` and `close` (host times) and `rc`, the playback's exit status.

The transitions go to `RESERVED`, `SNAPSHOT`, `STAGED`, `STACK`, `SIM`, `FORMAT`, `BOUND`, `CAPTURE`, each phase of the plan in order, and `END`, then possibly `RESTORED`. Each `from` is the previous `to`; the first is `"START"`.

## What validates

- Every line is complete and parses with exactly its keys and types. `t` and `seq` are contiguous.
- In every second, the packets and the IN frames add up, and `urb_err` ≤ `urbs`. The footer equals the sums. Each second's `slips` equals its lines in `slips.jsonl`.
- The counters never decrease, with one `boot_id` in the samples and the anchors.
- The two anchors' offsets (host time minus uptime) differ by at most 0.4 s.
- The samples span the run exactly, as above.
- Every result says `yes` twice. The first phase starts at `t0` and END at the footer's `end`.
- Each phase lasts its planned `secs`, so each capture second has one phase.
- In each phase, at least one probe per 10 s (at least one), each with the plan's load. A phase with bursts has one dose equal to the plan's.
- In a phase with toggles, the plan's count of toggles: in order, inside the phase, `rc` 0, each `toggle_secs` to `toggle_secs` + 1 long.

## What makes it CLEAN

- In every second: no URB error or lost URB, and no packet other than `pkt_ok`.
- In every second: no silent, off-ramp or unread frame, no slip, no other endpoint's error and no usbmon drop.
- In every second: `checked` within 1 % of 48000.
- In every second of a `held` phase and every whole second inside a toggle: `out.frames` within 1 % of 48000.
- No counter rose between the first sample and the last.

Otherwise the run is DEFECT when anything that parsed shows a failure, and INCOMPLETE when nothing does. A grader exception is INCOMPLETE.
