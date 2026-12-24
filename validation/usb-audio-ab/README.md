# USB audio A/B on the board

`usb-audio-ab.sh` grades how cleanly the bridge delivers USB audio IN under load. It runs one image at a time.

Run it on two images with the same bench, ladder and load. The verdict is the A/B between the two runs.

## The bench

- **The bridge:** a PocketBeagle 2 on this BSP's image, the board under test. The host reaches it only over its USB network link.
- **The partner:** a second board on this BSP's image, wired to the bridge's eth0. Its `milan-mediad -S 0` sends the test stream.
- **The host:** Linux with usbmon, a systemd user manager, ALSA's `arecord` and `aplay`, an iperf3 with `--timestamps`, Python 3 and `flock`.

The host needs passwordless `sudo` for `usbiso-ramp`, `aplay`, `arecord`, `chrt` and `aecp-ctl.py`. With `HOST_LL` set, it also needs it for `nmcli` and `ip`.

Both boards need `iperf3`, `stress-ng`, `start-stop-daemon`, `setsid`, `chrt` and `milan-dp`. The bridge needs the `bulk` cgroup.

Copy `bench.env.example` outside the tree, fill in the bench's values and pass it as `BENCH`. Both boards are reached as root by the ssh host names it gives.

A filled bench file, `out/` and every receipt hold the bench's serial, entity IDs and addresses. Keep them private: `.gitignore` leaves them out.

## Building

On the host:

```sh
mkdir -p build
cc -O2 -Wall -Wextra -o build/usbiso-ramp usbiso-ramp.c
aarch64-linux-gnu-gcc -O2 -Wall -Wextra -static -o build/fifo-burst-arm64 fifo-burst.c
```

The script stages `board.sh` and `fifo-burst-arm64` to the bridge for each run and removes them at the end.

## Running

```sh
BENCH=~/my-bench.env ./usb-audio-ab.sh before
BENCH=~/my-bench.env ./usb-audio-ab.sh after
```

The receipts are in `out/LABEL`. Each phase's verdict is in `out/LABEL/run.log`, and in `STATUS_FILE` when one is set.

A run directory holds one attempt. The script refuses a `LABEL` whose directory exists: retry with a new one.

| Variable | Default | Meaning |
|---|---|---|
| `LADDER` | `0:900 0.3:240 0.6:240 1.0:600` | burst in ms : step length in s |
| `TALT_N` | `60` | playback opens and closes, one every 10 s |
| `QUIET` | `1.0:240` | the last step: the burst and the load without usb0's traffic |
| `NCM_MBPS` | `40` | iperf3 TCP rate each way over usb0, inside its 50 Mbit/s cap |
| `RELAY_MBPS` | `5` | iperf3 UDP rate from the host through the bridge's relay to the partner |
| `OUT` | `out` here | where each run's `LABEL` directory goes |
| `CONTROLLER_ID` | random | the AECP controller's entity ID; by default a fresh locally administered one per run |

The load and every host unit stop on their own after the planned run time plus a margin.

To grade a finished run again: `grade.py run out/LABEL`.

## Changes and recovery

Each board and host change is appended to `CHANGE_LOG` before it is made. A change whose log line fails is not made.

Before the first change, the script writes the found state of both boards and the bridge's inputs. It also writes a journal and a recovery note, `RECOVERY`.

Each change's flag goes into the journal before the change, so an interrupted change is undone too.

Every exit runs the restore from the journal. TERM, INT and HUP lead to it; a second signal during the restore is ignored.

The restore then compares both boards with their found state:

- daemons and their arguments, threads with their priorities and CPUs, refused loops and `local.env`;
- the gadget's request count, iperf3, and no run directory left;
- the bridge's input formats and bindings, and no host unit of the run left.

It says `restored` and removes `RECOVERY`, or says `NOT RESTORED` with the difference, posts it and exits 1.

A guard unit, `usb-audio-ab-guard-RUN`, waits for the runner. If the runner dies before its restore, as on SIGKILL, the guard runs the restore.

After a host crash, follow `RECOVERY`: `BENCH=... ./usb-audio-ab.sh --restore LABEL` restores from that journal.

The bridge keeps bindings across a reboot, so restore even after one.

## Phases

Each phase is a named window in `phases.tsv`, from its start to the next one's. Together they cover the run from the control window to the end.

0. **Before any change.** A new run directory, the host's tools, no other run's units on the host. With `HOST_LL` set, the host's link-local is put back.
1. **Found state.** Both boards and the bridge's inputs are recorded. The script refuses a board with another run's directory, or an unexpected state.
2. **Source.** The bridge's stack restarts in direct-link mode, without SRP. The partner's `milan-mediad` restarts with `-S 0`, and the bridge's input is bound to it.
3. **Capture.** `usbiso-ramp` reads the bridge's IN endpoint from usbmon, packet by packet. The host holds capture and playback open.
4. **`control`.** 20 s without load. It must grade CLEAN.
5. **`load-start`.** The load starts and is checked: the bridge's workers, both iperf3 servers, traffic both ways on usb0 and through the relay.
6. **The ladder.** One phase per step, `B0`, `B0.3` and so on, each followed by `after-B0.3` while it is graded.
7. **`playback-stop`, `capture-only`, `talt`.** Playback closes. Then it opens for 5 s and closes `TALT_N` times.
8. **`quiet-change`, `quiet-B1.0`.** Playback opens again and the host's iperf3 clients stop; the rest of the load and the burst stay. This separates usb0's traffic from the rest.
9. **`end`.** The run is graded phase by phase. The load and capture stop, and both boards are restored and checked.

