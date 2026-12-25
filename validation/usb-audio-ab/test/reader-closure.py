#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""reader-closure.py: no damage to the capture reads as CLEAN.

    reader-closure.py WORK_DIR      exit 0: every damaged capture graded DEFECT or INCOMPLETE

From synth-usbmon.py's clean capture of a 3 s held phase, URBs are damaged one at a time, read by usbiso-ramp
and graded with fixture.py's journal and board, the replay included. The URBs: the lead's, the plan's first
two and last two, a sample over its middle second, and the tail's. Each completion: the descriptors cut, a URB
status, a packet status, more errors than its descriptors show, another length, a submission error in its
place, an error of another URB before it, or the completion dropped. IN completions also: the payload cut (by
the capture, or in the header too), a frame or the last frame zeroed. Each submission: dropped, or cut to its
header. Then the capture's end: a record header cut at each length, a record cut; and the drop file: a count
out of range, not a number, a record's line missing. The capture unchanged must grade CLEAN.
Needs usbiso-ramp built at WORK_DIR/usbiso-ramp, or $USBISO_RAMP.
"""
import concurrent.futures
import multiprocessing
import os
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture  # noqa: E402
import grade  # noqa: E402

FSZ, MAXP = 128, 896
HDR, records, cut, patched = fixture.HDR, fixture.records, fixture.cut, fixture.patched
T0 = fixture.T0
EDGES = (-500, 0, 1, 2998, 2999, 3000, 3500)       # URBs of the lead, the plan's first and last, and the tail


def submission_error(rec, new_id=None):
    """REC's URB failed at submission instead (usbmon's E, status -71, no descriptor); NEW_ID: another URB's."""
    h = list(HDR.unpack_from(rec[1]))
    h[1], h[6], h[7] = ord("E"), ord("-"), ord("E")
    h[10:] = [-71, 0, 0, 0, 0, 0, 0, 0, 0]
    if new_id is not None:
        h[0] = new_id
    return [struct.pack("<IIII", *struct.unpack("<IIII", rec[0])[:2], 64, 64), HDR.pack(*h)]


def damages(rec, is_in):
    """(name, the record's replacement: a list of records, empty when it is dropped) for one completion."""
    desc = 64                                     # the first descriptor; the payload follows the 8 of them
    other = HDR.unpack_from(rec[1])[0] + 0x10000
    submit = patched(patched(cut(rec, 64 + 8 * 16, True), 0, "<Q", other), 8, "<B", ord("S"))
    out = [("descriptors cut", [cut(rec, 64 + 3 * 16)]),
           ("URB status -71", [patched(rec, 28, "<i", -71)]),
           ("packet 3 status -18", [patched(rec, desc + 3 * 16, "<i", -18)]),
           ("an error count its descriptors do not show", [patched(rec, 40, "<i", 1)]),
           ("a length its descriptors do not add up to", [patched(rec, 32, "<I", 0)]),
           ("a submission error instead", [submission_error(rec)]),
           ("another URB's submission error before it", [submit, submission_error(rec, other), rec]),
           ("completion dropped", [])]
    if is_in:
        mid = len(rec[1]) - 3 * MAXP              # into packet 5's payload
        frame = 64 + 8 * 16 + 2 * MAXP + FSZ      # packet 2, frame 1
        b = bytearray(rec[1]); b[frame:frame + FSZ] = bytes(FSZ)
        z = bytearray(rec[1]); z[-FSZ:] = bytes(FSZ)
        out += [("payload cut by the capture", [cut(rec, mid)]), ("payload cut, len_cap too", [cut(rec, mid, True)]),
                ("frame zeroed", [[rec[0], bytes(b)]]), ("last frame zeroed", [[rec[0], bytes(z)]])]
    return out


