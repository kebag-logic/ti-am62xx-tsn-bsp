#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""attribution.py: grade.py's slip attribution against its rule, every combination of the gap's evidence.

    attribution.py      exit 0: every case as stated

Over every zero/nonzero combination of silent_in_gap, empty_in_gap, host_pkts, host_flags and the capture
lost or whole around the gap, with steps that fit the host's packets, miss them or go back: a capture that
lost events never gives HOST or BRIDGE; silent or empty frames in the gap, no host packet, or a start-frame
step not known, never give HOST; any host evidence never gives BRIDGE; HOST needs 5 to 7 frames per host
packet. Then the named cases, the counterexamples of the earlier rounds among them.
"""
import itertools
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from grade import attribute  # noqa: E402


def slip(step, silent=0, empty=0, pkts=0, flags=0):
    return {"t": 1.0, "gap_from": 0.99, "step": step, "silent_in_gap": silent, "empty_in_gap": empty,
            "host_pkts": pkts, "host_flags": flags}


NAMED = [
    ("packets the host missed, their frames lost", slip(12, pkts=2), False, "HOST"),
    ("a start-frame gap of 2 microframes, 12 frames lost", slip(12, pkts=2, flags=4), False, "HOST"),
    ("frames lost inside the bridge, full packets", slip(12), False, "BRIDGE"),
    ("the bridge sent 2 empty packets, 12 frames lost", slip(12, empty=2), False, "BRIDGE"),
    ("frames silenced in place, nothing from the host", slip(55, silent=55), False, "BRIDGE"),
    ("a dry ring, no packet the host counted", slip(12, flags=8), False, "UNRESOLVED"),
    ("4 error packets, then silent packets received", slip(24, silent=24, pkts=4), False, "UNRESOLVED"),
    ("a 4800-frame silence, then a start-frame gap", slip(4812, silent=4800, pkts=2, flags=4), False, "UNRESOLVED"),
    ("a URB error inside a bridge silence", slip(4800, silent=4800, pkts=8, flags=2), False, "UNRESOLVED"),
    ("2 error packets, 48 frames lost", slip(48, pkts=2), False, "UNRESOLVED"),
    ("an empty packet beside the host's error", slip(12, empty=1, pkts=2), False, "UNRESOLVED"),
    ("the host's packets, the capture lost events around them", slip(12, pkts=2), True, "UNRESOLVED"),
    ("nothing from the host, the capture lost events around it", slip(12), True, "UNRESOLVED"),
    ("the host's packets, the start-frame step not known", slip(12, pkts=2, flags=16), False, "UNRESOLVED"),
    ("nothing from the host, the start-frame step not known", slip(12, flags=16), False, "UNRESOLVED"),
    ("a failed URB's 8 packets counted once, 48 frames lost", slip(48, pkts=8, flags=2), False, "HOST"),
    ("a failed URB's 8 packets, the ramp 96 frames on", slip(96, pkts=8, flags=2), False, "UNRESOLVED"),
    ("the ramp went back, nothing from the host", slip(-6), False, "BRIDGE"),
    ("the ramp went back after the host's error", slip(-6, pkts=1), False, "UNRESOLVED"),
]


def main():
    fails, n = [], 0
    gaps = itertools.product((0, 6), (0, 1), (0, 2), (0, 2, 4, 8, 14, 16, 30), (False, True))
    for silent, empty, pkts, flags, lost in gaps:
        for step in (12, 10, 14, 9, 15, 48, -6):
            got = attribute(slip(step, silent, empty, pkts, flags), not lost)
            n += 1
            broken = [why for why, bad in (
                ("a capture that lost events gave " + got, lost and got != "UNRESOLVED"),
                ("HOST with silent or empty frames in the gap", got == "HOST" and (silent or empty)),
                ("HOST without a host packet", got == "HOST" and not pkts),
                ("HOST with the start-frame step not known", got == "HOST" and flags & 16),
                ("HOST with a step that 5 to 7 frames a packet do not make",
                 got == "HOST" and not 5 * pkts <= step <= 7 * pkts),
                ("BRIDGE with the host's evidence", got == "BRIDGE" and (pkts or flags)),
                ("UNRESOLVED with no evidence at all", got == "UNRESOLVED" and not (pkts or flags or lost)),
                ("UNRESOLVED where HOST is proven", got == "UNRESOLVED" and not (silent or empty or lost)
                 and pkts and not flags & 16 and 5 * pkts <= step <= 7 * pkts)) if bad]
            if broken:
                fails.append(f"FAIL step {step} silent {silent} empty {empty} host_pkts {pkts} flags {flags} "
                             f"lost {lost}: {got}: {broken[0]}")
    for name, s, lost, want in NAMED:
        got = attribute(s, not lost)
        print(f"{'ok  ' if got == want else 'FAIL'} {name}: {got}" + ("" if got == want else f", want {want}"))
        if got != want:
            fails.append(f"FAIL {name}")
    if fails:
        print("\n".join(fails[:20]))
    print(f"attribution: {n} combinations and {len(NAMED)} named cases " + ("FAILED" if fails else "all as expected"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
