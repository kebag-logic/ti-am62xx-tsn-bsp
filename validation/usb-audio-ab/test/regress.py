#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""regress.py: every way an earlier grader passed a run it should not have, on the evidence of today.

    regress.py WORK_DIR      exit 0: every case graded as stated

Each case is fixture.py's run (control, load-start, B0.3, talt, quiet: 11 s) with one change: an option of
synth-usbmon.py, damage to the capture before usbiso-ramp reads it, or an edit of the evidence files. Each must
grade as stated, and a slip be attributed as stated. The fixture's URB u completes in the second
fixture.T0 + u // 1000: control holds URBs 0-1999, load-start 2000-2999, B0.3 3000-4999, talt 5000-8999 (its
toggle 5250-7750) and quiet 9000-10999. Board sample i is taken 0.7 s before the second i of the run.
Needs usbiso-ramp built at WORK_DIR/usbiso-ramp, or $USBISO_RAMP.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture  # noqa: E402
import grade  # noqa: E402

T0 = fixture.T0


def samples(fs, key, value, frm, to=None):
    """KEY = VALUE in board samples FRM to TO (not included; None: to the last)."""
    for s in fs["board.jsonl"][frm:to]:
        s[key] = value


def second(fs, t):
    return next(r for r in fs["sec.jsonl"] if r.get("t") == T0 + t)


def journal(fs, rec, **match):
    return next(r for r in fs["journal.jsonl"] if r["rec"] == rec and all(r.get(k) == v for k, v in match.items()))


def drop_key(rec, key):
    del rec[key]


def renumber(recs):
    for n, r in enumerate(recs):
        r["seq"] = n


def without_talt(fs):
    plan = fs["journal.jsonl"][0]
    plan["phases"] = [p for p in plan["phases"] if p["name"] != "talt"]


def toggle_into_control(fs):
    x = journal(fs, "toggle")
    fs["journal.jsonl"].remove(x)
    i = fs["journal.jsonl"].index(journal(fs, "probe", phase="control"))
    fs["journal.jsonl"].insert(i + 1, dict(x, phase="control", open=T0 - 0.25 + 0.5, close=T0 + 2.75 - 0.5))
    renumber(fs["journal.jsonl"])


def payload_cut(urb):
    def damage(recs):
        i = fixture.find(recs, 0x82, "C", urb)
        recs[i] = fixture.cut(recs[i], 64 + 8 * 16)       # the header and descriptors only, len_cap as it was
        return recs
    return damage


HOST = {"BRIDGE": 0, "HOST": 1, "UNRESOLVED": 0}           # one slip, of this class
BRIDGE = {"BRIDGE": 1, "HOST": 0, "UNRESOLVED": 0}
UNRESOLVED = {"BRIDGE": 0, "HOST": 0, "UNRESOLVED": 1}

