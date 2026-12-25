#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""faults.py: run-ab.py on fake.py's bench, a fault in every state: no forward transition, both boards restored.

    faults.py WORK_DIR [-j N] [-k WORD]      exit 0: every case as stated (N at once, default 8; -k: the
                                             cases whose name holds WORD only)

Each state of a short plan (the transitions, each phase, END) meets each fault: its calls fail, hang, print
nothing or garbage; the reservation check names no board; or once, the journal becomes unwritable, the
reservation lapses, the runner gets TERM or KILL. In every case:
- the journal's last intent is that state's (nothing went forward);
- both fake boards, the bridge's inputs and the host's units end as they were before the run, and the recovery
  note is gone; a lapsed reservation keeps the note until a --restore once reserved again;
- the runner exits 3 when it had changed nothing, else 1;
- the call log shows each bind right after a matching SET and GET, and no gadget, power or ALSA control call.
One run with no fault goes to its end: CLEAN, restored; a second --restore then touches no board. Named
cases: a first bind that does not lock is retried, each bind after its SET and GET, and the run is CLEAN; a
restore whose calls fail never says restored; a dose short of the plan stops the run; the bench's refusals
of a reservation check that is empty, blank, not executable or not a path.
"""
import json
import os
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

T = os.path.dirname(os.path.abspath(__file__))
H = os.path.dirname(T)
TRANSITIONS = ("RESERVED", "SNAPSHOT", "STAGED", "STACK", "SIM", "FORMAT", "BOUND", "CAPTURE")
KINDS = ("fails", "hangs", "empty", "garbage", "journal", "lapse", "unnamed", "term", "kill")


def phase(name, secs, play="held", load="full", bursts=0, dose_us=0, toggles=0):
    return {"name": name, "secs": secs, "play": play, "load": load, "bursts": bursts, "dose_us": dose_us,
            "toggles": toggles}


PLAN = {"toggle_secs": 1, "phases": [
    phase("control", 2, load="none"),
    phase("load-start", 2),
    phase("B0.3", 6, bursts=2, dose_us=300),
    phase("talt", 4, play="toggles", toggles=1),
    phase("quiet", 3, load="quiet"),
]}
STATES = TRANSITIONS + tuple(p["name"] for p in PLAN["phases"]) + ("END",)
UNCHANGED = ("RESERVED", "SNAPSHOT")           # a fault there stops the run before any change


def fake(w, *args):
    return subprocess.run([sys.executable, "-I", os.path.join(w, "fake.py"), *args], capture_output=True,
                          text=True, check=True).stdout


class Bench:
    def __init__(self, w):
        self.w = w
        subprocess.run([sys.executable, "-I", os.path.join(T, "fake.py"), "setup", w, H], check=True)
        with open(os.path.join(w, "plan.json"), "w") as f:
            json.dump(PLAN, f)
        self.env = dict(os.environ, PATH=f"{w}/bin:{os.environ['PATH']}", FAKE_W=w)
        self.o = os.path.join(w, "out", "t1")
        self.before = self.world()

    def world(self):
        return json.loads(fake(self.w, "world", self.w))

    def run(self, *args, record_pid=True):
        p = subprocess.Popen([sys.executable, "-I", os.path.join(self.w, "h/run-ab.py"), *args],
                             stdout=open(os.path.join(self.w, "runner.out"), "a"), stderr=subprocess.STDOUT,
                             env=self.env, cwd=self.w)
        if record_pid:
            with open(os.path.join(self.w, "runner.pid"), "w") as f:
                f.write(f"{p.pid}\n")
        try:
            return p.wait(240)
        except subprocess.TimeoutExpired:
            p.kill()
            return "hung"

    def start(self):
        return self.run(os.path.join(self.w, "bench.env"), "t1", os.path.join(self.w, "plan.json"))

    def restore(self):
        return self.run("--restore", os.path.join(self.w, "bench.env"), "t1", record_pid=False)

    def settle(self, secs=60):
        """Until the guard has restored (if it must) and every unit of the run has ended."""
        until = time.time() + secs
        while time.time() < until:
            busy = os.path.exists(os.path.join(self.o, "RECOVERY")) and not os.path.exists(
                os.path.join(self.o, "restore.end"))
            if not busy and not self.world()["units"]:
                return
            time.sleep(0.5)

    def last_intent(self):
        """The journal's last intent's state, from the journal or where the fault moved it."""
        j = os.path.join(self.o, "journal.jsonl")
        if os.path.isdir(j):
            j += ".moved"
        to = None
        with open(j) as f:
            for line in f:
                if line.endswith("\n") and json.loads(line).get("rec") == "intent":
                    to = json.loads(line)["to"]
        return to

    def calls(self):
        r = subprocess.run([sys.executable, "-I", os.path.join(T, "calls.py"), os.path.join(self.w, "calls.log")],
                           capture_output=True, text=True)
        return r.returncode, r.stdout.strip().splitlines()[-3:]

    def board_calls(self):
        with open(os.path.join(self.w, "calls.log")) as f:
            return sum(json.loads(x)["tool"] in ("ssh", "aecp-ctl.py") for x in f)

    def recovery(self):
        return os.path.exists(os.path.join(self.o, "RECOVERY"))

    def diff(self):
        now = self.world()
        return {k: (self.before[k], now[k]) for k in self.before if self.before[k] != now[k]}


def fault_case(work, state, kind):
    b = Bench(os.path.join(work, f"{state}-{kind}"))
    with open(os.path.join(b.w, "fault"), "w") as f:
        f.write(f"{state} {kind}\n")
    rc = b.start()
    b.settle()
    why = []
    if kind == "lapse" and state not in UNCHANGED:
        if not b.recovery():
            why.append("the reservation lapsed, yet the recovery note is gone")
        os.remove(os.path.join(b.w, "unreserved"))
        if (r := b.restore()) != 0:
            why.append(f"--restore once reserved again exited {r}")
        b.settle()
    want = -signal.SIGKILL if kind == "kill" else 3 if state in UNCHANGED else 1
    if rc != want:
        why.append(f"exit {rc}, want {want}")
    if (last := b.last_intent()) != state:
        why.append(f"the last intent is {last}")
    if b.recovery():
        why.append("the recovery note is left")
    if d := b.diff():
        why.append(f"not as before: {json.dumps(d)[:300]}")
    rc, out = b.calls()
    if rc != 0:
        why.append(f"calls: {' | '.join(out)}")
    return f"{state} {kind}", why


def clean_case(work, fault=None):
    b = Bench(os.path.join(work, "clean" if fault is None else fault.replace(" ", "-")))
    if fault:
        with open(os.path.join(b.w, "fault"), "w") as f:
            f.write(fault + "\n")
    rc = b.start()
    b.settle()
    why = [] if rc == 0 else [f"exit {rc}, want 0"]
    grade = os.path.join(b.o, "grade.txt")
    verdict = (open(grade).read().strip().splitlines() or [""])[-1] if os.path.exists(grade) else ""
    if not verdict.startswith("RUN CLEAN"):
        why.append(f"graded {verdict[:200] or 'nothing'}")
    if b.last_intent() != "RESTORED":
        why.append(f"the last intent is {b.last_intent()}")
    if b.recovery() or b.diff():
        why.append(f"not restored: {json.dumps(b.diff())[:300]}")
    rc, out = b.calls()
    if rc != 0:
        why.append(f"calls: {' | '.join(out)}")
    before = b.board_calls()
    if (r := b.restore()) != 0:
        why.append(f"a second --restore exited {r}, want 0 (nothing to restore)")
    if b.board_calls() != before:
        why.append("a second --restore called a board")
    if (r := b.start()) != 2:
        why.append(f"the same label again exited {r}, want 2 (refused)")
    return f"{fault or 'clean'}: CLEAN, restored; --restore and the same label again", why


def restore_fault_case(work, kind):
    """TERM in BOUND, the restore's calls failing: NOT RESTORED, the note kept; then restored once they work."""
    b = Bench(os.path.join(work, f"restore-{kind}"))
    with open(os.path.join(b.w, "fault"), "w") as f:
        f.write(f"BOUND term\nrestore {kind}\n")
    rc = b.start()
    b.settle()
    why = [] if rc == 1 else [f"exit {rc}, want 1"]
    log = open(os.path.join(b.o, "run.log")).read()
    if "restored:" in log or "NOT RESTORED" not in log or not b.recovery():
        why.append("the failed restore said restored, or the note is gone")
    os.remove(os.path.join(b.w, "fault"))
    if (r := b.restore()) != 0:
        why.append(f"--restore once the calls work exited {r}")
    b.settle()
    if b.recovery() or b.diff():
        why.append(f"not restored: {json.dumps(b.diff())[:300]}")
    if (last := b.last_intent()) != "BOUND":
        why.append(f"the last intent is {last}")
    return f"restore {kind}", why


