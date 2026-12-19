#!/usr/bin/env python3

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

"""The SK-AM62B-P1's headphone jack across a restart, its codec there before milan-mediad or after it
(run-netns-jack-late.sh).

set:   ADD_AUDIO_MAPPINGS on bridge B's STREAM_PORT_INPUT 0, stream 0 channel 2 into Jack Out L (cluster 32) and
       stream 1 channel 5 into Jack Out R (cluster 33), read back (as jack.py 2).
grade: after B's milan-ctrld and milan-mediad were killed and started again, the codec there from the start or
       registering after the streams:
       1. GET_AUDIO_MAP of port 0 still holds the two rows: the map survived the restart;
       2. the codec records, and each row sounds (its channel's ramp running) within 0.5 s of its stream's first
          PDU at B, or of the codec's first frame when the codec came after the streams, and both within 0.5 s of the
          later one's: the restored map plays at once, with no controller. After the restart each of B's inputs
          probes after a random delay of its own, 0 to 1 s (Milan v1.2 5.5.3.5.10), and the codec, there from the
          start, records from the first input listening, one of the four, so a row's stream may start up to a
          second after the codec's first frame: where, from the stream's PDUs and the codec's frames, each counted
          at a time on one clock (stream_starts);
       3. as jack.py 3 from there: R - L = 11 and L climbing 32 a frame on every frame, the crystal's drift
          absorbed, the servo locked, no jump, the latency measured after the placement.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import aecp  # noqa: E402
import jack  # noqa: E402
import peer  # noqa: E402

APPEAR_S = 40                           # the longest the codec may take to record, after the start
SETTLE_S = 25                           # as jack.py: the servo's lock and the measured stretch
PDU_NS = 125_000                        # class A: a PDU each 125 us, 6 frames at 48 kHz
FRAMES_RX = 11                          # Milan FRAMES_RX (media.h): every PDU of the stream, taken or not
RAMP_RUN = 480                          # frames of a channel's ramp climbing 31 to 33 a frame: it sounds (10 ms)


def stream_starts(milan_dp: str, dp: str, md: str, wav: str) -> tuple[list[int] | None, str]:
    """With the codec there from the start: the codec's frame at which each of jack.ROWS' streams brought B its
    first PDU, below 0 when before the codec's first frame: a row that sounds 0.5 s after its stream came is late,
    whatever kept it (the map or the codec's start). B's milan-mediad runs with AVB_DIAGNOSTICS=1, so its block
    holds each input's FRAMES_RX with the CLOCK_MONOTONIC time it was counted at (COUNTER_SAMPLE): the stream's
    first PDU came that many PDUs before. The codec's frames, counted on the same clock around the read, place that
    time on its timeline. None unless milan-dp reads the block and each row's input has its sample, some PDUs, one
    binding, one lock and no unlock, and no sequence gap, interruption or restart so far (a relock or a rebind
    counts its stream again from there)."""
    try:
        t = time.monotonic_ns()
        w = jack.frames_of(wav)
        run = subprocess.run([milan_dp, dp, md], capture_output=True, text=True, timeout=10)
        t, w = (t + time.monotonic_ns()) // 2, (w + jack.frames_of(wav)) // 2
        v = dict(x.split("=", 1) for x in run.stdout.splitlines() if "=" in x and " " not in x)
        samples = {int(f[2]): (int(f[9]), int(f[10]), int(f[7]), int(f[8]), int(f[6])) for f in
                   (x.split() for x in run.stdout.splitlines() if x.startswith("COUNTER_SAMPLE in "))}
        rows = [s for s, *_ in jack.ROWS]
        got = [samples[s] for s in rows]
        breaks = [sum(int(v[f"listener{s or ''}_{k}"]) for k in ("seq_mismatch", "stream_interrupted",
                                                                  "media_restarts", "media_unlocked")) for s in rows]
        locks = [int(v[f"listener{s or ''}_media_locked"]) for s in rows]
    except (OSError, subprocess.TimeoutExpired, KeyError, ValueError, IndexError, TypeError) as e:
        return None, f"milan-mediad's block unread: {e!r}"
    seen = (f"rows' inputs' PDUs {[g[1] for g in got]} counted at {[g[0] for g in got]} ns, codec frame {w} at {t} "
            f"ns, bindings {[g[4] for g in got]}, locks {locks}, sequence gaps + interruptions + restarts + unlocks "
            f"{breaks}")
    if run.returncode != 0 or any(breaks) or locks != [1] * len(rows) or any(
            n == 0 or k != FRAMES_RX or not valid >> FRAMES_RX & 1 or binds != 1 for _, n, valid, k, binds in got):
        return None, f"exit {run.returncode}, {seen}"
    return [w - (t - (at - (n - 1) * PDU_NS)) * jack.RATE // 1_000_000_000 for at, n, _, _, _ in got], seen


def sounding(*chs) -> int:
    """The first frame from which the channels' ramps all run: RAMP_RUN frames, none silent, each 31 to 33 above
    the last (as jack.graded's steps). Not a stray sample before it."""
    run = 0
    for i in range(1, len(chs[0])):
        run = run + 1 if all(ch[i - 1] and 31 <= (ch[i] - ch[i - 1]) & 0xFFFFFFFF <= 33 for ch in chs) else 0
        if run == RAMP_RUN:
            return i - RAMP_RUN
    return len(chs[0])


def controller(b_mac: str):
    mac = bytes.fromhex(b_mac.replace(":", ""))
    wire = peer.Wire("veth0", mac)
    wire.control_only()
    return wire, aecp.Controller(wire, mac, peer.mac_int(mac[:3] + b"\xff\xfe" + mac[3:]), (peer.CONTROLLER,))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("set", "grade"))
    ap.add_argument("--b-mac", required=True)
    for k in ("--wav", "--log", "--mediad-b", "--ppm", "--latency-us", "--milan-dp", "--dp", "--md"):
        ap.add_argument(k)
    ap.add_argument("--appear-ms", default="0")
    a = ap.parse_args()
    g = peer.Grader()
    wire, ctl = controller(a.b_mac)
    try:
        if a.mode == "set":
            st = aecp.map_edit(ctl, aecp.ADD_AUDIO_MAPPINGS, aecp.D_STREAM_PORT_INPUT, jack.JACK_PORT, jack.ROWS)
            rows = jack.port_map(ctl, jack.JACK_PORT)
            g.check("set: ADD_AUDIO_MAPPINGS of stream 0 channel 2 into Jack Out L and stream 1 channel 5 into "
                    "Jack Out R: SUCCESS, and read back", st == aecp.SUCCESS and rows is not None
                    and all(r in rows for r in jack.ROWS), f"{st} {rows}")
            print(f"jack-late set: {'FAIL' if g.failed else 'PASS'}")
            return 1 if g.failed else 0
        rows = jack.port_map(ctl, jack.JACK_PORT)
        g.check("1 the jack's two rows of STREAM_PORT_INPUT 0 after the restart: the map survived it",
                rows is not None and all(r in rows for r in jack.ROWS), str(rows))
    finally:
        ctl.stop = wire.stop = True

    t0 = time.monotonic()
    while jack.frames_of(a.wav) == 0 and time.monotonic() - t0 < APPEAR_S:
        time.sleep(0.1)
    g.check("2 the codec records", jack.frames_of(a.wav) > 0, f"{jack.frames_of(a.wav)} frames after "
            f"{time.monotonic() - t0:.1f} s")
    # where the rows' streams started, read now (B's four inputs have locked): the codec after the streams
    # (run-netns-jack-late.sh has seen the inputs lock while it was absent) has each there before its first frame
    starts, seen = (([0] * len(jack.ROWS), f"the codec appeared {a.appear_ms} ms after milan-mediad, the streams "
                     "before it") if int(a.appear_ms) > 0 else stream_starts(a.milan_dp, a.dp, a.md, a.wav))
    time.sleep(SETTLE_S)

    lines = jack.jack_lines(a.log)
    os.kill(int(a.mediad_b), signal.SIGTERM)
    for _ in range(100):
        try:
            os.kill(int(a.mediad_b), 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    left, right = jack.load(a.wav)
    n = len(left)
    sounds = [sounding(ch) for ch in (left, right)]
    together = sounding(left, right)
    both = next((i for i in range(n) if left[i] and right[i]), n)
    g.check("2 the restored map plays at once: each row sounds within 0.5 s of its stream's first PDU at B (of "
            "the codec's first frame when it came after them), and both rows together within 0.5 s of the later "
            "stream's", starts is not None and together < n
            and all(s - start < jack.RATE // 2 for s, start in zip(sounds, starts))
            and together - max(starts) < jack.RATE // 2,
            f"L (stream 0) sounds from frame {sounds[0]}, R (stream 1) from {sounds[1]}, both together from "
            f"{together}; their streams from {starts} of {n} ({seen})")
    jack.graded(g, left, right, both + jack.TRANSIENT, n, float(a.ppm), lines, a.log, a.latency_us)
    print(f"jack-late: {'FAIL (%d failed)' % g.failed if g.failed else 'PASS'}")
    return 1 if g.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
