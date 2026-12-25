#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""runner-mutants.py: runner-faults.py catches each way run-ab.py could break its rules.

    runner-mutants.py WORK_DIR [-j N]      exit 0: every mutant fails the cases named for it (N mutants at
                                           once, default 4)

Each mutant is a copy of the harness with one rule of run-ab.py removed. runner-faults.py runs on it the cases that
rule protects (those whose name holds the given words), and at least one of them must fail.
"""
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

H = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MUTANTS = {   # name: (the rule's code, what replaces it, the cases that must catch it)
    "FORMAT's undo dropped": (
        '''yield "FORMAT", f"format {BRIDGE_INPUT} {self.found['fmt'][BRIDGE_INPUT]}", self.set_format''',
        '''yield "FORMAT", "none", self.set_format''', "FORMAT kill"),
    "the restore's verdict always yes": (
        "        return accept(*answers.values())\n\n    def restore_log", "        return YES\n\n    def restore_log",
        "an input's binding not read"),
    "a read back ignored": ("answer = check() if made == YES else made", "answer = made", "STACK garbage"),
    "no reservation check before the intent": (
        'is not read back."""\n        self.gate()\n', 'is not read back."""\n', "before the first intent"),
    "a bind retried without its SET and GET": (
        "fmt = accept(self.set_format(), self.format_ok())",
        "fmt = accept(self.set_format(), self.format_ok()) if attempt == 1 else YES", "BOUND unlocked once"),
    "the restore's result without the reservation": (
        "        guard = self.lock_check()\n        answer = accept(*answers)",
        "        guard = YES\n        answer = accept(*answers)", "reservation lapses before the final check"),
    "no signal handler": ("        signal.signal(s, on_signal)", "        pass", "SIM term"),
    "X1 the bridge's directory removed with processes left": (
        "        left = self.left(\"bridge\")\n        if left != YES:\n            return left\n",
        "", "the bridge's stop leaves 7"),
    "X1 the partner's directory removed with processes left": (
        "        left = self.left(\"partner\")\n        if left != YES:\n            return left\n",
        "", "the partner's stop leaves 7"),
    "X2 the GET not compared with FMT": (
        'return UNKNOWN if fmt is None else YES if fmt == self.b["FMT"] else NO',
        "return UNKNOWN if fmt is None else YES", "GET reads another format"),
    "X3 a unit not answering counts as gone": (
        'YES if s == "gone" else NO if s == "active" else UNKNOWN for s in st',
        'NO if s == "active" else YES for s in st', "systemctl show empty"),
    "X4 a unit not answering counts as running": (
        'return YES if st == "active" else NO if st == "gone" else UNKNOWN',
        'return NO if st == "gone" else YES', "CAPTURE: systemctl show empty"),
    "X5 a staged file's hash not compared": (
        "return YES if rc == 0 and out.split()[0] == hashlib.sha256(data).hexdigest() else NO",
        "return YES if rc == 0 else NO", "a staged file's hash differs"),
    "X6 an input not read counts as found": (
        'answers[f"input {i}"] = UNKNOWN if fmt is None or rx is None else YES if (fmt, rx) == was else NO',
        'answers[f"input {i}"] = YES if fmt is None or rx is None or (fmt, rx) == was else NO',
        "an input's binding not read"),
    "X7 no reservation check after the change": (
        '        guard = self.lock_check()\n        self.journal.add("result", to=to',
        '        guard = YES\n        self.journal.add("result", to=to', "a lapse in its read back"),
    "X8 a probe's load not compared with the plan": (
        '''load=load if load in LOADS else UNKNOWN)\n        if load != p["load"]:''',
        '''load=load if load in LOADS else UNKNOWN)\n        if False:''', "the load probe in the phase"),
    "the playback stopped with the reader": (
        'answers += [self.unit_stop("cap"), self.unit_stop(*RUN_UNITS)]',
        "answers += [self.unit_stop(*RUN_UNITS)]", "the reader gone before the playback"),
    "the units stopped in one call": (
        """        for n in names:
            self.cmd(["systemctl", "--user", "stop", self.unit_name(n) + ".service"])
