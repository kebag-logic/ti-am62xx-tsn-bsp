#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""live.py: grade.py live, the stop rule, on fixture.py's run cut 6.5 s in, while T-ALT plays.

    live.py WORK_DIR      exit 0: every case as stated

The run so far goes on; it stops on evidence that does not validate, a gap on the wire or evidence too old.
A line still being written, or a transition not yet read back, is not a reason to stop. An underrun is a
defect for the grade, not a reason to stop. Needs usbiso-ramp built at WORK_DIR/usbiso-ramp, or $USBISO_RAMP.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture  # noqa: E402
import grade  # noqa: E402

T0 = fixture.T0
NOW = T0 + 6.5


def cut(full):
    """The four files as they stand at NOW: the seconds written, the journal up to T-ALT's probe, the samples taken."""
    fs = {f: [json.loads(line) for line in open(f"{full}/{f}")] for f in grade.FILES}
    fs["sec.jsonl"] = [r for r in fs["sec.jsonl"] if r["rec"] == "header" or r.get("t", NOW + 1) <= NOW]
    fs["slips.jsonl"] = [s for s in fs["slips.jsonl"] if s["t"] < NOW]
    j = fs["journal.jsonl"]
    fs["journal.jsonl"] = j[:j.index(next(r for r in j if r["rec"] == "probe" and r["phase"] == "talt")) + 1]
    fs["board.jsonl"] = [s for s in fs["board.jsonl"] if s["uptime"] - fixture.UPTIME + T0 <= NOW]
    return fs


def counter_from(fs, key, value, i):
    for s in fs["board.jsonl"][i:]:
        s[key] = value


def went_back(fs):
    counter_from(fs, "playout_jumps", 3, 0)
    counter_from(fs, "playout_jumps", 0, 5)


def not_read_back(fs):
    del fs["journal.jsonl"][-2:]                  # T-ALT's result and probe: its intent waits for the readback


CASES = [
    ("the run so far", None, NOW, 0),
    ("judged 30 s later: the evidence is old", None, NOW + 30, 1),
    ("a gap on the wire", lambda fs: counter_from(fs, "listener1_stream_interrupted", 1, 5), NOW, 1),
    ("an underrun", lambda fs: counter_from(fs, "playout_underruns", 1, 5), NOW, 0),
    ("a counter went back", went_back, NOW, 1),
    ("a second missing", lambda fs: fs["sec.jsonl"].pop(3), NOW, 1),
    ("a transition not yet read back", not_read_back, NOW, 0),
]


def main():
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    w = sys.argv[1]
    os.environ.setdefault("USBISO_RAMP", f"{w}/usbiso-ramp")
    fixture.capture(f"{w}/full", fixture.plan())
    fixture.evidence(f"{w}/full", fixture.plan())
    fails = 0
    for n, (name, edit, now, want) in enumerate(CASES + [("a line still being written", "partial", NOW, 0)]):
        d = f"{w}/case{n}"
        os.makedirs(d, exist_ok=True)
        fs = cut(f"{w}/full")
        if callable(edit):
            edit(fs)
        for f, recs in fs.items():
            fixture.write(f"{d}/{f}", recs)
        if edit == "partial":
            with open(f"{d}/sec.jsonl", "a") as f:
                f.write('{"rec":"sec","t":')
        got = grade.live(d, now)
        fails += got != want
        print(f"{'ok  ' if got == want else 'FAIL'} {name}: exit {got}" + ("" if got == want else f", want {want}"))
    print(f"live: {n + 1} cases " + ("FAILED" if fails else "all as expected"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
