# USB audio A/B

These tools grade how cleanly the bridge delivers USB audio under load, from a run's evidence.

Run the same ladder and load on two images: the verdict is the A/B between the two runs.

`run-ab.py` makes a run on the bench and writes its evidence. `usbiso-ramp` and `grade.py` read and grade it, with no board.

## The evidence

A run directory holds four files, and the verdict reads nothing else. [EVIDENCE.md](EVIDENCE.md) gives every record and key.

| File | What it holds |
|---|---|
| `sec.jsonl` | the host's view of the bridge's USB audio, one record per second |
| `slips.jsonl` | every ramp slip, with the host's evidence in the gap before it |
| `board.jsonl` | the bridge's counters, once a second |
| `journal.jsonl` | the plan, and every step of the run as it was made and read back |

`usbiso-ramp` writes the first two. `run-ab.py` writes the others, the counters from `board.sh sample` on the bridge.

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

## The run

### The bench

- **The bridge:** a PocketBeagle 2 on this BSP's image, the board under test. The host reaches it only over its USB network link.
- **The partner:** a second board on this BSP's image, wired to the bridge's eth0. Its `milan-mediad -S 0` sends the test stream.
- **The host:** Linux with usbmon, a systemd user manager, ALSA's `arecord` and `aplay`, an iperf3 with `--timestamps`, and Python 3.

The host needs passwordless `sudo` for `true`, for `chrt -f PRIO taskset -c CPUS` before `usbiso-ramp`, `arecord` and `aplay`, and for `timeout N python3 -I .../aecp-ctl.py`.

Both boards need `iperf3`, `stress-ng`, `start-stop-daemon`, `setsid`, `chrt`, `awk` and `milan-dp`. The bridge needs the `bulk` cgroup.

Copy `bench.env.example` outside the tree and fill in the bench's values. Both boards are reached as root by the ssh host names it gives.

Its `LOCK_CHECK` is required: the path of an executable that exits 0 and prints both entity IDs only while both boards are reserved for you.

A filled bench file, `out/` and every run directory hold the bench's serial, entity IDs and addresses. Keep them private: `.gitignore` leaves them out.

### Building

On the host:

```sh
mkdir -p build
cc -O2 -Wall -Wextra -o build/usbiso-ramp usbiso-ramp.c
aarch64-linux-gnu-gcc -O2 -Wall -Wextra -static -o build/fifo-burst-arm64 fifo-burst.c
```

The run stages `board.sh` and `fifo-burst-arm64` on the bridge, and removes them at the end.

### Running

```sh
./run-ab.py ~/my-bench.env before
./run-ab.py ~/my-bench.env after
```

The run directory is `out/LABEL`. `run.log` tells the run as it goes, and `STATUS_FILE`, when set, gets the start, a stop and the verdict.

The exit status is the verdict once both boards are restored: 0 CLEAN, 4 DEFECT, 5 INCOMPLETE.

- 1: the run stopped, or the boards are not as found.
- 2: the bench refused it.
- 3: it stopped before it changed anything.

A run directory holds one attempt. A `LABEL` whose directory exists is refused: retry with a new one.

A third argument names a plan file, JSON with `toggle_secs` and `phases` as in the journal's plan record. Without it the plan is `PLAN` in `run-ab.py`, the phases below.

To grade a finished run again: `./grade.py run out/LABEL`.

### Transitions

The run is a fixed list of transitions. Each one goes through the same steps:

1. The reservation check: `LOCK_CHECK` must exit 0 and name both boards.
2. The intent goes into `journal.jsonl`, with the undo that reverses it. The write is synced and its size checked.
3. The change is made and read back. The check runs again.
4. The result goes into the journal: the check's answer and the read back's, each `yes`, `no` or `unknown`.

Anything but `yes` stops the run. A command that fails, hangs, prints nothing or prints something else answers `unknown`.

| State | The change | Read back | Undo |
|---|---|---|---|
| `RESERVED` | none | both boards answer, and the reservation check | none |
| `SNAPSHOT` | none: both boards, the bridge's inputs and the host's USB device recorded | as expected: no other run, every input's format and binding read, input 1 unbound | none |
| `STAGED` | the recovery note and the guard unit; the run's directory on the bridge | the guard active, the directory staged, each file's hash | stop the run's processes, remove the directory |
| `STACK` | the bridge's `S95avb restart` on the run's `avb.env`, without SRP | the loops running, gPTP locked or master | `S95avb restart` as found |
| `SIM` | the partner's `milan-mediad` restarted with `-S 0` | its arguments, the found ones plus `-S 0` | restarted with the found arguments |
| `FORMAT` | SET_STREAM_FORMAT `FMT` on input 1 | GET_STREAM_FORMAT equal | the found format set back |
| `BOUND` | each bind right after a SET and an equal GET; up to 3 binds | GET_RX_STATE names the partner's output 0, the listener locked | UNBIND_RX |
| `CAPTURE` | `usbiso-ramp`, `arecord`, `aplay`, the counter sampler | the capture's header and a ramp, the units active, samples | the units stopped |
| each phase | the phase's load, playback and bursts | the load probe, the playback, the bursts running | the load or the bursts stopped |
| `END` | TERM to `usbiso-ramp` in END's second | the footer ends at that second | none |

The USB gadget is never touched. No transition powers a board off, reboots it or sets an ALSA control.

### Phases

Each phase starts at its whole second: the first at the capture's `t0`, each next one its planned seconds later. Each capture second belongs to one phase.

