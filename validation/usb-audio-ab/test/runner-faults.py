#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""runner-faults.py: run-ab.py on fake.py's bench, a fault in every state: no forward transition, both boards restored.

    runner-faults.py WORK_DIR [-j N] [-k WORD]      exit 0: every case as stated (N at once, default 8; -k:
                                                    the cases whose name holds WORD only)

The fake bench keeps its own clock (fake.py): a case's result does not depend on how fast the host runs it.

Each state of a short plan (the transitions, each phase, END) meets each fault: its calls fail, hang, print
nothing or garbage; the reservation check names no board; or once, the journal becomes unwritable, the
reservation lapses, the runner gets TERM or KILL. In every case:
- the fault fired, and the journal's last intent is that state's (nothing went forward);
- both fake boards, the bridge's inputs and the host's units end as they were before the run, the runner's
  scope is empty and the recovery note is gone; a lapsed reservation keeps the note, with no board call until
  it is renewed, and a --restore then restores;
- the runner exits 3 when it had changed nothing, else 1;
- the call log shows each bind right after a matching SET and GET, and no gadget, power or ALSA control call.
Clean runs with the playback held and with none go to their end: CLEAN, restored; a second --restore then
touches no board. In a restore the reader has exited before the playback stops. The named cases each hold one
finding's counterexample (cases()); some also bound when the run stops: within 1.5 s of a lapse, by a phase's
entry deadline.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

T = os.path.dirname(os.path.abspath(__file__))
H = os.path.dirname(T)
TRANSITIONS = ("RESERVED", "SNAPSHOT", "STAGED", "STACK", "SIM", "FORMAT", "BOUND", "CAPTURE")
KINDS = ("fails", "hangs", "empty", "garbage", "journal", "lapse", "term", "kill")
ENTRY = 4.0                        # run-ab.py's: a phase's read back within this of its start


def phase(name, secs, load="full", bursts=0, dose_us=0):
    return {"name": name, "secs": secs, "load": load, "bursts": bursts, "dose_us": dose_us}


# Two plans: the playback held throughout, and none
HELD = {"play": "held", "phases": [
    phase("control", 8, load="none"),               # 3 s from its probe at 5 s to the next phase
    phase("load-start", 6),
    phase("B0.3", 6, bursts=2, dose_us=300),
    phase("quiet", 6, load="quiet"),
]}
NONE = {"play": "none", "phases": [phase("n-control", 6, load="none"), phase("n-load", 6)]}
STATES = TRANSITIONS + tuple(p["name"] for p in HELD["phases"]) + ("END",)
UNCHANGED = ("RESERVED", "SNAPSHOT")           # a fault there stops the run before any change


def fake(w, *args):
    return subprocess.run([sys.executable, "-I", os.path.join(w, "fake.py"), *args], capture_output=True,
                          text=True, check=True).stdout

