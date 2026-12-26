#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""mutate.py: no change to a CLEAN run's evidence leaves it CLEAN, on the relations alone and with the replay.

    mutate.py FIXTURE_DIR WORK_DIR      exit 0: every mutant DEFECT or INCOMPLETE

From the four files of a CLEAN run (fixture.py makes them, and FIXTURE_DIR/plan.json, the PLAN it is graded
with), every single mutant: each line deleted, copied, swapped with the next or cut in half; each key at any
depth, list elements included, removed, nulled, negated, retyped or incremented; each file cut at every byte.
Then every pair of increments within one line. A mutant that grades CLEAN means a key or line whose change
nothing checks. There is no random choice: every run makes the same mutants.

Each mutant is graded twice, counted apart, and never with the footer's sums (V3):
  relations   no integrity check: the relations, and C1 to C3 on the footer, must refuse it, unless it changes
              only keys of REPLAY_ONLY, which the replay alone fixes (listed, not a failure).
  replay      the replay: what the reader writes again from the evidence must refuse it.
In both, two changes of time are another good run, and CLEAN (listed, not a failure):
  probe 0     moved inside its window; faults.py grades the window's edges.
  a second    the transition to READY, CAPTURE or SAVED made 1 s later, in its second: its `at` and `time` both.
"""
import collections
import concurrent.futures
import copy
import json
import multiprocessing
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import grade  # noqa: E402

# sec.jsonl's keys that only the replay fixes: how to read the capture, how many events it holds, and how many URBs
# (of 1 to 8 packets) carried the playback's packets
REPLAY_ONLY = {("dev",), ("ramp_bits",), ("events",), ("out", "urbs")}
MODES = ("relations", "replay")
BATCH = 200                                   # the mutants a worker takes at a time


def text_of(lines):
    return "".join(line + "\n" for line in lines)


def verdict_at(path, plan, integrity=()):
    try:
        return grade.verdict(grade.Run(path, plan, integrity=integrity))
    except Exception as e:                        # a grader exception is INCOMPLETE
        return "INCOMPLETE", f"grader exception: {e!r}"


def paths(x, prefix=()):
    """Every key path of X, with its value: dict keys and list indexes at any depth."""
    items = x.items() if type(x) is dict else enumerate(x) if type(x) is list else ()
    for key, value in items:
        yield prefix + (key,), value
        yield from paths(value, prefix + (key,))


def field_ops(value):
    if type(value) in (int, float):
        return ["remove", "null", "negate", "retype", "increment"]
    if type(value) in (str, list, dict):
        return ["remove", "null", "retype"]
    return ["remove", "null"]


def field_change(obj, path, op):
    out = copy.deepcopy(obj)
    parent = out
    for part in path[:-1]:
        parent = parent[part]
    key, value = path[-1], parent[path[-1]]
    if op == "remove":
        del parent[key]
    elif op == "null":
        parent[key] = None
    elif op == "negate":
        parent[key] = -value
    elif op == "increment":
        parent[key] = value + 1
    else:                                         # retype
        parent[key] = str(value) if type(value) in (int, float) else 1 if type(value) is str else "x"
    return out


def label(name, i, op, path=()):
    keys = "".join(f"[{p}]" if type(p) is int else f".{p}" for p in path).lstrip(".")
    return f"{name}:{i + 1} {op} {keys}".rstrip()


def singles(name, text):
    """Every single mutant of the file NAME: (its name, the file's new text, the keys changed)."""
    ls = text.splitlines()
    for i, line in enumerate(ls):
        changed = {"delete": ls[:i] + ls[i + 1:], "duplicate": ls[:i + 1] + [line] + ls[i + 1:],
                   "truncate": ls[:i] + [line[:len(line) // 2]] + ls[i + 1:]}
        if i + 1 < len(ls):
            changed["swap"] = ls[:i] + [ls[i + 1], line] + ls[i + 2:]
        for op, new in changed.items():
            if text_of(new) != text:
                yield label(name, i, op), text_of(new), ()
        obj = json.loads(line)
        for path, value in paths(obj):
            for op in field_ops(value):
                new = field_change(obj, path, op)
                if new != obj:                        # a change of value, not only of its text (-0, 1.50)
                    yield label(name, i, op, path), with_line(ls, i, new), (path,)
    for n in range(len(text)):
        yield f"{name} cut to {n} bytes", text[:n], ()


def pairs(name, text):
    """Every pair of increments within one line of the file NAME: the mutants that could keep a relation."""
    ls = text.splitlines()
    for i, line in enumerate(ls):
        obj = json.loads(line)
        numbers = [path for path, value in paths(obj) if type(value) in (int, float)]
        for n, x in enumerate(numbers):
            for y in numbers[n + 1:]:
                new = field_change(field_change(obj, x, "increment"), y, "increment")
                both = " + ".join(label(name, i, "increment", path) for path in (x, y))
                yield both, with_line(ls, i, new), (x, y)


def with_line(lines, i, obj):
    return text_of(lines[:i] + [json.dumps(obj, separators=(",", ":"))] + lines[i + 1:])


def probe0_in_window(text, new):
    """NEW moves only a probe 0, and it is still before its phase's end and its first 5 s."""
    was, now = ([json.loads(line) for line in x.splitlines()] for x in (text, new))
    changed = [(a, b) for a, b in zip(was, now) if a != b]
    (a, b), secs = changed[0], {p["name"]: p["secs"] for p in was[0]["phases"]}
    if len(changed) != 1 or a["rec"] != "probe" or dict(a, time=b["time"]) != b:
        return False
    at = next(r["at"] for r in was if r["rec"] == "intent" and r["to"] == a["phase"])
    first = next(r for r in was if r["rec"] == "probe" and r["phase"] == a["phase"])
    return a is first and a["time"] < b["time"] < at + min(5, secs[a["phase"]])


def another_second(text, new):
    """NEW moves only a transition outside the phases, setup or restore, to the next second."""
    changed = [json.loads(a) for a, b in zip(text.splitlines(), new.splitlines()) if a != b]
    return len(changed) == 1 and changed[0]["rec"] == "intent" and changed[0]["to"] in grade.STATES + ("SAVED",)


JOB = {}       # main()'s work, for its forked workers


def graded(start):
    """The mutants from START on, a batch: ({(mode, verdict): count}, the lines to print)."""
    texts, plan, d = JOB["texts"], JOB["plan"], f"{JOB['work']}/m{os.getpid()}"
    os.makedirs(d, exist_ok=True)
    for name in ("evidence.pcap", "evidence.drops", "events.jsonl"):  # what the replay and before_lead() read
        if not os.path.lexists(f"{d}/{name}"):
            os.symlink(os.path.abspath(f"{JOB['fixture']}/{name}"), f"{d}/{name}")
    counts, lines = collections.Counter(), []
    for name, what, new, keys in JOB["mutants"][start:start + BATCH]:
        for f, text in texts.items():
            with open(f"{d}/{f}", "w", encoding="utf-8") as out:
                out.write(new if f == name else text)
        for mode in MODES:
            v = verdict_at(d, plan, ("replay",) if mode == "replay" else ())[0]
            counts[mode, v] += 1
            if v != "CLEAN":
                continue
            if name == "journal.jsonl" and keys == (("time",),) and probe0_in_window(texts[name], new):
                lines.append(f"     {mode}: {what}: inside its window")
            elif name == "journal.jsonl" and keys == (("at",), ("time",)) and another_second(texts[name], new):
                lines.append(f"     {mode}: {what}: a transition outside the phases, 1 s later")
            elif mode == "relations" and name == "sec.jsonl" and keys and set(keys) <= REPLAY_ONLY:
                lines.append(f"     relations: {what}: the replay's alone")
            else:
                lines.append(f"FAIL {mode}: {what}")
    return counts, lines


def main():
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    fixture, work = sys.argv[1:]
    texts = {}
    for name in grade.FILES:
        with open(os.path.join(fixture, name), encoding="utf-8") as f:
            texts[name] = f.read()
    plan = grade.read_plan(os.path.join(fixture, "plan.json"))
    v, why = verdict_at(fixture, plan, grade.INTEGRITY)
    if v != "CLEAN":
        print(f"mutate: the fixture is not CLEAN: {why}")
        return 1
    one, two = ([(name, *m) for name, text in texts.items() for m in make(name, text)] for make in (singles, pairs))
    JOB.update(texts=texts, plan=plan, fixture=fixture, work=work, mutants=one + two)
    counts, lines = collections.Counter(), []
    with concurrent.futures.ProcessPoolExecutor(min(12, len(os.sched_getaffinity(0))),
                                                multiprocessing.get_context("fork")) as pool:
        for c, more in pool.map(graded, range(0, len(one + two), BATCH)):
            counts += c
            lines += more
    failures = [x for x in lines if x.startswith("FAIL")]
    print("\n".join([x for x in lines if x not in failures] + failures[:50]))
    print(f"mutate: {len(one)} single mutants and {len(two)} pairs within a line")
    for mode in MODES:
        print(f"mutate: {mode}: {counts[mode, 'CLEAN']} CLEAN ({sum(f' {mode}: ' in x for x in lines)} listed); "
              f"DEFECT {counts[mode, 'DEFECT']}, INCOMPLETE {counts[mode, 'INCOMPLETE']}")
    print("mutate: " + ("FAILED" if failures else "no CLEAN mutant but those listed, in both modes"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