### The source

- The bridge restarts with `AVB_ENV=<copy> /etc/init.d/S95avb restart`, the copy with `AVB_SRP_DOMAIN=none`. Only S95avb brings the loops back; the USB gadget is not touched.
- The partner's `milan-mediad` stops as `milan-bridge.sh halt` stops it: TERM, 3 s, then `kill -9`. Its TERM shutdown can hang.
- In the partner's stream, frame n, channel c carries n · 8 + c. That is `usbiso-ramp --ramp-bits 3`.
- Before each bind, the bridge's input gets SET_STREAM_FORMAT and a read back.
- Up to 3 binds: the bind must succeed, GET_RX_STATE must name the partner's output 0, and the listener must lock.

### The burst

`fifo-burst` spins on the bridge's CPU 1 at SCHED_FIFO 65 once a second. Each step's phase starts before the first burst, and the step needs its full count of bursts.

On this BSP, the USB interrupt threads run at FIFO 68 and 67 and the playout at 69, all on CPU 1. The burst preempts none of them.

It holds off what runs below 65 on CPU 1, such as the gadget's network worker `u_ether` (FIFO 1) and softirq work. `found-bridge.txt` records the ordering of each run.

### Stop rules

Checked every 10 s:

- A gap on the wire: the bridge's `listener1_seq_mismatch`, `stream_interrupted` or `media_unlocked` rises, or its counters are not read.
- `usbiso-ramp` or `arecord` ends, or the bridge's counter login ends.
- The load is lost: a worker or an iperf3 server ends, or a stream logs under 1 Mbit/s for 25 s.

## Grading

`grade.py step` grades one window. Its verdict is one of three:

- **DEFECT:** an empty, odd or erroneous IN packet, a URB error, an iso error on the device's other endpoints, a slip, a silent run, an off-ramp frame or an underrun.
- **INCOMPLETE:** no defect, but the evidence does not cover the window: a capture second missing, under 99.9 % of 48 kHz's ramp frames, usbmon drops, counters not read.
- **CLEAN:** neither.

Every capture second that overlaps the window counts, and each event counts by its own time. A silent run still open at the end counts.

The bridge's counters must be read within 3 s before the window and within 3 s after it. The grader therefore waits for the evidence after the window has closed.

A slip is HOST when the host reported an error, a start-frame gap or a dry ring at its position, and no empty packet came before it there.

It is BRIDGE when the bridge's packets there were all received: an empty answer, or a jump inside full packets. With both, it is UNRESOLVED.

That attribution is the host's view only. An empty packet with status 0 is what the host controller received; why the bridge sent it is not seen.

`grade.py talt` grades the whole playback period as a window. It also needs `TALT_N` opens, each with exit status 0. Per-open and per-close counts are given beside it.

`grade.py run` grades each phase and the whole run. `grade.py wire` exits 1 on a gap on the wire and 2 when the counters were not read.

Receipts from before this harness name the bridge differently in their clock anchor line. `grade.py` accepts any one-word name there.

## The load

| Item | What runs |
|---|---|
| CPU | four SCHED_OTHER spinners in the bulk cgroup, not pinned, and `stress-ng --cpu 1 --taskset 0` |
| Journal and storage | `logger` 10 lines a second, and a 4 KiB fsync'd write to the run's file in `/data` each second |
| ssh | a login every 10 s; the counter reader is one long session |
| usb0 | iperf3 `--bidir` TCP at `NCM_MBPS` each way, host to the bridge |
| The relay | iperf3 UDP at `RELAY_MBPS`, 1200-byte datagrams, host to a temporary `iperf3 -s` on the partner |
| AECP | GET_STREAM_FORMAT and GET_COUNTERS every 2 s |

The spinners stay off CPUs 1 to 3 on purpose: a SCHED_OTHER task there gets 50 ms a second from the fair server, even over the media loops.

Pinned, they interrupt the bridge's input and silence 50 ms of USB IN once a second, on any image. That load grades the media loops, not the USB path.

On a PocketBeagle 2 under this load, CPU 0 holds usb0 to about 25 Mbit/s to the bridge and 18 Mbit/s from it, below its cap.

Each phase's line gives the rates.

`hostjitter.jsonl` is for reading beside a defect: no verdict uses it.

## Desk tests

None needs a board.

- `test/ramp-bits.sh` makes synthetic usbmon captures with `synth-usbmon.py`, one per known defect. It checks what `usbiso-ramp` reports for each, at both ramp layouts.
- `test/grade.sh` checks `grade.py` on synthetic runs. Each way a window could pass without being clean is a case that must grade DEFECT or INCOMPLETE.
- `test/restore.sh` runs `usb-audio-ab.sh` against fake boards. It sends TERM during the bind and during the restore, kills the runner, and fails the restore.

## Files

| File | What it is |
|---|---|
| `usb-audio-ab.sh` | the run, and `--restore` |
| `bench.env.example` | the bench's values |
| `board.sh` | the boards' side: state, staging, the stack, the load, the burst, the partner's `milan-mediad` |
| `grade.py` | `step`, `talt`, `run`, `wire` and `load` |
| `usbiso-ramp.c` | the host's usbmon reader of the IN endpoint |
| `hostjitter.py` | a host stall detector, run beside the capture |
| `aecp-ctl.py` | GET and SET_STREAM_FORMAT, GET_COUNTERS, and ACMP bind, unbind and state |
| `fifo-burst.c` | the SCHED_FIFO burst on the bridge |
| `synth-usbmon.py`, `test/` | the desk tests |
