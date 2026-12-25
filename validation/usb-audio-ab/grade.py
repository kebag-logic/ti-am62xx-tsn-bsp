#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""Grade a USB audio A/B run from its evidence: sec.jsonl, slips.jsonl, board.jsonl and journal.jsonl in
RUNDIR (EVIDENCE.md has every record and key).

    grade.py run RUNDIR          the run's verdict: exit 0 CLEAN, 4 DEFECT, 5 INCOMPLETE
    grade.py live RUNDIR [NOW]   the run so far, while it is written: exit 0 to go on, 1 to stop
                                 (NOW: the host time to judge freshness at, for tests; default now)

validate() checks every record and how they fit together; it computes no audio result. clean() is the one
positive conjunction, on validated evidence only. seen() names what failed in whatever parses. The run is
CLEAN when nothing is invalid and clean() holds; otherwise DEFECT when seen() found something, else
INCOMPLETE. A grader exception is INCOMPLETE. Each slip is attributed by its own rule, which never changes
the verdict.
"""
import json
import math
import sys
import time

RATE = 48000                    # the stream's frames a second
TOLERANCE = 480                 # 1 % of RATE: a second's checked or played frames
ANCHOR_WIDTH = 0.4              # the most seconds between an anchor's two host times
DRIFT = 0.4                     # the most seconds the two anchors' offsets may differ
PROBE_SECS = 10                 # at least one load probe per this many seconds of a phase
LIVE_LAG = 5.0                  # live: the newest second and sample at most this old
STATES = ("RESERVED", "SNAPSHOT", "STAGED", "STACK", "SIM", "FORMAT", "BOUND", "CAPTURE")
COUNTERS = ("playout_underruns", "playout_placements", "playout_jumps", "usb_in_missed", "usb_out_missed",
            "listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked")
WIRE = COUNTERS[5:]             # the source broke: live, the run stops
FILES = ("sec.jsonl", "slips.jsonl", "board.jsonl", "journal.jsonl")

# ---- the schema: a key's type, or a record (dict), a list of records, or an enum ----
N, I, F, S = "an integer >= 0", "an integer", "a number >= 0", "a string"


def enum(*values):
    return ("enum", values)


DIR = dict.fromkeys(("urbs", "urb_err", "urb_lost", "pkts", "pkt_ok", "pkt_empty", "pkt_err", "pkt_odd", "pkt_unread",
                     "frames"), N)
IN = dict(DIR, checked=N, silent=N, offramp=N, unread=N, slips=N)
COUNTS = {"in": IN, "out": DIR, "other_ep_err": N, "usbmon_dropped": N}
HEADER = {"rec": enum("header"), "schema": enum(1), "t0": N}
SECOND = {"rec": enum("sec"), "t": N, **COUNTS, "usbmon_stats": enum("read", "file")}
FOOTER = {"rec": enum("footer"), "end": N, "seconds": N, **COUNTS, "rc": enum(0)}
SLIP = {"t": F, "step": I, "silent_in_gap": N, "empty_in_gap": N, "host_pkts": N, "host_flags": N}
SAMPLE = {"seq": N, "uptime": F, "boot_id": S, **dict.fromkeys(COUNTERS, N)}
YNU = enum("yes", "no", "unknown")
LOADS = ("none", "full", "quiet")
PHASE = {"name": S, "secs": N, "play": enum("held", "none", "toggles"), "load": enum(*LOADS), "bursts": N,
         "dose_us": N, "toggles": N}
JOURNAL = {
    "plan": {"seq": N, "rec": S, "schema": enum(1), "label": S, "toggle_secs": N, "phases": ("list", PHASE)},
    "intent": {"seq": N, "rec": S, "from": S, "to": S, "at": N, "time": F, "undo": S},
    "result": {"seq": N, "rec": S, "to": S, "guard": YNU, "readback": YNU},
    "anchor": {"seq": N, "rec": S, "host_before": F, "uptime": F, "host_after": F, "boot_id": S},
    "probe": {"seq": N, "rec": S, "phase": S, "load": enum(*LOADS, "unknown")},
    "dose": {"seq": N, "rec": S, "phase": S, "bursts": N, "dose_us": N},
    "toggle": {"seq": N, "rec": S, "phase": S, "n": N, "open": F, "close": F, "rc": I},
}


def mismatch(v, spec, where):
    """Why V does not have the type SPEC, or None."""
    if isinstance(spec, dict):
        if type(v) is not dict:
            return f"{where}: not a record"
        if set(v) != set(spec):
            return f"{where}: keys {sorted(set(v) ^ set(spec))} missing or extra"
        return next((m for k in spec if (m := mismatch(v[k], spec[k], f"{where}.{k}"))), None)
    if isinstance(spec, tuple) and spec[0] == "list":
        if type(v) is not list or not v:
            return f"{where}: not a list of records"
        return next((m for i, x in enumerate(v) if (m := mismatch(x, spec[1], f"{where}[{i}]"))), None)
    if isinstance(spec, tuple):
        return None if any(type(v) is type(x) and v == x for x in spec[1]) else f"{where}: {v!r} not one of {spec[1]}"
    ok = {N: type(v) is int and v >= 0, I: type(v) is int, S: type(v) is str,
          F: type(v) in (int, float) and math.isfinite(v) and v >= 0}[spec]
    return None if ok else f"{where}: {v!r} is not {spec}"


def no_duplicates(pairs):
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("a key repeats")
    return dict(pairs)


def no_constant(name):
    raise ValueError(f"{name} is not a number")


def lines(rundir, name, final, bad):
    """The parsed lines of RUNDIR/NAME (None for a line that does not parse). Live, a last line without its
    newline is still being written and is left out; at the end it is a cut line."""
    try:
        with open(f"{rundir}/{name}", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        bad.append(f"{name}: {e}")
        return []
    parts = text.split("\n")
    if parts[-1] and final:
        bad.append(f"{name}:{len(parts)}: cut short (no newline)")
    out = []
    for n, line in enumerate(parts[:-1], 1):
        try:
            out.append(json.loads(line, object_pairs_hook=no_duplicates, parse_constant=no_constant))
        except ValueError as e:
            bad.append(f"{name}:{n}: {e}")
            out.append(None)
    return out


def typed(recs, spec_of, name, bad):
    """RECS with each record's schema checked; the ones that fail are reported and left None."""
    out = []
    for n, r in enumerate(recs, 1):
        spec = spec_of(r)
        why = "unknown record" if spec is None else mismatch(r, spec, f"{name}:{n}")
        if r is not None and why:
            bad.append(why if spec is not None else f"{name}:{n}: unknown record")
            r = None
        out.append(r)
    return out


