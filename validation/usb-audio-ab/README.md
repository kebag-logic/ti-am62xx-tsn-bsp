# USB audio A/B: the reader and the grader

These tools grade how cleanly the bridge delivers USB audio under load, from a run's evidence.

Run the same ladder and load on two images: the verdict is the A/B between the two runs.

This part reads and grades. It needs no board, and it is tested on the desk.

## The evidence

A run directory holds six files. The verdict reads them and PLAN, the plan the run was ordered with, and nothing else. [EVIDENCE.md](EVIDENCE.md) gives every record and key.

| File | What it holds |
|---|---|
| `sec.jsonl` | the host's view of the bridge's USB audio, one record per second |
| `slips.jsonl` | every ramp slip, with the host's evidence in the gap before it |
| `evidence.pcap`, `evidence.drops` | every usbmon event of the device, and usbmon's lost events, to read again |
| `board.jsonl` | the bridge's counters, once a second |
| `journal.jsonl` | the plan, and every step of the run as it was made and read back |

`usbiso-ramp` writes the first four. The bridge's sampler and the runner write the others.

PLAN is a file outside the run directory: `{"play": "held" or "none", "phases": [...]}`, the plan as the runner was given it. The journal's plan must be PLAN.

## Reading the USB traffic

`usbiso-ramp` reads usbmon on the host, read-only. It needs no change to the host's USB stack.

```sh
cc -O2 -Wall -Wextra -DREADER_SRC="\"$(sha256sum usbiso-ramp.c | cut -c1-16)\"" -o build/usbiso-ramp usbiso-ramp.c
sudo build/usbiso-ramp --live BUS --dev DEV --ramp-bits 3 --evidence-mb MB --out RUNDIR
build/usbiso-ramp --pcap CAPTURE.pcap --pcap-drops CAPTURE.drops --dev DEV --ramp-bits 3 --end END --out RUNDIR
```

The build puts the hash of the reader's source in each header. The grader requires the reader it replays with to have the same.

- **Live:** the usbmon binary ring of bus BUS. A TERM in second x makes x the plan's last second. The reader accounts one more, the tail, then writes the footer.
- **Offline:** a capture in usbmon's pcap form (link type 220), and END, the plan's last second. Its drop file gives usbmon's lost events per second; without it, the run cannot be CLEAN.
- **The stream:** the partner's `milan-mediad -S 0` is a counting ramp on 8 channels, `--ramp-bits 3`. Each frame must continue it.
- **The URBs:** `--ppu-in` (default 8) is the packets of each IN URB. `--ppu-out` (default 8) is the most an OUT URB holds. The grader takes only 8 for both, the bench's.
- **Stopped URBs:** a URB unlinked when the host closes its stream is counted as stopped, apart from the failed ones. Any stop in a run is a defect.

Open the capture and the playback before the reader starts, and close them after it has exited: the playback is the same for the whole run.

Start the reader at least 1.5 s before the first phase. It accounts a lead second before the plan and a tail second after it. Both must be clean.

The reader puts every packet and every IN frame in exactly one bucket. A packet it could not read counts as unread.

A capture it cannot read whole makes it exit with an error, and the footer says so:

| Exit | Meaning |
|---|---|
| 0 | read to the end |
| 1 | stopped early |
| 2 | a usage or I/O error |
| 3 | the capture is malformed, or ends before its tail |
| 4 | the evidence reached `--evidence-mb`: the grader cannot read it again |

`evidence.pcap` holds every event of the device: about 8 MB a second, and about 13 MB with playback. Give `--evidence-mb` 14 MB for each second of the run, and 64 more. `events.jsonl` is for people: the anomalies with their packets.

## Grading

```sh
./grade.py run RUNDIR PLAN          # exit 0 CLEAN, 4 DEFECT, 5 INCOMPLETE
./grade.py live RUNDIR PLAN [NOW]   # while the run is written: exit 0 to go on, 1 to stop
```

The grade has three parts:

1. **Validate:** every record has exactly its keys and types, and the files fit together.
   - Each record meets a table of exact relations between its URBs, packets and frames.
   - The lead, the plan's phases and the tail own the records.
   - `usbiso-ramp` reads `evidence.pcap` again, exits 0 and writes the same `sec.jsonl` and `slips.jsonl`. The grader runs `$USBISO_RAMP`, else `build/usbiso-ramp`, else `usbiso-ramp` beside `grade.py`.