class Bench:
    def __init__(self, w, plan=HELD, cmd_secs=None):
        """A fresh fake bench in W for PLAN; CMD_SECS: (a board command's, a host command's) time on the clock,
        if not fake.py's."""
        self.w = w
        subprocess.run([sys.executable, "-I", os.path.join(T, "fake.py"), "setup", w, H,
                        *(map(repr, cmd_secs) if cmd_secs else [])], check=True)
        with open(os.path.join(w, "plan.json"), "w") as f:
            json.dump(plan, f)
        self.env = dict(os.environ, PATH=f"{w}/bin:{os.environ['PATH']}", FAKE_W=w,
                        USB_AB_CLOCK=os.path.join(w, "clock"))
        self.o = os.path.join(w, "out", "t1")
        self.before = self.world()

    def world(self):
        return json.loads(fake(self.w, "world", self.w))

    def fault(self, *lines):
        self.faults = list(lines)
        with open(os.path.join(self.w, "fault"), "w") as f:
            f.write("".join(x + "\n" for x in lines))

    def run(self, *args, record_pid=True):
        p = subprocess.Popen([sys.executable, "-I", os.path.join(self.w, "h/run-ab.py"), *args],
                             stdout=open(os.path.join(self.w, "runner.out"), "a"), stderr=subprocess.STDOUT,
                             env=self.env, cwd=self.w)
        if record_pid:
            with open(os.path.join(self.w, "runner.pid"), "w") as f:
                f.write(f"{p.pid}\n")
        try:
            return p.wait(600)
        except subprocess.TimeoutExpired:
            p.kill()
            return "hung"

    def start(self, bench="bench.env"):
        return self.run(os.path.join(self.w, bench), "t1", os.path.join(self.w, "plan.json"))

    def restore(self, bench="bench.env"):
        return self.run("--restore", os.path.join(self.w, bench), "t1", record_pid=False)

    def settle(self, secs=120):
        """Until the guard has restored (if it must), and every unit and the runner's scope have ended."""
        until = time.time() + secs
        while time.time() < until:
            busy = os.path.exists(os.path.join(self.o, "RECOVERY")) and not os.path.exists(
                os.path.join(self.o, "restore.end"))
            w = self.world()
            if not busy and not w["units"] and not w["scope"]:
                return
            time.sleep(0.5)

    def calls(self):
        with open(os.path.join(self.w, "calls.log")) as f:
            return [json.loads(x) for x in f]

    def journal(self):
        j = os.path.join(self.o, "journal.jsonl")
        if os.path.isdir(j):
            j += ".moved"
        with open(j) as f:
            return [json.loads(x) for x in f if x.endswith("\n")]

    def last_intent(self):
        """The journal's last intent's state, from the journal or where the fault moved it."""
        to = [r["to"] for r in self.journal() if r.get("rec") == "intent"]
        return to[-1] if to else None

    def check_calls(self):
        r = subprocess.run([sys.executable, "-I", os.path.join(T, "calls.py"), os.path.join(self.w, "calls.log")],
                           capture_output=True, text=True)
        return [] if r.returncode == 0 else [f"calls: {' | '.join(r.stdout.strip().splitlines()[-3:])}"]

    def board_calls(self, since=0.0, until=float("inf")):
        """The calls to a board (ssh and aecp-ctl) the runner and its restores made in [SINCE, UNTIL) host time;
        a fault's mark is not a call."""
        return [c for c in self.calls() if c["tool"] in ("ssh", "aecp-ctl.py") and "fault" not in c
                and since <= c["t"] < until and c["state"] != "unit"]

    def fired(self, n=0):
        """Fault line N met the call it names: its count reached its AT (1 when none is given)."""
        w = self.faults[n].split()
        at = int(w[-1].rstrip("+")) if len(w) > 2 and re.fullmatch(r"\d+\+?", w[-1]) else 1
        try:
            return int(open(os.path.join(self.w, f"fault.count.{n}")).read() or 0) >= at
        except FileNotFoundError:
            return False

    def recovery(self):
        return os.path.exists(os.path.join(self.o, "RECOVERY"))

    def diff(self):
        now = self.world()
        return {k: (self.before[k], now[k]) for k in self.before if self.before[k] != now[k]}

    def as_before(self):
        """Why the bench is not as before the run: the recovery note, a difference, a bad call."""
        why = ["the recovery note is left"] if self.recovery() else []
        if d := self.diff():
            why.append(f"not as before: {json.dumps(d)[:300]}")
        return why + self.check_calls()

    def lapse_mark(self):
        """The lapse's mark in the call log (its host time and process), or None."""
        return next((c for c in self.calls() if c.get("fault") == "lapse"), None)

    def renew_and_restore(self, why):
        """A lapsed reservation: the note kept and no board call while lapsed (but the one that met the lapse);
        renewed, --restore restores."""
        mark = self.lapse_mark()
        if mark is None:
            why.append("the lapse never came")
            return
        if not self.recovery():
            why.append("the reservation lapsed, yet the recovery note is gone")
        if calls := [c for c in self.board_calls(mark["t"]) if c["pid"] != mark["pid"]]:
            why.append(f"{len(calls)} board calls while the reservation was lapsed, the first "
                       f"{calls[0]['tool']} {calls[0].get('op')} in {calls[0]['state']}")
        os.remove(os.path.join(self.w, "unreserved"))
        if (r := self.restore()) != 0:
            why.append(f"--restore once reserved again exited {r}")
        self.settle()


def fault_case(work, state, kind, plan=HELD, op=None, at=None):
    """A fault in STATE: the run stops there and restores (a lapse: once renewed)."""
    b = Bench(os.path.join(work, f"{state}-{op + '-' if op else ''}{kind}"), plan)
    b.fault(" ".join(x for x in (state, op, kind, at) if x))
    rc = b.start()
    b.settle()
    why = [] if b.fired() else ["the fault never fired"]
    if kind == "lapse" and state not in UNCHANGED:
        b.renew_and_restore(why)
    want = -signal.SIGKILL if kind == "kill" else 3 if state in UNCHANGED else 1
    if rc != want:
        why.append(f"exit {rc}, want {want}")
    if (last := b.last_intent()) != state:
        why.append(f"the last intent is {last}")
    return why + b.as_before()


