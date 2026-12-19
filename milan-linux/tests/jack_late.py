#!/usr/bin/env python3

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

"""The SK-AM62B-P1's headphone jack across a restart, its codec there before milan-mediad or after it
(run-netns-jack-late.sh).

set:   ADD_AUDIO_MAPPINGS on bridge B's STREAM_PORT_INPUT 3, stream 0 channel 2 into Jack Out L (cluster 8) and
       stream 1 channel 5 into Jack Out R (cluster 9), read back (as jack.py 2).
grade: after B's milan-ctrld and milan-mediad were killed and started again, the codec there from the start or
       registering after the streams:
       1. GET_AUDIO_MAP of port 3 still holds the two rows: the map survived the restart;
       2. the codec records, and each row sounds within 0.5 s of its stream's first PDU at B, or of the codec's
          first frame when the stream came first, and both rows within 0.5 s of the later one's: the restored map
          plays at once, with no controller. After the restart each of B's inputs probes after a random delay of
          its own, 0 to 1 s (Milan v1.2 5.5.3.5.10), and the codec, there from the start, records from the first
          input listening, one of the four, so a row's stream may start up to a second after the codec's first
          frame: where, from how many PDUs fewer than the first input's it has taken (stream_starts);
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
PDU_FRAMES = 6                          # milan-mediad's frames a PDU: class A at 48 kHz, 8000 PDUs a second


def stream_starts(milan_dp: str, dp: str, md: str) -> tuple[list[int] | None, str]:
    """With the codec there from the start: the codec's frame at which each of jack.ROWS' streams brought B its
    first PDU. The codec records from the first of B's inputs listening, so a stream started as many frames after
    the codec's first as it has taken PDUs fewer than the earliest input, times their frames: one report of
    milan-mediad's, all its inputs' counters at once (however old the report, the differences hold). None unless
    the block reads and each input's PDUs came on unbroken (no sequence gap, interruption or restart), the rows'
    streams with some: then the counts place them."""
    try:
        run = subprocess.run([milan_dp, dp, md], capture_output=True, text=True, timeout=10)
        v = dict(x.split("=", 1) for x in run.stdout.splitlines() if "=" in x)
        inputs = [f"listener{k or ''}" for k in range(int(v["n_listeners"]))]
        pdus = [int(v[f"{p}_frames_rx"]) for p in inputs]
        breaks = [int(v[f"{p}_seq_mismatch"]) + int(v[f"{p}_stream_interrupted"]) + int(v[f"{p}_media_restarts"])
                  for p in inputs]
    except (OSError, subprocess.TimeoutExpired, KeyError, ValueError) as e:
        return None, f"milan-mediad's block unread: {e!r}"
    seen = f"PDUs taken {pdus}, sequence gaps + interruptions + restarts {breaks}"
    if run.returncode != 0 or any(breaks) or any(pdus[s] == 0 for s, *_ in jack.ROWS):
        return None, f"exit {run.returncode}, {seen}"
    return [(max(pdus) - pdus[s]) * PDU_FRAMES for s, *_ in jack.ROWS], seen


def controller(b_mac: str):
    mac = bytes.fromhex(b_mac.replace(":", ""))
    wire = peer.Wire("veth0", mac)
    wire.control_only()
    return wire, aecp.Controller(wire, mac, peer.mac_int(mac[:3] + b"\xff\xfe" + mac[3:]), (peer.CONTROLLER,))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("set", "grade"))
    ap.add_argument("--b-mac", required=True)
    for k in ("--wav", "--log", "--mediad-b", "--ppm", "--latency-us", "--milan-dp", "--dp", "--md",
              "--appear-ms"):
        ap.add_argument(k)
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
        g.check("1 the jack's two rows of STREAM_PORT_INPUT 3 after the restart: the map survived it",
                rows is not None and all(r in rows for r in jack.ROWS), str(rows))
    finally:
        ctl.stop = wire.stop = True

    t0 = time.monotonic()
    while jack.frames_of(a.wav) == 0 and time.monotonic() - t0 < APPEAR_S:
        time.sleep(0.1)
    g.check("2 the codec records", jack.frames_of(a.wav) > 0, f"{jack.frames_of(a.wav)} frames after "
            f"{time.monotonic() - t0:.1f} s")
    time.sleep(SETTLE_S)

    lines = jack.jack_lines(a.log)
    # the codec after the streams (run-netns-jack-late.sh has seen B's four inputs lock while it was absent): each
    # row's stream there before the codec's first frame
    starts, seen = (([0] * len(jack.ROWS), f"the codec appeared {a.appear_ms} ms after milan-mediad, the streams "
                     "before it") if int(a.appear_ms) > 0 else stream_starts(a.milan_dp, a.dp, a.md))
    os.kill(int(a.mediad_b), signal.SIGTERM)
    for _ in range(100):
        try:
            os.kill(int(a.mediad_b), 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    left, right = jack.load(a.wav)
    n = len(left)
    sounds = [next((i for i in range(n) if ch[i]), n) for ch in (left, right)]
    both = next((i for i in range(n) if left[i] and right[i]), n)
    g.check("2 the restored map plays at once: each row sounds within 0.5 s of its stream's first PDU at B (of "
            "the codec's first frame when the stream came first), and both rows within 0.5 s of the later stream's",
            starts is not None and all(s < n for s in sounds)
            and all(s - start < jack.RATE // 2 for s, start in zip(sounds, starts))
            and both - max(starts) < jack.RATE // 2,
            f"L (stream 0) from frame {sounds[0]}, R (stream 1) from {sounds[1]}, both from {both}; their streams "
            f"from {starts} of {n} ({seen})")
    jack.graded(g, left, right, both + jack.TRANSIENT, n, float(a.ppm), lines, a.log, a.latency_us)
    print(f"jack-late: {'FAIL (%d failed)' % g.failed if g.failed else 'PASS'}")
    return 1 if g.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
