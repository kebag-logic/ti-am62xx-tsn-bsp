#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""test_check_order.py - a script the host may refuse hides no other in make check (#150).

The scripts that check the host before they start (tests/host_ready.py, exit 3) stop make when it refuses
them. So in what `make check` runs, every other test must come before the first of them, and so in
check-sk-jack. The order is make's own: `make -n` with MAKE=true lists the commands without running them, and
each sub-make it would run is listed the same way, in its place. Each refusing script is then refused in turn:
what make would have run before it is checked to hold every other test.

usage: test_check_order.py [MAKE-VARIABLE=VALUE...]   (from milan-linux/; MILAN_FPGA=... as make check has it)
"""

import os
import re
import shlex
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOP = os.path.dirname(HERE)
PREFLIGHT = re.compile(r'host_ready\.py" [\w-]+ \|\| exit')


def refusing():
    """The scripts that run the host's check before they start: tests/<name>."""
    return sorted(f"tests/{f}" for f in os.listdir(HERE) if f.endswith(".sh") and
                  PREFLIGHT.search(open(os.path.join(HERE, f)).read()))


def commands(target, args):
    """What `make target` runs, in order, sub-makes expanded: a list of command lines."""
    # a make of its own: none of the make running this test's flags, jobs or level
    env = {k: v for k, v in os.environ.items() if k not in ("MAKEFLAGS", "MFLAGS", "MAKELEVEL", "MAKEOVERRIDES")}
    out = subprocess.run(["make", "-n", "--no-print-directory", "MAKE=true", *args, target], cwd=TOP, env=env,
                         capture_output=True, text=True, check=True).stdout
    lines, cmd = [], ""
    for line in out.splitlines():
        cmd += line[:-1] + " " if line.endswith("\\") else line
        if not line.endswith("\\"):
            lines.append(cmd)
            cmd = ""
    done = []
    for c in lines:
        w = shlex.split(c)
        if w and w[0] == "true" and "-C" not in w:
            # a sub-make of this Makefile: its targets, with its variables
            sub = [x for x in w[1:] if "=" in x]
            for t in (x for x in w[1:] if "=" not in x):
                done += commands(t, args + sub)
        else:
            done.append(c)
    return done


def tests(cmds):
    """The commands that run a test: a script of tests/, a test program, a test in Python."""
    found = []
    for c in cmds:
        w = [x for x in shlex.split(c) if not re.match(r"^[A-Z_]+=", x)]
        if not w:
            continue
        prog = w[1] if w[0].startswith("python") and len(w) > 1 else w[0]
        if prog.startswith("tests/") or os.path.basename(prog).startswith("test_"):
            found.append((prog, c))
    return found


def check(target, args, refuse, failed):
    run = tests(commands(target, args))
    names = [p for p, _c in run]
    for r in refuse:
        if r not in names:
            continue
        before = names[:names.index(r)]
        hidden = [c for p, c in run[names.index(r) + 1:] if p not in refuse]
        ok = not hidden
        print(f"[{'PASS' if ok else 'FAIL'}] make {target}, {r} refused: {len(before)} tests ran before it"
              + (f"; hidden: {hidden}" if hidden else ", none hidden"))
        failed += not ok
    return failed, names


def main():
    args = sys.argv[1:]
    refuse = refusing()
    failed = 0
    expected = {"tests/run-netns-4x4.sh", "tests/run-netns-clock.sh", "tests/run-netns-counters.sh",
                "tests/run-netns-jack-in.sh", "tests/run-netns-jack-late.sh", "tests/run-netns-jack-retry.sh",
                "tests/run-netns-jack.sh", "tests/run-netns-listener.sh", "tests/run-netns-loop.sh",
                "tests/run-netns-loopback-map.sh", "tests/run-netns-loops-fallback.sh", "tests/run-netns-maps.sh",
                "tests/run-netns-media-tm-listener.sh",
                "tests/run-netns-nvm-board.sh", "tests/run-netns-roundtrip.sh", "tests/run-netns-talker-ring.sh",
                "tests/run-netns-talker-stop.sh", "tests/run-netns-talker.sh", "tests/run-netns-tu.sh",
                "tests/test_record_bracket.sh"}
    ok = set(refuse) == expected
    print(f"[{'PASS' if ok else 'FAIL'}] the scripts the host may refuse: {refuse}")
    failed += not ok
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(f"{tmp}/build/sk")       # some targets need the build directory to be there
        failed, names = check("check", args + [f"O={tmp}/build"], refuse, failed)
        ok = all(r in names for r in refuse)
        print(f"[{'PASS' if ok else 'FAIL'}] make check runs each of them: "
              f"{[r for r in refuse if r not in names] or 'all'}")
        failed += not ok
        failed, names = check("check-sk-jack", args + [f"O={tmp}/build"], refuse, failed)
        ok = names[-1:] == ["tests/run-netns-jack.sh"]
        print(f"[{'PASS' if ok else 'FAIL'}] make check-sk-jack ends with the jack's script: {names[-1:]}")
        failed += not ok
    print(f"test_check_order: {'PASS' if not failed else f'FAIL ({failed})'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