def clean_case(work, name, plan=HELD, fault=None, check=None):
    """A run to its end: CLEAN, restored, its journal's last transition RESTORED; a second --restore touches no
    board, and the same label again is refused. CHECK(bench) adds what this run must show."""
    b = Bench(os.path.join(work, name), plan)
    if fault:
        b.fault(fault)
    rc = b.start()
    b.settle()
    why = [] if rc == 0 else [f"exit {rc}, want 0"]
    grade = os.path.join(b.o, "grade.txt")
    verdict = (open(grade).read().strip().splitlines() or [""])[-1] if os.path.exists(grade) else ""
    if not verdict.startswith("RUN CLEAN"):
        why.append(f"graded {verdict[:300] or 'nothing'}")
    if b.last_intent() != "RESTORED":
        why.append(f"the last intent is {b.last_intent()}")
    why += b.as_before() + (check(b) if check else [])
    before = len(b.board_calls())
    if (r := b.restore()) != 0:
        why.append(f"a second --restore exited {r}, want 0 (nothing to restore)")
    if len(b.board_calls()) != before:
        why.append("a second --restore called a board")
    if (r := b.start()) != 2:
        why.append(f"the same label again exited {r}, want 2 (refused)")
    return why


def late_probe_case(work, name, board_secs, inside):
    """Each command to a board BOARD_SECS long: load-start's probe 0 comes late. INSIDE: after 1 s and before
    5 s, and the run CLEAN; else not before 5 s, and the run stops there (INCOMPLETE) and restores."""
    b = Bench(os.path.join(work, name), HELD, cmd_secs=(board_secs, 0.02))
    rc = b.start()
    b.settle()
    why = [] if rc == (0 if inside else 1) else [f"exit {rc}, want {0 if inside else 1}"]
    at = next(r["at"] for r in b.journal() if r.get("rec") == "intent" and r["to"] == "load-start")
    first = [r["time"] - at for r in b.journal() if r.get("rec") == "probe" and r["phase"] == "load-start"][:1]
    grade = os.path.join(b.o, "grade.txt")
    verdict = (open(grade).read().strip().splitlines() or [""])[-1] if os.path.exists(grade) else ""
    if inside and not (first and 1 <= first[0] < 5 and verdict.startswith("RUN CLEAN")):
        why.append(f"probe 0 at {first} s, graded {verdict[:200]}")
    if not inside and (first or not verdict.startswith("RUN INCOMPLETE") or b.last_intent() != "load-start"
                       or "load-start: the probe due from 0 s not made before 5 s" not in open(
                           os.path.join(b.o, "run.log")).read()):
        why.append(f"probe 0 at {first} s, the last intent {b.last_intent()}, graded {verdict[:200]}")
    return why + b.as_before()


def restore_case(work, name, faults, fixed=None, at="BOUND", check=None):
    """TERM in state AT (after FAULTS, which may act on the same call), the restore meeting FAULTS: NOT RESTORED,
    the note kept, and CHECK(bench) on that restore; once FIXED (the faults removed and FIXED run on the bench), a
    --restore restores."""
    b = Bench(os.path.join(work, name))
    b.fault(*faults, f"{at} term")
    rc = b.start()
    b.settle(10)                                   # the runner restored before it exited; what FAULTS keep stays
    why = [] if rc == 1 else [f"exit {rc}, want 1"]
    why += [f"the fault {n} never fired" for n in range(len(faults) + 1) if not b.fired(n)]
    log = open(os.path.join(b.o, "run.log")).read()
    if "restored:" in log or "NOT RESTORED" not in log or not b.recovery():
        why.append("the failed restore said restored, or the note is gone")
    why += check(b) if check else []
    os.remove(os.path.join(b.w, "fault"))
    if fixed:
        fixed(b)
    if (r := b.restore()) != 0:
        why.append(f"--restore once fixed exited {r}")
    b.settle()
    if (last := b.last_intent()) != at:
        why.append(f"the last intent is {last}")
    return why + b.as_before()


def end_restore_case(work, name, fault):
    """A run to END whose restore meets FAULT: not restored (no RESTORED yes), the note kept; then restored."""
    b = Bench(os.path.join(work, name))
    b.fault(fault)
    rc = b.start()
    b.settle()
    why = [] if rc == 1 else [f"exit {rc}, want 1"]
    if not b.fired():
        why.append("the fault never fired")
    restored = [r for r in b.journal() if r.get("rec") == "result" and r.get("to") == "RESTORED"]
    if any(r["guard"] == r["readback"] == "yes" for r in restored) or not b.recovery():
        why.append("the restore was journaled restored, or the note is gone")
    os.remove(os.path.join(b.w, "fault"))
    if os.path.exists(os.path.join(b.w, "unreserved")):      # a lapse's fault: the reservation back too
        os.remove(os.path.join(b.w, "unreserved"))
    for d in ("journal.jsonl", "changes.log"):
        if os.path.isdir(os.path.join(b.o, d)):
            os.rmdir(os.path.join(b.o, d))
            os.replace(os.path.join(b.o, d + ".moved"), os.path.join(b.o, d))
    if (r := b.restore()) != 0:
        why.append(f"--restore once fixed exited {r}")
    b.settle()
    return why + b.as_before()


