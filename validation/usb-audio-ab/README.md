# USB audio A/B

These tools grade how cleanly the bridge delivers USB audio under load, from a run's evidence.

Run the same plan on two images: the verdict is the A/B between the two runs.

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

`run-ab.py` makes one run: playback held, a control without load, then at most one full load. It stops at the first anomaly.

The operator sets the boards up and restores them, by the lists below. The tool changes nothing on a board but its own load on the bridge.

### The bench

- **The bridge:** a PocketBeagle 2 on this BSP's image, the board under test. The host reaches it only over its USB network link.
- **The partner:** a second board on this BSP's image, wired to the bridge's eth0. Its `milan-mediad -S 0` sends the test stream.
- **The host:** Linux with usbmon, a systemd user manager, ALSA's `arecord` and `aplay`, bash, an iperf3 with `--timestamps`, and Python 3.

Both boards need `iperf3`, `ethtool`, `tc` and `milan-dp`. The bridge also needs `stress-ng`, `setsid`, `awk` and the `bulk` cgroup.

The host needs passwordless `sudo` for three commands: `true`, `chrt -f PRIO` before `usbiso-ramp`, `arecord` and `aplay`, and `timeout N python3 -I .../aecp-ctl.py`.

Build the reader as above, after `mkdir -p build`. Copy `bench.env.example` outside the tree and fill it in. Its `LOCK_CHECK` is an executable that prints both entity IDs only while both boards are reserved for you.

A filled bench file, `out/` and every run directory hold the bench's serial, entity IDs and addresses. Keep them private.

### Set up

`board BRIDGE state` below stands for `ssh BRIDGE sh -s -- state < board.sh`, and `aecp` for `sudo -n timeout 30 python3 -I aecp-ctl.py HOST_IF OUTDIR`. `BRIDGE` and `PARTNER` are the ssh names, `BE` and `PE` the entity IDs.

| Step | Do | Check |
|---|---|---|
| 1 | Reserve both boards. | `LOCK_CHECK` prints both IDs; each board's `state` answers, its `id` the right one, `missing-tools none` |
| 2 | Note what you found: `board BRIDGE state`, `board PARTNER state`, `aecp getfmt BE in 1`, `aecp rx BE 1`. Keep the partner's `milan-mediad` arguments, without the program's path. | input 1 is unbound; `run_processes 0` on both |
| 3 | `board BRIDGE stage`, then `ssh BRIDGE 'cat > /tmp/usb-audio-ab/board.sh' < board.sh`. | `AVB_SRP_DOMAIN=none`; `state` gives `staged` with the hash of `board.sh` |
| 4 | `board BRIDGE stack staged`: the bridge's stack on the staged `avb.env`, without SRP. | `state`: `loops-refused no`, and gPTP `locked=1` or a master |
| 5 | `board PARTNER stage serve`: the iperf3 server for the relay's load. | `iperf3 -s running` |
| 6 | `board PARTNER mediad-halt`, then `board PARTNER mediad-start ARGS -S 0`, with the arguments of step 2. | `stopped`; then the command line it prints |
| 7 | `aecp setfmt BE in 1 FMT` | exit 0: it reads the format back |
| 8 | `aecp bind PE 0 BE 1` right after step 7. For another try, repeat step 7 first. | `aecp rx BE 1` names `PE`; `state` on the bridge gives `listener1_locked=1` |

### Run

```sh
./run-ab.py --check ~/my-bench.env               # READY alone, read only
./run-ab.py ~/my-bench.env control CONTROL.json  # first in a session: the control only
./run-ab.py ~/my-bench.env LABEL [PLAN]          # 20 s without load, then 900 s of full load
```

- **READY** reads the bench. Anything not as the list leaves it is "not ready", with its step, and nothing is started.
- **CAPTURE** starts the reader, `arecord`, `aplay` and the bridge's counter sampler. It needs a ramp and two samples before the lead.
- **The phases** each start in their own second. The full load is the only start after CAPTURE. It must be read back within 4 s.
- **END** ends the reader in its second, **SAVED** follows once both boards' evidence is saved whole.

The last line, also in `run.log`, is the verdict that `grade.py` wrote to `grade.txt`. Without one the run is INCOMPLETE. The exit status says the same: 0 CLEAN, 4 DEFECT, 5 INCOMPLETE. 1 means CLEAN, but the last line names what may still run. 2 means not ready, nothing started.