| Phase | Seconds | Playback | Load | Bursts |
|---|---|---|---|---|
| `control` | 20 | held | none | |
| `load-start` | 40 | held | full | |
| `B0` | 900 | held | full | |
| `B0.3`, `B0.6` | 250 each | held | full | 240 of 0.3 and 0.6 ms |
| `B1.0` | 610 | held | full | 600 of 1.0 ms |
| `playback-stop` | 20 | none | full | |
| `talt` | 600 | 60 opens of 5 s | full | |
| `quiet-start` | 20 | held | quiet | |
| `quiet-B1.0` | 250 | held | quiet | 240 of 1.0 ms |

- **Held:** `aplay` holds the bridge's card open. After a phase without it, it opens 3 s before the phase starts.
- **Toggles:** each open starts early in a second, so that the whole seconds inside it are played.
- **Bursts:** `fifo-burst` spins on the bridge's CPU 1 at SCHED_FIFO 65 once a second. Its own lines give the dose, which must equal the plan's.

On this BSP the USB interrupt threads run at FIFO 68 and 67 and the playout at 69, all on CPU 1. The burst preempts none of them.

It holds off what runs below 65 on CPU 1, such as the gadget's network worker `u_ether` (FIFO 1) and softirq work.

### The load

| Item | What runs |
|---|---|
| CPU | four SCHED_OTHER spinners in the bulk cgroup, not pinned, and `stress-ng --cpu 1 --taskset 0` |
| Journal and storage | `logger` 10 lines a second, and a 4 KiB fsync'd write to the run's file in `/data` each second |
| ssh | a login every 10 s |
| usb0 | iperf3 `--bidir` TCP at `NCM_MBPS` each way, host to the bridge |
| The relay | iperf3 UDP at `RELAY_MBPS`, 1200-byte datagrams, host to a temporary `iperf3 -s` on the partner |
| AECP | GET_STREAM_FORMAT and GET_COUNTERS every 2 s |

The quiet load is the same without usb0's traffic and the relay's. It separates usb0 from the rest.

The spinners stay off CPUs 1 to 3 on purpose: a SCHED_OTHER task there gets 50 ms a second from the fair server, even over the media loops.

### Probes and stop rules

Every 5 s in each phase, and at its start, the run journals a load probe: `none`, `full`, `quiet` or `unknown`. The probe must equal the plan's load.

It then checks the capture, `arecord`, the sampler and a held playback, and runs `grade.py live`. Anything else stops the run.

### Clock anchors and counter samples

`board.sh sample` reads the bridge's counters once in each second of uptime. `run-ab.py` writes `board.jsonl` from them.

An anchor reads the bridge's uptime between two host times, over a session already open. One comes right before the first phase, one right after END.

`board.jsonl` starts at the last sample before the first phase and ends at the first after END, by the anchors' worst offsets. `board-raw.txt` keeps every sample.

### Changes and recovery

Each board and host change is appended to `CHANGE_LOG` before it is made. A change whose log line fails is not made.

Every stop restores: each intent's undo, newest first, then both boards against what `SNAPSHOT` found. TERM, INT and HUP stop the run; during the restore they are ignored.

The restore compares both boards with their found state and the bridge's input formats and bindings. It also checks that no host unit of the run is left.

The board state holds the daemons, threads, refused loops, `local.env`, the run's processes and any run directory. Each answer must be `yes`.

Only then does the restore say `restored` and remove `RECOVERY`. Otherwise it says `NOT RESTORED` and posts it, and the note stays.

A run that reached END journals the restore as the transition to `RESTORED`. `restore.jsonl` holds each undo's answer and the final check.

The restore runs the reservation check first. If the reservation has lapsed it touches no board and keeps `RECOVERY`.

A guard unit, `usb-audio-ab-guard-RUN`, waits for the runner. If the runner dies before it restores, as on SIGKILL, the guard restores from the journal.

After a host crash, follow `RECOVERY`: `./run-ab.py --restore BENCH LABEL`. A run already restored has nothing to restore: it exits 0 and contacts no board.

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
| `faults.py` | `run-ab.py` on a fake bench: a fault in each state, then no forward transition, both boards restored, and the call log clean; one run CLEAN to its end |
| `runner-mutants.py` | `run-ab.py` with one rule removed (an undo, the restore's check, a read back, the reservation check, a bind's SET and GET, the signal handler) fails `faults.py` |

`fixture.py` makes the CLEAN run they start from. `synth-usbmon.py` makes the captures.

`fake.py` is the fake bench: both boards, aecp-ctl, the host's units, ALSA, iperf3 and the capture. It logs every call.

`calls.py` checks that log: each bind right after a matching SET and GET, and no gadget, power or ALSA control call.

## Files

| File | Role |
|---|---|
| `usbiso-ramp.c` | the reader: usbmon to `sec.jsonl` and `slips.jsonl` |
| `grade.py` | the grader |
| `EVIDENCE.md` | the evidence's records and keys |
| `synth-usbmon.py` | synthetic captures with known defects |
| `run-ab.py` | the run: its transitions, probes, journal and restore |
| `board.sh` | the board side, on the bridge and on the partner |
| `aecp-ctl.py` | one AECP or ACMP operation from the host |
| `fifo-burst.c` | the burst on the bridge's CPU 1 |
| `bench.env.example` | the bench file's keys |
| `test/` | the desk tests |