def stopped_case(work, name, faults, state, plan=HELD, check=None):
    """FAULTS (a line, or a list) stop the run in STATE, and it restores; CHECK(bench) adds what this finding
    needs."""
    b = Bench(os.path.join(work, name), plan)
    b.fault(*([faults] if isinstance(faults, str) else faults))
    rc = b.start()
    b.settle()
    why = [] if b.fired() else ["the fault never fired"]
    want = 3 if state in UNCHANGED else 1
    if rc != want:
        why.append(f"exit {rc}, want {want}")
    if (last := b.last_intent()) != state:
        why.append(f"the last intent is {last}")
    if check:
        why += check(b)
    return why + b.as_before()


def asked_partner_case(work, state):
    """A run-ab.py changed to send the partner a command in STATE: the run stops before it goes out, and is not
    CLEAN."""
    b = Bench(os.path.join(work, f"asked-partner-{state}"))
    p = os.path.join(b.w, "h/run-ab.py")
    rule = "    def anchor(self):\n" if state == "END" else "    def relay_rate(self):\n"
    with open(p, encoding="utf-8") as f:
        text = f.read()
    if text.count(rule) != 1:
        return ["no place for the command in run-ab.py"]
    name, args = re.search(r"def (\w+)\((.*)\)", rule).groups()
    with open(p, "w", encoding="utf-8") as f:
        f.write(text.replace(rule, f"    def {name}({args}):\n        if self.state == {state!r}:\n"
                                   f"            self.line(\"partner\", \"uptime\")\n        return self.{name}_()\n\n"
                                   f"    def {name}_({args}):\n"))
    rc = b.start()
    b.settle()
    why = [] if rc == 1 else [f"exit {rc}, want 1"]
    if b.last_intent() != ("RESTORED" if state == "END" else state):      # past END the restore is a transition too
        why.append(f"the last intent is {b.last_intent()}")
    if f"{state}: uptime for the partner" not in open(os.path.join(b.o, "run.log")).read():
        why.append("the run does not say why it stopped")
    if "RUN CLEAN" in open(os.path.join(b.o, "grade.txt")).read():
        why.append("graded CLEAN")
    return why + partner_quiet(b) + b.as_before()


def binds(b):
    return [c for c in b.calls() if c["tool"] == "aecp-ctl.py" and c.get("op", [""])[0] == "bind"]


def one_bind(b):
    return [] if len(binds(b)) == 1 else [f"{len(binds(b))} binds, want 1 (no bind after an unknown read)"]


def no_bind(b):
    return [] if not binds(b) else [f"{len(binds(b))} binds after a SET that failed or read back otherwise"]


def sessions(n):
    def check(b):
        got = sum(1 for c in b.calls() if c["tool"] == "ssh" and c.get("op") == ["uptimes"])
        return [] if got == n else [f"{got} uptime sessions, want {n}"]
    return check


def lapsed_mid_phase(work, name, plan, state, at):
    """The reservation lapses inside phase STATE, after its read back: the run stops there with no board call
    while lapsed, and restores once renewed."""
    b = Bench(os.path.join(work, name), plan)
    b.fault(f"{state} load-check lapse {at}")
    rc = b.start()
    b.settle()
    why = [] if rc == 1 else [f"exit {rc}, want 1"]
    if (last := b.last_intent()) != state:
        why.append(f"the last intent is {last}")
    why += stopped_within(b, b.lapse_mark(), 1.5, "the lapse")
    b.renew_and_restore(why)
    return why + b.as_before()


def stopped_within(b, mark, secs, what):
    """The run's restore began within SECS of the call MARK (on the clock)."""
    if mark is None:
        return [f"{what} never came"]
    first = next((c["vt"] for c in b.calls() if c["state"] == "restore" and c["vt"] >= mark["vt"]), None)
    if first is None:
        return [f"no restore after {what}"]
    late = first - mark["vt"]
    return [f"the restore began {late:.2f} s after {what}, more than {secs} s"] if late > secs else []


