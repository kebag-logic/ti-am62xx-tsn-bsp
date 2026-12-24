#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""Grade one window of a usb-audio-ab.sh run (host time, seconds since the epoch).

    grade.py step RUNDIR A B          one line: the USB IN view, the bridge's counters, the wire
    grade.py talt RUNDIR TOGGLES.TSV  per playback open and close: empty packets and slips
    grade.py wire RUNDIR A B          exit 1 when the bridge's listener saw a gap on the wire

RUNDIR holds what usb-audio-ab.sh writes: usb/{events,sec}.jsonl (usbiso-ramp),
diag-1hz.txt (the bridge's milan-dp counters, one line a second, its uptime
first), usbcap.txt (the bridge's device number) and run.log (the clock anchor
line).

Attribution: an empty IN packet the host did not flag as an error is the
bridge's (the gadget had nothing queued). A slip within 150 ms after a host
packet or URB error, a start-frame gap, an empty host ring or a completion gap
over 4 ms is the host's; any other slip is the bridge's.
"""
import json
import re
import sys

PLAYOUT = ("playout_underruns", "playout_placements", "playout_jumps")
USB = ("usb_in_missed", "usb_out_missed")
WIRE = ("listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked")
HOST_ANOMALY = ("pkterr", "urberr", "sfgap", "ringlow")


def anchor(rundir):
    """Host time minus the bridge's uptime, from the run's anchor line."""
    m = re.search(r"clock anchor: host ([0-9.]+) bridge uptime ([0-9.]+)", open(rundir + "/run.log").read())
    return float(m.group(1)) - float(m.group(2))


def counters(rundir, a, b, keys):
    """The change of the bridge's counters KEYS over [a, b], or None when not sampled."""
    off = anchor(rundir)
    c0 = c1 = None
    for line in open(rundir + "/diag-1hz.txt"):
        kv = dict(re.findall(r"(\w+)=(-?\d+)", line))
        if not all(k in kv for k in keys):
            continue
        try:
            t = float(line.split()[0]) + off
        except ValueError:
            continue
        if t <= a:
            c0 = [int(kv[k]) for k in keys]
        if t <= b:
            c1 = [int(kv[k]) for k in keys]
    if c0 is None or c1 is None:
        return None
    return [y - x for x, y in zip(c0, c1)]


def events(rundir):
    return [json.loads(line) for line in open(rundir + "/usb/events.jsonl")]


def slips(ev, a, b):
    """The slips in [a, b] as (BRIDGE, HOST, steps)."""
    anom = [x["t"] for x in ev if x["ev"] in HOST_ANOMALY or (x["ev"] == "cgap" and x["gap_ms"] > 4)]
    bridge = host = 0
    steps = []
    for x in ev:
        if x["ev"] != "disc" or not a <= x["t"] <= b:
            continue
        if any(x["t"] - 0.15 <= t <= x["t"] + 0.0005 for t in anom):
            host += 1
        else:
            bridge += 1
        steps.append(x["step"])
    return bridge, host, steps


