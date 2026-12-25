#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""mutate.py: no change to a CLEAN run's evidence leaves it CLEAN.

    mutate.py FIXTURE_DIR WORK_DIR [--pairs N] [--seed S]      exit 0: every mutant DEFECT or INCOMPLETE

From the four files of a CLEAN run (fixture.py makes them), every single mutant: each line deleted, copied,
swapped with the next or cut in half; each key at any depth, list elements included, removed, nulled,
negated, retyped or incremented; each file without its last newline. Then N random pairs of them (default
10 000, seed 1). A mutant that grades CLEAN means a key or line whose change nothing checks.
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


def text_of(lines, cut=False):
    return "\n".join(lines) + ("\n" if lines and not cut else "")


def verdict_at(path):
    try:
        return grade.verdict(grade.Run(path))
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
                    new = ls[:i] + [json.dumps(field_change(obj, path, op), separators=(",", ":"))] + ls[i + 1:]
                    if text_of(new) != texts[name]:
                        out.append((name, i, op, path, new))
        if text_of(ls, True) != texts[name]:
            out.append((name, -1, "cut", (), ls))
    return out


def grade_changes(work, originals, changes):
    """Grade the fixture with CHANGES ({file: (lines, cut)}) in WORK/m."""
    d = os.path.join(work, "m")
    os.makedirs(d, exist_ok=True)
    for name in grade.FILES:
        ls, cut = changes.get(name, (originals[name], False))
        with open(os.path.join(d, name), "w", encoding="utf-8") as f:
            f.write(text_of(ls, cut))
    return verdict_at(d)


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
    v, why = verdict_at(a.fixture)
    if v != "CLEAN":
        print(f"mutate: the fixture is not CLEAN: {why}")
        return 1
    mutations = generate(texts, originals)
    counts, failures = {"CLEAN": 0, "DEFECT": 0, "INCOMPLETE": 0}, []

    def record(v, labels):
        counts[v] += 1
        if v == "CLEAN":
            failures.append("FAIL " + " + ".join(labels))

    for m in mutations:
        record(grade_changes(a.work, originals, {m[0]: (m[4], m[2] == "cut")})[0], [label(m)])
    rng, made = random.Random(a.seed), 0
    while made < a.pairs:
        x, y = rng.choice(mutations), rng.choice(mutations)
        if compatible(x, y):
            made += 1
            record(grade_changes(a.work, originals, pair_changes(x, y, originals))[0], [label(x), label(y)])
    if failures:
        print("\n".join(failures[:50]))
    print(f"mutate: {len(mutations)} single mutants and {made} pairs, {counts['CLEAN']} CLEAN; "
          f"DEFECT {counts['DEFECT']}, INCOMPLETE {counts['INCOMPLETE']}")
    print("mutate: " + ("FAILED" if failures else "all non-CLEAN"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
