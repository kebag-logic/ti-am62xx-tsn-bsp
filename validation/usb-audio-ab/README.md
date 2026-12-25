# USB audio A/B

These tools grade how cleanly the bridge delivers USB audio under load, from a run's evidence.

Run the same ladder and load on two images: the verdict is the A/B between the two runs.

`run-ab.py` makes a run on the bench and writes its evidence. `usbiso-ramp` and `grade.py` read and grade it, with no board.

## The evidence

A run directory holds six files. The verdict reads them and PLAN, the plan the run was ordered with, and nothing else. [EVIDENCE.md](EVIDENCE.md) gives every record and key.

| File | What it holds |
|---|---|
| `sec.jsonl` | the host's view of the bridge's USB audio, one record per second |
| `slips.jsonl` | every ramp slip, with the host's evidence in the gap before it |
| `evidence.pcap`, `evidence.drops` | every usbmon event of the device, and usbmon's lost events, to read again |
| `board.jsonl` | the bridge's counters, once a second |
| `journal.jsonl` | the plan, and every step of the run as it was made and read back |

`usbiso-ramp` writes the first four. `run-ab.py` writes the others, the counters from `board.sh sample` on the bridge.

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

Open the capture and the playback before the lead second, and close them after the reader has exited: the playback is the same for the whole run.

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
cc -O2 -Wall -Wextra -DREADER_SRC="\"$(sha256sum usbiso-ramp.c | cut -c1-16)\"" -o build/usbiso-ramp usbiso-ramp.c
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

A third argument names a plan file, JSON with `play` and `phases` as in the journal's plan record. Without it the plan is `PLAN` in `run-ab.py`, the phases below.

The run writes its plan to `out/LABEL.plan.json`, outside the run directory, and grades against that file. To grade a finished run again: `./grade.py run out/LABEL out/LABEL.plan.json`.

### Transitions

The run is a fixed list of transitions. Each one goes through the same steps:

1. The reservation check: `LOCK_CHECK` must exit 0 and name both boards. It also runs before every command that reaches a board, and once a second while a phase runs.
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
| `SIM` | the partner's `milan-mediad` restarted with `-S 0`; its iperf3 server for the relay started, and the server's log followed over one login | its arguments, the found ones plus `-S 0`; the server listening, the log's unit active | the server stopped, `milan-mediad` restarted with the found arguments |
| `FORMAT` | SET_STREAM_FORMAT `FMT` on input 1 | GET_STREAM_FORMAT equal | the found format set back |
| `BOUND` | each bind right after a SET and an equal GET; up to 3 binds | GET_RX_STATE names the partner's output 0, the listener locked | UNBIND_RX |
| `CAPTURE` | `usbiso-ramp`, `arecord`, `aplay`, the counter sampler | the capture's header and a ramp, the units active, samples | the units stopped |
| each phase | the phase's load and bursts | the load probe, the bursts running | the load or the bursts stopped |
| `END` | TERM to `usbiso-ramp` in END's second | the footer ends at that second | none |

The USB gadget is never touched. No transition powers a board off, reboots it or sets an ALSA control.

### Phases

Each phase starts at its whole second: the first at the capture's `t0`, each next one its planned seconds later. Each capture second belongs to one phase.

| Phase | Seconds | Load | Bursts |
|---|---|---|---|
| `control` | 20 | none | |
| `load-start` | 40 | full | |
| `B0` | 900 | full | |
| `B0.3`, `B0.6` | 250 each | full | 240 of 0.3 and 0.6 ms |
| `B1.0` | 610 | full | 600 of 1.0 ms |
| `quiet-start` | 20 | quiet | |
| `quiet-B1.0` | 250 | quiet | 240 of 1.0 ms |

- **Playback:** the plan's `play` is `held`. `aplay` holds the bridge's card open from `CAPTURE` until the reader has exited, at the end and in a restore.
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
| The relay | iperf3 UDP at `RELAY_MBPS`, 1200-byte datagrams, host to the partner's iperf3 server, which `SIM` starts |
| AECP | GET_STREAM_FORMAT and GET_COUNTERS every 2 s |

The quiet load is the same without usb0's traffic and the relay's. It separates usb0 from the rest.

A probe finds the load only when every part answers: the bridge's workers, both host pollers running with a recent success, and, for the full load, the relay's traffic. The phase's read back must find it within 4 s of the phase's start.

