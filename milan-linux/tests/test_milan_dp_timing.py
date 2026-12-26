#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""test_milan_dp_timing.py - `milan-dp -t` as it is run, on the blocks of the exporter's tests.

What it prints is compared as a whole with milan-dp-timing.txt, whose figures come from fixture_blocks.c's formulas and
not from the program. A block that is not of now is refused: a reason on stderr, nothing on stdout, status 1.

usage: test_milan_dp_timing.py FIXTURE_BLOCKS MILAN_DP...
Each MILAN_DP is tested: the program, and the one under the address and undefined behaviour sanitizers.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FIXTURE, PROGRAMS = sys.argv[1], sys.argv[2:]
PREFIX = f"/test-dp-{os.getpid()}-"
MEDIA = PREFIX + "milan-media"
SLOW = 5                # tries for a block that this host let grow old before it was read
failures = 0


def check(what, ok, detail=""):
    global failures
    failures += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {what}" + ("" if ok else f"\n{detail}"))


def blocks(mode, writer=0):
    subprocess.run([FIXTURE, PREFIX, mode, *([str(writer)] if writer else [])], check=True)


def run(program, *args):
    r = subprocess.run([program, "-t", *args], capture_output=True, text=True, timeout=20)
    return r.returncode, r.stdout, r.stderr


def expected():
    """The sections of milan-dp-timing.txt by their names."""
    text = Path(__file__).with_name("milan-dp-timing.txt").read_text()
    parts = re.split(r"^== (\S+)\n", re.sub(r"^#.*\n", "", text, flags=re.M), flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def steady(out, writer):
    """The page without what no two runs share: the writer's PID, and the time since the block was made."""
    said = re.search(r"^timing_age_ns=(\d+)$", out, re.M)
    if said is None:
        return out
    age = int(said[1])
    out = out.replace(f"timing_writer_pid={writer}\ntiming_age_ns={age}\n", "")
    return re.sub(r" age_ns:(-?\d+)", lambda m: f" age_ns:{int(m[1]) - age}", out)


def current(program, name, mode, want, writer):
    for _ in range(SLOW):
        blocks(mode, writer)
        rc, out, err = run(program, MEDIA)
        if "is old" not in err:
            break
    got = steady(out, writer) if rc == 0 else out
    check(f"{name}: {mode}", (rc, err, got) == (0, "", want), f"status {rc}, {err}--- got\n{got}--- want\n{want}")


def refused(program, name, mode, reason, writer):
    blocks(mode, writer)
    rc, out, err = run(program, MEDIA)
    check(f"{name}: {mode}: refused, {reason}", (rc, out, err) == (1, "", f"milan-dp: {reason}\n"), f"status {rc}, {out}{err}")


def program_checks(program, writer, ended):
    name, want = Path(program).name, expected()
    fresh = want["fresh"]
    for mode in ("fresh", "timing-quiet", "timing-no-tick", "timing-bad-figures"):
        current(program, name, mode, want[mode], writer)
    # a threshold that is there twice, and the loops before they count
    current(program, name, "timing-slow-100", re.sub(r" over_60000_ns:\d+", "", fresh), writer)
    current(program, name, "timing-loop-starts", re.sub(r"^loop_.*\n", "", fresh, flags=re.M), writer)

    the = f"the timing block of {MEDIA} "
    unread = the + "cannot be read: of another version or length, or always being written"
    left = the + "was left by a milan-mediad that has ended"
    empty = the + "has nothing in it yet"
    refused(program, name, "fresh", left, ended)
    refused(program, name, "fresh", left, os.getpid())           # its PID is another program's now
    refused(program, name, "stale-timing", the + "is old: milan-mediad runs, and has not written it for over 2 s", writer)
    refused(program, name, "timing-future", the + "is dated ahead of this board's clock", writer)
    refused(program, name, "timing-unpublished", empty, writer)
    refused(program, name, "timing-bad-publication", empty, writer)
    refused(program, name, "timing-other-size", the + "is of another milan-mediad's layout", writer)
    for mode in ("timing-old-version", "timing-short", "timing-busy"):
        refused(program, name, mode, unread, writer)
    refused(program, name, "no-timing",
            f"no timing block of {MEDIA}: milan-mediad writes one only with its media telemetry on", writer)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copy(shutil.which("sleep"), Path(tmp, "milan-mediad"))
        writer = subprocess.Popen([str(Path(tmp, "milan-mediad")), "600"])
        ended = subprocess.Popen(["true"])
        ended.wait()
        try:
            for program in PROGRAMS:
                program_checks(program, writer.pid, ended.pid)
        finally:
            blocks("clean")
            writer.kill()
            writer.wait()
    return failures != 0


sys.exit(main())
