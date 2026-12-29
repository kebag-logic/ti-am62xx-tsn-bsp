#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""fixture.py: a whole run's evidence on the desk, CLEAN when nothing is changed.

    fixture.py DIR held|none    synth-usbmon.py's clean capture of a plan, usbiso-ramp's sec.jsonl, slips.jsonl and
                                evidence from it, the journal.jsonl and board.jsonl that fit, and DIR/plan.json,
                                the PLAN to grade it with

held: the load ladder with playback held (HELD: no load, the load start, bursts, the quiet load). none: 6 s of
full load with no playback (NONE). As a module: plan(play, *phases), capture() and evidence(dir, plan) for a
capture already read. URB u of either endpoint completes in the second T0 + u // 1000.
Needs usbiso-ramp built at DIR/usbiso-ramp, or $USBISO_RAMP.
"""
import json
import math
import os
import struct
import subprocess
import sys

H = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T0 = 1797913000                  # synth-usbmon.py's URB 0: the first phase starts here, the capture's t0
PRE = 1600                       # IN URBs before it: the reader's lead record and the 0.5 s before that
UPTIME = 1000.0                  # the bridge's uptime at T0
BOOT = "6d1e2c3a-0000-4000-8000-0123456789ab"
STATES = ("READY", "CAPTURE")
COUNTERS = ("playout_underruns", "playout_placements", "playout_jumps", "usb_in_missed", "usb_out_missed",
            "listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked",
            "listener1_late_timestamp", "listener1_underruns")


def phase(name, secs, load="full", bursts=0, dose_us=0):
    return {"name": name, "secs": secs, "load": load, "bursts": bursts, "dose_us": dose_us}


def plan(play, *phases):
    """The PLAN the run was ordered with: grade.py's second argument."""
    return {"play": play, "phases": list(phases)}


HELD = plan("held", phase("control", 2, load="none"), phase("load-start", 1), phase("B0.3", 2, bursts=2, dose_us=300),
            phase("quiet", 2, load="quiet"))
NONE = plan("none", phase("none", 6))


def starts(p):
    at = [T0]
    for x in p["phases"]:
        at.append(at[-1] + x["secs"])
    return at                    # each phase's start, then END


def write(path, recs):
    with open(path, "w") as f:
        for r in recs:
            f.write(json.dumps(r, separators=(",", ":")) + "\n")


def journal(p):
    at = starts(p)
    recs = [{"seq": 0, "rec": "plan", "schema": 4, **p}]

    def add(r):
        recs.append({"seq": len(recs), **r})

    def go(frm, to, second):
        add({"rec": "intent", "from": frm, "to": to, "at": second, "time": second + 0.05})
        add({"rec": "result", "to": to, "readback": "yes"})

    def anchor(host):
        add({"rec": "anchor", "host_before": host - 0.05, "uptime": host - T0 + UPTIME, "host_after": host + 0.05,
             "boot_id": BOOT})

    prev = "START"
    for n, s in enumerate(STATES):
        go(prev, s, T0 - 20 + 2 * n)
        prev = s
    anchor(T0 - 0.5)
    for x, a in zip(p["phases"], at):
        go(prev, x["name"], a)
        prev = x["name"]
        for n in range(math.ceil(x["secs"] / 5)):
            add({"rec": "probe", "phase": prev, "time": a + 5 * n + 0.1, "load": x["load"]})
        if x["bursts"]:
            add({"rec": "dose", "phase": prev, "bursts": x["bursts"], "dose_us": x["dose_us"]})
    go(prev, "END", at[-1])
    anchor(at[-1] + 0.5)
    go("END", "SAVED", at[-1] + 3)
    return recs


def board(p):
    """1 Hz samples from 0.7 s before the first phase to 0.3 s after END, every counter 0: the last sample before
    the first phase and the first after END, whatever the anchors' offset."""
    n = starts(p)[-1] - T0 + 2
    return [{"seq": i, "uptime": round(UPTIME - 0.7 + i, 3), "boot_id": BOOT, **dict.fromkeys(COUNTERS, 0)}
            for i in range(n)]