class Run:
    """The evidence of RUNDIR, validated: .bad lists what does not hold."""

    def __init__(self, rundir, final=True):
        self.final, self.bad = final, []
        bad = self.bad
        self.raw = {name: lines(rundir, name, final, bad) for name in FILES}   # what parses, for seen()
        self.sec = typed(self.raw["sec.jsonl"], self.sec_spec, "sec.jsonl", bad)
        self.slips = typed(self.raw["slips.jsonl"], lambda r: SLIP, "slips.jsonl", bad)
        self.board = typed(self.raw["board.jsonl"], lambda r: SAMPLE, "board.jsonl", bad)
        self.journal = typed(self.raw["journal.jsonl"],
                             lambda r: JOURNAL.get(r.get("rec")) if type(r) is dict else {}, "journal.jsonl", bad)
        self.seconds, self.phases, self.toggles, self.anchors = {}, [], [], []
        self.plan, self.t0, self.end, self.offset = None, None, None, None
        if None in self.sec + self.slips + self.board + self.journal:
            return                            # what does not parse is reported; nothing is fitted around it
        self.validate_seconds()
        self.validate_board()
        self.validate_journal()
        self.validate_run()

    def sec_spec(self, r):
        if type(r) is not dict:
            return {}
        return {"header": HEADER, "sec": SECOND, "footer": FOOTER}.get(r.get("rec"))

    def validate_seconds(self):
        bad, recs = self.bad, self.sec
        if not recs or recs[0]["rec"] != "header":
            bad.append("sec.jsonl: no header first")
            return
        self.t0 = recs[0]["t0"]
        body = recs[1:]
        footer = body.pop() if body and body[-1]["rec"] == "footer" else None
        if self.final and footer is None:
            bad.append("sec.jsonl: no footer: the capture did not end")
        for n, r in enumerate(body):
            if r["rec"] != "sec" or r["t"] != self.t0 + 1 + n:
                bad.append(f"sec.jsonl:{n + 2}: not the second {self.t0 + 1 + n}")
                return
            for d in ("in", "out"):
                x = r[d]
                if x["pkts"] != sum(x[k] for k in ("pkt_ok", "pkt_empty", "pkt_err", "pkt_odd", "pkt_unread")):
                    bad.append(f"sec.jsonl:{n + 2}: {d} packets do not add up")
                if x["urb_err"] > x["urbs"]:
                    bad.append(f"sec.jsonl:{n + 2}: {d} more URB errors than URBs")
            if r["in"]["frames"] != sum(r["in"][k] for k in ("checked", "silent", "offramp", "unread")):
                bad.append(f"sec.jsonl:{n + 2}: in frames do not add up")
            self.seconds[r["t"]] = r
        self.end = body[-1]["t"] if body else self.t0
        if footer:
            want = {"in": {}, "out": {}}
            for d in ("in", "out"):
                want[d] = {k: sum(r[d][k] for r in body) for k in footer[d]}
            for k in ("other_ep_err", "usbmon_dropped"):
                want[k] = sum(r[k] for r in body)
            got = {k: footer[k] for k in want}
            if footer["end"] != self.end or footer["seconds"] != len(body) or got != want:
                bad.append("sec.jsonl: the footer is not the seconds' sums")
        for n, s in enumerate(self.slips, 1):
            t = math.floor(s["t"]) + 1
            if s["step"] == 0 or s["host_flags"] & ~14:
                bad.append(f"slips.jsonl:{n}: step 0 or unknown host flags")
            if n > 1 and s["t"] < self.slips[n - 2]["t"]:
                bad.append(f"slips.jsonl:{n}: out of time order")
            if t not in self.seconds and (self.final or t <= self.end):
                bad.append(f"slips.jsonl:{n}: at {s['t']:.3f}, outside the capture's seconds")
        per = {}
        for s in self.slips:
            per[math.floor(s["t"]) + 1] = per.get(math.floor(s["t"]) + 1, 0) + 1
        for t, r in self.seconds.items():
            if r["in"]["slips"] != per.get(t, 0):
                bad.append(f"sec.jsonl: the second {t} counts {r['in']['slips']} slips, "
                           f"slips.jsonl has {per.get(t, 0)}")

    def validate_board(self):
        bad, b = self.bad, self.board
        if not b:
            bad.append("board.jsonl: no sample")
            return
        for n, s in enumerate(b):
            if s["seq"] != n or math.floor(s["uptime"]) != math.floor(b[0]["uptime"]) + n:
                bad.append(f"board.jsonl:{n + 1}: not sample {n} in the second of uptime "
                           f"{math.floor(b[0]['uptime']) + n}")
                return
            if s["boot_id"] != b[0]["boot_id"]:
                bad.append(f"board.jsonl:{n + 1}: another boot")
            if n and any(s[c] < b[n - 1][c] for c in COUNTERS):
                bad.append(f"board.jsonl:{n + 1}: a counter decreased")

    def validate_journal(self):
        """The journal against the plan: transitions in order, each made at its whole second and read back;
        the phases with their probes, dose and toggles."""
        bad, j = self.bad, self.journal
        if not j or j[0]["rec"] != "plan":
            bad.append("journal.jsonl: no plan first")
            return
        self.plan = plan = j[0]
        names = [p["name"] for p in plan["phases"]]
        if len(set(names)) != len(names) or set(names) & set(STATES + ("START", "END", "RESTORED")):
            bad.append("journal.jsonl: phase names repeat or are state names")
            return
        for p in plan["phases"]:
            if (not p["secs"] or (p["toggles"] > 0) != (p["play"] == "toggles") or (not p["bursts"] and p["dose_us"])
                    or (p["toggles"] and not plan["toggle_secs"])):
                bad.append(f"journal.jsonl: the plan's phase {p['name']} does not hold together")
        order = ["START", *STATES, *names, "END", "RESTORED"]
        state, last_time, phase, pending, ats = "START", 0.0, None, None, {}
        inside = {name: {"probe": [], "dose": [], "toggle": []} for name in names}
        for n, r in enumerate(j):
            where = f"journal.jsonl:{n + 1}"
            if r["seq"] != n:
                bad.append(f"{where}: seq {r['seq']}, want {n}")
                return
            kind = r["rec"]
            if n == 0:
                if kind != "plan":
                    bad.append(f"{where}: the plan is record 0 only")
                continue
            if pending:                                   # an intent's result comes next
                if kind != "result" or r["to"] != pending or r["guard"] != "yes" or r["readback"] != "yes":
                    bad.append(f"{where}: the transition to {pending} not read back yes")
                    return
                state, pending = r["to"], None
                phase = state if state in inside else None
                continue
            if kind == "intent":
                nxt = order[order.index(state) + 1] if state != "RESTORED" else None
                if r["to"] != nxt or r["from"] != state:
                    bad.append(f"{where}: {r['from']} to {r['to']}, want {state} to {nxt}")
                    return
                if not r["at"] <= r["time"] < r["at"] + 1 or r["time"] <= last_time:
                    bad.append(f"{where}: made at {r['time']}, not in its second {r['at']} or not after the last")
                last_time, pending = r["time"], r["to"]
                if r["to"] == names[0] and (len(self.anchors) != 1 or j[n - 1]["rec"] != "anchor"):
                    bad.append(f"{where}: the first phase without an anchor right before it")
                ats[r["to"]] = r["at"]
            elif kind == "anchor":
                nxt = j[n + 1]["rec"] if n + 1 < len(j) else None
                first = state == "CAPTURE" and nxt in ("intent", None) and not self.anchors
                last = state == "END" and j[n - 1]["rec"] == "result" and len(self.anchors) == 1
                if not (first or last):
                    bad.append(f"{where}: an anchor not right before the first phase or right after END")
                self.anchors.append(r)
            elif kind in ("probe", "dose", "toggle"):
                if phase is None or r["phase"] != phase:
                    bad.append(f"{where}: a {kind} for {r['phase']} in {state}")
                else:
                    inside[phase][kind].append(r)
            else:
                bad.append(f"{where}: a {kind} out of place")
        if pending and self.final:
            bad.append(f"journal.jsonl: the transition to {pending} has no result")
        if self.final and (state not in ("END", "RESTORED") or len(self.anchors) != 2):
            bad.append(f"journal.jsonl: ends in {state} with {len(self.anchors)} anchors: the run did not finish")
        bounds = [ats[x] for x in names + ["END"] if x in ats]
        for i, p in enumerate(plan["phases"][:len(bounds)]):
            a, b = bounds[i], bounds[i + 1] if i + 1 < len(bounds) else None
            self.phases.append((p, a, b))
            if b is not None and b - a != p["secs"]:
                bad.append(f"journal.jsonl: the phase {p['name']} lasted {b - a} s, the plan {p['secs']} s")
            if b is None and not self.final:
                continue                                  # live: the phase still runs
            self.validate_phase(p, a, b, inside[p["name"]])

    def validate_phase(self, p, a, b, got):
        bad, name = self.bad, p["name"]
        if len(got["probe"]) < max(1, p["secs"] // PROBE_SECS) or any(x["load"] != p["load"] for x in got["probe"]):
            bad.append(f"phase {name}: {len(got['probe'])} load probes, not all {p['load']}")
        doses = [(x["bursts"], x["dose_us"]) for x in got["dose"]]
        if doses != ([(p["bursts"], p["dose_us"])] if p["bursts"] else []):
            bad.append(f"phase {name}: doses {doses}, the plan {p['bursts']} of {p['dose_us']} us")
        tg, ts = got["toggle"], self.plan["toggle_secs"]
        if len(tg) != p["toggles"]:
            bad.append(f"phase {name}: {len(tg)} of {p['toggles']} toggles")
        prev = a
        for n, x in enumerate(tg):
            if (x["n"] != n or x["open"] < prev or not ts <= x["close"] - x["open"] < ts + 1 or (b and x["close"] > b)
                    or x["rc"] != 0):
                bad.append(f"phase {name}: toggle {n} out of order or place, {x['close'] - x['open']:.2f} s, "
                           f"rc {x['rc']}")
            prev = x["close"]
            self.toggles.append(x)

    def validate_run(self):
        """The capture's seconds, the phases and the counter samples on one clock."""
        bad = self.bad
        if not self.phases or self.t0 is None:
            bad.append("no phase or no capture: nothing to grade")
            return
        if self.phases[0][1] != self.t0:
            bad.append(f"the first phase starts at {self.phases[0][1]}, the capture at {self.t0}")
        end = self.phases[-1][2]
        if self.final and end != self.end:
            bad.append(f"END at {end}, the capture's last second {self.end}")
        if not self.anchors or not self.board:
            return
        lo = min(x["host_before"] - x["uptime"] for x in self.anchors)
        hi = max(x["host_after"] - x["uptime"] for x in self.anchors)
        self.offset = (lo, hi)
        for x in self.anchors:
            if not 0 < x["host_after"] - x["host_before"] <= ANCHOR_WIDTH or x["boot_id"] != self.board[0]["boot_id"]:
                bad.append(f"an anchor {x['host_after'] - x['host_before']:.3f} s wide or of another boot")
        mid = [(x["host_before"] + x["host_after"]) / 2 - x["uptime"] for x in self.anchors]
        if max(mid) - min(mid) > DRIFT:
            bad.append(f"the anchors' offsets differ by {max(mid) - min(mid):.3f} s")
        # the samples span the run exactly: from the last surely before the first phase to the first surely after END
        u = [x["uptime"] for x in self.board]
        if u[0] + hi > self.phases[0][1] or (self.final and len(u) > 1 and u[1] + hi <= self.phases[0][1]):
            bad.append("the first counter sample is not the last one before the first phase")
        if self.final and end is not None and (u[-1] + lo < end or (len(u) > 1 and u[-2] + lo >= end)):
            bad.append("the last counter sample is not the first one after END")


def clean(r):
    """The positive conditions on validated evidence, each named: (name, held)."""
    held = {t for p, a, b in r.phases if p["play"] == "held" for t in range(a + 1, b + 1)}
    toggled = {t for x in r.toggles for t in range(math.ceil(x["open"]) + 1, math.floor(x["close"]) + 1)}
    secs = list(r.seconds.values())
    in_bad = ("urb_err", "urb_lost", "pkt_empty", "pkt_err", "pkt_odd", "pkt_unread", "silent", "offramp", "unread",
              "slips")
    out_bad = ("urb_err", "urb_lost", "pkt_empty", "pkt_err", "pkt_odd", "pkt_unread")
    first, last = r.board[0], r.board[-1]
    return [
        ("every second's IN packets and frames all good", all(not any(s["in"][k] for k in in_bad) for s in secs)),
        ("every second's OUT packets all good", all(not any(s["out"][k] for k in out_bad) for s in secs)),
        ("no other endpoint's error, no usbmon drop",
         all(not s["other_ep_err"] and not s["usbmon_dropped"] for s in secs)),
        ("every second 48000 frames checked", all(abs(s["in"]["checked"] - RATE) <= TOLERANCE for s in secs)),
        ("every held and toggled second 48000 frames played",
         all(abs(r.seconds[t]["out"]["frames"] - RATE) <= TOLERANCE for t in held | toggled)),
        ("no counter rose", all(first[c] == last[c] for c in COUNTERS)),
    ]


def seen(r):
    """What failed, in whatever parsed, valid or not: {what: count}."""
    got = {}

    def add(what, n):
        if type(n) is int and n > 0:
            got[what] = got.get(what, 0) + n

    for s in r.raw["sec.jsonl"]:
        if type(s) is dict and s.get("rec") == "sec":
            for d, keys in (("in", ("urb_err", "pkt_empty", "pkt_err", "pkt_odd", "silent", "offramp", "slips")),
                            ("out", ("urb_err", "pkt_empty", "pkt_err", "pkt_odd"))):
                for k in keys:
                    add(f"{d} {k}", s.get(d, {}).get(k) if type(s.get(d)) is dict else None)
            add("other_ep_err", s.get("other_ep_err"))
    add("slip lines", sum(1 for s in r.raw["slips.jsonl"] if type(s) is dict))
    samples = [s for s in r.raw["board.jsonl"] if type(s) is dict]
    for p, q in zip(samples, samples[1:]):
        for c in COUNTERS:
            if type(p.get(c)) is int and type(q.get(c)) is int:
                add(c, q[c] - p[c])
    return got


def attribute(slip, dropped):
    """HOST, BRIDGE or UNRESOLVED for one slip; DROPPED: usbmon lost events in its second, or that is not known."""
    s = slip
    if (s["step"] > 0 and not s["silent_in_gap"] and not s["empty_in_gap"] and s["host_pkts"] > 0
            and 5 * s["host_pkts"] <= s["step"] <= 7 * s["host_pkts"] and not dropped):
        return "HOST"
    if not s["host_pkts"] and not s["host_flags"] and not dropped:
        return "BRIDGE"
    return "UNRESOLVED"


def classes(r, slips):
    n = {"BRIDGE": 0, "HOST": 0, "UNRESOLVED": 0}
    for s in slips:
        sec = r.seconds.get(math.floor(s["t"]) + 1)
        n[attribute(s, sec is None or sec["usbmon_dropped"] > 0)] += 1
    return n


def phase_lines(r):
    """One line per phase: a view of the seconds it owns, and what was seen there."""
    out = []
    for p, a, b in r.phases:
        b = r.end if b is None else b
        secs = [r.seconds[t] for t in range(a + 1, b + 1) if t in r.seconds]
        tot = lambda d, k: sum(s[d][k] for s in secs)
        bad = {f"{d} {k}": tot(d, k) for d, keys in (("in", ("urb_err", "pkt_empty", "pkt_err", "pkt_odd", "silent",
                                                                 "offramp")), ("out", ("urb_err", "pkt_err")))
               for k in keys if tot(d, k)}
        slips = [s for s in r.slips if a <= s["t"] < b]
        rises = {}
        if r.offset:
            for x, y in zip(r.board, r.board[1:]):
                if x["uptime"] + r.offset[0] < b and y["uptime"] + r.offset[1] > a:
                    for c in COUNTERS:
                        if y[c] > x[c]:
                            rises[c] = rises.get(c, 0) + y[c] - x[c]
        cl = classes(r, slips)
        seen_here = ", ".join([f"{k} {v}" for k, v in bad.items()] + [f"{k} +{v}" for k, v in rises.items()] +
                              ([f"slips {len(slips)} (BRIDGE {cl['BRIDGE']}, HOST {cl['HOST']}, UNRESOLVED "
                                f"{cl['UNRESOLVED']}) steps {[s['step'] for s in slips][:10]}"] if slips else []))
        dose = f", {p['bursts']} bursts of {p['dose_us']} us" if p["bursts"] else ""
        out.append(f"phase {p['name']} ({b - a} s, play {p['play']}, load {p['load']}{dose}): "
                   f"seen {seen_here or 'nothing'} | checked {tot('in', 'checked')}, played {tot('out', 'frames')}, "
                   f"unread {tot('in', 'unread') + tot('in', 'pkt_unread') + tot('out', 'pkt_unread')}, "
                   f"usbmon drops {sum(s['usbmon_dropped'] for s in secs)}")
    return out


def verdict(r):
    """(verdict, why) of a final run."""
    found = seen(r)
    conditions = [] if r.bad else clean(r)
    unheld = [name for name, held in conditions if not held]
    if not r.bad and all(held for _, held in conditions):
        return "CLEAN", f"every record valid, {len(conditions)} conditions held"
    why = [f"invalid: {'; '.join(r.bad[:5])}{f' (+{len(r.bad) - 5} more)' if len(r.bad) > 5 else ''}"] if r.bad else []
    why += [f"not held: {'; '.join(unheld)}"] if unheld else []
    if found:
        return "DEFECT", " | ".join(["seen " + ", ".join(f"{k} {v}" for k, v in found.items())] + why)
    return "INCOMPLETE", "nothing seen | " + " | ".join(why)


def run(rundir):
    r = Run(rundir)
    if not r.bad or r.phases:
        try:
            print("\n".join(phase_lines(r)))
        except (KeyError, TypeError):
            pass                                          # the views of evidence that did not validate
    v, why = verdict(r)
    print(f"RUN {v}: {why}")
    return {"CLEAN": 0, "DEFECT": 4, "INCOMPLETE": 5}[v]


def live(rundir, now=None):
    """While the run is written: stop on evidence that does not validate, or a gap on the wire."""
    r = Run(rundir, final=False)
    why = list(r.bad)
    rose = [c for c in WIRE if seen(r).get(c)]
    if rose:
        why.append(f"the wire: {', '.join(rose)} rose")
    now = time.time() if now is None else now
    if not r.bad:
        if r.end is not None and r.end < now - LIVE_LAG:
            why.append(f"the capture's newest second is {now - r.end:.0f} s old")
        if r.offset and r.board[-1]["uptime"] + r.offset[1] < now - LIVE_LAG:
            why.append("the newest counter sample is old")
    print(f"live: stop: {'; '.join(why[:5])}" if why else "live: go on")
    return 1 if why else 0


def main():
    args = sys.argv[1:]
    if not (args[:1] == ["run"] and len(args) == 2 or args[:1] == ["live"] and len(args) in (2, 3)):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        return run(args[1]) if args[0] == "run" else live(args[1], float(args[2]) if len(args) == 3 else None)
    except Exception as e:                                # fail closed: a grader that cannot grade says so
        print(f"{'RUN INCOMPLETE' if args[0] == 'run' else 'live: stop'}: the grader failed: {e!r}")
        return 5 if args[0] == "run" else 1


if __name__ == "__main__":
    sys.exit(main())
