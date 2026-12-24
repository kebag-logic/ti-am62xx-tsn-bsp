# USB audio A/B on the board

`usb-audio-ab.sh` grades how cleanly the bridge delivers USB audio IN under load. It runs one image at a time.

Run it on two images with the same bench, ladder and load. The verdict is the A/B between the two runs.

## The bench

- **The bridge:** a PocketBeagle 2 on this BSP's image, the board under test. The host reaches it only over its USB network link.
- **The partner:** a second board on this BSP's image, wired to the bridge's eth0. Its `milan-mediad -S 0` sends the test stream.
- **The host:** Linux with usbmon, ALSA's `arecord` and `aplay`, iperf3, Python 3 and passwordless `sudo` for the capture and AECP.

Copy `bench.env.example`, fill in the bench's values and pass it as `BENCH`. Both boards are reached by the ssh host names it gives, as root.

## Building

On the host:

```sh
mkdir -p build
cc -O2 -Wall -Wextra -o build/usbiso-ramp usbiso-ramp.c
aarch64-linux-gnu-gcc -O2 -Wall -Wextra -static -o build/fifo-burst-arm64 fifo-burst.c
```

The script stages `fifo-burst-arm64` to the bridge for each run and removes it at the end.

## Running

```sh
BENCH=my-bench.env ./usb-audio-ab.sh before
BENCH=my-bench.env ./usb-audio-ab.sh after
```

The receipts are in `out/LABEL`. Each step's verdict is in `out/LABEL/run.log`, and in `STATUS_FILE` when one is set.

| Variable | Default | Meaning |
|---|---|---|
| `LADDER` | `0:900 0.3:240 0.6:240 1.0:600` | burst in ms : step length in s |
| `TALT_N` | `60` | playback opens and closes, one every 10 s |
| `QUIET` | `1.0:240` | the last step: the burst and the load without usb0's traffic |
| `NCM_MBPS` | `40` | iperf3 TCP rate each way over usb0, inside its 50 Mbit/s cap |
| `RELAY_MBPS` | `5` | iperf3 UDP rate from the host through the bridge's relay to the partner |
| `OUT` | `out` here | where each run's `LABEL` directory goes |

Each board and host change is appended to `CHANGE_LOG` before it is made. Every exit restores both boards. The run log then says `restored` or `RESTORE MISMATCH`.

## Steps

0. **Host link.** With `HOST_LL` set, the host's address on the link is put back if a bridge boot dropped it. NetworkManager then leaves that interface alone.
1. **Found state.** The script records both boards' daemons, the bridge's gadget, threads and `local.env` hash, and its input formats. It refuses to start on an unexpected state.
2. **Source.** The bridge's stack restarts in direct-link mode, without SRP. The partner's `milan-mediad` restarts with `-S 0`, and the bridge's input is bound to it.
3. **Capture.** `usbiso-ramp` reads the bridge's IN endpoint from usbmon, packet by packet. The host holds capture and playback open. A 20 s window without load must grade CLEAN.
4. **Load.** The load starts and runs through steps 5 to 7.
5. **Ladder.** Each step runs `fifo-burst` on the bridge's CPU 1 at SCHED_FIFO 65. It spins once a second, holding the USB interrupt threads off their CPU.
6. **Playback opens and closes.** `TALT_N` times, playback opens for 5 s and closes for 5 s. Empty packets and slips are counted around each open and each close.
7. **Quiet step.** The host's iperf3 clients stop; the rest of the load and the burst stay. It separates usb0's traffic from the rest.
8. **End.** The load and capture stop. Both boards are restored and compared with their found state.

### Details of the source

- The bridge restarts with `AVB_ENV=<copy> /etc/init.d/S95avb restart`, the copy with `AVB_SRP_DOMAIN=none`. Only S95avb brings the loops back; the USB gadget is not touched.
- The partner's `milan-mediad` stops as `milan-bridge.sh halt` stops it: TERM, 3 s, then `kill -9`. Its TERM shutdown can hang.
- In the partner's stream, frame n, channel c carries n · 8 + c. That is `usbiso-ramp --ramp-bits 3`.
- The bridge's input gets SET_STREAM_FORMAT and a read back before each ACMP bind. It tries up to 3 times, until its listener locks.

### Stop rules

Checked every 10 s:

- A gap on the wire: the bridge's `listener<N>_seq_mismatch`, `stream_interrupted` or `media_unlocked` rises.
- `usbiso-ramp` or `arecord` ends.
- The bridge's counter login ends.

## Grading

`grade.py step` grades one window. It is CLEAN only with all of these:

- 0 empty IN packets, 0 slips, 0 silent runs and 0 off-ramp frames.
- `playout_underruns` +0.
- At least one ramp frame checked, and no usbmon drops.

Each step also reports the wire counters, `usb_in_missed`, the host's iso errors and the largest completion gap.

A slip is HOST within 150 ms after a host error, a start-frame gap, an empty host ring or a completion gap over 4 ms.

Any other slip is the bridge's, and so is an empty packet the host did not flag.

`grade.py talt` counts each open from −0.2 to +1.0 s and each close from −1.0 to +0.5 s. `grade.py wire` fails on a gap on the wire.

## The load

| Item | What runs |
|---|---|
| CPU | four SCHED_OTHER spinners in the bulk cgroup, not pinned, and `stress-ng --cpu 1 --taskset 0` |
| Journal and storage | `logger` 10 lines a second, and a 4 KiB fsync'd write in `/data` each second |
| ssh | a login every 10 s; the counter reader is one long session |
| usb0 | iperf3 `--bidir` TCP at `NCM_MBPS` each way, host to the bridge |
| The relay | iperf3 UDP at `RELAY_MBPS`, 1200-byte datagrams, host to a temporary `iperf3 -s` on the partner |
| AECP | GET_STREAM_FORMAT and GET_COUNTERS every 2 s |

The spinners stay off CPUs 1 to 3 on purpose: a SCHED_OTHER task there gets 50 ms a second from the fair server, even over the media loops.

Pinned, they interrupt the bridge's input and silence 50 ms of USB IN once a second, on any image. That load grades the media loops, not the USB path.

On a PocketBeagle 2 under this load, CPU 0 holds usb0 to about 25 Mbit/s to the bridge and 18 Mbit/s from it, below its cap.

## Desk test

`test/ramp-bits.sh` needs no board. It makes synthetic usbmon captures with `synth-usbmon.py`, one per known defect, and checks what `usbiso-ramp` reports for each.

It checks each scenario at both ramp layouts (`--ramp-bits` 5 and 3), and that a step-8 capture read as step 32 is off-ramp.

## Files

| File | What it is |
|---|---|
| `usb-audio-ab.sh` | the run, steps 0 to 8 |
| `bench.env.example` | the bench's values |
| `bridge-load.sh` | the bridge's side: `load SECONDS` and `diag` |
| `grade.py` | `step`, `talt` and `wire` grading of a run directory |
| `usbiso-ramp.c` | the host's usbmon reader of the IN endpoint |
| `hostjitter.py` | a host stall detector, run beside the capture |
| `aecp-ctl.py` | GET and SET_STREAM_FORMAT, GET_COUNTERS, and ACMP bind, unbind and state |
| `fifo-burst.c` | the SCHED_FIFO burst on the bridge |
| `synth-usbmon.py`, `test/ramp-bits.sh` | the desk test |