The relay's traffic must show at both ends, in the last 5 s: the host sending at least 90 % of `RELAY_MBPS`, and some of it arriving at the partner. Most of it does not arrive, by design: the bridge's [control relay](../../docs/control-relay.md) passes at most 1 Mb/s of such traffic. On the bench 0.5 to 1 Mb/s of 5 arrived.

The full load starts with the relay's client: on the bench it took 3 s to connect once the bridge was loaded. One login to the bridge then starts its workers and its iperf3 server.

The runner sends the partner no command from `CAPTURE` until the restore. In bench trials, short commands on the partner made packets of its stream late: the bridge then plays silence, and the run would grade its own doing. One that would go there stops the run instead, and a stopped run is never CLEAN. What arrives at the partner is read on the host, from the log that `SIM` follows over a login already open.

The spinners stay off CPUs 1 to 3 on purpose: a SCHED_OTHER task there gets 50 ms a second from the fair server, even over the media loops.

### Probes and stop rules

Each phase journals load probes: `none`, `full`, `quiet` or `unknown`. Each must equal the plan's load.

Probe 0 comes after the phase's read back, before the phase's 5th second and before its end. Probe n, n ≥ 1, comes in the phase's second 5 n. A probe not made by then stops the run.

It then checks the capture, `arecord`, the sampler and the playback, and runs `grade.py live`. Anything else stops the run.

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

The runner and every command it starts run in one host scope, `usb-audio-ab-scope-RUN`. The guard and `--restore` end that scope, and wait for it to empty, before any undo.

`run.json` binds the journal to its run: the run's ID, the bench file's hash, the journal's first line, and each board's ID and boot. `--restore` refuses another bench file or another journal. If either board is not the one found, or is in another boot, it makes no undo.

After a host crash, follow `RECOVERY`: `./run-ab.py --restore BENCH LABEL`. A run already restored has nothing to restore: it exits 0 and contacts no board.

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
| `board-test.sh` | `board.sh stop` on a made-up process tree: a run's process it cannot read is never taken as gone. A TERM to the load leaves none of its processes. `board.sh state` answers whole on an image with no BUILD_ID. |
| `aecp-ctl-test.py` | with no response, a BIND_RX is sent once, the other commands again |
| `runner-faults.py` | `run-ab.py` on a fake bench: a fault in each state, then no forward transition, both boards restored, and the call log clean; a run with playback and one without CLEAN to their end. The fake clock gives each command time: 0.25 s for one that reaches a board, 0.02 s for a host's. Slower boards make probe 0 late, then too late. A runner changed to send the partner a command under grading stops before it goes out. |
| `runner-mutants.py` | `run-ab.py` with any one of its rules removed fails `runner-faults.py`. The rules include an undo, a read back, the reservation check before each command, a bind's SET and GET, the run's binding, the scope, the load's pollers and the probe times. |

`fixture.py` makes the CLEAN runs they start from. `synth-usbmon.py` makes the captures.

`mutate.py` grades each change twice: on the relations alone, and with the replay. It lists apart, not as failures:

- on the relations alone, what only the replay fixes: `dev` and `ramp_bits`, how to read the capture; `events`, how many it holds; and the OUT `urbs`, in how many URBs the playback's packets went;
- probe 0 moved inside its window;
- a transition of the setup or the restore made one second later, its `at` and `time` both.

`fake.py` is the fake bench: both boards, aecp-ctl, the host's units, ALSA, iperf3 and the capture. It logs every call.

`calls.py` checks that log: each bind right after a matching SET and GET, and no gadget, power or ALSA control call.

## Files

| File | Role |
|---|---|
| `usbiso-ramp.c` | the reader: usbmon to `sec.jsonl`, `slips.jsonl` and the evidence |
| `grade.py` | the grader |
| `EVIDENCE.md` | the evidence's records and keys |
| `synth-usbmon.py` | synthetic captures with known defects |
| `run-ab.py` | the run: its transitions, probes, journal and restore |
| `board.sh` | the board side, on the bridge and on the partner |
| `aecp-ctl.py` | one AECP or ACMP operation from the host |
| `fifo-burst.c` | the burst on the bridge's CPU 1 |
| `bench.env.example` | the bench file's keys |
| `test/` | the desk tests |
