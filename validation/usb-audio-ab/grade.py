#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""Grade a usb-audio-ab.sh run directory (times in host seconds since the epoch).

    grade.py step RUNDIR A B             one window [A, B]
    grade.py talt RUNDIR TOGGLES.TSV N   the playback opens and closes: their whole period as one window, N expected
    grade.py run RUNDIR                  every phase of RUNDIR/phases.tsv as a named window, then the run as one
    grade.py wire RUNDIR A B             exit 1 on a gap on the wire in [A, B], 2 when the counters were not sampled
    grade.py load RUNDIR                 exit 1 when a host iperf3 stream logged under 1 Mbit/s in its last 25 s

RUNDIR holds what usb-audio-ab.sh writes: usb/{events,sec}.jsonl (usbiso-ramp),
diag-1hz.txt (the bridge's milan-dp counters once a second, its uptime first)
and run.log (one clock anchor line: host time and the bridge's uptime), and the
host's iperf3 logs, their lines stamped in host seconds.

A window is DEFECT when it holds any empty, odd or erroneous IN packet, a URB
error, an iso error packet on the device's other endpoints, a slip, a silent
run, an off-ramp frame or a playout underrun. It is INCOMPLETE when no defect
was seen but the evidence does not cover it: a second missing from the
capture, fewer ramp frames than 48 kHz gives, usbmon drops, counters not
sampled on both sides, no single clock anchor. Only then is it CLEAN.

An event the capture logged gives its exact time. Where usbiso-ramp
suppressed event lines, the second's own count stands and its events are
taken as inside the window.

A slip is HOST when the host reported something at its position (a packet or
URB error, a start-frame gap, an empty ring) and no empty packet came before
it there. It is BRIDGE when the bridge's packets around it were all received:
an empty answer from the bridge, or a jump inside full packets. With both
kinds of evidence it is UNRESOLVED. This is the host's view only.
"""
import bisect
import json
import math
import re
import sys
import time

RATE = 48000                    # the stream format's frames a second
COVER = 0.999                   # the share of RATE x seconds that must be checked ramp frames
FRESH = 3.0                     # a counter sample must lie within this many seconds outside the window
WIRE_FRESH = 10.0               # the stop rule's: its last sample within this many seconds of now
PLAYOUT = ("playout_underruns", "playout_placements", "playout_jumps")
USB = ("usb_in_missed", "usb_out_missed")
WIRE = ("listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked")
HOST_EV = ("pkterr", "urberr", "sfgap", "ringlow")
# the per-second count in sec.jsonl ("in") and the event that times each one
COUNTED = (("zlp", "zlp"), ("errpk", "pkterr"), ("urberr", "urberr"), ("odd", "oddpkt"), ("offramp", "offramp"))


class Run:
    def __init__(self, rundir):
        self.dir = rundir
        self.ev = [json.loads(line) for line in open(rundir + "/usb/events.jsonl")]
        self.times = {}
        for x in self.ev:
            if "t" in x:
                self.times.setdefault(x["ev"], []).append(x["t"])
        for v in self.times.values():
            v.sort()
        self.sec = {}
        for line in open(rundir + "/usb/sec.jsonl"):
            s = json.loads(line)
            self.sec[int(s["t"])] = s
        try:
            anchors = re.findall(r"clock anchor: host ([0-9.]+) \S+ uptime ([0-9.]+)", open(rundir + "/run.log").read())
        except FileNotFoundError:
            anchors = []
        self.anchor_note = None if len(anchors) == 1 else f"{len(anchors)} clock anchor lines in run.log, want 1"
        self.off = float(anchors[0][0]) - float(anchors[0][1]) if len(anchors) == 1 else None
        self.diag = []
        if self.off is not None:
            for line in open(rundir + "/diag-1hz.txt"):
                try:
                    t = float(line.split()[0]) + self.off
                except (ValueError, IndexError):
                    continue
                self.diag.append((t, {k: int(v) for k, v in re.findall(r"(\w+)=(-?\d+)", line)}))

    def counters(self, a, b, keys, end_fresh=True, fresh=FRESH):
        """The change of KEYS from the last sample at or before A to the first at or after B
        (with end_fresh False: the last at or before B). (deltas, None) or (None, why not)."""
        if self.off is None:
            return None, self.anchor_note
        rows = [(t, kv) for t, kv in self.diag if all(k in kv for k in keys)]
        before = [r for r in rows if r[0] <= a]
        after = [r for r in rows if r[0] >= b] if end_fresh else [r for r in rows if r[0] <= b][-1:]
        if not before or a - before[-1][0] > fresh:
            return None, f"{keys[0]} not sampled within {fresh:.0f} s before the window"
        if not after or abs(after[0][0] - b) > fresh:
            return None, f"{keys[0]} not sampled within {fresh:.0f} s of the window's end"
        d = [after[0][1][k] - before[-1][1][k] for k in keys]
        if any(x < 0 for x in d):
            return None, f"{keys[0]} went backwards (a daemon restarted?)"
        return d, None

    def seconds(self, a, b):
        """The capture's seconds [t - 1, t) that overlap [a, b]: (records, missing seconds)."""
        want = range(math.floor(a) + 1, math.floor(b) + 2)
        return [self.sec[t] for t in want if t in self.sec], [t for t in want if t not in self.sec]

    def count(self, recs, a, b, key, ev):
        """Events EV inside [a, b], plus those of the overlapping seconds whose lines were suppressed."""
        ts, n = self.times.get(ev, []), 0
        for r in recs:
            here = ts[bisect.bisect_left(ts, r["t"] - 1):bisect.bisect_left(ts, r["t"])]
            n += sum(a <= x <= b for x in here) + max(0, r["in"].get(key, len(here)) - len(here))
        return n

    def evidence(self, x):
        """(host, empty) at a slip: from its own fields, or for older captures from its packet lengths and the
        host's events in the 1.5 ms before it (None when such a second suppressed lines)."""
        if "host" in x:
            return x["host"], x["empty"]
        rec = self.sec.get(math.floor(x["t"]) + 1, {"in": {}})
        if rec["in"].get("suppressed", 0):
            return None, None
        host = any(e["ev"] in HOST_EV and "t" in e and x["t"] - 0.0015 <= e["t"] <= x["t"] for e in self.ev)
        empty = x.get("prev_lens", []).count(0) + x.get("lens", [])[:x.get("pkt", 0)].count(0)
        return int(host), empty

    def silent_runs(self, a, b):
        """Silent runs that overlap [a, b], a run still open at the capture's end included: (runs, frames, why
        not known)."""
        runs, note = [], None
        ended = {x["t"] for x in self.ev if x["ev"] in ("silent", "silent_tail") and "t" in x}
        for x in self.ev:
            if x["ev"] == "silent":
                runs.append((x["t"], x.get("t_end", x["t"] + x["frames"] / RATE), x["frames"]))
            elif x["ev"] == "silent_tail":
                if "t" in x:
                    runs.append((x["t"], math.inf, x["frames"]))
                else:
                    note = "a silent run at the capture's end, its start not logged"
            elif x["ev"] == "silent_start" and x["t"] not in ended:
                runs.append((x["t"], math.inf, 0))             # still silent: the capture runs on
        hit = [r for r in runs if r[0] <= b and r[1] >= a]
        return len(hit), sum(r[2] for r in hit), note

    def step(self, a, b):
        """(verdict, line) for the window [a, b]."""
        recs, missing = self.seconds(a, b)
        why = []
        if missing:
            why.append(f"{len(missing)} s missing from the capture (first {missing[0]})")
        n = {key: self.count(recs, a, b, key, ev) for key, ev in COUNTED}
        other = sum(r.get("other_errpk", 0) for r in recs)
        checked = sum(r["in"]["checked"] for r in recs)
        expected = RATE * (len(recs) + len(missing))
        if checked < COVER * expected:
            why.append(f"{checked} of {expected} ramp frames checked")
        prev = self.sec.get(math.floor(a), recs[0] if recs else {})
        drops = (recs[-1].get("usbmon_dropped", 0) - prev.get("usbmon_dropped", 0)) if recs else 0
        if drops:
            why.append(f"usbmon dropped {drops} events")
        maxgap = max((r["in"]["maxgap_ms"] for r in recs), default=0.0)
        cls = {"BRIDGE": 0, "HOST": 0, "UNRESOLVED": 0}
        steps = []
        for x in self.ev:
            if x["ev"] == "disc" and a <= x["t"] <= b:
                host, empty = self.evidence(x)
                cls["UNRESOLVED" if host is None or (host and empty) else "HOST" if host else "BRIDGE"] += 1
                steps.append(x["step"])
        runs, sframes, note = self.silent_runs(a, b)
        if note:
            why.append(note)
        po, why_po = self.counters(a, b, PLAYOUT)
        us, _ = self.counters(a, b, USB)
        wi, _ = self.counters(a, b, WIRE)
        if why_po:
            why.append(why_po)
        defect = (any(n.values()) or other or steps or runs or (po is not None and po[0] > 0))
        verdict = "DEFECT" if defect else "INCOMPLETE" if why else "CLEAN"
        fmt = lambda v: "n/a" if v is None else "/".join(f"+{x}" for x in v)
        line = (f"{verdict}: empties {n['zlp']}, IN error packets {n['errpk']}, URB errors {n['urberr']}, "
                f"odd packets {n['odd']}, slips {len(steps)} (BRIDGE {cls['BRIDGE']}, HOST {cls['HOST']}, "
                f"UNRESOLVED {cls['UNRESOLVED']}) steps {steps[:10]}, silent runs {runs} ({sframes} frames), "
                f"off-ramp {n['offramp']}, underruns {fmt(po and po[:1])} (placements/jumps {fmt(po and po[1:])}) | "
                f"{b - a:.1f} s, {checked}/{expected} ramp frames checked, other iso error packets {other}, "
                f"usbmon drops {drops}, max completion gap {maxgap:.2f} ms | usb_in/out_missed {fmt(us)} | "
                f"wire seq/interrupted/unlocked {fmt(wi)}")
        rates = iperf(self.dir, a, b)
        if rates:
            line += " | load " + ", ".join(f"{k} {v:.1f}" for k, v in rates.items()) + " Mbit/s"
        if why:
            line += " | not covered: " + "; ".join(why)
        return verdict, line


def iperf(rundir, a, b):
    """The host's iperf3 rates in Mbit/s by stream: the mean of the intervals logged in [a, b]."""
    got = {}
    for name, f in (("usb0", "iperf-ncm.txt"), ("relay", "iperf-relay.txt")):
        try:
            lines = open(f"{rundir}/{f}").read().splitlines()
        except FileNotFoundError:
            continue
        for line in lines:
            m = re.match(r"(\d+) \[ *\d+\](?:\[(\w+)-C\])? +[0-9.]+-[0-9.]+ +sec .* ([0-9.]+) ([KMG]?)bits/sec", line)
            if m and a <= int(m[1]) <= b and not re.search(r"sender|receiver", line):
                key = f"{name} {m[2]}" if m[2] else name
                got.setdefault(key, []).append(float(m[3]) * {"K": 1e-3, "M": 1.0, "G": 1e3, "": 1e-6}[m[4]])
    return {k: sum(v) / len(v) for k, v in got.items()}


def worst(verdicts):
    return "DEFECT" if "DEFECT" in verdicts else "INCOMPLETE" if "INCOMPLETE" in verdicts or not verdicts else "CLEAN"


def step(rundir, a, b):
    print(Run(rundir).step(a, b)[1])
    return 0


def talt(rundir, toggles, want):
    r = Run(rundir)
    tg = []
    for line in open(toggles):                       # open time, close time, aplay's exit status
        f = line.split()
        if f:
            tg.append((float(f[0]), float(f[1]), int(f[2]) if len(f) > 2 else None))
    why = []
    if len(tg) != want:
        why.append(f"{len(tg)} of {want} opens done")
    failed = [i for i, x in enumerate(tg) if x[2] != 0]
    if failed:
        why.append(f"{len(failed)} opens failed or not recorded (first #{failed[0]})")
    v, line = r.step(tg[0][0] - 0.2, tg[-1][1] + 0.5) if tg else ("INCOMPLETE", "no toggle recorded")
    verdict = "DEFECT" if v == "DEFECT" else "INCOMPLETE" if v == "INCOMPLETE" or why else "CLEAN"
    empties = [x["t"] for x in r.ev if x["ev"] in ("zlp", "pkterr")]
    slips = [x["t"] for x in r.ev if x["ev"] == "disc"]
    cnt = lambda a, b: (sum(a <= t <= b for t in empties), sum(a <= t <= b for t in slips))
    opens = [cnt(o - 0.2, o + 1.0) for o, _, _ in tg]
    closes = [cnt(c - 1.0, c + 0.5) for _, c, _ in tg]
    bad = lambda v: [i for i, x in enumerate(v) if x != (0, 0)]
    print(f"{verdict}: {len(tg)} playback opens and closes of {want}{', ' + '; '.join(why) if why else ''}; "
          f"at opens {sum(x[0] for x in opens)} empty or error packets / {sum(x[1] for x in opens)} slips "
          f"({len(bad(opens))} opens with any), at closes {sum(x[0] for x in closes)} / {sum(x[1] for x in closes)} "
          f"({len(bad(closes))} closes with any) | the whole period: {line}")
    for i in bad(opens)[:10]:
        print(f"  open #{i} at {tg[i][0]:.3f}: empty or error packets {opens[i][0]}, slips {opens[i][1]}")
    for i in bad(closes)[:10]:
        print(f"  close #{i} at {tg[i][1]:.3f}: empty or error packets {closes[i][0]}, slips {closes[i][1]}")
    return 0


def run(rundir):
    r = Run(rundir)
    ph = [line.rstrip("\n").split("\t") for line in open(rundir + "/phases.tsv") if line.strip()]
    ph = [(name, float(t)) for name, t in ph]
    if len(ph) < 2 or ph[-1][0] != "end":
        print(f"INCOMPLETE: phases.tsv has no end line ({len(ph)} lines): the run did not finish")
        return 0
    got = []
    for (name, a), (_, b) in zip(ph, ph[1:]):
        v, line = r.step(a, b)
        got.append((name, v))
        print(f"phase {name} ({b - a:.0f} s): {line}")
    v, line = r.step(ph[0][1], ph[-1][1])
    verdict = worst([v] + [x for _, x in got])
    names = lambda w: ", ".join(n for n, x in got if x == w) or "none"
    print(f"RUN {verdict}: {len(got)} phases, {ph[-1][1] - ph[0][1]:.0f} s from {ph[0][0]} to the end; "
          f"DEFECT in {names('DEFECT')}; INCOMPLETE in {names('INCOMPLETE')} | the whole run: {line}")
    return 0


def wire(rundir, a, b):
    wi, why = Run(rundir).counters(a, b, WIRE, end_fresh=False, fresh=WIRE_FRESH)
    if wi is None:
        print(f"wire: not sampled ({why})")
        return 2
    print(f"wire seq/interrupted/unlocked {'/'.join(f'+{x}' for x in wi)}")
    return 1 if any(wi) else 0


def load(rundir):
    now = time.time()
    rates = iperf(rundir, now - 25, now)
    low = [k for k in ("usb0 TX", "usb0 RX", "relay") if rates.get(k, 0) < 1]
    print(f"load: {', '.join(f'{k} {v:.1f}' for k, v in rates.items()) or 'no interval'} Mbit/s in the last 25 s"
          + (f"; under 1 Mbit/s or not logged: {', '.join(low)}" if low else ""))
    return 1 if low else 0


def main():
    args = sys.argv[1:]
    try:
        if args[0] == "step" and len(args) == 4:
            return step(args[1], float(args[2]), float(args[3]))
        if args[0] == "talt" and len(args) == 4:
            return talt(args[1], args[2], int(args[3]))
        if args[0] == "run" and len(args) == 2:
            return run(args[1])
        if args[0] == "load" and len(args) == 2:
            return load(args[1])
        if args[0] == "wire" and len(args) == 4:
            return wire(args[1], float(args[2]), float(args[3]))
    except IndexError:
        pass
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
