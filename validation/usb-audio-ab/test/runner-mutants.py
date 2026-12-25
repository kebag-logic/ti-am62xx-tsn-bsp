#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""runner-mutants.py: faults.py catches each way run-ab.py could break its rules.

    runner-mutants.py WORK_DIR      exit 0: every mutant fails the cases named for it

Each mutant is a copy of the harness with one rule of run-ab.py removed. faults.py runs on it the cases that
rule protects, and at least one of them must fail.
"""
import os
import shutil
import subprocess
import sys

H = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MUTANTS = {   # name: (the rule's code, what replaces it, the cases that must catch it)
    "FORMAT's undo dropped": (
        'self.transition("FORMAT", f"format {BRIDGE_INPUT} {fmt}", self.set_format, self.format_ok)',
        'self.transition("FORMAT", "none", self.set_format, self.format_ok)', "FORMAT kill"),
    "the restore's check always yes": (
        "bad = {k: v for k, v in answers.items() if v != YES}", "bad = {}", "restore fails"),
    "a read back ignored": (
        "if answer != YES or guard != YES:", "if guard != YES:", "STACK garbage"),
    "no reservation check before the intent": (
        'if guard != YES:\n            raise Stop(f"the reservation check answered {guard} before {to}")',
        "pass", "LOCK_CHECK not executable"),
    "a bind retried without its SET and GET": (
        "            self.set_format()\n            if self.format_ok() != YES:\n", "            if False:\n",
        "BOUND unlocked"),
    "the restore without the reservation check": (
        "        guard = self.lock_check()\n        if guard != YES:\n            self.post(",
        "        guard = YES\n        if guard != YES:\n            self.post(", "STAGED lapse"),
    "no signal handler": (
        "        signal.signal(s, on_signal)", "        pass", "SIM term"),
}


def main():
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    work = os.path.abspath(sys.argv[1])
    os.makedirs(work)
    missed = 0
    for n, (name, (rule, broken, cases)) in enumerate(MUTANTS.items()):
        d = os.path.join(work, f"m{n}")
        shutil.copytree(H, os.path.join(d, "usb-audio-ab"), ignore=shutil.ignore_patterns("__pycache__", "out"))
        p = os.path.join(d, "usb-audio-ab", "run-ab.py")
        with open(p, encoding="utf-8") as f:
            text = f.read()
        if text.count(rule) != 1:
            print(f"FAIL {name}: the rule is not in run-ab.py once")
            missed += 1
            continue
        with open(p, "w", encoding="utf-8") as f:
            f.write(text.replace(rule, broken))
        r = subprocess.run([sys.executable, "-I", os.path.join(d, "usb-audio-ab/test/faults.py"),
                            os.path.join(d, "faults"), "-k", cases], capture_output=True, text=True)
        caught = r.returncode == 1 and any(x.startswith("FAIL") for x in r.stdout.splitlines())
        missed += not caught
        print(f"{'ok  ' if caught else 'FAIL'} {name}: {'caught by' if caught else 'not caught by'} {cases}")
    print(f"runner-mutants: {len(MUTANTS)} mutants, " + (f"{missed} not caught" if missed else "all caught"))
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