2. **Clean:** a list of positive conditions, all of which must hold.
   - Every second has 48000 checked frames and nothing else.
   - With playback held, every second plays 48000 frames. With none, nothing is played.
   - Nothing failed or stopped on any isochronous endpoint.
   - No counter rises.
3. **Seen:** what failed, read from every line, whether it parses or not, whatever its spacing. The footer's counts are read too.

The run is CLEAN only when every record validates and every condition holds.

Otherwise it is DEFECT when something failed, and INCOMPLETE when nothing did. A grader that fails is INCOMPLETE.

Each phase, the lead and the tail get a line: what was seen in their seconds, and the packets and frames each way. The lines carry no verdict.

The `RUN` line ends with the plan and the slips' classes.

`live` runs the same validation and conditions on the files as they grow, the current phase included. It stops the run on any of these:

- evidence that does not validate or is not clean;
- a counter that rose, on the wire or in the bridge;
- evidence more than 5 s old.

It goes on before the first phase, and while a line or a transition's readback is still being written. Once a phase has begun, it stops without the first anchor.

## Attribution

Each slip gets its own class, from the evidence in its gap. The class never changes the verdict.

- **HOST:** the host reported lost packets there, and they account for the step at 5 to 7 frames each.
  - No silent frame or empty packet is in the gap, the start-frame step is known, and no URB contradicts its descriptors.
- **BRIDGE:** the bridge's own: the host reported nothing there.
- **UNRESOLVED:** anything else, such as mixed evidence or a dry ring. It means the slip is not classified.

HOST and BRIDGE also need the capture whole from the second before the gap to the second after the slip: no usbmon drop, and no URB or packet lost.

This is the host's view only.

## Desk tests

`bash test/run.sh NEWDIR` builds the reader and runs them all at the same time, with no board, usbmon or sudo. It takes about a minute on 12 or more CPUs. Each part leaves its log in NEWDIR.

| Test | What it proves |
|---|---|
| `ramp-bits.sh` | the reader on each synthetic defect at both ramp layouts |
| `faults.py` | a run with playback and one without are CLEAN from the command line. Each fault of the [failure model](EVIDENCE.md#failure-model) gets its verdict, in the lead, mid-phase, at a load start and in the tail. Each time window is graded just inside and just outside both its edges. Feedback missed after a host stall is INCOMPLETE. With any condition of the stall missing it is DEFECT, and each limit is graded at 3,999, 4,000 and 4,001 µs. |
| `mutate.py` | a CLEAN run is never CLEAN again with any line deleted, copied, swapped or cut, any key removed, nulled, negated, retyped or incremented, any two numbers of a line incremented, or any file cut at any byte. |
| `reader-closure.py` | a capture is never CLEAN after any of these, in the lead, the plan or the tail: a URB's payload or descriptors cut, a status set, fields that contradict its descriptors, a submission error, a frame zeroed, or an event dropped. The same holds for a cut pcap record and a bad drop file. |
| `attribution.py` | each zero or nonzero combination of a gap's evidence gets the stated class |
| `regress.py` | each run an earlier grader passed, or a review found graded wrong, is now graded as stated |
| `live.py` | the live stop rule on a run cut short: it goes on, or stops on invalid, unclean or old evidence |

`fixture.py` makes the CLEAN runs they start from. `synth-usbmon.py` makes the captures.

`mutate.py` grades each change twice: on the relations alone, and with the replay. It lists apart, not as failures:

- on the relations alone, what only the replay fixes: `dev` and `ramp_bits`, how to read the capture; `events`, how many it holds; and the OUT `urbs`, in how many URBs the playback's packets went;
- probe 0 moved inside its window;
- a transition of the setup or the restore made one second later, its `at` and `time` both.

## Files

| File | Role |
|---|---|
| `usbiso-ramp.c` | the reader: usbmon to `sec.jsonl`, `slips.jsonl` and the evidence |
| `grade.py` | the grader |
| `EVIDENCE.md` | the evidence's records and keys |
| `synth-usbmon.py` | synthetic captures with known defects |
| `test/` | the desk tests |