def picks_of(recs):
    """(name, index, replacement) of every damage to the URBs sampled."""
    t1 = T0 + 1
    sample = {}
    for i, (_, b) in enumerate(recs):
        h = HDR.unpack_from(b)
        t = h[8] + h[9] / 1e6
        if h[4] == 14 and h[2] == 0 and h[3] in (0x82, 0x01) and t1 + 0.05 < t < t1 + 0.95:
            sample.setdefault((h[3], chr(h[1])), []).append(i)
    picks = []
    for ep in (0x82, 0x01):
        mid = sample[(ep, "C")]
        n = 12 if ep == 0x82 else 6
        idx = mid[:: max(1, len(mid) // n)][:n]
        idx += [fixture.find(recs, ep, "C", u) for u in EDGES]
        for i in idx:
            picks += [(f"ep 0x{ep:02x} URB at {i}: {name}", i, new) for name, new in damages(recs[i], ep == 0x82)]
        subs = [sample[(ep, "S")][len(sample[(ep, "S")]) // 2]]
        subs += [fixture.find(recs, ep, "S", u) for u in EDGES]
        for i in subs:
            picks += [(f"ep 0x{ep:02x} URB at {i}: submission dropped", i, []),
                      (f"ep 0x{ep:02x} URB at {i}: submission cut to its header", i, [cut(recs[i], 64)])]
    return picks


def drop_files(path):
    """(name, the drop file's text) of every damage to it."""
    lines = open(path).read().splitlines(keepends=True)
    at = next(n for n, line in enumerate(lines) if line.startswith(f"{T0 + 2} "))
    tail = next(n for n, line in enumerate(lines) if line.startswith(f"{T0 + 4} "))
    edit = lambda n, new: "".join(lines[:n] + [new] + lines[n + 1:])
    return [("drops: a count of 2^32", edit(at, f"{T0 + 2} 4294967296\n")),
            ("drops: a negative count", edit(at, f"{T0 + 2} -1\n")),
            ("drops: not a number", edit(at, f"{T0 + 2} 0x\n")),
            ("drops: a record's line missing", edit(at, "")),
            ("drops: the tail's line missing", edit(tail, "")),
            ("drops: the last line without its newline", "".join(lines)[:-1])]


PLAN = fixture.plan("held", fixture.phase("control", 3, load="none"))
JOB = {}       # main()'s work, for its forked workers


def graded(n):
    """The case N read and graded: (the reader's rc, the verdict, why)."""
    body, drop_text = JOB["cases"][n][1:]
    d = f"{JOB['w']}/m{os.getpid()}"
    os.makedirs(d, exist_ok=True)
    with open(f"{d}/usb.drops", "w") as f:
        f.write(drop_text)
    p = subprocess.run([os.environ["USBISO_RAMP"], "--pcap", "/dev/stdin", "--pcap-drops", f"{d}/usb.drops", "--dev",
                        "14", "--ramp-bits", "3", "--end", str(T0 + 3), "--out", d], input=JOB["head"] + body(),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    fixture.evidence(d, PLAN)
    try:
        return p.returncode, *grade.verdict(grade.Run(d, PLAN))
    except Exception as e:                        # a grader exception is INCOMPLETE
        return p.returncode, "INCOMPLETE", repr(e)


def main():
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    w = sys.argv[1]
    reader = os.environ.get("USBISO_RAMP") or f"{w}/usbiso-ramp"
    os.environ["USBISO_RAMP"] = reader
    kept = []

    def keep(recs):                               # the capture's records, kept before it is emptied
        kept.extend(recs)
        return recs

    fixture.capture(f"{w}/clean", PLAN, damage=keep)
    head, recs = fixture.PCAP_HEAD, kept
    drops = open(f"{w}/clean/usb.drops").read()
    whole = b"".join(b"".join(r) for r in recs)
    cases = [("unchanged", lambda: whole, drops)]     # (name, a function that makes the capture, the drop file)
    cases += [(name, lambda i=i, new=new: b"".join(b"".join(r) for r in recs[:i] + new + recs[i + 1:]), drops)
              for name, i, new in picks_of(recs)]
    cases += [(f"the capture's end: a record header cut to {n} bytes", lambda n=n: whole + recs[0][0][:n], drops)
              for n in range(1, 16)]
    cases += [("the capture's end: a record cut", lambda: whole + recs[-1][0] + recs[-1][1][:40], drops)]
    cases += [(name, lambda: whole, text) for name, text in drop_files(f"{w}/clean/usb.drops")]
    fails, verdicts = [], {}
    JOB.update(w=w, head=head, cases=cases)
    with concurrent.futures.ProcessPoolExecutor(min(12, len(os.sched_getaffinity(0))),
                                                multiprocessing.get_context("fork")) as pool:
        results = list(pool.map(graded, range(len(cases)), chunksize=4))
    for (name, _, _), (rc, v, why) in zip(cases, results):
        kind = name.split(": ", 1)[1] if name.startswith("ep ") else name
        kind = f"ep {name[3:7]} {kind}" if name.startswith("ep ") else kind
        verdicts.setdefault(kind, {}).setdefault(v, 0)
        verdicts[kind][v] += 1
        if (v == "CLEAN") != (name == "unchanged"):
            fails.append(f"FAIL {name}: {v} (reader rc {rc}): {why[:200]}")
    if fails:
        print("\n".join(fails[:50]))
    for kind, got in verdicts.items():
        print(f"  {kind}: " + ", ".join(f"{v} {k}" for k, v in sorted(got.items())))
    print(f"reader-closure: {len(cases) - 1} damaged captures and the unchanged one")
    print("reader-closure: " + ("FAILED" if fails else "all as expected"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