def within_entry(b, state):
    """The run stopped in STATE's entry: its restore began by the entry's deadline (ENTRY s, its commands)."""
    at = next(r["at"] for r in b.journal() if r.get("rec") == "intent" and r["to"] == state)
    return stopped_within(b, {"vt": at}, ENTRY + 1.0, f"{state}'s start")


def only_state_calls(b):
    """The restore found a board in another boot: it read the boards' state, and made no undo on them."""
    ops = [(c.get("op") or [""])[0] for c in b.board_calls() if c["state"] == "restore"]
    return [f"the restore called {sorted(set(ops) - {'state'})} on a board in another boot"] if set(ops) - {
        "state"} else []


def reader_first(b):
    """The playback stopped once the reader was gone: a record never holds its stopped URBs."""
    ops = [(c.get("op") or [""], c.get("out") or "") for c in b.calls()
           if c["tool"] == "systemctl"]
    stop = next((n for n, (op, _) in enumerate(ops) if op[0] == "stop" and any("-aplay" in x for x in op)), None)
    if stop is None:
        return ["the playback was never stopped"]
    read = [out for op, out in ops[:stop] if op[0] == "show" and op[1].endswith("-cap.service")]
    gone = read and "ActiveState=inactive" in read[-1]
    return [] if gone else ["the playback stopped with the reader not read as gone"]


def partner_quiet(b):
    """From CAPTURE's intent until the restore no command goes to the partner: a login there can disturb its talker."""
    since = next(c["vt"] for c in b.calls() if c["state"] == "CAPTURE")
    ops = [c.get("op") for c in b.calls() if c["tool"] == "ssh" and c.get("host") == "partner" and c["vt"] >= since
           and c["state"] != "restore"]
    return [f"commands to the partner in the run: {ops}"] if ops else []


def relay_first(b):
    """The relay's client starts before the bridge's load, which would hold up its connection."""
    ops = [(c.get("op") or [c.get("unit", "")])[0] for c in b.calls() if c["tool"] in ("ssh", "systemd-run")]
    relay = next((n for n, x in enumerate(ops) if x.endswith("-iperf-relay")), None)
    return [] if relay is not None and relay < ops.index("start-load") else ["the relay's client not before the load"]


def unreserved_first(work):
    """The reservation check names no board before RESERVED's intent: no intent, nothing changed."""
    b = Bench(os.path.join(work, "unreserved-first"))
    b.fault("START lock-check unnamed")
    rc = b.start()
    b.settle()
    why = [] if b.fired() else ["the fault never fired"]
    if rc != 3:
        why.append(f"exit {rc}, want 3")
    if intents := [r["to"] for r in b.journal() if r.get("rec") == "intent"]:
        why.append(f"intents journaled: {intents}")
    return why + b.as_before()


def lapsed_in_readback(work, state):
    """The reservation lapses at the last board call of STATE's read back: its result says the reservation
    no, the run stops there with no board call while lapsed, and restores once renewed."""
    b = Bench(os.path.join(work, f"{state}-lapse-readback"))
    b.fault(f"{state} load-check lapse 1")
    rc = b.start()
    b.settle()
    why = [] if rc == 1 else [f"exit {rc}, want 1"]
    if (last := b.last_intent()) != state:
        why.append(f"the last intent is {last}")
    if [r["guard"] for r in b.journal() if r.get("rec") == "result" and r["to"] == state] != ["no"]:
        why.append(f"{state}'s result does not say the reservation no")
    b.renew_and_restore(why)
    return why + b.as_before()


def restore_lapse_case(work):
    """TERM in BOUND; the reservation lapses at the restore's first board call: no other board call, NOT
    RESTORED, the note kept; renewed, --restore restores."""
    b = Bench(os.path.join(work, "restore-lapse"))
    b.fault("BOUND term", "restore state lapse 1")
    rc = b.start()
    b.settle()
    why = [] if rc == 1 else [f"exit {rc}, want 1"]
    b.renew_and_restore(why)
    return why + b.as_before()


def guarded_case(work, name, faults, plan=HELD):
    """FAULTS end in a KILL of the runner (while a command is in flight, or it restores): the
    guard ends the runner's scope before it restores, so a late command changes nothing after the restore."""
    b = Bench(os.path.join(work, name), plan)
    b.fault(*faults)
    rc = b.start()
    b.settle()
    why = [] if rc == -signal.SIGKILL else [f"exit {rc}, want {-signal.SIGKILL}"]
    why += [f"the fault {n} never fired" for n in range(len(faults)) if not b.fired(n)]
    return why + b.as_before()


