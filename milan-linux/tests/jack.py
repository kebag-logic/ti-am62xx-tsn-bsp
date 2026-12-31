#!/usr/bin/env python3

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

"""The SK-AM62B-P1's headphone jack, graded on a running bridge (run-netns-jack.sh).

Bridge B runs the SK model, whose one STREAM_PORT_INPUT has the jack's two
AUDIO_CLUSTERs, "Jack Out L" and "Jack Out R", after the 32 of its run
(clusters 32 and 33 of the port), and milan-mediad -j sim:PPM+US:WAV: a
simulated codec whose crystal runs PPM off gPTP and whose path holds US
microseconds past its buffer, recording what the rate converter gives it.
Bridge A sends the counting ramp of a simulated USB host, USB channel c of
frame n carrying n * 32 + c, as four 8-channel streams bound to B's inputs.

1. The model's default map leaves the jack unmapped: GET_AUDIO_MAP of port 0
   names no cluster past 31, and the jack plays silence.
2. ADD_AUDIO_MAPPINGS on port 0 (IEEE 1722.1-2021 7.4.45, Milan v1.2 5.4.2.26):
   stream 0 channel 2 into cluster 32 (Jack Out L), stream 1 channel 5 into
   cluster 33 (Jack Out R): any input's stream may feed the port's clusters
   (7.2.19, 5.3.10.1). Cluster 36 is past the port's 36 clusters (34 and 35
   are the loopback's): BAD_ARGUMENTS; the model has no STREAM_PORT_INPUT 1:
   NO_SUCH_DESCRIPTOR.
3. The jack plays the two channels from the next PDU on: R - L stays 11
   (USB channel 13 - USB channel 2), and L climbs by 32 a frame, never a frame
   skipped or played twice; over the last seconds, the codec's frames carry
   the media clock's at 1 / (1 + PPM) each, and the playout's servo has
   settled the converter's pitch on 1e6 / (1 + PPM): the crystal's drift
   absorbed, none of it lost or repeated. The codec path's fixed latency is
   not a presentation error, not a jump: the jack's playout keeps its first
   placement, and milan-mediad logs the latency it measured after it and the
   frames it skipped for it. latency_limits() says which measurements pass.
4. REMOVE_AUDIO_MAPPINGS: the jack is silent again.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import signal
import struct
import sys
import time
from array import array
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import aecp  # noqa: E402
import peer  # noqa: E402

RATE = 48000
JACK_PORT = 0                           # the one STREAM_PORT_INPUT
RUN = 32                                # the port's clusters before the jack's: its USB channels
ROWS = [(0, 2, RUN + 0, 0), (1, 5, RUN + 1, 0)]
L_USB, R_USB = 0 * 8 + 2, 1 * 8 + 5     # the USB channels of the rows' stream channels
CONVERTER_FRAMES = 16                   # what the jack's rate converter holds (src/asrc.h, ASRC_TAPS / 2)
LATENCY = "jack latency "                # milan-mediad's line on a measurement (jack_latency_report)
LATENCY_LINE = LATENCY + r"(-?\d+) us measured after placement \d+ \(\d+ since the last line\), (\d+) frames skipped$"
QUEUE_US = 8000                         # the jack's queue: milan-mediad -q, as both scripts start it
SETTLE_S = 25                           # the servo's lock (about 10 s) and the measured stretch
MEASURE_S = 8                           # the last seconds the drift is measured over
REPORT_S = 15                           # milan-mediad reports a jack that plays every 10 s
MAX_STEP = 1.001                        # the rate converter's limit: input frames for an output frame
QUEUED = RATE // 50                     # more than the player's queue (8 ms) and what the converter holds
TRANSIENT = 64                          # frames of the converter's start (ASRC_TAPS and more)


def frames_of(wav: str) -> int:
    """Frames the codec has recorded by now: its file, 44 octets of header then 2 x 4 octets a frame."""
    try:
        return max(0, (os.path.getsize(wav) - 44) // 8)
    except OSError:
        return 0


def load(wav: str) -> tuple[array, array]:
    data = Path(wav).read_bytes()
    channels, bits = struct.unpack_from("<H", data, 22)[0], struct.unpack_from("<H", data, 34)[0]
    if (channels, bits) != (2, 32):
        raise ValueError(f"{wav}: {channels} channels of {bits} bits, not 2 of 32")
    s = array("i", data[44:44 + (len(data) - 44) // 8 * 8])
    if sys.byteorder == "big":
        s.byteswap()
    return s[0::2], s[1::2]


def port_map(ctl, port: int) -> list | None:
    """GET_AUDIO_MAP of every page of a STREAM_PORT_INPUT's map (IEEE 1722.1-2021 7.4.44): its mappings, None
    unless each page answers SUCCESS."""
    rows, page, pages = [], 0, 1
    while page < pages:
        r, _ = ctl.command(aecp.GET_AUDIO_MAP, struct.pack(">HHHH", aecp.D_STREAM_PORT_INPUT, port, page, 0))
        if r is None or r["status"] != aecp.SUCCESS:
            return None
        p = r["payload"]
        pages = aecp.u16(p, 6)
        rows += [struct.unpack_from(">HHHH", p, 12 + 8 * k) for k in range(aecp.u16(p, 8))]
        page += 1
    return rows


REPORT = re.compile(r"jack (?:active|idle)(?:, locked)? \| frames (\d+) placements \d+ jumps (\d+) underruns (\d+) ")


def jack_lines(log: str) -> list:
    """What milan-mediad's log says of the jack's playout, from the first report of the running player on."""
    lines = [x for x in log.splitlines() if re.search(r"\bjack (active|idle)\b", x)]
    return lines[next((i for i, x in enumerate(lines) if "jack active" in x), len(lines)):]


def read(log_path: str) -> str:
    return Path(log_path).read_text(errors="replace")


def counted(log: str) -> int:
    """The frames in the last report of the jack's playout, 0 without one."""
    lines = jack_lines(log)
    m = REPORT.search(lines[-1]) if lines else None
    return int(m.group(1)) if m else 0


