#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""Grade a usb-audio-ab.sh run directory (times in host seconds since the epoch).

    grade.py step RUNDIR A B [PLAY]      one window [A, B]; PLAY: play (the host's playback held open) or none
    grade.py talt RUNDIR TOGGLES.TSV N   the playback opens and closes: their whole period as one window, N expected
    grade.py run RUNDIR                  every phase of RUNDIR/phases.tsv as a named window, then the run as one
    grade.py wire RUNDIR A B             exit 1 on a gap on the wire in [A, B], 2 when that is not known
    grade.py load RUNDIR                 exit 1 when a host iperf3 stream logged under 1 Mbit/s in its last 25 s

Each grading mode exits 0 once it has printed its verdict; any other exit is a failure to grade.

RUNDIR holds what usb-audio-ab.sh writes: usb/{events,sec}.jsonl (usbiso-ramp),
diag-1hz.txt (the bridge's milan-dp counters once a second, its uptime first),
run.log (one clock anchor line: host time and the bridge's uptime), phases.tsv
(each phase's name, start and playback: play, none or toggles), toggles.tsv
(each playback open: open and close time, aplay's exit status, seconds played),
plan.env (TALT_N), and the host's iperf3 logs, their lines stamped in host seconds.

A window is DEFECT when it holds any empty, odd or erroneous IN packet, a URB
error, an iso error packet on the device's other endpoints, a slip, a silent
run, an off-ramp frame, a playout underrun or a gap on the wire (a sequence
mismatch, an interrupted or unlocked stream at the bridge's input).

It is CLEAN only when the evidence proves it complete; anything missing, reset
or ambiguous makes it INCOMPLETE:
- every second of the capture is there, with 99.9 % of 48 kHz checked ramp frames;
- usbmon's drop count was read for every second, and is 0 in each;
- the event file holds every event each second counts, and every line before it;
- the counters were sampled from before the window to after it, no sample
  more than 3 s from the next, and none went backwards;
- one clock anchor;
- with play, the whole seconds carry the host's playback: 99.9 % of 48 kHz in
  frames on the OUT endpoint, 99 % in each; with toggles, every open of the plan
  exited 0 and played its frames.

An event the capture logged gives its exact time. A count with no event, which
the capture suppressed or the file lost, is taken as inside the window.

A slip is HOST when the host reported something between it and the last frame
that continued the ramp (a packet or URB error, a start-frame gap, an empty
ring), no empty packet came there, and packet errors alone account for its
frames (5 to 7 a packet). It is BRIDGE when the host reported nothing there.
Any other slip is UNRESOLVED. This is the host's view only.
"""
import bisect
import json
import math
import re
import sys
import time

RATE = 48000                    # the stream format's frames a second
COVER = 0.999                   # the share of RATE x seconds that must be checked ramp frames, or played frames
SECOND_COVER = 0.99             # the share of RATE each second must play: completions fall either side of a second
FRESH = 3.0                     # the most seconds between two counter samples, and outside the window
WIRE_FRESH = 10.0               # the stop rule's: its last sample within this many seconds of now
PLAYOUT = ("playout_underruns", "playout_placements", "playout_jumps")
USB = ("usb_in_missed", "usb_out_missed")
WIRE = ("listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked")
HOST_EV = ("pkterr", "urberr", "sfgap", "ringlow")
# the per-second count in sec.jsonl ("in"), the event that times each one, and whether usbiso-ramp writes
# every such event (True) or may suppress some, counted in "suppressed" (False)
COUNTED = (("zlp", "zlp", False), ("errpk", "pkterr", False), ("urberr", "urberr", True), ("odd", "oddpkt", False),
           ("offramp", "offramp", False), ("disc", "disc", True))
STATS_KNOWN = ("read", "file")  # usbmon's drop count read, or given with a pcap


def complete_lines(path):
    """The lines of PATH that end in a newline: a writer may be in the middle of the last one."""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return text.split("\n")[:-1]


def brief(why):
    """WHY without repeats, at most 3 of them and how many more."""
    why = sorted(set(why), key=why.index)
    return why[:3] + ([f"{len(why) - 3} more such"] if len(why) > 3 else [])


class Run:
    def __init__(self, rundir):
        self.dir = rundir
        lines = complete_lines(rundir + "/usb/events.jsonl")
        self.ev_lines = len(lines)
        self.ev = [json.loads(line) for line in lines]
        self.times = {}
        for x in self.ev:
            if "t" in x:
                self.times.setdefault(x["ev"], []).append(x["t"])
        for v in self.times.values():
            v.sort()
        start = next((x for x in self.ev if x["ev"] == "start"), {})
        self.dev = str(start.get("dev"))
        self.frame_bytes = start.get("channels", 32) * start.get("ssize", 4)
        self.sec = {}
        for line in complete_lines(rundir + "/usb/sec.jsonl"):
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
            for line in complete_lines(rundir + "/diag-1hz.txt"):
                try:
                    t = float(line.split()[0]) + self.off
                except (ValueError, IndexError):
                    continue
                self.diag.append((t, {k: int(v) for k, v in re.findall(r"(\w+)=(-?\d+)", line)}))

    def counters(self, a, b, keys, end_fresh=True, fresh=FRESH):
        """What KEYS added over [A, B]: every increase from the last sample at or before A through the first at
        or after B (with end_fresh False: the last at or before B, within FRESH of it), summed per key.
        (sums, None), or (sums or None, why the window is not covered): samples too far apart or outside it,
        or a counter that went backwards (its rise is still summed)."""
        if self.off is None:
            return None, self.anchor_note
        rows = [(t, kv) for t, kv in self.diag if all(k in kv for k in keys)]
        times = [t for t, _ in rows]
        i = bisect.bisect_right(times, a) - 1
        j = bisect.bisect_left(times, b) if end_fresh else bisect.bisect_right(times, b) - 1
        if i < 0 or a - times[i] > fresh:
            return None, f"{keys[0]} not sampled within {fresh:.0f} s before the window"
        if j >= len(rows) or j < i or abs(times[j] - b) > fresh:
            return None, f"{keys[0]} not sampled within {fresh:.0f} s of the window's end"
        span = rows[i:j + 1]
        sums = [0] * len(keys)
        why = []
        for (t0, p), (t1, q) in zip(span, span[1:]):
            if t1 - t0 > fresh:
                why.append(f"{keys[0]} not sampled for {t1 - t0:.1f} s from {t0:.1f}")
            for n, k in enumerate(keys):
                d = q[k] - p[k]
                if d > 0:
                    sums[n] += d
                elif d < 0:
                    why.append(f"{k} went backwards at {t1:.1f} ({p[k]} to {q[k]}): reset, not a new baseline")
        return sums, "; ".join(why[:3]) or None

    def seconds(self, a, b):
        """The capture's seconds [t - 1, t) that overlap [a, b]: (records, missing seconds)."""
        want = range(math.floor(a) + 1, math.floor(b) + 2)
        return [self.sec[t] for t in want if t in self.sec], [t for t in want if t not in self.sec]

    def in_second(self, ev, t):
        ts = self.times.get(ev, [])
        return ts[bisect.bisect_left(ts, t - 1):bisect.bisect_left(ts, t)]

    def tally(self, recs, a, b):
        """Per counted kind: its events inside [a, b], plus every count of these seconds without its event.
        Also why the event file does not account for these seconds' counts."""
        n, why = {}, []
        for key, ev, every in COUNTED:
            n[key] = 0
        for r in recs:
            short = 0
            for key, ev, every in COUNTED:
                here = self.in_second(ev, r["t"])
                n[key] += sum(a <= x <= b for x in here)
                if key not in r["in"]:
                    continue
                missing = r["in"][key] - len(here)
                if missing < 0:
                    why.append(f"{len(here)} {ev} events in the second to {r['t']}, counted {r['in'][key]}")
                    continue
                n[key] += missing
                if every and missing:
                    why.append(f"{missing} {ev} events counted in the second to {r['t']} missing from events.jsonl")
                elif not every:
                    short += missing
            if short != r["in"].get("suppressed", short):
                why.append(f"{short} events counted in the second to {r['t']} not in events.jsonl, "
                           f"{r['in'].get('suppressed')} suppressed")
            if "ev_lines" not in r:
                why.append("the event file's line count not recorded")
            elif r["ev_lines"] > self.ev_lines:
                why.append(f"events.jsonl holds {self.ev_lines} lines, {r['ev_lines']} written before the second to "
                           f"{r['t']}: cut short")
        return n, brief(why)

    def drops(self, recs):
        """(usbmon drops in these seconds, why that is not known)."""
        unknown = [r["t"] for r in recs if r.get("usbmon_stats") not in STATS_KNOWN]
        why = f"usbmon's drop count not known for {len(unknown)} s (first the second to {unknown[0]})" if unknown else None
        return sum(r.get("usbmon_dropped", 0) for r in recs), why

    def attribute(self, x):
        """BRIDGE, HOST or UNRESOLVED for the slip X (see the module's text)."""
        if "host" in x:
            host, empty, pkts = x["host"], x["empty"], x.get("host_pkts")
            if not host:
                return "BRIDGE"
            if empty or pkts is None or (host == 1 and not 5 * pkts <= x["step"] <= 7 * pkts):
                return "UNRESOLVED"
            return "HOST"
        # a capture before the host field: the host's events in the 1.5 ms before it, or a suppressed second
        rec = self.sec.get(math.floor(x["t"]) + 1, {"in": {}})
        near = any(e["ev"] in HOST_EV and "t" in e and x["t"] - 0.0015 <= e["t"] <= x["t"] for e in self.ev)
        return "UNRESOLVED" if near or rec["in"].get("suppressed", 0) else "BRIDGE"

    def silent_runs(self, recs, a, b):
        """Silent runs that overlap [a, b], a run still open at the capture's end included: (runs, frames, why
        not known). A second that counts silent frames with no run over it counts as one of unknown length."""
        runs, why = [], []
        ended = {x["t"] for x in self.ev if x["ev"] in ("silent", "silent_tail") and "t" in x}
        for x in self.ev:
            if x["ev"] == "silent":
                runs.append((x["t"], x.get("t_end", x["t"] + x["frames"] / RATE), x["frames"]))
            elif x["ev"] == "silent_tail":
                if "t" in x:
                    runs.append((x["t"], math.inf, x["frames"]))
                else:
                    why.append("a silent run at the capture's end, its start not logged")
            elif x["ev"] == "silent_start" and x["t"] not in ended:
                runs.append((x["t"], math.inf, 0))             # still silent: the capture runs on
        hit = [r for r in runs if r[0] <= b and r[1] >= a]
        frames = sum(r[2] for r in hit)
        lost = []
        for r in recs:
            if r["in"].get("silent", 0) and not any(s[0] < r["t"] and s[1] >= r["t"] - 1 for s in runs):
                lost.append(f"{r['in']['silent']} silent frames in the second to {r['t']} and no silent run logged")
                hit.append((r["t"] - 1, r["t"], r["in"]["silent"]))
                frames += r["in"]["silent"]
        return len(hit), frames, why + brief(lost)

    def played(self, recs, a, b):
        """Why the host's playback over [a, b] is not proven, or None: the whole seconds inside it must carry
        99.9 % of 48 kHz in frames on the bridge's OUT endpoint, and each of them 99 %."""
        whole = [r for r in recs if r["t"] - 1 >= a and r["t"] <= b]
        if not whole:
            return "no whole second to prove the playback in"
        short = [r["t"] for r in whole if self.out_frames(r) < SECOND_COVER * RATE]
        if short:
            return (f"playback not proven in {len(short)} of {len(whole)} s (first the second to {short[0]}: "
                    f"{self.out_frames(self.sec[short[0]])} OUT frames)")
        total = sum(self.out_frames(r) for r in whole)
        if total < COVER * RATE * len(whole):
            return f"{total} OUT frames played in {len(whole)} s"
        return None

    def out_frames(self, r):
        dev = r.get("devs", {}).get(self.dev)
        return dev[1] // self.frame_bytes if dev else 0

    def step(self, a, b, play="none", notes=()):
        """(verdict, line) for the window [a, b], the host's playback PLAY (play or none) in it; NOTES are
        further reasons the window is not covered."""
        recs, missing = self.seconds(a, b)
        why = list(notes)
        if missing:
            why.append(f"{len(missing)} s missing from the capture (first {missing[0]})")
        n, why_ev = self.tally(recs, a, b)
        why += why_ev
        other = sum(r.get("other_errpk", 0) for r in recs)
        checked = sum(r["in"]["checked"] for r in recs)
        expected = RATE * (len(recs) + len(missing))
        if checked < COVER * expected:
            why.append(f"{checked} of {expected} ramp frames checked")
        drops, why_drops = self.drops(recs)
        if why_drops:
            why.append(why_drops)
        if drops:
            why.append(f"usbmon dropped {drops} events")
        maxgap = max((r["in"]["maxgap_ms"] for r in recs), default=0.0)
        cls = {"BRIDGE": 0, "HOST": 0, "UNRESOLVED": 0}
        steps = []
        for x in self.ev:
            if x["ev"] == "disc" and a <= x["t"] <= b:
                cls[self.attribute(x)] += 1
                steps.append(x["step"])
        cls["UNRESOLVED"] += n["disc"] - len(steps)          # counted, its event lost: no position to judge
        runs, sframes, why_silent = self.silent_runs(recs, a, b)
        why += why_silent
        po, why_po = self.counters(a, b, PLAYOUT)
        wi, why_wi = self.counters(a, b, WIRE)
        us, _ = self.counters(a, b, USB)
        why += [w for w in (why_po, why_wi) if w]
        if play == "play":
            why_play = self.played(recs, a, b)
            if why_play:
                why.append(why_play)
        elif play != "none":
            why.append(f"the playback in the window not stated ({play})")
        underruns = po[0] if po else 0
        defect = (any(n.values()) or other or runs or underruns or (wi and any(wi)))
        verdict = "DEFECT" if defect else "INCOMPLETE" if why else "CLEAN"
        fmt = lambda v: "n/a" if v is None else "/".join(f"+{x}" for x in v)
        line = (f"{verdict}: empties {n['zlp']}, IN error packets {n['errpk']}, URB errors {n['urberr']}, "
                f"odd packets {n['odd']}, slips {n['disc']} (BRIDGE {cls['BRIDGE']}, HOST {cls['HOST']}, "
                f"UNRESOLVED {cls['UNRESOLVED']}) steps {steps[:10]}, silent runs {runs} ({sframes} frames), "
                f"off-ramp {n['offramp']}, underruns {fmt(po and po[:1])} (placements/jumps {fmt(po and po[1:])}), "
                f"wire seq/interrupted/unlocked {fmt(wi)} | "
                f"{b - a:.1f} s, playback {play}, {checked}/{expected} ramp frames checked, other iso error packets "
                f"{other}, usbmon drops {drops}, max completion gap {maxgap:.2f} ms | usb_in/out_missed {fmt(us)}")
        rates = iperf(self.dir, a, b)
        if rates:
            line += " | load " + ", ".join(f"{k} {v:.1f}" for k, v in rates.items()) + " Mbit/s"
        if why:
            line += " | not covered: " + "; ".join(why)
        return verdict, line

    def toggles(self, path, want):
        """The toggles of PATH, and why they do not prove the plan's WANT opens: (toggles, why)."""
        tg = []
        for line in open(path, encoding="utf-8"):
            f = line.split()
            if f:
                tg.append((float(f[0]), float(f[1]), int(f[2]) if len(f) > 2 else None,
                           float(f[3]) if len(f) > 3 else None))
        why = []
        if len(tg) != want:
            why.append(f"{len(tg)} of {want} opens done")
        failed = [i for i, x in enumerate(tg) if x[2] != 0]
        if failed:
            why.append(f"{len(failed)} opens failed or not recorded (first #{failed[0]})")
        short = []
        for i, (o, c, _, secs) in enumerate(tg):
            recs, missing = self.seconds(o, c)
            if secs is None or missing or sum(self.out_frames(r) for r in recs) < COVER * RATE * secs:
                short.append(i)
        if short:
            why.append(f"{len(short)} opens without their frames on the OUT endpoint (first #{short[0]})")
        return tg, why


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


def step(rundir, a, b, play):
    print(Run(rundir).step(a, b, play)[1])
    return 0


def talt_lines(r, path, want):
    """(verdict, lines) for the playback opens and closes of PATH."""
    tg, why = r.toggles(path, want)
    v, line = r.step(tg[0][0] - 0.2, tg[-1][1] + 0.5) if tg else ("INCOMPLETE", "no toggle recorded")
    verdict = "DEFECT" if v == "DEFECT" else "INCOMPLETE" if v == "INCOMPLETE" or why else "CLEAN"
    empties = [x["t"] for x in r.ev if x["ev"] in ("zlp", "pkterr")]
    slips = [x["t"] for x in r.ev if x["ev"] == "disc"]
    cnt = lambda a, b: (sum(a <= t <= b for t in empties), sum(a <= t <= b for t in slips))
    opens = [cnt(x[0] - 0.2, x[0] + 1.0) for x in tg]
    closes = [cnt(x[1] - 1.0, x[1] + 0.5) for x in tg]
    bad = lambda v: [i for i, x in enumerate(v) if x != (0, 0)]
    out = [f"{verdict}: {len(tg)} playback opens and closes of {want}{', ' + '; '.join(why) if why else ''}; "
           f"at opens {sum(x[0] for x in opens)} empty or error packets / {sum(x[1] for x in opens)} slips "
           f"({len(bad(opens))} opens with any), at closes {sum(x[0] for x in closes)} / {sum(x[1] for x in closes)} "
           f"({len(bad(closes))} closes with any) | the whole period: {line}"]
    out += [f"  open #{i} at {tg[i][0]:.3f}: empty or error packets {opens[i][0]}, slips {opens[i][1]}"
            for i in bad(opens)[:10]]
    out += [f"  close #{i} at {tg[i][1]:.3f}: empty or error packets {closes[i][0]}, slips {closes[i][1]}"
            for i in bad(closes)[:10]]
    return verdict, out


def talt(rundir, toggles, want):
    print("\n".join(talt_lines(Run(rundir), toggles, want)[1]))
    return 0


def plan(rundir):
    """RUNDIR/plan.env's NAME=VALUE lines."""
    try:
        return dict(line.rstrip("\n").split("=", 1) for line in open(rundir + "/plan.env") if "=" in line)
    except FileNotFoundError:
        return {}


def run(rundir):
    r = Run(rundir)
    ph = [line.rstrip("\n").split("\t") for line in open(rundir + "/phases.tsv") if line.strip()]
    ph = [(f[0], float(f[1]), f[2] if len(f) > 2 else "not stated") for f in ph]
    if len(ph) < 2 or ph[-1][0] != "end":
        print(f"INCOMPLETE: phases.tsv has no end line ({len(ph)} lines): the run did not finish")
        return 0
    if any(q[1] <= p[1] for p, q in zip(ph, ph[1:])):
        print("INCOMPLETE: phases.tsv's phases are not in time order")
        return 0
    want = plan(rundir).get("TALT_N")
    got = []
    for (name, a, play), (_, b, _) in zip(ph, ph[1:]):
        if play == "toggles":
            why = (["plan.env has no TALT_N"] if want is None else
                   r.toggles(rundir + "/toggles.tsv", int(want))[1])
            v, line = r.step(a, b, "none", why)
        else:
            v, line = r.step(a, b, play)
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
    if wi and any(wi):
        print(f"wire seq/interrupted/unlocked {'/'.join(f'+{x}' for x in wi)}{' (' + why + ')' if why else ''}")
        return 1
    if why:
        print(f"wire: not known ({why})")
        return 2
    print(f"wire seq/interrupted/unlocked {'/'.join(f'+{x}' for x in wi)}")
    return 0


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
        if args[0] == "step" and len(args) in (4, 5):
            return step(args[1], float(args[2]), float(args[3]), args[4] if len(args) == 5 else "not stated")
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
