#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""mutate.py: no change to a CLEAN run's evidence leaves it CLEAN, on the relations alone and with the replay.

    mutate.py FIXTURE_DIR WORK_DIR [--pairs N] [--seed S]      exit 0: every mutant DEFECT or INCOMPLETE

From the four files of a CLEAN run (fixture.py makes them, and FIXTURE_DIR/plan.json, the PLAN it is graded
with), every single mutant: each line deleted, copied, swapped with the next or cut in half; each key at any
depth, list elements included, removed, nulled, negated, retyped or incremented; each file without its last
newline. Then every pair of increments within one line of sec.jsonl, and N random pairs of any mutants
(default 10 000, seed 1). A mutant that grades CLEAN means a key or line whose change nothing checks.

Each mutant is graded twice, counted apart, and never with the footer's sums (V3):
  relations   no integrity check: the relations, and C1 to C3 on the footer, must refuse it, unless it changes
              only keys of REPLAY_ONLY, which the replay alone fixes (listed, not a failure).
  replay      the replay: what the reader writes again from the evidence must refuse it.
In both, a mutant that moves only a time the rules allow anywhere in a window (WINDOWED: probe 0's, a CAPTURE
open's) may grade CLEAN if its new time is inside that window as this file reads it from the journal (listed,
not a failure); regress.py grades each window's edges.
"""
import argparse
import copy
import json
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import grade  # noqa: E402

KEEPS_LINES = {"remove", "null", "negate", "retype", "increment", "truncate"}   # mutants that keep the line count
REPLAY_ONLY = {("dev",), ("ramp_bits",),            # sec.jsonl's keys that only the replay fixes: how to read
               ("stop_inflight",), ("other_ep_stopped",)}  # the capture again, and the stops at a close (at most
MODES = ("relations", "replay")                       # those in flight)
PROBE_EVERY = 5


def text_of(lines, cut=False):
    return "\n".join(lines) + ("\n" if lines and not cut else "")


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


def label(m):
    path = "".join(f"[{p}]" if type(p) is int else f".{p}" for p in m[3]).lstrip(".")
    return f"{m[0]}:{m[1] + 1} {m[2]} {path}".rstrip()


def generate(texts, lines):
    """Every single mutant: (file, line index, op, key path, the file's new lines)."""
    out = []
    for name in grade.FILES:
        ls = lines[name]
        for i, line in enumerate(ls):
            candidates = [("delete", ls[:i] + ls[i + 1:]), ("duplicate", ls[:i + 1] + [line] + ls[i + 1:])]
            if i + 1 < len(ls):
                candidates.append(("swap", ls[:i] + [ls[i + 1], line] + ls[i + 2:]))
            candidates.append(("truncate", ls[:i] + [line[:len(line) // 2]] + ls[i + 1:]))
            out += [(name, i, op, (), new) for op, new in candidates if text_of(new) != texts[name]]
            obj = json.loads(line)
            for path, value in paths(obj):
                for op in field_ops(value):
                    changed = field_change(obj, path, op)
                    if changed != obj:                    # a change of value, not only of its text (-0, 1.50)
                        new = ls[:i] + [json.dumps(changed, separators=(",", ":"))] + ls[i + 1:]
                        out.append((name, i, op, path, new))
        if text_of(ls, True) != texts[name]:
            out.append((name, -1, "cut", (), ls))
    return out


def replay_only(m):
    return m[0] == "sec.jsonl" and m[3] in REPLAY_ONLY


def windowed(originals, m):
    """M moves only probe 0's time inside [its phase's intent, the earlier of a + 5 s and the next intent), or a
    CAPTURE open's inside [CAPTURE's intent, t0 - 1): windows the rules allow it anywhere in (EVIDENCE.md)."""
    if m[0] != "journal.jsonl" or m[2] != "increment" or m[3] != ("time",):
        return False
    j = [json.loads(line) for line in originals["journal.jsonl"]]
    r, t = j[m[1]], json.loads(m[4][m[1]])["time"]
    intents = [x for x in j if x["rec"] == "intent"]
    where = r.get("phase")
    k = next((i for i, x in enumerate(intents) if x["to"] == where), None)
    if k is None or r["rec"] not in ("probe", "playback") or k + 1 == len(intents):
        return False
    if r["rec"] == "probe":
        first = next(x for x in j if x["rec"] == "probe" and x["phase"] == where)
        return first is r and intents[k]["time"] <= t < min(intents[k]["at"] + PROBE_EVERY, intents[k + 1]["time"])
    t0 = json.loads(originals["sec.jsonl"][0])["t0"]
    return where == "CAPTURE" and r["action"] == "open" and intents[k]["time"] <= t < t0 - 1


def grade_changes(work, plan, originals, changes, ms):
    """Grade the fixture with CHANGES ({file: (lines, cut)}), the mutants MS, in WORK/m in each mode:
    {mode: verdict}."""
    d = os.path.join(work, "m")
    os.makedirs(d, exist_ok=True)
    for name in grade.FILES:
        ls, cut = changes.get(name, (originals[name], False))
        with open(os.path.join(d, name), "w", encoding="utf-8") as f:
            f.write(text_of(ls, cut))
    return {mode: verdict_at(d, plan, ("replay",) if mode == "replay" else ())[0] for mode in MODES}


def compatible(a, b):
    """Two mutants that apply together: other lines, and in one file only those that keep its line count."""
    if (a[0], a[1]) == (b[0], b[1]):
        return False
    return a[0] != b[0] or (a[2] in KEEPS_LINES and b[2] in KEEPS_LINES)


def pair_changes(a, b, originals):
    if a[0] != b[0]:
        return {a[0]: (a[4], a[2] == "cut"), b[0]: (b[4], b[2] == "cut")}
    ls = originals[a[0]][:]
    for m in (a, b):
        ls[m[1]] = m[4][m[1]]
    return {a[0]: (ls, False)}


def increment_pairs(mutations):
    """Every pair of increments within one line of sec.jsonl: the mutants that could keep a relation."""
    inc = {}
    for m in mutations:
        if m[0] == "sec.jsonl" and m[2] == "increment":
            inc.setdefault(m[1], []).append(m)
    return [(x, y) for ms in inc.values() for i, x in enumerate(ms) for y in ms[i + 1:]]


def line_pair(x, y, originals):
    """Both changes X and Y, on the one line they share."""
    ls = originals[x[0]][:]
    ls[x[1]] = json.dumps(field_change(field_change(json.loads(ls[x[1]]), x[3], x[2]), y[3], y[2]),
                          separators=(",", ":"))
    return {x[0]: (ls, False)}


def main():
    ap = argparse.ArgumentParser(usage=__doc__)
    ap.add_argument("fixture")
    ap.add_argument("work")
    ap.add_argument("--pairs", type=int, default=10000)
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    texts = {}
    for name in grade.FILES:
        with open(os.path.join(a.fixture, name), encoding="utf-8") as f:
            texts[name] = f.read()
    originals = {name: text.splitlines() for name, text in texts.items()}
    plan = grade.read_plan(os.path.join(a.fixture, "plan.json"))
    v, why = verdict_at(a.fixture, plan, grade.INTEGRITY)
    if v != "CLEAN":
        print(f"mutate: the fixture is not CLEAN: {why}")
        return 1
    mutations = generate(texts, originals)
    counts = {mode: {"CLEAN": 0, "DEFECT": 0, "INCOMPLETE": 0} for mode in MODES}
    failures, listed = [], []

    def record(changes, *ms):
        for mode, v in grade_changes(a.work, plan, originals, changes, ms).items():
            counts[mode][v] += 1
            if v != "CLEAN":
                continue
            what = " + ".join(label(m) for m in ms)
            if all(windowed(originals, m) for m in ms):
                listed.append(f"     {mode}: {what}: inside its window")
            elif mode == "relations" and all(replay_only(m) for m in ms):
                listed.append(f"     relations: {what}: the replay's alone")
            else:
                failures.append(f"FAIL {mode}: {what}")

    for name in ("evidence.pcap", "evidence.drops"):         # what the replay reads
        os.makedirs(os.path.join(a.work, "m"), exist_ok=True)
        link = os.path.join(a.work, "m", name)
        if not os.path.lexists(link):
            os.symlink(os.path.abspath(os.path.join(a.fixture, name)), link)
    for m in mutations:
        record({m[0]: (m[4], m[2] == "cut")}, m)
    within = increment_pairs(mutations)
    for x, y in within:
        record(line_pair(x, y, originals), x, y)
    rng, made = random.Random(a.seed), 0
    while made < a.pairs:
        x, y = rng.choice(mutations), rng.choice(mutations)
        if compatible(x, y):
            made += 1
            record(pair_changes(x, y, originals), x, y)
    print("\n".join(listed + failures[:50]))
    print(f"mutate: {len(mutations)} single mutants, {len(within)} pairs within a line and {made} random pairs")
    for mode in MODES:
        c = counts[mode]
        print(f"mutate: {mode}: {c['CLEAN']} CLEAN ({sum(f' {mode}: ' in x for x in listed)} listed); "
              f"DEFECT {c['DEFECT']}, INCOMPLETE {c['INCOMPLETE']}")
    print("mutate: " + ("FAILED" if failures else "no CLEAN mutant but those listed, in both modes"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