def replay_case(work):
    """A completed journal with the note left beside it (a crash between the two), and a later session's
    binding on the bridge: --restore removes the note, contacts no board, undoes nothing."""
    b = Bench(os.path.join(work, "replay-completed"))
    b.start()
    b.settle()
    with open(os.path.join(b.o, "RECOVERY"), "w") as f:
        f.write("left by a crash\n")
    os.remove(os.path.join(b.o, "restore.end"))
    with open(os.path.join(b.w, "boards.json")) as f:
        st = json.load(f)
    st["bridge"]["inputs"][1].update(tk="020000fffe000009", tu=2)
    with open(os.path.join(b.w, "boards.json"), "w") as f:
        json.dump(st, f)
    before = len(b.board_calls())
    r = b.restore()
    why = [] if r == 0 else [f"--restore exited {r}, want 0"]
    if len(b.board_calls()) != before:
        why.append(f"{len(b.board_calls()) - before} board calls replaying a completed journal")
    if b.world()["inputs"][1]["tk"] != "020000fffe000009" or b.recovery():
        why.append("the later session's binding was undone, or the note kept")
    return why


def refused_restore(work, name, edit):
    """A run stopped by a lapse in SIM (the note kept), renewed; EDIT(bench) makes the run's records or bench
    not the run's: --restore refuses (2), contacts no board, keeps the note; the true ones then restore."""
    b = Bench(os.path.join(work, name))
    b.fault("SIM lapse")
    b.start()
    b.settle()
    os.remove(os.path.join(b.w, "unreserved"))
    os.remove(os.path.join(b.w, "fault"))
    bench, undo = edit(b)
    before = len(b.board_calls())
    r = b.restore(bench)
    why = [] if r == 2 else [f"--restore exited {r}, want 2 (refused)"]
    if len(b.board_calls()) != before:
        why.append(f"{len(b.board_calls()) - before} board calls by a refused restore")
    if not b.recovery():
        why.append("the note is gone")
    undo(b)
    if (r := b.restore()) != 0:
        why.append(f"--restore with the run's own records exited {r}")
    b.settle()
    return why + b.as_before()


def swapped_bench(b):
    text = open(os.path.join(b.w, "bench.env")).read()
    text = text.replace("BRIDGE_SSH=bridge", "BRIDGE_SSH=@").replace("PARTNER_SSH=partner", "PARTNER_SSH=bridge")
    with open(os.path.join(b.w, "swapped.env"), "w") as f:
        f.write(text.replace("BRIDGE_SSH=@", "BRIDGE_SSH=partner"))
    return "swapped.env", lambda b: None


def empty_journal(b):
    j = os.path.join(b.o, "journal.jsonl")
    shutil.copy(j, j + ".kept")
    open(j, "w").close()
    return "bench.env", lambda b: os.replace(j + ".kept", j)


def bench_case(work, name, edit, want):
    """The bench file or plan edited: the run refused (2) or stopped before any change (3), no intent."""
    b = Bench(os.path.join(work, name))
    edit(b)
    rc = b.start()
    why = [] if rc == want else [f"exit {rc}, want {want}"]
    if os.path.exists(os.path.join(b.o, "journal.jsonl")) and b.last_intent() is not None:
        why.append(f"an intent was made: {b.last_intent()}")
    if b.board_calls():
        why.append(f"{len(b.board_calls())} board calls")
    return why + ([f"not as before: {b.diff()}"] if b.diff() else [])


def bench_line(key, value):
    def edit(b):
        p = os.path.join(b.w, "bench.env")
        text = open(p).read()
        open(p, "w").write("".join(f"{key}={value(b.w)}\n" if x.startswith(f"{key}=") else x
                                   for x in text.splitlines(True)))
    return edit


def plan_edit(change):
    def edit(b):
        p = os.path.join(b.w, "plan.json")
        plan = json.load(open(p))
        change(plan)
        json.dump(plan, open(p, "w"))
    return edit