def frames_to_count(end: int) -> int:
    """The count from which on a report has seen the codec's frames before `end`. The player counts what goes into the
    rate converter, the recording what comes out: at most MAX_STEP in for each one out. A frame counts when it is
    queued, before it is played."""
    return math.ceil(end * MAX_STEP) + QUEUED


def stopped(pid: int) -> bool:
    """Whether the process has ended: gone, or not yet collected by its script."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] == "Z"
    except (FileNotFoundError, ProcessLookupError):
        return True


def stop_and_read(g, pid: int, log_path: str, end: int) -> tuple[str, str]:
    """Stops milan-mediad, and gives its log of this moment and the finished one. The recording is graded up to frame
    `end`, which is past. A new report can repeat old counts, and none is sure to come as the daemon stops: so the
    jack plays on until a report has counted all of that. How the daemon ended, its script checks (exit 0)."""
    early = read(log_path)
    want = max(frames_to_count(end), counted(early) + 1)
    wait_for(lambda: stopped(pid) or counted(read(log_path)) >= want, REPORT_S)
    ran, count = not stopped(pid), counted(read(log_path))
    if ran:
        os.kill(pid, signal.SIGTERM)
        wait_for(lambda: stopped(pid), 10)
    g.check("3 the jack's reports count all that is graded, then milan-mediad stopped when it was asked to",
            count >= want and ran and stopped(pid), f"{count} frames counted, {want} wanted within {REPORT_S} s; "
            f"{'stopped before' if not ran else 'stopped' if stopped(pid) else 'still running'}")
    return early, read(log_path)


def wait_for(done, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        time.sleep(0.1)


def unchanged(lines: list, end: int) -> tuple[bool, bool, str]:
    """Whether the jumps, and the underruns, stayed as in the first report. Every report counts. Two are the least,
    the frames go up and never back, and the last one has counted what is graded, the codec's frames before `end`."""
    found = [REPORT.search(x) for x in lines]
    if len(found) < 2 or not all(found):
        return False, False, f"{len(found)} reports, {sum(m is None for m in found)} not understood"
    frames, jumps, underruns = zip(*([int(n) for n in m.groups()] for m in found))
    want = frames_to_count(end)
    whole = frames[0] < frames[-1] >= want and list(frames) == sorted(frames)
    return (whole and len(set(jumps)) == 1, whole and len(set(underruns)) == 1,
            f"in {len(lines)} reports: frames {frames[0]} to {frames[-1]}, {want} wanted, jumps "
            f"{sorted(set(jumps))}, underruns {sorted(set(underruns))}" + ("" if whole else "; not one whole run"))


def latency_limits(path_us: int) -> tuple[int, int]:
    """The acceptance limits of a measurement after a placement, in us, for a codec path of path_us.

    The least: the simulated codec counts the path in whole frames, and the converter adds the frames it holds. The
    playout places on the next whole frame, which takes one off. One more is allowed for rounding, to be safe.
    The most: the compensation budget. The time the codec took to start is a real lateness, in the measurement, and
    the playout makes up half its queue of it at most (src/playout.c). A measurement can be larger, but the frames
    then stay late. How long a start takes is the host's, so this limit is wide: tests/test_playout_latency.c has
    the exact value, on a fake clock."""
    frames = path_us * RATE // 1_000_000 + CONVERTER_FRAMES
    return (frames - 2) * 1_000_000 // RATE, QUEUE_US // 2


