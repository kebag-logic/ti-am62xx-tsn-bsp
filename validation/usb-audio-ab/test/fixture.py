#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""fixture.py: a whole run's evidence on the desk, CLEAN when nothing is changed.

    fixture.py DIR [PHASES]    synth-usbmon.py's clean capture of the phases, usbiso-ramp's sec.jsonl,
                               slips.jsonl and evidence from it, the journal.jsonl and board.jsonl that fit, and
                               DIR/plan.json, the PLAN to grade it with

PHASES is a JSON list of phases (EVIDENCE.md); the default has one of each kind. A held playback opens in
CAPTURE (a first held phase) or 0.1 s into its phase, and closes 0.1 s into the phase that ends it, its last
STOP_K URBs unlinked; that phase's toggles start in its second record. As a module: plan(), synth_args(plan)
(the synth's options for its playback), evidence(dir, plan) for a capture already read, and reference(plan).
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
TOGGLE_SECS = 2
CHANGE = 0.1                     # a playback change, this long into its phase (its intent at 0.05 s)
STOP_K = 4                       # the OUT URBs in flight when a held playback closes, unlinked
BOOT = "6d1e2c3a-0000-4000-8000-0123456789ab"
STATES = ("RESERVED", "SNAPSHOT", "STAGED", "STACK", "SIM", "FORMAT", "BOUND", "CAPTURE")


def phase(name, secs, play="held", load="full", bursts=0, dose_us=0, toggles=0):
    return {"name": name, "secs": secs, "play": play, "load": load, "bursts": bursts, "dose_us": dose_us,
            "toggles": toggles}


def plan():
    return [phase("control", 2, load="none"), phase("load-start", 1), phase("B0.3", 2, bursts=2, dose_us=300),
            phase("talt", 4, play="toggles", toggles=1), phase("quiet", 2, play="none", load="quiet")]


def starts(phases):
    at = [T0]
    for p in phases:
        at.append(at[-1] + p["secs"])
    return at                    # each phase's start, then END


def changes(phases):
    """(where, open or close, the host time) of each playback change: where the plan starts or stops holding it."""
    out = []
    for i, (p, a) in enumerate(zip(phases, starts(phases))):
        before = i > 0 and phases[i - 1]["play"] == "held"
        if (p["play"] == "held") != before:
            where = "CAPTURE" if i == 0 else p["name"]
            out.append((where, "open" if p["play"] == "held" else "close", T0 - 5.5 if i == 0 else a + CHANGE))
    return out


def toggles(phases):
    """(phase, n, open, close) of every toggle: 0.25 s into its slot of TOGGLE_SECS + 1 s (from its phase's second
    record when the phase closes the playback), open TOGGLE_SECS + 0.5 s."""
    out, closing = [], {w for w, kind, _ in changes(phases) if kind == "close"}
    for p, a in zip(phases, starts(phases)):
        for n in range(p["toggles"]):
            o = a + (1 if p["name"] in closing else 0) + 0.25 + n * (TOGGLE_SECS + 1)
            out.append((p["name"], n, o, o + TOGGLE_SECS + 0.5))
    return out


def synth_args(phases):
    """The synth's --urbs, --no-play and --out-stop: OUT URBs from each open (the first 50 ms after it) to each
    close, there STOP_K of them unlinked, and inside each toggle; none elsewhere."""
    at = starts(phases)
    urbs = (at[-1] - T0) * 1000 + 1020   # the tail after END, and an event after it that closes it
    ms = lambda t: round((t - T0) * 1000)
    play, args, lo = [], ["--urbs", str(urbs), "--pre", str(PRE)], None
    for where, kind, t in changes(phases):
        if kind == "open":
            lo = 0 if where == "CAPTURE" else ms(t) + 50
        else:
            play.append((lo, ms(t) - 10))
            args += ["--out-stop", f"{ms(t) - 10}:{STOP_K}"]
            lo = None
    if lo is not None:
        play.append((lo, urbs))
    play += [(math.ceil((o - T0) * 1000), math.floor((c - T0) * 1000)) for _, _, o, c in toggles(phases)]
    u = 0
    for lo, hi in sorted(play):
        if lo > u:
            args += ["--no-play", f"{u}:{lo}"]
        u = max(u, hi)
    if u < urbs:
        args += ["--no-play", f"{u}:{urbs}"]
    return args


def write(path, recs):
    with open(path, "w") as f:
        for r in recs:
            f.write(json.dumps(r, separators=(",", ":")) + "\n")


def reference(phases):
    """The PLAN the run was ordered with: grade.py's second argument."""
    return {"toggle_secs": TOGGLE_SECS if any(p["toggles"] for p in phases) else 0, "phases": phases}


def journal(phases):
    at = starts(phases)
    recs = [{"seq": 0, "rec": "plan", "schema": 3, **reference(phases)}]

    def add(r):
        recs.append({"seq": len(recs), **r})

    def go(frm, to, second):
        add({"rec": "intent", "from": frm, "to": to, "at": second, "time": second + 0.05, "undo": f"undo {to}"})
        add({"rec": "result", "to": to, "guard": "yes", "readback": "yes"})

    def anchor(host):
        add({"rec": "anchor", "host_before": host - 0.05, "uptime": host - T0 + UPTIME, "host_after": host + 0.05,
             "boot_id": BOOT})

    def playback(where, kind, t):
        add({"rec": "playback", "phase": where, "action": kind, "time": round(t, 6)})

    change = {where: (kind, t) for where, kind, t in changes(phases)}
    prev = "START"
    for n, s in enumerate(STATES):
        go(prev, s, T0 - 20 + 2 * n)
        prev = s
    if "CAPTURE" in change:
        playback("CAPTURE", *change["CAPTURE"])
    anchor(T0 - 0.5)
    tg = toggles(phases)
    for p, a in zip(phases, at):
        go(prev, p["name"], a)
        prev = p["name"]
        if p["name"] in change:
            playback(p["name"], *change[p["name"]])
        for n in range(math.ceil(p["secs"] / 5)):
            add({"rec": "probe", "phase": p["name"], "time": a + 5 * n + 0.1, "load": p["load"]})
        for name, n, o, c in tg:
            if name == p["name"]:
                add({"rec": "toggle", "phase": name, "n": n, "open": o, "close": c, "rc": 0})
        if p["bursts"]:
            add({"rec": "dose", "phase": p["name"], "bursts": p["bursts"], "dose_us": p["dose_us"]})
    go(prev, "END", at[-1])
    anchor(at[-1] + 0.5)
    return recs


def board(phases):
    """1 Hz samples from 0.7 s before the first phase to 0.3 s after END, every counter 0: the last sample before
    the first phase and the first after END, whatever the anchors' offset."""
    n = starts(phases)[-1] - T0 + 2
    return [{"seq": i, "uptime": round(UPTIME - 0.7 + i, 3), "boot_id": BOOT, **dict.fromkeys(
        ("playout_underruns", "playout_placements", "playout_jumps", "usb_in_missed", "usb_out_missed",
         "listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked"), 0)} for i in range(n)]


def evidence(d, phases):
    write(f"{d}/journal.jsonl", journal(phases))
    write(f"{d}/board.jsonl", board(phases))
    write(f"{d}/plan.json", [reference(phases)])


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


def capture(d, phases, extra=(), ramp_bits=3, damage=None, check=True, reader_opts=()):
    """synth-usbmon.py's capture of PHASES (EXTRA: more of its options), read by usbiso-ramp into D (READER_OPTS:
    more of its options). DAMAGE: a function that changes the capture's list of records first. CHECK: usbiso-ramp
    must succeed."""
    os.makedirs(d, exist_ok=True)
    reader = os.environ.get("USBISO_RAMP") or f"{d}/usbiso-ramp"
    subprocess.run([sys.executable, "-I", f"{H}/synth-usbmon.py", "--scenario", "clean", "--ramp-bits", str(ramp_bits),
                    "--out", d, *synth_args(phases), *extra], check=True, stdout=subprocess.DEVNULL)
    if damage:
        head, recs = records(f"{d}/usb.pcap")
        recs = damage(recs)
        with open(f"{d}/usb.pcap", "wb") as f:
            f.write(head + b"".join(b"".join(r) for r in recs))
    subprocess.run([reader, "--pcap", f"{d}/usb.pcap", "--pcap-drops", f"{d}/usb.drops", "--dev", "14", "--ramp-bits",
                    str(ramp_bits), "--end", str(starts(phases)[-1]), *reader_opts, "--out", d], check=check,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.truncate(f"{d}/usb.pcap", 0)               # read: the grader needs only what usbiso-ramp wrote


def main():
    if len(sys.argv) not in (2, 3):
        print(__doc__, file=sys.stderr)
        return 2
    phases = json.load(open(sys.argv[2])) if len(sys.argv) == 3 else plan()
    capture(sys.argv[1], phases)
    evidence(sys.argv[1], phases)
    return 0


if __name__ == "__main__":
    sys.exit(main())
