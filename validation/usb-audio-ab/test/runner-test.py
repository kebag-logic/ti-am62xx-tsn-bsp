#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""runner-test.py WORK_DIR [NAME]: run-ab.py on desk.py's scripted bench; exit 0: each row (with NAME in it) as stated.

controls   whole runs, CLEAN by grade.py; their commands are a fixed list.
latch      25 anomalies at 7 moments: nothing starts once one is written; TERM to the reader, two saves, the stops.
answers    each command fails, hangs, answers empty or garbled; each fact of a board wrong or missing. In READY nothing
           is started; later it is a stop as above. A failed save is "unavailable", and the other is made.
signals    TERM in each state, KILL, and a label used before.
mutants    run-ab.py with one rule removed: the row named fails.
"""
import contextlib
import json
import multiprocessing
import os
import pathlib
import signal
import sys

sys.path[:0] = [str(d) for d in pathlib.Path(__file__).resolve().parents[:2]]
import desk  # noqa: E402
import fixture  # noqa: E402
import grade  # noqa: E402
from desk import LEAD, T0  # noqa: E402

CONTROL, FULL = fixture.phase("control", 6, load="none"), fixture.phase("full", 7)
PLANS = {"control": fixture.plan("held", CONTROL), "full": fixture.plan("held", CONTROL, FULL),
         "silent": fixture.plan("none", CONTROL, FULL)}
START, END = T0 + 6, T0 + 13
MOMENTS = {"before the lead": T0 - 1.5, "in the control's last second": T0 + 5.3, "50 ms before the start": T0 + 5.95,
           "inside the start": T0 + 6.01, "in the hold": T0 + 9.3, "in the last second": T0 + 12.4,
           "between END and the footer": T0 + 13.1}
READY = ["sudo", "list-units", "lock", "bridge state", "getfmt", "rx", "partner state"]
SAVES = ["TERM cap", "bridge save", "partner save"]
STOPS = ["stop arecord", "stop aplay", "stop sampler", "stop load", "bridge stop"]
WHOLE = [*READY, "unit cap", "unit arecord", "unit aplay", "unit sampler", "bridge uptimes", "unit load",
         "bridge start-load", "TERM cap", "bridge uptimes", *SAVES[1:], *STOPS]
UNUSED = {"control": ("unit load", "bridge start-load", "stop load"), "silent": ("unit aplay", "stop aplay")}
W = pathlib.Path(sys.argv[1]).resolve()


# ---- what a row must end as: the claims that do not hold ----
failed = lambda claims: [claim for claim, holds in claims.items() if not holds]
text = lambda d, name: (d.o / name).read_text() if (d.o / name).exists() else ""
commands = lambda d: [x for _, x in d.calls if x != "is-active"]
not_ready = lambda d, rc: failed({f"exit {rc}": rc == 2, f"READY alone: {commands(d)}": not {*commands(d)} - {*READY}})


def clean(d, rc, plan="full"):
    return failed({f"exit {rc}": rc == 0, "SAVED": '"SAVED"' in text(d, "journal.jsonl"),
                   f"its commands: {commands(d)}": commands(d) == [x for x in WHOLE if x not in UNUSED.get(plan, ())]})


def stopped(d, rc, shown, says, late=0.5):
    """A stop at most LATE s after SHOWN, the time its reason could be seen; stop.txt SAYS why."""
    why = text(d, "stop.txt") or "0 no stop.txt"
    ends = [x for x in commands(d) if x in SAVES or x.startswith("stop ") or x == "bridge stop"]
    after = [x for t, x in d.calls if t > shown + 1e-6 and (x.startswith("unit ") or x == "bridge start-load")]
    return failed({f"exit {rc}": rc in (4, 5), "no SAVED": '"SAVED"' not in text(d, "journal.jsonl"),
                   f"{says!r} in {why!r}": says in why and 0 < float(why.split()[0]) <= shown + late,
                   f"nothing started after it: {after}": not after,
                   f"the saves before the stops: {ends}": ends[:3] == SAVES and not {*ends[3:]} & {*SAVES},
                   "two commands to the partner": sum(x.startswith("partner") for x in commands(d)) == 2})


def save_failed(d, rc, who, why):
    """WHO's save says WHY it does not count, the other is whole, and the stops still follow."""
    other = text(d, f"save-{'partner' if who == 'bridge' else 'bridge'}.txt")
    return failed({f"exit {rc}": rc == 5, "no SAVED": '"SAVED"' not in text(d, "journal.jsonl"),
                   f"{why!r} in save-{who}.txt": why in text(d, f"save-{who}.txt"),
                   "the other whole": "as READY read it" in other,
                   f"the stops: {commands(d)}": commands(d)[-len(STOPS):] == STOPS})