def step(rundir, a, b):
    dev = re.search(r" dev (\d+) serial", open(rundir + "/usbcap.txt").read()).group(1)
    n = zlp = err = checked = dropped = 0
    maxgap = 0.0
    for line in open(rundir + "/usb/sec.jsonl"):
        s = json.loads(line)
        if a <= s["t"] - 1 and s["t"] <= b:
            n += 1
            zlp += s["in"]["zlp"]
            checked += s["in"]["checked"]
            dropped += s.get("usbmon_dropped", 0) + s["in"].get("suppressed", 0)
            err += s["devs"].get(dev, [0] * 8)[6]
            maxgap = max(maxgap, s["in"]["maxgap_ms"])
    ev = events(rundir)
    bridge, host, st = slips(ev, a, b)
    silent = sum(1 for x in ev if x["ev"] == "silent" and a <= x["t"] <= b)
    offramp = sum(1 for x in ev if x["ev"] == "offramp" and a <= x["t"] <= b)
    po = counters(rundir, a, b, PLAYOUT)
    us = counters(rundir, a, b, USB)
    wi = counters(rundir, a, b, WIRE)
    fmt = lambda v: "n/a" if v is None else "/".join(f"+{x}" for x in v)
    verdict = "CLEAN" if (dropped == 0 and zlp - err == 0 and bridge + host == 0 and silent == 0 and offramp == 0
                          and po is not None and po[0] == 0 and checked > 0) else "DEFECT"
    if dropped:
        verdict = "INCOMPLETE"             # usbmon lost events or usbiso-ramp suppressed lines
    print(f"{verdict}: empties {zlp - err} (BRIDGE), slips {bridge + host} (BRIDGE {bridge}, HOST {host}) steps {st[:10]}, "
          f"silent {silent}, off-ramp {offramp}, underruns {fmt(po and po[:1])} "
          f"(placements/jumps {fmt(po and po[1:])}) | {n} s, {checked} ramp frames checked, host iso error packets {err}, usbmon drops {dropped}, "
          f"max completion gap {maxgap:.2f} ms | usb_in/out_missed {fmt(us)} | wire seq/interrupted/unlocked {fmt(wi)}")
    return 0


def talt(rundir, toggles):
    ev = events(rundir)
    zlp = [x["t"] for x in ev if x["ev"] == "zlp"]
    disc = [x for x in ev if x["ev"] == "disc"]
    tg = [tuple(float(v) for v in line.split("\t")[:2]) for line in open(toggles) if line.strip()]
    cnt = lambda a, b: (sum(a <= t <= b for t in zlp), sum(a <= x["t"] <= b for x in disc))
    opens = [cnt(o - 0.2, o + 1.0) for o, _ in tg]
    closes = [cnt(c - 1.0, c + 0.5) for _, c in tg]
    whole = cnt(tg[0][0] - 0.2, tg[-1][1] + 0.5) if tg else (0, 0)
    bad = lambda v: [i for i, x in enumerate(v) if x != (0, 0)]
    clean = not bad(opens) and not bad(closes) and whole == (0, 0) and len(tg) > 0
    print(f"{'CLEAN' if clean else 'DEFECT'}: {len(tg)} playback opens and {len(tg)} closes; "
          f"at opens {sum(x[0] for x in opens)} empties / {sum(x[1] for x in opens)} slips ({len(bad(opens))} opens with any), "
          f"at closes {sum(x[0] for x in closes)} / {sum(x[1] for x in closes)} ({len(bad(closes))} closes with any), "
          f"whole toggle period {whole[0]} empties / {whole[1]} slips")
    for i in bad(opens)[:10]:
        print(f"  open #{i} at {tg[i][0]:.3f}: empties {opens[i][0]}, slips {opens[i][1]}")
    for i in bad(closes)[:10]:
        print(f"  close #{i} at {tg[i][1]:.3f}: empties {closes[i][0]}, slips {closes[i][1]}")
    return 0


def wire(rundir, a, b):
    wi = counters(rundir, a, b, WIRE)
    if wi is None:
        print("wire: not sampled")
        return 0
    print(f"wire seq/interrupted/unlocked {'/'.join(f'+{x}' for x in wi)}")
    return 1 if any(wi) else 0


def main():
    if len(sys.argv) < 4 or sys.argv[1] not in ("step", "talt", "wire"):
        print(__doc__, file=sys.stderr)
        return 2
    mode, rundir = sys.argv[1], sys.argv[2]
    if mode == "talt":
        return talt(rundir, sys.argv[3])
    a, b = float(sys.argv[3]), float(sys.argv[4])
    return step(rundir, a, b) if mode == "step" else wire(rundir, a, b)


if __name__ == "__main__":
    sys.exit(main())