PLAN is JSON with `play` and `phases`, as in the journal's plan record: one phase with load `none`, then at most one with `full`. For the control only:

```json
{"play": "held", "phases": [{"name": "control", "secs": 20, "load": "none", "bursts": 0, "dose_us": 0}]}
```

A `LABEL` is used once. To grade a run again: `./grade.py run out/LABEL out/LABEL.plan.json`.

### The first anomaly

Level: Operator. The observer reads all complete new records before judging
their age. If the observer itself was delayed, a fresh event already on disk
therefore keeps the run alive. The 3 s limit still refuses a stopped writer;
broken or missing events still stop the run. To change the observation order,
keep the cases in `test/freshness.py` passing; do not extend the age limit. The
age is taken at a time before the reading, so a pause of the observer between
reading and judging does not count either.

After the first ramp frame, the tool reads what the reader and the sampler write, every 0.1 s in every wait. It stops on:

- an event of the reader other than its timing notes, events it left out, a slip, or a failed count in a record;
- a rise of any of the bridge's 10 counters, another boot, a missing sample, or one without the full load;
- no new second or sample for 3 s, or a process of the run that ended. When a part of the host's load ends, the rest goes on until both boards are saved;
- a failed answer to any command, a probe that does not find the load, `grade.py live`, or a signal.

From then on nothing starts. A stop and a clean end leave in the same order:

1. `stop.txt` gets the time and the first anomaly.
2. The reader ends and writes its footer. Playback and load still run.
3. `save-bridge.txt`, then `save-partner.txt`: counters, gPTP, `ethtool -S`, queues and logs. With one of these empty the save is "unavailable". The other is still made. The bridge's 10 counters must be as in the first sample.
4. The tool's own processes end: on the host, then the load on the bridge. Then the run is graded.

The partner gets two commands, one in READY and one in the save. Both read; the save also leaves a mark in the staged directory. A command there can make its stream late, and the run would grade that. A rise of its late, underrun or send error counters between the two makes the run INCOMPLETE. The save's own login could cause one: look at `talker_late` in the first control run, before you spend 15 minutes on the full load.

### After a KILL, or a save that failed

Keep the evidence before you stop or restart anything:

1. Find RUN: `systemctl --user list-units 'usb-audio-ab-*'` names units `usb-audio-ab-RUN-PART`. Once the load has started, the directory in `/tmp/usb-audio-ab` on the bridge has the same name.
2. `board BRIDGE save RUN > save-bridge.txt` and `board PARTNER save RUN > save-partner.txt`, in a new directory for each try: a save the run made stays as it is. Each must end in `saved whole`.
3. Then end what still runs, or wait for its time limit: `systemctl --user stop 'usb-audio-ab-*'` and `board BRIDGE stop`.

Review such a run before you start another, even without a `stop.txt`. A terminal that closes does not end the saves: `run.log` has what it would have shown.

### The load

| Part | What runs |
|---|---|
| CPU | four SCHED_OTHER spinners in the bulk cgroup, not pinned, and `stress-ng` on CPU 0 |
| Log and storage | `logger` 10 lines a second, and a 4 KiB fsync'd write in `/data` each second |
| usb0 | iperf3 TCP at `NCM_MBPS` each way, host to the bridge |
| The relay | iperf3 UDP at `RELAY_MBPS`, host to the partner |

Every sample must show all workers alive. A probe every 5 s, and one at the end, also needs usb0 at `NCM_MIN_MBPS` or more each way and the relay's client sending, both at most 3 s old. The [control relay](../../docs/control-relay.md) passes at most 1 Mb/s of it, so the partner's save must only show that some arrived.

### Restore

| Step | Do | Check |
|---|---|---|
| 1 | Read `stop.txt`, `save-bridge.txt` and `save-partner.txt`, and any save made by hand. After a stop, report it and wait for a yes: the next steps clear the boards' counters. | the last line of the run's two is `as READY read it`, or you know why not |
| 2 | `board BRIDGE stop`, then `aecp unbind PE 0 BE 1` | `left 0`; `aecp rx BE 1` names no talker |
| 3 | `aecp setfmt BE in 1` with the format of step 2 above, if it was another. | exit 0 |
| 4 | `board PARTNER stop`, `board PARTNER mediad-halt`, `board PARTNER mediad-start` with the arguments found. | `left 0`, `stopped`, the command line found |
| 5 | `board BRIDGE stack` | `state` as in step 4 above; `aecp getfmt BE in 1` and `aecp rx BE 1` as in your notes |
| 6 | `board BRIDGE unstage` and `board PARTNER unstage` | each path `gone` |
| 7 | Compare both boards' `state` with your notes. Then release the reservation. | equal but for the counters; `systemctl --user list-units 'usb-audio-ab-*'` is empty |