# ---- the latch: 25 anomalies, each shown at the time T ----
added = lambda name, line: lambda d, t: d.write(t, name, line + "\n")
silent = lambda unit: lambda d, t: d.at(t, lambda: d.held.add(unit))


def risen(counter):
    def arrange(d, t):
        d.sampled = t % 1
        d.at(t - 0.001, lambda: d.counters.update({counter: d.counters[counter] + 1}))
    return arrange


DIES = {T0 - 1.5: "cap", T0 + 5.3: "aplay", T0 + 9.3: "load", T0 + 12.4: "sampler"}
ANOMALIES = [                                             # what, how it is made, stop.txt's word for it, seen after
    *[(f"a {ev} event", added("events.jsonl", f'{{"ev":"{ev}","t":1.0}}'), ev, 0) for ev in (
        "slip", "silent_start", "unknown")],
    *[(f"a record's {k}", added("sec.jsonl", '{"rec":"sec",%s}' % part), k, 0) for k, part in (
        ("silent", '"in":{"silent":1}'), ("pkt_err", '"in":{"pkt_err":2}'), ("pkt_empty", '"out":{"pkt_empty":1}'),
        *((k, f'"{k}":1') for k in ("other_ep_err", "host_stalls", "usbmon_dropped")))],
    ("a slip's line", added("slips.jsonl", '{"t":1.0,"step":67}'), "slips.jsonl", 0),
    *[(f"{c} risen", risen(c), c, 0) for c in fixture.COUNTERS],
    ("a cut sample", added("board-raw.txt", "1004.50 6d1e2c3a-0000"), "not a whole sample", 0),
    ("a cut record", added("sec.jsonl", '{"rec":"sec","t":'), "not a record", 0),
    ("a dead unit", lambda d, t: d.at(t, lambda: d.units.update({DIES.get(t, "arecord"): False})), "not running", 1),
    ("the reader silent", silent("cap"), "", 4), ("the sampler silent", silent("sampler"), "no sample", 4)]


def latch_rows():
    for name, arrange, says, wait in ANOMALIES:
        for moment, t in MOMENTS.items():
            mute = name == "the reader silent"            # it has a second from T0 on; no footer: the wait for it
            shown, late = max(t, T0 * mute) + wait, 16 if mute and t > END - 2 else 0.5
            yield f"latch: {name} {moment}", lambda d, a=arrange, t=t: a(d, t), (
                lambda d, rc, s=shown, w=says, late=late: stopped(d, rc, s, w, late))


# ---- the answers ----
fault = lambda name, kind, nth=1: lambda d: d.faults.setdefault(name, {}).update({nth: kind})
ends = lambda judge, *args: lambda d, rc: judge(d, rc, *args)


def change(name, key, value, t=None):
    """The bench's attribute NAME, or its KEY, is VALUE; from the time T on when one is given."""
    def do(d):
        setattr(d, name, value if key is None else {**getattr(d, name), key: value})
    return lambda d: do(d) if t is None else d.at(t, lambda: do(d))


KINDS = ("fails", "hangs", "empty", "garbled")
WRONG = {
    "bridge": {"id": "02:00:00:00:00:09", "boot": "none", "build": "", "missing-tools": "tc,none", "run_processes": "2",
               "gptp": "port_state=LISTENING locked=0", "staged": "none", "iperf3": "running", "loops-refused": "yes",
               "listener1_locked": "0"},
    "partner": {"id": "02:00:00:00:00:09", "boot": "", "iperf3": "none", "milan-mediad": "milan-mediad: x -s",
                **dict.fromkeys(desk.SENT, "")}}