def evidence(d, p):
    write(f"{d}/journal.jsonl", journal(p))
    write(f"{d}/board.jsonl", board(p))
    write(f"{d}/plan.json", [p])


# ---- the capture's records, to damage one ----
HDR = struct.Struct("<QBBBBHbbqiiIIiiiiII")
PCAP_HEAD = struct.pack("<IHHiIII", 0xa1b2c3d4, 2, 4, 0, 0, 262144, 220)   # synth-usbmon.py's


def records(path):
    """The pcap's global header and its records, each [pcap record header, usbmon bytes]."""
    data = open(path, "rb").read()
    head, out, off = data[:24], [], 24
    while off < len(data):
        n = struct.unpack_from("<I", data, off + 8)[0]
        out.append([data[off:off + 16], data[off + 16:off + 16 + n]])
        off += 16 + n
    return head, out


def find(recs, ep, kind, urb):
    """The index of URB number URB's submission or completion (KIND "S" or "C") on endpoint EP."""
    base = {0x82: 0xffff000000000000, 0x01: 0xdddd000000000000}[ep]
    return next(i for i, (_, b) in enumerate(recs) if HDR.unpack_from(b)[:2] == (base + urb, ord(kind)))


def cut(rec, n, header_too=False):
    """REC with its usbmon bytes cut to N (the capture's snap length); HEADER_TOO: len_cap says so as well."""
    b = bytearray(rec[1][:n])
    if header_too:
        struct.pack_into("<I", b, 36, n - 64)
    return [struct.pack("<IIII", *struct.unpack("<IIII", rec[0])[:2], n, n), bytes(b)]


def patched(rec, offset, fmt, value):
    b = bytearray(rec[1])
    struct.pack_into(fmt, b, offset, value)
    return [rec[0], bytes(b)]


def capture(d, p, extra=(), damage=None, check=True, reader_opts=(), truncate=True):
    """synth-usbmon.py's capture of the plan P (EXTRA: more of its options; its --no-play in place of the plan's),
    read by usbiso-ramp into D (READER_OPTS: more of its options). DAMAGE: a function that changes the capture's
    list of records first. CHECK: usbiso-ramp must succeed. TRUNCATE: the capture is not kept."""
    os.makedirs(d, exist_ok=True)
    reader = os.environ.get("USBISO_RAMP") or f"{d}/usbiso-ramp"
    end = starts(p)[-1]
    urbs = (end - T0) * 1000 + 1020               # the tail after END, and an event after it that closes it
    played = p["play"] == "held" or any(x.startswith("--no-play") for x in extra)
    silent = [] if played else [f"--no-play={-PRE}:{urbs}"]
    subprocess.run([sys.executable, "-I", f"{H}/synth-usbmon.py", "--scenario", "clean", "--ramp-bits", "3", "--out", d,
                    "--urbs", str(urbs), "--pre", str(PRE), *silent, *extra], check=True, stdout=subprocess.DEVNULL)
    if damage:
        head, recs = records(f"{d}/usb.pcap")
        recs = damage(recs)
        with open(f"{d}/usb.pcap", "wb") as f:
            f.write(head + b"".join(b"".join(r) for r in recs))
    subprocess.run([reader, "--pcap", f"{d}/usb.pcap", "--pcap-drops", f"{d}/usb.drops", "--dev", "14", "--ramp-bits",
                    "3", "--end", str(end), *reader_opts, "--out", d], check=check, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    if truncate:
        os.truncate(f"{d}/usb.pcap", 0)           # read: the grader needs only what usbiso-ramp wrote


def main():
    if len(sys.argv) != 3 or sys.argv[2] not in ("held", "none"):
        print(__doc__, file=sys.stderr)
        return 2
    p = HELD if sys.argv[2] == "held" else NONE
    capture(sys.argv[1], p)
    evidence(sys.argv[1], p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
