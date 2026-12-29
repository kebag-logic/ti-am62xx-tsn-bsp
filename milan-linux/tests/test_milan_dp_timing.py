#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""test_milan_dp_timing.py - `milan-dp -t` as it is run, on the blocks of the exporter's tests.

What it prints is compared as a whole with milan-dp-timing.txt, whose figures come from fixture_blocks.c's formulas and
not from the program. A block that is not of now is refused: a reason on stderr, nothing on stdout, status 1.

usage: test_milan_dp_timing.py FIXTURE_BLOCKS MILAN_DP...
Each MILAN_DP is tested: the program, and the one under the address and undefined behaviour sanitizers.
"""

import mmap
import os
import re
import shutil
import subprocess
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

FIXTURE, PROGRAMS = sys.argv[1], sys.argv[2:]
PREFIX = f"/test-dp-{os.getpid()}-"
MEDIA = PREFIX + "milan-media"
SLOW = 5                # tries for a block that this host let grow old before it was read
SEQ = 8                 # where a block's sequence counter is (shmblk.h), odd while it is written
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


def aged(program, name, mode, shift_s, writer):
    """The block's age against this test's own clock, the one the block is dated by."""
    for _ in range(SLOW):
        t = [time.monotonic_ns()]
        blocks(mode, writer)
        t.append(time.monotonic_ns())
        rc, out, err = run(program, MEDIA)
        t.append(time.monotonic_ns())
        if "is old" not in err:
            break
    said = re.search(r"^timing_age_ns=(\d+)$", out, re.M)
    least, most = int(shift_s * 1e9), int(shift_s * 1e9) + t[2] - t[0]
    check(f"{name}: {mode}: its age", rc == 0 and said is not None and least <= int(said[1]) <= most,
          f"status {rc}, {err}{said and said[1]}, {least} to {most} wanted")


def read_while_written(program, name, writer):
    """A block that is being written 8 ms of each 10: the reader waits for the write's end. One try would mostly fail."""
    failed, reads = 0, 12
    for _ in range(reads):
        blocks("timing-busy", writer)
        over = threading.Event()

        def write():
            with open(f"/dev/shm{MEDIA}-tm", "r+b") as f, mmap.mmap(f.fileno(), 0) as block:
                while not over.is_set():
                    for pause in (0.008, 0.002):
                        time.sleep(pause)
                        struct.pack_into("=I", block, SEQ, struct.unpack_from("=I", block, SEQ)[0] + 1)
        thread = threading.Thread(target=write)
        thread.start()
        failed += run(program, MEDIA)[0] != 0
        over.set()
        thread.join()
    check(f"{name}: a block that is being written is tried again", failed <= reads // 3, f"{failed} of {reads} refused")


def refused(program, name, mode, reason, writer):
    blocks(mode, writer)
    rc, out, err = run(program, MEDIA)
    check(f"{name}: {mode}: refused, {reason}", (rc, out, err) == (1, "", f"milan-dp: {reason}\n"), f"status {rc}, {out}{err}")


def program_checks(program, writer, ended, unreaped, other):
    name, want = Path(program).name, expected()
    fresh = want["fresh"]
    for mode in ("fresh", "timing-quiet", "timing-no-tick", "timing-bad-figures"):
        current(program, name, mode, want[mode], writer)
    # a threshold that is there twice, and the loops before they count
    current(program, name, "timing-slow-100", re.sub(r" over_60000_ns:\d+", "", fresh), writer)
    current(program, name, "timing-loop-starts", re.sub(r"^loop_.*\n", "", fresh, flags=re.M), writer)

    aged(program, name, "fresh", 0, writer)
    aged(program, name, "timing-recent", 1.5, writer)
    read_while_written(program, name, writer)

    the = f"the timing block of {MEDIA} "
    unread = (the + "cannot be read: this user may not, or it is of another version or length, or in the middle of a write, "
              "which a milan-mediad that died in it never ends")
    left = the + "was left by a milan-mediad that has ended"
    empty = the + "has nothing in it yet"
    refused(program, name, "fresh", left, ended)
    refused(program, name, "fresh", left, unreaped)              # it has exited, and its parent has not waited for it
    refused(program, name, "fresh", left, other)                 # its PID is another program's now, whose name is as long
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
        shutil.copy(shutil.which("sleep"), Path(tmp, "other-mediad"))
        writer = subprocess.Popen([str(Path(tmp, "milan-mediad")), "600"])
        other = subprocess.Popen([str(Path(tmp, "other-mediad")), "600"])
        ended = subprocess.Popen(["true"])
        ended.wait()
        unreaped = subprocess.Popen([str(Path(tmp, "milan-mediad")), "0"])
        os.waitid(os.P_PID, unreaped.pid, os.WEXITED | os.WNOWAIT)
        try:
            for program in PROGRAMS:
                program_checks(program, writer.pid, ended.pid, unreaped.pid, other.pid)
        finally:
            blocks("clean")
            for process in (writer, other):
                process.kill()
                process.wait()
            unreaped.wait()
    return failures != 0


sys.exit(main())