def answer_rows():
    said_nothing = (("sudo", "empty"), ("sudo", "garbled"), ("list-units", "empty"))       # as when they answer well
    rows = [(f"{x} {kind}", fault(x, kind), not_ready) for x in READY for kind in KINDS
            if (x, kind) not in said_nothing]
    rows += [(f"{x} {kind}", fault(x, kind), ends(stopped, t + 1, "", 61)) for x, t, kinds in (
        *((f"unit {u}", T0 - LEAD, KINDS[:2]) for u in ("cap", "arecord", "aplay", "sampler")),
        ("unit load", START, KINDS[:2]), ("bridge start-load", START, KINDS), ("bridge uptimes", T0 - 2, KINDS),
        ("TERM cap", END, KINDS[:2])) for kind in kinds]
    for kind in KINDS:
        rows += [(f"the last uptimes {kind}", fault("bridge uptimes", kind, 2), ends(stopped, END + 1, "uptime", 62)),
                 *((f"is-active {kind} from {t - T0} s on", change("ill", None, ("is-active", t, kind)),
                    ends(stopped, t + 1, "not running", 11)) for t in (T0 - 2, T0 + 9)),
                 *((f"{who} save {kind}", fault(f"{who} save", kind), ends(save_failed, who, "unavailable"))
                   for who in ("bridge", "partner"))]
    rows += [(f"{x} {kind}", fault(x, kind), clean) for x in STOPS for kind in KINDS[:2]]
    rows += [(f"the {who}'s {k} {'wrong' if v else 'missing'}", change("facts", who, {k: v and f"{k} {v}\n"}),
              not_ready) for who, facts in WRONG.items() for k, wrong in facts.items() for v in {wrong, ""}]
    rows += [(f"the partner's {k} {'risen' if v else 'missing'} in its save", change("saved", k, v),
              ends(save_failed, "partner", k)) for k in desk.SENT for v in (9, None)]
    rows += [(f"the load's {way or 'relay'} too slow", change("mbps", way, 4.9 if way else 0),
              ends(stopped, START + 1, "not read back", 3.5)) for way in desk.LOGS]
    rows += [(f"the bridge's load {load} from {t - T0} s on", change("load", None, load, t),
              ends(stopped, t + 3, "unknown")) for load, t in (((6, 1), T0 + 8), ((7, 0), T0 + 8), ((1, 0), T0 - 1))]
    rows += [("both boards in another boot", change("boot", None, fixture.BOOT.replace("6d", "77"), T0 + 9.3),
              ends(stopped, T0 + 9.5, "another boot")),
             ("nothing of the relay's load at the partner", change("arrived", None, "Accepted connection\n"),
              ends(save_failed, "partner", "nothing of the relay"))]
    return [(f"answers: {name}", *row) for name, *row in rows]


def signal_rows():
    term = lambda t, s=signal.SIGTERM: lambda d: d.at(t, lambda: os.kill(os.getpid(), s))
    yield "signals: TERM in READY", term(T0 - LEAD - 1.5), not_ready
    for state, t in (("CAPTURE", T0 - 5), ("the control", T0 + 2), ("the start", START + 0.1), ("the hold", T0 + 9),
                     ("END", END + 0.5)):
        yield f"signals: TERM in {state}", term(t), ends(stopped, t, "SIGTERM")
    yield "signals: TERM after END", term(END + 1.3), clean
    yield AFTER[0], term(T0 + 9, signal.SIGKILL), clean
    yield AFTER[1], lambda d: None, lambda d, rc: failed({f"exit {rc}": rc == 2, f"no {d.calls}": not d.calls})