""", """        self.cmd(["systemctl", "--user", "stop", *(self.unit_name(n) + ".service" for n in names)])
""", "clean none"),
    "the relay's client after the load": (
        """        if start_ncm:
            self.change(f"the bridge: iperf3 -s -1""", """        if start_ncm:
            self.board("bridge", "start-load", self.pt, "1")
            self.change(f"the bridge: iperf3 -s -1""", "clean held"),
    "probe 0 allowed past 5 s": (
        "slots = [(at, min(at + PROBE_EVERY, end))]", "slots = [(at, end)]", "probe 0 not before 5 s"),
    "no reservation check before a board.sh command": (
        'not sent")\n        self.gate()\n', 'not sent")\n', "restore lapse after its first"),
    "no reservation check before an AECP command": (
        'JSON object or None)."""\n        self.gate()\n', 'JSON object or None)."""\n', "FORMAT lapse"),
    "no reservation check each second of a phase": (
        "                self.gate()\n                checked = now", "                checked = now",
        "control: a lapse after its read back"),
    "one board named twice in the bench": ("        if got[a] == got[b]:", "        if False:", "the bridge's"),
    "a restore with a log write failed still restored": (
        "answer = accept(answer, guard, NO if self.log_failed else YES)", "answer = accept(answer, guard)",
        "the change log unwritable"),
    "--restore on another bench file": (
        'if sha256_file(r.bench_path) != r.binding["bench_sha256"]:', "if False:", "hosts swapped"),
    "a completed journal replayed": ("    if completed(recs):", "    if False:", "a completed journal"),
    "undos in another boot": (
        "            who = self.identity()", "            who = YES", "a board in another boot"),
    "the dead runner's scope not ended": (
        'if not scope or scope == os.environ.get("USB_AB_SCOPE"):', "if True:", "KILL with a SET in flight"),
    "a command to the partner allowed in the graded part": (
        '        if who == "partner" and self.under_test:', "        if False:", "a runner that asks the partner"),
    "the relay's load certified by what arrives alone": (
        'sent >= 0.9 * float(self.b["RELAY_MBPS"]) and got > 0', "got > 0", "client at half its rate"),
    "the relay's load certified by what is sent alone": (
        'and got > 0 else NO', "else NO", "no relay interval"),
    "the load certified without its pollers": (
        'polling = accept(units["sshcycle"], units["aecp"], self.polled("sshcycle"), self.polled("aecp"))',
        "polling = YES", "the ssh poller never succeeds"),
    "the load certified without the relay's rate": (
        'return "full" if rate == YES else rate', 'return "full"', "no relay interval"),
    "a phase's entry read again past its deadline": (
        "or self.clock.now() >= at + ENTRY:", "or self.clock.now() >= at + 60:", "no relay interval"),
}


def caught(d, name, rule, broken, cases):
    """The mutant NAME in the new directory D: its line, and whether runner-faults.py caught it."""
    shutil.copytree(H, os.path.join(d, "usb-audio-ab"), ignore=shutil.ignore_patterns("__pycache__", "out"))
    p = os.path.join(d, "usb-audio-ab", "run-ab.py")
    with open(p, encoding="utf-8") as f:
        text = f.read()
    if text.count(rule) != 1:
        return False, f"FAIL {name}: the rule is not in run-ab.py once"
    with open(p, "w", encoding="utf-8") as f:
        f.write(text.replace(rule, broken))
    r = subprocess.run([sys.executable, "-I", os.path.join(d, "usb-audio-ab/test/runner-faults.py"),
                        os.path.join(d, "faults"), "-j", "4", "-k", cases], capture_output=True, text=True)
    subprocess.run(["pkill", "-KILL", "-f", os.path.join(d, "")], check=False)   # a mutant can leave its units running
    got = r.returncode == 1 and any(x.startswith("FAIL") for x in r.stdout.splitlines())
    return got, f"{'ok  ' if got else 'FAIL'} {name}: {'caught by' if got else 'not caught by'} {cases}"


def main():
    a = sys.argv[1:]
    if not a or a[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    work = os.path.abspath(a[0])
    jobs = int(a[a.index("-j") + 1]) if "-j" in a else 4
    os.makedirs(work)
    todo = [(os.path.join(work, f"m{n}"), name, *m) for n, (name, m) in enumerate(MUTANTS.items())]
    missed = 0
    with ThreadPoolExecutor(jobs) as pool:
        for got, line in pool.map(lambda t: caught(*t), todo):
            missed += not got
            print(line, flush=True)
    print(f"runner-mutants: {len(MUTANTS)} mutants, " + (f"{missed} not caught" if missed else "all caught"))
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