def cases(work):
    """Every case: (name, function)."""
    c = [("clean held", lambda: clean_case(
             work, "clean-held", check=lambda b: reader_first(b) + partner_quiet(b) + relay_first(b))),
         ("clean none", lambda: clean_case(work, "clean-none", NONE)),
         ("load-start TERM: the reader gone before the playback stops", lambda: stopped_case(
             work, "reader-first", "load-start load-check term", "load-start", check=reader_first)),
         ("the reservation unnamed before the first intent: no intent", lambda: unreserved_first(work)),
         ("control: a lapse in its read back, before the reservation's check", lambda: lapsed_in_readback(
             work, "control")),
         ("board commands 0.6 s: probe 0 late, before 5 s", lambda: late_probe_case(work, "late-probe", 0.6, True)),
         ("board commands 2.6 s: probe 0 not before 5 s", lambda: late_probe_case(work, "past-probe", 2.6, False)),
         ("BOUND unlocked once: bound again after a SET and GET, CLEAN",
          lambda: clean_case(work, "bound-unlocked", fault="BOUND listener unlocked 1")),
         ("a partial anchor answer: the session abandoned, a new one, CLEAN",
          lambda: clean_case(work, "anchor-partial", fault="CAPTURE uptimes partial 1"))]
    c += [(f"{s} {k}", lambda s=s, k=k: fault_case(work, s, k)) for s in STATES for k in KINDS]
    c += [(f"{s} lock-check {k}", lambda s=s, k=k: fault_case(work, s, k, op="lock-check"))
          for s in ("STAGED", "BOUND", "load-start") for k in ("fails", "hangs", "empty", "garbage")]
    c += [(f"{s} lock-check unnamed", lambda s=s: fault_case(work, s, "unnamed", op="lock-check")) for s in STATES]
    c += [(f"{s}: a lapse after its read back", lambda s=s: lapsed_mid_phase(work, f"{s}-lapse-late", HELD, s, "3"))
          for s in (x["name"] for x in HELD["phases"])]
    c += [("B0.3 short", lambda: stopped_case(work, "B0.3-short", "B0.3 burst-result short", "B0.3")),
          ("STACK: the restart fails, the old stack runs", lambda: stopped_case(work, "stack-fails",
                                                                              "STACK stack fails", "STACK")),
          ("BOUND: the listener read empty once: no second bind", lambda: stopped_case(
              work, "listener-empty", "BOUND listener empty 1", "BOUND", check=one_bind)),
          ("FORMAT: SET fails with a good GET after: no bind", lambda: stopped_case(
              work, "format-setfail", "FORMAT setfmt setfail", "FORMAT", check=no_bind)),
          ("FORMAT: GET reads another format: no bind", lambda: stopped_case(
              work, "format-other", "FORMAT getfmt other-format", "FORMAT", check=no_bind)),
          ("BOUND: SET fails before the bind: no bind", lambda: stopped_case(
              work, "bound-setfail", "BOUND setfmt setfail", "BOUND", check=no_bind)),
          ("SNAPSHOT: an RX answer without its talker", lambda: stopped_case(
              work, "snapshot-rx", "SNAPSHOT rx incomplete", "SNAPSHOT")),
          ("SNAPSHOT: a state without its boot", lambda: stopped_case(
              work, "snapshot-state", "SNAPSHOT state incomplete", "SNAPSHOT")),
          ("CAPTURE: systemctl show empty: no unit taken as running", lambda: stopped_case(
              work, "capture-show-empty", "CAPTURE systemctl.show empty", "CAPTURE")),
          ("STAGED: a staged file's hash differs", lambda: stopped_case(
              work, "staged-hash", "STAGED put bad-hash", "STAGED")),
          ("load-start: the pollers start and end at once", lambda: stopped_case(
              work, "pollers-lost", "load-start systemd-run lost", "load-start")),
          ("load-start: the ssh poller never succeeds", lambda: stopped_case(
              work, "poller-fails", "unit loadavg fails", "load-start")),
          ("load-start: no relay interval within the entry", lambda: stopped_case(
              work, "relay-late", "unit iperf3-log late", "load-start",
              check=lambda b: within_entry(b, "load-start"))),
          ("load-start: the relay's client at half its rate", lambda: stopped_case(
              work, "relay-slow", "unit client slow-client", "load-start",
              check=lambda b: within_entry(b, "load-start"))),
          *[(f"{s}: a runner that asks the partner: not sent, not graded", lambda s=s: asked_partner_case(work, s))
            for s in ("load-start", "END")],
          ("B0.3: the load probe in the phase finds no load, after its entry did", lambda: stopped_case(
              work, "probe-load", "B0.3 load-check garbage 2+", "B0.3", check=lambda b: [] if (
                  "B0.3: the load probe answered unknown" in open(os.path.join(b.o, "run.log")).read())
              else ["not stopped by the load probe"])),
          ("restore lapse after its first board call", lambda: restore_lapse_case(work)),
          ("KILL with a SET in flight", lambda: guarded_case(work, "kill-late-set",
                                                             ["FORMAT setfmt slow", "FORMAT setfmt kill"])),
          ("KILL in the restore: the guard restores", lambda: guarded_case(
              work, "restore-kill", ["BOUND term", "restore mediad-halt kill"])),
          ("TERM in the restore: ignored, restored", lambda: stopped_case(
              work, "restore-term", ["BOUND term", "restore stop term"], "BOUND")),
          ("a completed journal with the note left", lambda: replay_case(work)),
          ("--restore with the bench's hosts swapped", lambda: refused_restore(work, "swapped", swapped_bench)),
          ("--restore with an empty journal and the note", lambda: refused_restore(work, "lostnote",
                                                                                 empty_journal))]
    c += [(f"restore {k}", lambda k=k: restore_case(work, f"restore-{k}", [f"restore {k}"])) for k in
          ("fails", "empty", "garbage")]
    c += [("restore: systemctl show empty", lambda: restore_case(work, "restore-show-empty",
                                                                 ["restore systemctl.show empty"])),
          ("restore: a unit stays deactivating", lambda: restore_case(
              work, "restore-deactivating", ["restore systemctl.stop deactivating"], at="control")),
          ("restore: the partner's stop leaves 7", lambda: restore_case(work, "restore-left-partner",
                                                                       ["restore stop left 1"])),
          ("restore: the bridge's stop leaves 7", lambda: restore_case(work, "restore-left-bridge",
                                                                      ["restore stop left 2"])),
          ("restore: an input's binding not read", lambda: restore_case(work, "restore-rx",
                                                                       ["restore rx incomplete"])),
          ("restore: a board in another boot", lambda: restore_case(work, "restore-boot", ["restore state boot"],
                                                                     check=only_state_calls)),
          ("restore: the change log unwritable", lambda: restore_case(
              work, "restore-nolog", ["BOUND nolog"],
              fixed=lambda b: os.rmdir(os.path.join(b.o, "changes.log")))),
          ("END's restore: the reservation lapses before the final check", lambda: end_restore_case(
              work, "final-guard", "restore rx lapse 4")),
          ("END's restore: the journal unwritable before its result", lambda: end_restore_case(
              work, "final-journal", "restore rx journal 4"))]
    c += [("PARTNER_EID the bridge's", lambda: bench_case(work, "dup-eid", bench_line(
              "PARTNER_EID", lambda w: "020000fffe000002"), 2)),
          ("PARTNER_SSH the bridge's", lambda: bench_case(work, "dup-ssh", bench_line(
              "PARTNER_SSH", lambda w: "bridge"), 2)),
          ("LOCK_CHECK empty", lambda: bench_case(work, "lock-empty", bench_line("LOCK_CHECK", lambda w: ""), 2)),
          ("LOCK_CHECK not executable", lambda: bench_case(work, "lock-noexec", bench_line(
              "LOCK_CHECK", lambda w: f"{w}/bench.env"), 3)),
          ("LOCK_CHECK a command, not a path", lambda: bench_case(work, "lock-command", bench_line(
              "LOCK_CHECK", lambda w: "true"), 3)),
          ("LOCK_CHECK blank", lambda: bench_case(work, "lock-blank", bench_line("LOCK_CHECK", lambda w: '"   "'), 3)),
          ("a plan back to no load after a load", lambda: bench_case(work, "plan-unload", plan_edit(
              lambda p: p["phases"][3].update(load="none")), 2)),
          ("a plan that toggles the playback", lambda: bench_case(work, "plan-toggles", plan_edit(
              lambda p: p.update(play="toggles")), 2)),
          ("a plan with a phase's own playback", lambda: bench_case(work, "plan-phase", plan_edit(
              lambda p: p["phases"][1].update(play="none")), 2))]
    return c


def guarded(case):
    """A case's findings; a case that raised is one finding, not the end of the run."""
    try:
        return case()
    except Exception as e:                       # noqa: BLE001 (any error of the case's own is its finding)
        return [f"the case raised {type(e).__name__}: {e}"]


def main():
    a = sys.argv[1:]
    if not a or a[0].startswith("-"):
        print(__doc__, file=sys.stderr)
        return 2
    work = os.path.abspath(a[0])
    jobs = int(a[a.index("-j") + 1]) if "-j" in a else 8
    os.makedirs(work)
    todo = cases(work)
    if "-k" in a:
        word = a[a.index("-k") + 1]
        todo = [(n, f) for n, f in todo if word in n]
    bad = 0
    with ThreadPoolExecutor(jobs) as pool:
        for name, why in zip([n for n, _ in todo], pool.map(lambda nf: guarded(nf[1]), todo)):
            bad += bool(why)
            print(f"{'FAIL' if why else 'ok  '} {name}{': ' + '; '.join(why) if why else ''}", flush=True)
    print(f"runner-faults: {len(todo)} cases, " + (f"{bad} not as stated" if bad else "all as stated"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