AFTER = ("signals: KILL in the hold", "signals: a label used before")     # both on one label, after the rest
CONTROLS = [(f"controls: {p}", lambda d: None, ends(clean, p)) for p in PLANS]
ROWS = {name: how for name, *how in (*CONTROLS, *latch_rows(), *answer_rows(), *signal_rows())}
MUTANTS = {                                               # the rule gone: its text, the text instead, a row that fails
    "no latch in the waits": ("self.latch()\n            if done", "if done", "a slip event in the hold"),
    "an anomaly does not stop": ("check(not self.stopped, self.stopped)", "pass", "a slip event in the hold"),
    "no latch before the start": ("self.latch()\n        check(not self.stopped and not self.over,", "check(True,",
                                  "a slip event inside the start"),
    "a stop before the saves": ("saved = [tried(self.save", "self.need('', ['systemctl', '--user', 'stop', "
                                "self.units['arecord']]); saved = [tried(self.save", "a slip event in the hold"),
    "a counter not watched": ("grade.COUNTERS if s", "grade.COUNTERS[:-2] if s", "late_timestamp risen in the hold"),
    "the reader's events ignored": ('e.get("ev") not in NOTES', "False", "a silent_start event in the hold"),
    "an empty answer accepted": ("rc == 0 and want(out)", "rc == 0 and (not out or want(out))", "lock empty"),
    "SAVED after a stop": ("not self.stopped and saved ==", "saved ==", "a slip event in the hold"),
    "a dead unit ignored": ('state != "active"', 'state == "?"', "a dead unit in the hold"),
    "READY without the MAC": ('":".join(eid[i:i + 2] for i in (0, 2, 4, 10, 12, 14))', '".*"', "the bridge's id wrong"),
    "the sender's counters unread": ("self.was[who].items() if now", "() if now", "talker_late risen in its save"),
    "old data ignored": ("- self.sampled > FRESH", "- self.sampled > 999", "the sampler silent in the hold")}


def one(name, mutant=None, label="killed"):
    """The row NAME on run-ab.py, or on its MUTANT: the row's name, whether it ended right, the claims that failed."""
    plan = name.split()[-1] if name.startswith("controls") else "full"
    runner, (old, new, _) = W / "tool/run-ab.py", MUTANTS.get(mutant, ("", "", ""))
    d = desk.Desk(W / plan, PLANS[plan], W / "out" / label)
    ROWS[name][0](d)
    with open(W / f"{label}.log", "w", encoding="utf-8") as log, contextlib.redirect_stdout(log):
        exec(runner.read_text().replace(old, new), module := {"__name__": "run_ab", "__file__": runner})
        rc = module["main"]([str(W / "bench.env"), label, str(W / f"{plan}.json")], d)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)         # the pool ends its workers by it
    why = ROWS[name][1](d, rc)
    return (f"mutants: {mutant} ({name})", bool(why), why) if mutant else (name, not why, why)


def main():
    desk.tool(W)
    os.environ["USBISO_RAMP"] = str(W / "tool/build/usbiso-ramp")
    for plan, p in PLANS.items():
        (W / f"{plan}.json").write_text(json.dumps(p))
    only, source = (*sys.argv, "")[2], (W / "tool/run-ab.py").read_text()
    jobs = [(name, None) for name in ROWS if only in name and name not in AFTER]
    for mutant, (old, _, row) in MUTANTS.items():
        rows = [name for name in ROWS if name.endswith(row)]
        assert source.count(old) == len(rows) == 1, (mutant, source.count(old), rows)
        jobs += [(rows[0], mutant)] if only in f"mutants: {mutant}" else []
    with multiprocessing.get_context("fork").Pool(min(12, len(os.sched_getaffinity(0)))) as pool:
        pool.starmap(fixture.capture, [(str(W / plan), p) for plan, p in PLANS.items()], 1)
        results = pool.starmap(one, [(*job, f"r{n}") for n, job in enumerate(jobs)], 1)
    if not only:                                          # KILL leaves an INCOMPLETE run, its label is then refused
        (p := multiprocessing.get_context("fork").Process(target=one, args=(AFTER[0],))).start()
        p.join()
        verdict = grade.verdict(grade.Run(str(W / "out/killed"), PLANS["full"]))[0]
        why = failed({f"killed: {p.exitcode}": p.exitcode == -9, f"INCOMPLETE: {verdict}": verdict == "INCOMPLETE"})
        results += [(AFTER[0], not why, why), one(AFTER[1])]
    for name, ok, why in results:
        print(f"{'ok  ' if ok else 'FAIL'} {name}" + (f": not {'; not '.join(map(str, why))}" if why else ""))
    bad = sum(not ok for _, ok, _ in results)
    print(f"runner-test: {len(results)} rows " + (f"FAILED: {bad}" if bad else "all as stated"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
