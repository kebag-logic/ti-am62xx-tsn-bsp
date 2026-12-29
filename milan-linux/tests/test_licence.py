#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""test_licence.py - tests/licence.py's grading of T_svc on logs as milan-ctrld writes them. Among them the
daemon that licenses a source before its Listener Ready and withdraws it at once, then answers the Ready 25 ms
late: round 2's grader took the early licence and passed it at -2359 ms."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import licence  # noqa: E402

GRANT = "source {}: licensed (a Listener registered, reserved), published at {} us"
GONE = "source {}: licence withdrawn, published at {} us"
SENT, END = 10.0, 30.0                   # the Ready sent, the run's end, monotonic s

failed = 0


def case(name, lines, want, sent=SENT, n=1):
    """want: a T_svc in ms, or a fragment of the reason it cannot be graded."""
    global failed
    ms, why = licence.delay(licence.events("\n".join(lines) + "\n", n), sent, END)
    ok = abs(ms - want) < 1e-6 if isinstance(want, float) and ms is not None else \
        isinstance(want, str) and why is not None and want in why
    print(f"[{'PASS' if ok else 'FAIL'}] {name}: {ms if ms is not None else why}")
    failed += not ok


us = lambda s: int(round(s * 1e6))
case("on time", [GRANT.format(0, us(9.0)), GRANT.format(1, us(10.0021))], 2.1)
case("its own source only", [GRANT.format(10, us(10.001)), GRANT.format(1, us(10.003))], 3.0)
case("25 ms late: graded 25", [GRANT.format(1, us(10.025))], 25.0)
case("granted before the Ready and withdrawn, then 25 ms late",
     [GRANT.format(0, us(7.641)), GRANT.format(1, us(7.641)), GONE.format(1, us(7.6411)), GRANT.format(1, us(10.025))],
     "before its Ready")
case("granted before the Ready and kept", [GRANT.format(1, us(9.5))], "before its Ready")
case("withdrawn while Ready", [GRANT.format(1, us(10.002)), GONE.format(1, us(12.0))], "while Ready")
case("withdrawn after the run: graded", [GRANT.format(1, us(10.002)), GONE.format(1, us(31.0))], 2.0)
case("never licensed", [GRANT.format(0, us(9.0))], "never licensed")
case("only withdrawn", [GONE.format(1, us(10.5))], "not licensed")
case("no publication time (diagnostics off)", ["source 1: licensed (a Listener registered, reserved)"],
     "without its publication time")
case("times out of order", [GRANT.format(1, us(10.004)), GONE.format(1, us(10.003)), GRANT.format(1, us(10.005))],
     "out of order")
case("no Ready on the wire", [GRANT.format(1, us(10.002))], "no Listener Ready", sent=None)
print(f"test_licence: {'PASS' if not failed else f'FAIL ({failed})'}")
sys.exit(1 if failed else 0)
