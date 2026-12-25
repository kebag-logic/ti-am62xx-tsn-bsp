#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""reader-closure.py: no damage to the capture reads as CLEAN.

    reader-closure.py WORK_DIR      exit 0: every damaged capture graded DEFECT or INCOMPLETE

From synth-usbmon.py's clean capture of a 3 s held phase, URBs sampled over its middle second are damaged
one at a time, read by usbiso-ramp and graded with fixture.py's journal and board. IN completions: the
payload cut (by the capture, or in the header too), the descriptors cut, a URB status, a packet status, a
frame zeroed, the completion or the submission dropped. OUT completions: the same but the payload, which a
completion of the host's playback does not carry. The capture unchanged must grade CLEAN.
Needs usbiso-ramp built at WORK_DIR/usbiso-ramp, or $USBISO_RAMP.
"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture  # noqa: E402
import grade  # noqa: E402

FSZ, MAXP = 128, 896
HDR, records, cut, patched = fixture.HDR, fixture.records, fixture.cut, fixture.patched


def damages(rec, is_in):
    """(name, the record's replacement: a list of records, empty when it is dropped) for one completion."""
    desc = 64                                     # the first descriptor; the payload follows the 8 of them
    out = [("descriptors cut", [cut(rec, 64 + 3 * 16)]),
           ("URB status -71", [patched(rec, 28, "<i", -71)]),
           ("packet 3 status -18", [patched(rec, desc + 3 * 16, "<i", -18)]),
           ("completion dropped", [])]
    if is_in:
        mid = len(rec[1]) - 3 * MAXP              # into packet 5's payload
        frame = 64 + 8 * 16 + 2 * MAXP + FSZ      # packet 2, frame 1
        b = bytearray(rec[1]); b[frame:frame + FSZ] = bytes(FSZ)
        out += [("payload cut by the capture", [cut(rec, mid)]), ("payload cut, len_cap too", [cut(rec, mid, True)]),
                ("frame zeroed", [[rec[0], bytes(b)]])]
    return out


def main():
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    w = sys.argv[1]
    reader = os.environ.get("USBISO_RAMP") or f"{w}/usbiso-ramp"
    os.environ["USBISO_RAMP"] = reader
    phases = [fixture.phase("control", 3, load="none")]
    kept = []

    def keep(recs):                               # the capture's records, kept before it is emptied
        kept.extend(recs)
        return recs

    fixture.capture(f"{w}/clean", phases, damage=keep)
    head, recs = fixture.PCAP_HEAD, kept
    t1 = fixture.T0 + 1
    sample = {}
    for i, (ph, b) in enumerate(recs):
        h = HDR.unpack_from(b)
        t = h[8] + h[9] / 1e6
        if h[4] == 14 and h[2] == 0 and h[3] in (0x82, 0x01) and t1 + 0.05 < t < t1 + 0.95:
            sample.setdefault((h[3], chr(h[1])), []).append(i)
    picks = []
    for (ep, kind), idx in sample.items():
        if kind == "S":
            picks.append((f"ep 0x{ep:02x} URB at {idx[len(idx) // 2]}: submission dropped", idx[len(idx) // 2], []))
            continue
        for i in idx[:: max(1, len(idx) // (12 if ep == 0x82 else 6))][: 12 if ep == 0x82 else 6]:
            picks += [(f"ep 0x{ep:02x} URB at {i}: {name}", i, new) for name, new in damages(recs[i], ep == 0x82)]
    fails, n, verdicts = [], 0, {}
    for name, i, new in [("unchanged", None, None)] + picks:
        d = f"{w}/m"
        os.makedirs(d, exist_ok=True)
        body = b"".join(b"".join(r) for r in (recs if i is None else recs[:i] + new + recs[i + 1:]))
        p = subprocess.run([reader, "--pcap", "/dev/stdin", "--pcap-drops", f"{w}/clean/usb.drops", "--dev", "14",
                            "--ramp-bits", "3", "--evidence-mb", "0", "--out", d], input=head + body,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        fixture.evidence(d, phases)
        try:
            v, why = grade.verdict(grade.Run(d))
        except Exception as e:                    # a grader exception is INCOMPLETE
            v, why = "INCOMPLETE", repr(e)
        kind = name.split(": ", 1)[-1] if i is None else f"ep {name[3:7]} {name.split(': ', 1)[1]}"
        verdicts.setdefault(kind, {}).setdefault(v, 0)
        verdicts[kind][v] += 1
        if (v == "CLEAN") != (i is None):
            fails.append(f"FAIL {name}: {v} (reader rc {p.returncode}): {why[:200]}")
        n += 1
    if fails:
        print("\n".join(fails[:50]))
    for kind, got in verdicts.items():
        print(f"  {kind}: " + ", ".join(f"{v} {k}" for k, v in sorted(got.items())))
    print(f"reader-closure: {n - 1} damaged captures and the unchanged one")
    print("reader-closure: " + ("FAILED" if fails else "all as expected"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
