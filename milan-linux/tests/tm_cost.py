#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""tm_cost.py - run-tm-cost.sh's counting: the instructions of a media thread's own code, slot by slot.

A slot begins at its wake and is cut at each clock reading. The pieces up to the reading that ends the pass's work are
the pass; what follows is done in the time until the next tick.

usage: tm_cost.py count TRACE SECTIONS          the trace of qemu -d exec, and the marks' and the code's addresses
       tm_cost.py compare listener|talker WITHOUT WITH
"""

import re
import sys

ADDRESS = re.compile(r"\[[0-9a-f]+/([0-9a-f]+)/")
ORDINARY = range(16, 32)        # wakes without a fault, a report or a start
FAULT, BURST = 32, 36           # bench_tm_pass.c FAULT_AT, BURST_AT
AFTER = {"listener": 3, "talker": 2}    # a slot's last pieces, after its pass


def count(trace: str, sections: str) -> None:
    """A line a wake: the code's instructions in each piece."""
    ranges = []
    for line in open(sections):
        at, size = (int(n, 16) for n in line.split())
        ranges.append((at, at + size))
    wake, clock, code = ranges[1][0], ranges[2][0], ranges[3:]
    pieces, n = [], 0
    for line in open(trace):
        found = ADDRESS.search(line)
        if found is None:
            continue
        at = int(found[1], 16)
        if at not in (wake, clock):
            n += any(first <= at < end for first, end in code)
            continue
        pieces.append(n)
        n = 0
        if at == wake:
            print(*pieces)
            pieces = []


def slots(path: str) -> list:
    """Without the talker's spin, whose many readings have none of its own code between them."""
    pieces = [[int(n) for n in line.split()] for line in open(path)]
    return [[n for k, n in enumerate(slot) if n != 0 or k == 0] for slot in pieces]


def compare(loop: str, without: str, with_it: str) -> None:
    sides = slots(without), slots(with_it)
    after = AFTER[loop]

    def mean(side: list, part: slice) -> float:
        return sum(sum(side[k][part]) for k in ORDINARY) / len(ORDINARY)

    for what, part in (("in the pass", slice(None, -after)), ("after it", slice(-after, None))):
        plain, tm = (mean(side, part) for side in sides)
        print(f"{loop}, an ordinary slot, {what}: {plain:.0f} instructions, with the telemetry {tm:.0f}: {tm - plain:+.0f}")
    for what, k in (("one fault", FAULT), ("two faults of every PDU, the listener's", BURST)):
        plain, tm = (sum(side[k][:-after]) for side in sides)
        print(f"{loop}, the pass with {what}: {plain}, with the telemetry {tm}: {tm - plain:+d}")


if __name__ == "__main__":
    {"count": count, "compare": compare}[sys.argv[1]](*sys.argv[2:])