def latency_faults(log: str, path_us: int) -> list[str]:
    """What is wrong with the measurements in the finished log: a line that is not whole, a measurement outside
    latency_limits(), or a number of frames skipped that it cannot have."""
    least, most = latency_limits(path_us)
    faults = []
    for line in (x for x in log.splitlines() if LATENCY in x):
        m = re.search(LATENCY_LINE, line)
        if not m:
            faults.append(f"not understood: {line}")
            continue
        us, skipped = int(m.group(1)), int(m.group(2))
        # the log cuts the measurement to whole us: it was up to 999 ns more
        fewest, highest = us * 1000 * RATE // 1_000_000_000, (us * 1000 + 999) * RATE // 1_000_000_000
        if not least <= us <= most:
            faults.append(f"{us} us")
        elif not fewest <= skipped <= highest:
            faults.append(f"{us} us with {skipped} frames skipped")
    return faults


def graded(g, left: array, right: array, lo: int, hi: int, ppm: float, early: str, log: str,
           latency_us: str) -> None:
    """Section 3's checks on the codec's recording, frames lo..hi-1 with the two rows mapped: the channels each
    in its place, every frame, the crystal's drift absorbed, the servo locked, the placement kept, the codec
    never dry and the latency the playout measured after the placement. The servo's pitch and the latency
    must be in `early`, milan-mediad's log when the recording ended; the counts are the finished log's."""
    diff = [right[i] - left[i] for i in range(lo, hi)]
    bad_diff = [i for i, d in enumerate(diff) if abs(d - (R_USB - L_USB)) > 1]
    g.check(f"3 R - L = {R_USB - L_USB} on every frame (each its own stream's channel)",
            hi - lo > 10 * RATE and not bad_diff,
            f"{hi - lo} frames, {len(bad_diff)} off" + (f", first at {lo + bad_diff[0]}: {diff[bad_diff[0]]}"
                                                         if bad_diff else ""))
    steps = [(left[i + 1] - left[i]) & 0xFFFFFFFF for i in range(lo, hi - 1)]
    bad_steps = [i for i, s in enumerate(steps) if not 31 <= s <= 33]
    g.check("3 L climbs 32 a frame: no frame skipped or repeated, no glitch", not bad_steps,
            f"{len(bad_steps)} off" + (f", first at {lo + bad_steps[0]}: {steps[bad_steps[0]]}" if bad_steps
                                       else ""))
    s0 = hi - MEASURE_S * RATE
    # a recording too short to measure (a jack that never played on) fails the check, not the grader
    ratio = ((left[hi - 1] - left[s0]) & 0xFFFFFFFF) / (hi - 1 - s0) / 32.0 if s0 >= lo else 0.0
    measured = (1.0 / ratio - 1.0) * 1e6 if ratio else float("nan")
    g.check(f"3 the codec, {ppm:+g} ppm off gPTP, takes the media clock's frames at 1 / (1 + PPM) each, "
            f"over the last {MEASURE_S} s", abs(measured - ppm) < 5.0, f"{measured:+.2f} ppm")
    locked = [x for x in jack_lines(early) if "locked" in x]
    m = re.search(r"pitch (\d+)", locked[-1]) if locked else None
    want = 1e6 / (1.0 + ppm * 1e-6)
    # one sample of the servo's pitch, which wanders some tens of ppm on a loaded host: the slope above is the
    # measurement, this the servo's state, nearer the crystal's offset than no correction at all
    tolerance = max(40.0, abs(want - 1e6) / 2)
    g.check("3 the jack's servo locked, its pitch the crystal's offset", m is not None
            and abs(int(m.group(1)) - want) <= tolerance, f"{locked[-1] if locked else 'no locked report'}; "
            f"want {want:.0f} +- {tolerance:.0f}")
    no_jump, never_dry, counts = unchanged(jack_lines(log), hi)
    g.check("3 the jack's playout kept its placement: no jump since it first reported active",
            no_jump, counts)
    # a codec that ran dry for a few microframes leaves the rate within its limit, and the ramp has no step there
    g.check("3 the codec never ran dry: no underrun since the playout first reported active",
            never_dry, counts)
    least, most = latency_limits(int(latency_us))
    faults = latency_faults(log, int(latency_us))
    said = [x[x.index(LATENCY):] for x in log.splitlines() if LATENCY in x]
    g.check(f"3 the jack's playout logged the latency it measured after its placement, {least} to {most} us for a "
            f"path of {latency_us} us, and skipped its frames", LATENCY in early and not faults,
            f"wrong: {', '.join(faults)}" if faults else ", ".join(said) or f"no '{LATENCY.strip()}' line")


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("--b-mac", "--wav", "--log", "--mediad-b", "--ppm", "--latency-us"):
        ap.add_argument(k, required=True)
    a = ap.parse_args()
    ppm = float(a.ppm)
    g = peer.Grader()
    mac = bytes.fromhex(a.b_mac.replace(":", ""))
    wire = peer.Wire("veth0", mac)
    wire.control_only()
    ctl = aecp.Controller(wire, mac, peer.mac_int(mac[:3] + b"\xff\xfe" + mac[3:]), (peer.CONTROLLER,))
    try:
        rows = port_map(ctl, JACK_PORT)
        g.check("1 the default map of STREAM_PORT_INPUT 0: its run's 32 clusters, the jack's unmapped",
                rows is not None and sorted(r[2] for r in rows) == list(range(RUN)), str(rows))
        time.sleep(2)
        mark_add = frames_of(a.wav)
        g.check("1 the jack plays before any mapping (its playout runs with the inputs)", mark_add > RATE,
                f"{mark_add} frames")

        st = aecp.map_edit(ctl, aecp.ADD_AUDIO_MAPPINGS, aecp.D_STREAM_PORT_INPUT, JACK_PORT, [(0, 0, RUN + 4, 0)])
        g.check("2 ADD_AUDIO_MAPPINGS onto cluster 36 of port 0, past its 36 clusters: BAD_ARGUMENTS",
                st == aecp.BAD_ARGUMENTS, str(st))
        st = aecp.map_edit(ctl, aecp.ADD_AUDIO_MAPPINGS, aecp.D_STREAM_PORT_INPUT, 1, [(0, 0, 0, 0)])
        g.check("2 ADD_AUDIO_MAPPINGS on STREAM_PORT_INPUT 1, which the model has not: NO_SUCH_DESCRIPTOR",
                st == aecp.NO_SUCH_DESCRIPTOR, str(st))
        st = aecp.map_edit(ctl, aecp.ADD_AUDIO_MAPPINGS, aecp.D_STREAM_PORT_INPUT, JACK_PORT, ROWS)
        rows = port_map(ctl, JACK_PORT)
        g.check("2 ADD_AUDIO_MAPPINGS of stream 0 channel 2 into Jack Out L and stream 1 channel 5 into "
                "Jack Out R: SUCCESS, and read back", st == aecp.SUCCESS and rows is not None
                and all(r in rows for r in ROWS), f"{st} {rows}")

        time.sleep(SETTLE_S)
        mark_remove = frames_of(a.wav)
        st = aecp.map_edit(ctl, aecp.REMOVE_AUDIO_MAPPINGS, aecp.D_STREAM_PORT_INPUT, JACK_PORT, ROWS)
        g.check("4 REMOVE_AUDIO_MAPPINGS of the two rows: SUCCESS", st == aecp.SUCCESS, str(st))
        time.sleep(1.5)
        mark_silent = frames_of(a.wav)
        time.sleep(1.5)
    finally:
        ctl.stop = wire.stop = True

    # the codec's file is complete once milan-mediad has stopped. What it plays while the reports catch up is not judged
    n = frames_of(a.wav)
    early, log = stop_and_read(g, int(a.mediad_b), a.log, n)
    left, right = (channel[:n] for channel in load(a.wav))

    first = next((i for i in range(n) if left[i] or right[i]), n)
    g.check("1 the jack silent until the mapping: no sample before it", first >= mark_add,
            f"first sound at frame {first}, the mapping at {mark_add} or later")
    g.check("3 the jack sounds within 0.5 s of the mapping", first < mark_add + RATE // 2,
            f"frame {first} against {mark_add}")
    graded(g, left, right, first + TRANSIENT, min(mark_remove, n), ppm, early, log, a.latency_us)
    after = [i for i in range(min(mark_silent, n), n) if left[i] or right[i]]
    g.check("4 the jack silent again after REMOVE_AUDIO_MAPPINGS", mark_silent < n and not after,
            f"{n - mark_silent} frames from {mark_silent}, {len(after)} not silent")
    # the wrapper's verdict is the run's (run-netns-jack.sh): this is its part's
    print(f"jack.py: {'%d failed' % g.failed if g.failed else 'all passed'}")
    return 1 if g.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
