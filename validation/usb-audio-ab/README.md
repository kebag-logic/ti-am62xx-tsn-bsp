# USB audio A/B: the reader and the grader

These tools grade how cleanly the bridge delivers USB audio under load, from a run's evidence.

Run the same ladder and load on two images: the verdict is the A/B between the two runs.

This part reads and grades. It needs no board, and it is tested on the desk.

## The evidence

A run directory holds four files, and the verdict reads nothing else. [EVIDENCE.md](EVIDENCE.md) gives every record and key.

| File | What it holds |
|---|---|
| `sec.jsonl` | the host's view of the bridge's USB audio, one record per second |
| `slips.jsonl` | every ramp slip, with the host's evidence in the gap before it |
| `board.jsonl` | the bridge's counters, once a second |
| `journal.jsonl` | the plan, and every step of the run as it was made and read back |

`usbiso-ramp` writes the first two. The bridge's sampler and the runner write the others.

## Reading the USB traffic

`usbiso-ramp` reads usbmon on the host, read-only. It needs no change to the host's USB stack.

```sh
cc -O2 -Wall -Wextra -o build/usbiso-ramp usbiso-ramp.c
sudo build/usbiso-ramp --live BUS --dev DEV --ramp-bits 3 --out RUNDIR
build/usbiso-ramp --pcap CAPTURE.pcap --pcap-drops CAPTURE.drops --dev DEV --ramp-bits 3 --out RUNDIR
```

- **Live:** the usbmon binary ring of bus BUS. A TERM ends the capture with the last whole second, then the footer.
- **Offline:** a capture in usbmon's pcap form (link type 220). Its drop file gives usbmon's lost events per second; without it, the run cannot be CLEAN.
- **The stream:** the partner's `milan-mediad -S 0` is a counting ramp on 8 channels, `--ramp-bits 3`. Each frame must continue it.

The reader puts every packet and every IN frame in exactly one bucket. A packet it could not read counts as unread.

`events.jsonl` and `evidence.pcap` are for people: the anomalies with their packets, and the URBs around them for Wireshark.

## Grading

```sh
./grade.py run RUNDIR      # exit 0 CLEAN, 4 DEFECT, 5 INCOMPLETE
./grade.py live RUNDIR     # while the run is written: exit 0 to go on, 1 to stop
```

The grade has three parts:

1. **Validate:** every record has exactly its keys and types, the counts add up, and the files fit together. The plan's phases own every capture second.
2. **Clean:** a list of positive conditions, all of which must hold. Every second has 48000 checked frames and nothing else, held playback plays 48000 frames, and no counter rises.
3. **Seen:** what failed, read from whatever parses.

The run is CLEAN only when every record validates and every condition holds.

Otherwise it is DEFECT when something failed, and INCOMPLETE when nothing did. A grader that fails is INCOMPLETE.

Each phase gets a line: what was seen in its seconds, and how many frames were checked and played. The phase lines carry no verdict of their own.

`live` runs the same validation on the files as they grow. It stops the run on any of these:

- evidence that does not validate;
- a gap on the wire;
- evidence more than 5 s old.

## Attribution

Each slip gets its own class, from the evidence in its gap. The class never changes the verdict.

- **HOST:** the host reported lost packets there, and they account for the step at 5 to 7 frames each.
  - No silent frame, empty packet or usbmon drop is in the gap.
- **BRIDGE:** the host reported nothing there, and usbmon lost nothing in that second.
- **UNRESOLVED:** anything else, such as mixed evidence or a dry ring. It means the slip is not classified.

This is the host's view only.

## Desk tests

`bash test/run.sh NEWDIR` builds the reader and runs them all, with no board, usbmon or sudo:

| Test | What it proves |
|---|---|
| `ramp-bits.sh` | the reader on each synthetic defect at both ramp layouts |
| `mutate.py` | a CLEAN run with any line deleted, copied, swapped or cut, or any key removed, nulled, negated, retyped or incremented, is never CLEAN; also 10 000 random pairs |
| `reader-closure.py` | a capture with a URB's payload or descriptors cut, a status set, a frame zeroed or an event dropped is never CLEAN |
| `attribution.py` | each zero or nonzero combination of a gap's evidence gets the stated class |
| `regress.py` | each run an earlier grader passed is now graded as stated |
| `live.py` | the live stop rule on a run cut short: it goes on, or stops on invalid, wire-gap or old evidence |

`fixture.py` makes the CLEAN run they start from. `synth-usbmon.py` makes the captures.

## Files

| File | Role |
|---|---|
| `usbiso-ramp.c` | the reader: usbmon to `sec.jsonl` and `slips.jsonl` |
| `grade.py` | the grader |
| `EVIDENCE.md` | the evidence's records and keys |
| `synth-usbmon.py` | synthetic captures with known defects |
| `test/` | the desk tests |