## Desk tests

`bash test/run.sh NEWDIR` builds the reader and runs them all at the same time, with no board, usbmon or sudo. It takes about a minute on 16 CPUs and two on 8, with up to 5 GB or 3 GB in NEWDIR meanwhile. Each part leaves its log there, and no capture if it passed.

| Test | What it proves |
|---|---|
| `ramp-bits.sh` | the reader on each synthetic defect at both ramp layouts |
| `faults.py` | a run with playback and one without are CLEAN from the command line. Each fault of the [failure model](EVIDENCE.md#failure-model) gets its verdict, in the lead, mid-phase, at a load start and in the tail. Each time window is graded just inside and just outside both its edges. Feedback missed after a host stall is INCOMPLETE. With any condition of the stall missing it is DEFECT, and each limit is graded at 3,999, 4,000 and 4,001 µs. |
| `mutate.py` | a CLEAN run is never CLEAN again with any line deleted, copied, swapped or cut, any key removed, nulled, negated, retyped or incremented, any two numbers of a line incremented, or any file cut at any byte. |
| `reader-closure.py` | a capture is never CLEAN after any of these, in the lead, the plan or the tail: a URB's payload or descriptors cut, a status set, fields that contradict its descriptors, a submission error, a frame zeroed, or an event dropped. The same holds for a cut pcap record and a bad drop file. |
| `attribution.py` | each zero or nonzero combination of a gap's evidence gets the stated class |
| `regress.py` | each run an earlier grader passed, or a review found graded wrong, is now graded as stated |
| `live.py` | the live stop rule on a run cut short: it goes on, or stops on invalid, unclean or old evidence |
| `board-test.sh` | `board.sh stop` never takes a process of the run that it cannot read as gone. A save with an empty section is not whole, and no load starts after it. With `host-load.sh`, no client starts after a stop, and when one part ends the other goes on. `unstage` says what is gone. |
| `aecp-ctl-test.py` | with no response, a BIND_RX is sent once, the other commands again; a SUCCESS without all its fields is no answer |
| `runner-test.py` | `run-ab.py` on a scripted bench with its own clock: whole runs are CLEAN by a fixed list of commands. Each of 26 anomalies at 7 moments stops it, and nothing starts after. Each command that must succeed fails and hangs; those whose answer counts also answer empty and garbled. TERM in each state. An end as by KILL in the hold, and a closed terminal. A grade with no verdict, or with one its exit status denies, is INCOMPLETE. With any one of 13 rules removed, a row fails. |
| `smoke.py` | the same with real processes: the reader on a paced capture, `board.sh` and `host-load.sh`. One run is CLEAN. One stops at a dropout, one because the reader had no room to log a bad frame, each with both boards saved. No host unit and none of the board processes it started is left. One board's image has no BUILD_ID. |

`fixture.py` makes the CLEAN runs they start from. `synth-usbmon.py` makes the captures.

`mutate.py` grades each change twice: on the relations alone, and with the replay. It lists apart, not as failures:

- on the relations alone, what only the replay fixes: `dev` and `ramp_bits`, how to read the capture; `events`, how many it holds; and the OUT `urbs`, in how many URBs the playback's packets went;
- probe 0 moved inside its window;
- a transition before or after the phases made one second later, its `at` and `time` both.

`desk.py` is the scripted bench. Its answers were recorded on the real one, their IDs replaced.

## Files

| File | Role |
|---|---|
| `usbiso-ramp.c` | the reader: usbmon to `sec.jsonl`, `slips.jsonl` and the evidence |
| `grade.py` | the grader |
| `EVIDENCE.md` | the evidence's records and keys |
| `synth-usbmon.py` | synthetic captures with known defects |
| `run-ab.py` | the run: its checks, its first anomaly, its journal and what it saves |
| `board.sh` | the board side, on the bridge and on the partner |
| `host-load.sh` | the host's half of the load |
| `aecp-ctl.py` | one AECP or ACMP operation from the host |
| `bench.env.example` | the bench file's keys |
| `test/` | the desk tests |