def bench_case(work, name, edit, want):
    """The bench file edited: the run refused (2) or stopped before any change (3), no intent, as before."""
    b = Bench(os.path.join(work, name))
    name = {"lock-empty": "LOCK_CHECK empty", "lock-noexec": "LOCK_CHECK not executable",
            "lock-command": "LOCK_CHECK a command, not a path", "lock-blank": "LOCK_CHECK blank"}[name]
    path = os.path.join(b.w, "bench.env")
    text = open(path).read()
    open(path, "w").write(edit(text, b.w))
    rc = b.start()
    why = [] if rc == want else [f"exit {rc}, want {want}"]
    if os.path.exists(os.path.join(b.o, "journal.jsonl")) and b.last_intent() is not None:
        why.append(f"an intent was made: {b.last_intent()}")
    if b.diff():
        why.append("not as before")
    return name, why


class Case:
    def __init__(self, name, fn, *args):
        self.name, self.fn, self.args = name, fn, args

    def __call__(self):
        return self.fn(*self.args)


def lock_line(text, value):
    return "".join(f"LOCK_CHECK={value}\n" if x.startswith("LOCK_CHECK=") else x for x in text.splitlines(True))


def main():
    a = sys.argv[1:]
    if not a or a[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    work = os.path.abspath(a[0])
    jobs = int(a[a.index("-j") + 1]) if "-j" in a else 8
    os.makedirs(work)
    cases = [Case("clean", clean_case, work), Case("BOUND unlocked", clean_case, work, "BOUND unlocked")]
    cases += [Case("LOCK_CHECK empty", bench_case, work, "lock-empty", lambda t, w: lock_line(t, ""), 2)]
    cases += [Case("LOCK_CHECK not executable", bench_case, work, "lock-noexec",
                   lambda t, w: lock_line(t, f"{w}/bench.env"), 3)]
    cases += [Case("LOCK_CHECK a command, not a path", bench_case, work, "lock-command",
                   lambda t, w: lock_line(t, "true"), 3)]
    cases += [Case("LOCK_CHECK blank", bench_case, work, "lock-blank", lambda t, w: lock_line(t, '"   "'), 3)]
    cases += [Case(f"restore {k}", restore_fault_case, work, k) for k in ("fails", "empty", "garbage")]
    cases += [Case("B0.3 short", fault_case, work, "B0.3", "short")]
    cases += [Case(f"{s} {k}", fault_case, work, s, k) for s in STATES for k in KINDS]
    if "-k" in a:
        word = a[a.index("-k") + 1]
        cases = [c for c in cases if word in c.name]
    bad = 0
    with ThreadPoolExecutor(jobs) as pool:
        for name, why in pool.map(lambda c: c(), cases):
            bad += bool(why)
            print(f"{'FAIL' if why else 'ok  '} {name}{': ' + '; '.join(why) if why else ''}", flush=True)
    print(f"faults: {len(cases)} cases, {bad} not as stated" if bad else f"faults: {len(cases)} cases, all as stated")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