# (the round that found it, the case, synth-usbmon.py options, damage, edit of the evidence, verdict, a text the
# verdict line holds or the slips' classes)
CASES = [
    (0, "the clean run", [], None, None, "CLEAN", "conditions held"),
    (1, "an empty IN packet beside an error packet", ["--zlp", "1500:3", "--errpk", "1500:4"], None, None,
     "DEFECT", "in pkt_empty 1"),
    (1, "an empty IN packet in the run's first millisecond", ["--zlp", "0:0"], None, None, "DEFECT", "in pkt_empty 1"),
    (1, "an empty IN packet in the run's last millisecond", ["--zlp", "10999:7"], None, None, "DEFECT",
     "in pkt_empty 1"),
    (1, "an empty IN packet in the load start's first millisecond", ["--zlp", "2000:0"], None, None, "DEFECT",
     "in pkt_empty 1"),
    (1, "the ramp silent from 10.5 s to the end", ["--silent-from", "10500"], None, None, "DEFECT", "in silent"),
    (1, "no IN URB from 10.5 s to the end", ["--gap", "10500:11001"], None, None, "INCOMPLETE", "48000 frames checked"),
    (1, "an off-ramp frame in the load start, between the steps", ["--offramp", "2500"], None, None,
     "DEFECT", "in offramp 1"),
    (1, "a failed playback open", [], None, lambda fs: journal(fs, "toggle").update(rc=1), "INCOMPLETE", "toggle 0"),
    (1, "silence during T-ALT", ["--silent", "6000:6001"], None, None, "DEFECT", "in silent 48"),
    (1, "the next run appended to the same journal", [], None,
     lambda fs: fs["journal.jsonl"].extend(json.loads(json.dumps(fs["journal.jsonl"]))), "INCOMPLETE", "seq 0"),
    (1, "the board's samples without a wire counter", [], None,
     lambda fs: [drop_key(s, "listener1_seq_mismatch") for s in fs["board.jsonl"]], "INCOMPLETE", "keys"),
    (2, "no playback in a held phase", ["--no-play", "0:5000"], None, None, "INCOMPLETE", "frames played"),
    (2, "a usbmon drop inside the run", ["--drop", "3:7"], None, None, "INCOMPLETE", "usbmon drop"),
    (2, "the slips file empty after its slip", ["--scenario", "internal"], None,
     lambda fs: fs["slips.jsonl"].clear(), "DEFECT", "in slips 1"),
    (2, "an underrun, then the counter reset", [], None,
     lambda fs: samples(fs, "playout_underruns", 1, 5, 6), "DEFECT", "playout_underruns 1"),
    (2, "a wire gap at the load start", [], None,
     lambda fs: samples(fs, "listener1_seq_mismatch", 1, 3), "DEFECT", "listener1_seq_mismatch 1"),
    (2, "a packet error well before a bridge jump", ["--scenario", "internal", "--errpk", "1499:0"], None, None,
     "DEFECT", BRIDGE),
    (2, "a burst step short of its dose", [], None, lambda fs: journal(fs, "dose").update(bursts=1), "INCOMPLETE",
     "doses"),
    (3, "an underrun in a sample that misses a key", [], None,
     lambda fs: (samples(fs, "playout_underruns", 1, 5, 6), drop_key(fs["board.jsonl"][5], "playout_jumps")),
     "DEFECT", "playout_underruns 1"),
    (3, "a missed IN slot counted, then reset", [], None,
     lambda fs: samples(fs, "usb_in_missed", 5, 0, 6), "INCOMPLETE", "decreased"),
    (3, "a missed IN slot counted", [], None, lambda fs: samples(fs, "usb_in_missed", 1, 6), "DEFECT",
     "usb_in_missed 1"),
    (3, "a second's usbmon drops removed", ["--drop", "3:7"], None,
     lambda fs: drop_key(second(fs, 3), "usbmon_dropped"), "INCOMPLETE", "keys"),
    (3, "a clean copy of a second with drops", ["--drop", "3:7"], None,
     lambda fs: fs["sec.jsonl"].insert(4, dict(second(fs, 3), usbmon_dropped=0)), "INCOMPLETE", "not the second"),
    (3, "a second with no completion, the next with two", ["--cgap", "2000:1000"], None, None, "INCOMPLETE",
     "48000 frames checked"),
    (3, "a slip behind an IN payload the capture cut", ["--silent", "5499:5500"], payload_cut(5499), None,
     "INCOMPLETE", "IN packets and frames all good"),
    (3, "a second of playback lost across a phase boundary", ["--no-play", "2500:3500"], None, None, "INCOMPLETE",
     "frames played"),
    (3, "the T-ALT phase gone from the plan", [], None, without_talt, "INCOMPLETE", "want"),
    (3, "a successful toggle moved into control", [], None, toggle_into_control, "INCOMPLETE", "toggle"),
    (3, "a failed OUT URB", ["--out-urb-err", "3000"], None, None, "DEFECT", "out urb_err 1"),
    (3, "error packets, then silent packets received",
     ["--silent", "1500:1501"] + [x for p in range(4) for x in ("--errpk", f"1500:{p}")], None, None, "DEFECT",
     UNRESOLVED),
    (3, "a bridge silence, then a start-frame gap", ["--scenario", "sfgap", "--silent", "1400:1500"], None, None,
     "DEFECT", UNRESOLVED),
    (0, "packets the host missed", ["--scenario", "hostmiss"], None, None, "DEFECT", HOST),
    (0, "a start-frame gap", ["--scenario", "sfgap"], None, None, "DEFECT", HOST),
    (0, "the bridge's empty packets", ["--scenario", "devlate"], None, None, "DEFECT", BRIDGE),
    (0, "a dry ring", ["--scenario", "ringdry"], None, None, "DEFECT", UNRESOLVED),
]


def main():
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    w = sys.argv[1]
    os.environ.setdefault("USBISO_RAMP", f"{w}/usbiso-ramp")
    phases, fails = fixture.plan(), 0
    for n, (rnd, name, opts, damage, edit, want, check) in enumerate(CASES):
        d = f"{w}/case{n}"
        fixture.capture(d, phases, opts, damage=damage)
        fixture.evidence(d, phases)
        if edit:
            fs = {f: [json.loads(line) for line in open(f"{d}/{f}")] for f in grade.FILES}
            edit(fs)
            for f, recs in fs.items():
                fixture.write(f"{d}/{f}", recs)
        try:
            r = grade.Run(d)
            v, why = grade.verdict(r)
            got = grade.classes(r, [s for s in r.raw["slips.jsonl"] if s]) if isinstance(check, dict) else why
        except Exception as e:                    # a grader exception is INCOMPLETE
            v, why, got = "INCOMPLETE", repr(e), repr(e)
        ok = v == want and (got == check if isinstance(check, dict) else check in why)
        fails += not ok
        tag = f"round {rnd}" if rnd else "control"
        print(f"{'ok  ' if ok else 'FAIL'} {name} ({tag}): {v}"
              + ("" if ok else f", want {want} with {check}: {why[:300]}"))
    print(f"regress: {len(CASES)} cases " + ("FAILED" if fails else "all as expected"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
