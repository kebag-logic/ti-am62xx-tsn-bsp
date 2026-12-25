#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""Grade a USB audio A/B run from its evidence in RUNDIR (EVIDENCE.md has every record and key).

    grade.py run RUNDIR          the run's verdict: exit 0 CLEAN, 4 DEFECT, 5 INCOMPLETE
    grade.py live RUNDIR [NOW]   the run so far, while it is written: exit 0 to go on, 1 to stop
                                 (NOW: the host time to judge freshness at, for tests; default now)

Run() validates every record and how they fit together (V1 to V13); it computes no audio result. clean() is
the one positive conjunction (C1 to C7), on a validated run only. seen() names what failed in every line, read
or not. The run is CLEAN when it validated and clean() holds; otherwise DEFECT when seen() found something,
else INCOMPLETE. A grader exception is INCOMPLETE. Each slip is attributed by its own rule, which never
changes the verdict. The replay (V3) runs usbiso-ramp: $USBISO_RAMP, or the one built beside this file.
"""
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time

RATE = 48000                    # the stream's frames a second
TOLERANCE = 480                 # 1 % of RATE: a second's checked or played frames
PKTS = 8000                     # packets a second: one a microframe
PKT_TOLERANCE = 80              # 1 % of PKTS
ODD_FRAMES = 24                 # the most whole frames an odd packet holds: 3 x 1024 bytes
ANCHOR_WIDTH = 0.4              # the most seconds between an anchor's two host times
DRIFT = 0.4                     # the most seconds the two anchors' offsets may differ
PROBE_EVERY = 5                 # probe n of a phase is made in its second a + 5 n
TOGGLE_SHORT = 0.1              # a toggle's OUT may run this much shorter than toggle_secs
LIVE_LAG = 5.0                  # live: the newest record and sample at most this old
STATES = ("RESERVED", "SNAPSHOT", "STAGED", "STACK", "SIM", "FORMAT", "BOUND", "CAPTURE")
COUNTERS = ("playout_underruns", "playout_placements", "playout_jumps", "usb_in_missed", "usb_out_missed",
            "listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked")
FILES = ("sec.jsonl", "slips.jsonl", "board.jsonl", "journal.jsonl")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
KNOWN_FLAGS = 2 | 4 | 8 | 16
NO_SCHEDULE = 16

# ---- the schema: a key's type, or a record (dict), a list of records, or an enum ----
N, I, F, S = "an integer >= 0", "an integer", "a number >= 0", "a string"


def enum(*values):
    return ("enum", values)


DIR = dict.fromkeys(("urbs", "urb_err", "urb_lost", "sub_lost", "pkts", "pkt_5", "pkt_6", "pkt_7", "pkt_empty",
                     "pkt_err", "pkt_odd", "pkt_unread", "frames", "frames_odd"), N)
IN = dict(DIR, checked=N, silent=N, offramp=N, unread=N, slips=N, sf_skip=N)
COUNTS = {"in": IN, "out": DIR, "other_ep_err": N, "usbmon_dropped": N}
HEADER = {"rec": enum("header"), "schema": enum(2), "t0": N, "dev": N, "ramp_bits": N, "ppu_in": N, "ppu_out": N}
SECOND = {"rec": enum("sec"), "t": N, **COUNTS, "out_first": F, "out_last": F, "usbmon_stats": enum("read")}
FOOTER = {"rec": enum("footer"), "end": N, "seconds": N, **COUNTS, "rc": enum(0)}
SLIP = {"t": F, "gap_from": F, "step": I, "silent_in_gap": N, "empty_in_gap": N, "host_pkts": N, "host_flags": N}
SAMPLE = {"seq": N, "uptime": F, "boot_id": S, **dict.fromkeys(COUNTERS, N)}
YNU = enum("yes", "no", "unknown")
LOADS = ("none", "full", "quiet")
PHASE = {"name": S, "secs": N, "play": enum("held", "none", "toggles"), "load": enum(*LOADS), "bursts": N,
         "dose_us": N, "toggles": N}
JOURNAL = {
    "plan": {"seq": N, "rec": S, "schema": enum(2), "toggle_secs": N, "phases": ("list", PHASE)},
    "intent": {"seq": N, "rec": S, "from": S, "to": S, "at": N, "time": F, "undo": S},
    "result": {"seq": N, "rec": S, "to": S, "guard": YNU, "readback": YNU},
    "anchor": {"seq": N, "rec": S, "host_before": F, "uptime": F, "host_after": F, "boot_id": S},
    "probe": {"seq": N, "rec": S, "phase": S, "time": F, "load": enum(*LOADS, "unknown")},
    "dose": {"seq": N, "rec": S, "phase": S, "bursts": N, "dose_us": N},
    "toggle": {"seq": N, "rec": S, "phase": S, "n": N, "open": F, "close": F, "rc": I},
}

# what a record counts as failed (seen) and as lost by the capture (neither proves nor disproves the audio)
IN_FAILED = ("urb_err", "pkt_empty", "pkt_err", "pkt_odd", "silent", "offramp", "slips", "sf_skip")
OUT_FAILED = ("urb_err", "pkt_empty", "pkt_err", "pkt_odd")
LOST = ("urb_lost", "sub_lost", "pkt_unread")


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


def read_lines(rundir, name, final, bad):
    """RUNDIR/NAME's lines as text. Live, a last line without its newline is still being written and is left out;
    at the end it is a cut line, kept for seen()."""
    try:
        with open(f"{rundir}/{name}", encoding="utf-8") as f:
            parts = f.read().split("\n")
    except (OSError, UnicodeDecodeError) as e:
        bad.append(f"{name}: {e}")
        return []
    if parts[-1] and final:
        bad.append(f"{name}:{len(parts)}: cut short (no newline)")
    return parts if final and parts[-1] else parts[:-1]


def typed(text, spec_of, name, bad):
    """V1: each line parsed and checked against its schema; a line that is not a valid record is reported and
    left None."""
    out = []
    for n, line in enumerate(text, 1):
        try:
            r = json.loads(line, object_pairs_hook=no_duplicates, parse_constant=no_constant)
        except ValueError as e:
            bad.append(f"{name}:{n}: {e}")
            out.append(None)
            continue
        spec = spec_of(r) if type(r) is dict else None
        why = mismatch(r, spec, f"{name}:{n}") if spec else f"{name}:{n}: not a known record"
        if why:
            bad.append(why)
            r = None
        out.append(r)
    return out


# ---- the relations (EVIDENCE.md#relations): one function each, on a record R and the header H ----
def packets_add_up(r, h):
    return all(r[d]["pkts"] == sum(r[d][k] for k in ("pkt_5", "pkt_6", "pkt_7", "pkt_empty", "pkt_err", "pkt_odd",
                                                     "pkt_unread")) for d in ("in", "out"))


def urbs_hold_packets(r, h):
    return all(r[d]["pkts"] == h[ppu] * (r[d]["urbs"] + r[d]["urb_lost"]) and r[d]["urb_err"] <= r[d]["urbs"]
               and r[d]["sub_lost"] <= r[d]["urbs"] for d, ppu in (("in", "ppu_in"), ("out", "ppu_out")))


def frames_come_from_packets(r, h):
    def held(x, unread):
        return (x["frames"] == 5 * x["pkt_5"] + 6 * x["pkt_6"] + 7 * x["pkt_7"] + x["frames_odd"] + unread
                and x["frames_odd"] <= ODD_FRAMES * x["pkt_odd"])
    return held(r["in"], r["in"]["unread"]) and held(r["out"], 0)


def ramp_adds_up(r, h):
    x = r["in"]
    return x["frames"] == x["checked"] + x["silent"] + x["offramp"] + x["unread"]


def out_times_in_record(r, h):
    first, last = r["out_first"], r["out_last"]
    if not r["out"]["urbs"]:
        return first == last == 0
    return r["t"] - 1 <= first <= last < r["t"]


RELATIONS = (packets_add_up, urbs_hold_packets, frames_come_from_packets, ramp_adds_up, out_times_in_record)


def slips_counted(r, slips):
    return r["in"]["slips"] == sum(1 for s in slips if math.floor(s["t"]) + 1 == r["t"])


def gap_in_records(s, recs):
    """The slip's gap evidence within what the records of its gap counted."""
    total = lambda k: sum(x["in"][k] for x in recs)
    return (s["silent_in_gap"] <= total("silent") and s["empty_in_gap"] <= total("pkt_empty")
            and s["host_pkts"] <= total("pkt_err") + total("sf_skip"))


INTEGRITY = ("footer", "replay")


class Run:
    """The evidence of RUNDIR. .bad lists what does not hold; .valid is True only once every check ran and
    found nothing. INTEGRITY: the V3 checks to make, both by default; the desk tests' mutation closure leaves
    them out, so that it stands on the relations."""

    def __init__(self, rundir, final=True, integrity=INTEGRITY):
        self.rundir, self.final, self.bad, self.valid = rundir, final, [], False
        bad = self.bad
        self.text = {name: read_lines(rundir, name, final, bad) for name in FILES}
        self.sec = typed(self.text["sec.jsonl"], self.sec_spec, "sec.jsonl", bad)
        self.slips = typed(self.text["slips.jsonl"], lambda r: SLIP, "slips.jsonl", bad)
        self.board = typed(self.text["board.jsonl"], lambda r: SAMPLE, "board.jsonl", bad)
        self.journal = typed(self.text["journal.jsonl"], lambda r: JOURNAL.get(r.get("rec")), "journal.jsonl", bad)
        self.header = self.footer = self.plan = self.t0 = self.end = self.offset = None
        self.seconds, self.owner, self.phases, self.toggles, self.anchors, self.at = {}, {}, [], [], [], {}
        self.entered = set()                      # the states whose transition was read back
        if bad:
            return                            # what is not a record is reported; nothing is fitted around it
        for check in (self.validate_seconds, self.validate_slips, self.validate_board, self.validate_journal,
                      self.validate_run) + ((lambda: self.validate_integrity(integrity),) if final else ()):
            check()
            if bad:
                return
        self.valid = True

    def sec_spec(self, r):
        return {"header": HEADER, "sec": SECOND, "footer": FOOTER}.get(r.get("rec"))

    def validate_seconds(self):
        """V2: the header, the records one a second from t0 with every relation, the footer."""
        bad, recs = self.bad, self.sec
        if not recs or recs[0]["rec"] != "header":
            bad.append("sec.jsonl: no header first")
            return
        self.header = h = recs[0]
        self.t0 = h["t0"]
        body = recs[1:]
        if body and body[-1]["rec"] == "footer":
            self.footer = body.pop()
        elif self.final:
            bad.append("sec.jsonl: no footer: the capture did not end")
        for n, r in enumerate(body):
            if r["rec"] != "sec" or r["t"] != self.t0 + n:
                bad.append(f"sec.jsonl:{n + 2}: not the record {self.t0 + n}")
                return
            broken = [f.__name__ for f in RELATIONS if not f(r, h)]
            if broken:
                bad.append(f"sec.jsonl:{n + 2}: {', '.join(broken)} do not hold")
            self.seconds[r["t"]] = r
        last = body[-1]["t"] if body else self.t0 - 1
        if self.footer:
            self.end = self.footer["end"]
            if last != self.end + 1 or self.end < self.t0 + 1 or self.footer["seconds"] != self.end - self.t0:
                bad.append(f"sec.jsonl: the records end at {last}, not at the tail {self.end + 1} after "
                           f"{self.footer['seconds']} seconds of the plan, at least one")
        else:
            self.end = last                   # live: the newest record

    def validate_slips(self):
        """V4: each slip in time order inside the records, its gap within what they counted."""
        bad = self.bad
        for n, s in enumerate(self.slips, 1):
            t = math.floor(s["t"]) + 1
            if s["step"] == 0 or s["host_flags"] & ~KNOWN_FLAGS or s["gap_from"] > s["t"]:
                bad.append(f"slips.jsonl:{n}: step 0, unknown host flags, or the gap after the slip")
            if n > 1 and s["t"] < self.slips[n - 2]["t"]:
                bad.append(f"slips.jsonl:{n}: out of time order")
            if t not in self.seconds:
                bad.append(f"slips.jsonl:{n}: at {s['t']:.3f}, outside the records")
            recs = self.gap_records(s, 0, 0)
            if recs is not None and not gap_in_records(s, recs):
                bad.append(f"slips.jsonl:{n}: gap_in_records does not hold")
        for r in self.seconds.values():
            if not slips_counted(r, self.slips):
                bad.append(f"sec.jsonl: the record {r['t']}: slips_counted does not hold")

    def gap_records(self, s, before, after):
        """The records from BEFORE ahead of the slip's gap's first to AFTER past its own, or None when one is
        not there."""
        first, last = math.floor(s["gap_from"]) + 1 - before, math.floor(s["t"]) + 1 + after
        recs = [self.seconds.get(t) for t in range(first, last + 1)]
        return None if None in recs else recs

    def validate_board(self):
        """V5: the samples."""
        bad, b = self.bad, self.board
        if not b:
            bad.append("board.jsonl: no sample")
            return
        if not UUID.fullmatch(b[0]["boot_id"]):
            bad.append(f"board.jsonl:1: boot_id {b[0]['boot_id']!r} is not a UUID")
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
        """V6, V10 to V13: the transitions in order against the plan, each phase's probes, dose and toggles."""
        bad, j = self.bad, self.journal
        if not j or j[0]["rec"] != "plan":
            bad.append("journal.jsonl: no plan first")
            return
        self.plan = plan = j[0]
        if not self.plan_holds(plan):
            return
        names = [p["name"] for p in plan["phases"]]
        order = ["START", *STATES, *names, "END", "RESTORED"]
        state, last_time, pending = "START", 0.0, None
        inside = {name: {"probe": [], "dose": [], "toggle": []} for name in names}
        for n, r in enumerate(j):
            where = f"journal.jsonl:{n + 1}"
            if r["seq"] != n:
                bad.append(f"{where}: seq {r['seq']}, want {n}")
                return
            kind = r["rec"]
            if n == 0:
                continue
            if kind == "plan":
                bad.append(f"{where}: a second plan")
            elif pending:                                 # V6: an intent's result comes next
                if kind != "result" or r["to"] != pending or r["guard"] != "yes" or r["readback"] != "yes":
                    bad.append(f"{where}: the transition to {pending} not read back yes")
                    return
                state, pending = r["to"], None
                self.entered.add(state)
            elif kind == "intent":
                nxt = order[order.index(state) + 1] if state != "RESTORED" else None
                if r["to"] != nxt or r["from"] != state:
                    bad.append(f"{where}: {r['from']} to {r['to']}, want {state} to {nxt}")
                    return
                if not r["at"] <= r["time"] < r["at"] + 1 or r["time"] <= last_time:
                    bad.append(f"{where}: made at {r['time']}, not in its second {r['at']} or not after the last")
                last_time, pending = r["time"], r["to"]
                self.at[r["to"]] = r
            elif kind == "anchor":
                prev, nxt = j[n - 1], j[n + 1] if n + 1 < len(j) else None
                first = state == "CAPTURE" and not self.anchors and (nxt is None or nxt["rec"] == "intent")
                last = state == "END" and prev["rec"] == "result" and len(self.anchors) == 1
                if not (first or last):
                    bad.append(f"{where}: an anchor not right before the first phase or right after END")
                self.anchors.append(r)
            elif kind in inside.get(state, {}) and r["phase"] == state:
                inside[state][kind].append(r)
            else:
                bad.append(f"{where}: a {kind} in {state}")
        if pending and self.final:
            bad.append(f"journal.jsonl: the transition to {pending} has no result")
        if self.final and (state not in ("END", "RESTORED") or len(self.anchors) != 2):
            bad.append(f"journal.jsonl: ends in {state} with {len(self.anchors)} anchors: the run did not finish")
        starts = [self.at[x] for x in names + ["END"] if x in self.at]
        for i, p in enumerate(plan["phases"][:len(starts)]):
            a, b = starts[i]["at"], starts[i + 1]["at"] if i + 1 < len(starts) else None
            self.phases.append((p, a, b))
            if b is not None and b - a != p["secs"]:
                bad.append(f"journal.jsonl: the phase {p['name']} lasted {b - a} s, the plan {p['secs']} s")
            made = (starts[i]["time"], starts[i + 1]["time"] if b is not None else math.inf)
            self.validate_phase(p, a, b, made, inside[p["name"]])

    def plan_holds(self, plan):
        """V10."""
        names = [p["name"] for p in plan["phases"]]
        broken = [p["name"] for p in plan["phases"] if not p["secs"] or (p["toggles"] > 0) != (p["play"] == "toggles")
                  or (p["bursts"] > 0) != (p["dose_us"] > 0)]
        if len(set(names)) != len(names) or set(names) & set(STATES + ("START", "END", "RESTORED")):
            broken.append("names repeat or are state names")
        if (plan["toggle_secs"] > 0) != any(p["toggles"] for p in plan["phases"]):
            broken.append("toggle_secs")
        if broken:
            self.bad.append(f"journal.jsonl: the plan does not hold together: {', '.join(broken)}")
        return not broken

    def validate_phase(self, p, a, b, made, got):
        """V11 to V13 for the phase P from A to B (None: live, it still runs), its transitions made at the host
        times MADE: live, only what is written so far, and the probes whose second has passed once the phase
        was entered."""
        bad, name, ts = self.bad, p["name"], self.plan["toggle_secs"]
        upto = b if b is not None else self.end
        slots = [a + PROBE_EVERY * n for n in range(math.ceil(p["secs"] / PROBE_EVERY))]
        due = [x for x in slots if b is not None or (name in self.entered and x + 1 <= upto)]
        probes = got["probe"]
        if not len(due) <= len(probes) <= len(slots) or any(
                not max(x, made[0]) <= y["time"] < x + 1 or y["load"] != p["load"] for x, y in zip(slots, probes)):
            bad.append(f"phase {name}: probes at {[round(y['time'] - a, 2) for y in probes]} s with "
                       f"{[y['load'] for y in probes]}, want one in each second {[x - a for x in slots]} with "
                       f"{p['load']}")
        doses = [(x["bursts"], x["dose_us"]) for x in got["dose"]]
        if doses != ([(p["bursts"], p["dose_us"])] if p["bursts"] else []) and (b is not None or doses):
            bad.append(f"phase {name}: doses {doses}, the plan {p['bursts']} of {p['dose_us']} us")
        tg = got["toggle"]
        if len(tg) != p["toggles"] and (b is not None or len(tg) > p["toggles"]):
            bad.append(f"phase {name}: {len(tg)} of {p['toggles']} toggles")
        prev = None
        for n, x in enumerate(tg):
            if (x["n"] != n or not made[0] <= x["open"] < x["close"] <= made[1]
                    or not ts <= x["close"] - x["open"] < ts + 1 or (prev and math.floor(x["open"]) <= math.floor(prev["close"])) or x["rc"] != 0):
                bad.append(f"phase {name}: toggle {n} out of order or place, {x['close'] - x['open']:.2f} s, "
                           f"rc {x['rc']}")
            prev = x
            self.toggles.append((p, x))

    def validate_run(self):
        """V7 to V9: the records, the phases and the samples on one clock."""
        bad = self.bad
        if not self.phases:
            if self.final:
                bad.append("no phase: nothing to grade")
            return
        if self.phases[0][1] != self.t0:
            bad.append(f"the first phase starts at {self.phases[0][1]}, the records at {self.t0} + 1")
        end = self.phases[-1][2]
        if self.final and end != self.end:
            bad.append(f"END at {end}, the footer's end {self.end}")
        self.owner = {self.t0: "lead"}                    # V8: the owner of each record
        for p, a, b in self.phases:
            for t in range(a + 1, (b if b is not None else max(self.seconds, default=a)) + 1):
                self.owner[t] = p["name"]
        if end is not None:
            self.owner[end + 1] = "tail"
        if set(self.seconds) - set(self.owner) or (self.final and set(self.owner) != set(self.seconds)):
            bad.append("the lead, the phases and the tail do not own the records one to one")
        self.validate_anchors()

    def validate_anchors(self):
        """V7 and V9."""
        bad, x = self.bad, self.anchors
        if not x:
            return
        lo = min(a["host_before"] - a["uptime"] for a in x)
        hi = max(a["host_after"] - a["uptime"] for a in x)
        self.offset = (lo, hi)
        for a in x:
            if not 0 < a["host_after"] - a["host_before"] <= ANCHOR_WIDTH or a["boot_id"] != self.board[0]["boot_id"]:
                bad.append(f"an anchor {a['host_after'] - a['host_before']:.3f} s wide or of another boot")
        mid = [(a["host_before"] + a["host_after"]) / 2 - a["uptime"] for a in x]
        if max(mid) - min(mid) > DRIFT:
            bad.append(f"the anchors' offsets differ by {max(mid) - min(mid):.3f} s")
        first_phase = self.at[self.phases[0][0]["name"]]
        if not self.at["CAPTURE"]["time"] <= x[0]["host_before"] or x[0]["host_after"] > first_phase["time"]:
            bad.append("the first anchor is not between CAPTURE and the first phase")
        if len(x) == 2:
            restored = self.at.get("RESTORED")
            if (x[1]["host_before"] < self.at["END"]["time"] or (restored and x[1]["host_after"] > restored["time"])
                    or x[1]["uptime"] <= x[0]["uptime"]):
                bad.append("the last anchor is not after END (and before RESTORED)")
        # V9: from the last sample surely before the first phase to the first surely after END
        u, end = [s["uptime"] for s in self.board], self.phases[-1][2]
        if u[0] + hi > self.phases[0][1] or (self.final and len(u) > 1 and u[1] + hi <= self.phases[0][1]):
            bad.append("the first counter sample is not the last one before the first phase")
        if self.final and (u[-1] + lo < end or (len(u) > 1 and u[-2] + lo >= end)):
            bad.append("the last counter sample is not the first one after END")

    def validate_integrity(self, checks):
        """V3: the footer's sums, and the reader's own output again from the capture."""
        bad, body, foot = self.bad, list(self.seconds.values()), self.footer
        want = {d: {k: sum(r[d][k] for r in body) for k in foot[d]} for d in ("in", "out")}
        want.update({k: sum(r[k] for r in body) for k in ("other_ep_err", "usbmon_dropped")})
        if "footer" in checks and {k: foot[k] for k in want} != want:
            bad.append("sec.jsonl: the footer is not the records' sums")
        if "replay" in checks:
            self.replay()

    def replay(self):
        bad, h = self.bad, self.header
        reader = os.environ.get("USBISO_RAMP") or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                "usbiso-ramp")
        with tempfile.TemporaryDirectory(prefix="usb-audio-replay-") as d:
            args = [reader, "--pcap", f"{self.rundir}/evidence.pcap", "--pcap-drops", f"{self.rundir}/evidence.drops",
                    "--dev", h["dev"], "--ramp-bits", h["ramp_bits"], "--ppu-in", h["ppu_in"], "--ppu-out",
                    h["ppu_out"], "--t0", self.t0, "--end", self.end, "--no-evidence", "--out", d]
            try:
                subprocess.run([str(a) for a in args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=3600)
                same = all(open(f"{d}/{name}", "rb").read() == open(f"{self.rundir}/{name}", "rb").read()
                           for name in ("sec.jsonl", "slips.jsonl"))
            except (OSError, subprocess.SubprocessError) as e:
                bad.append(f"the replay of evidence.pcap failed: {e}")
                return
        if not same:
            bad.append("the replay of evidence.pcap does not give sec.jsonl and slips.jsonl")


def frames_played(recs):
    return sum(x["out"]["frames"] for x in recs)


def toggles_played(r):
    """C6: in a toggles or none phase, each record's OUT ends inside one toggle; each toggle's OUT runs long
    enough, with its frames."""
    ts, per = r.plan["toggle_secs"], {}
    for p, a, b in r.phases:
        if p["play"] == "held":
            continue
        closed = max([y["close"] for q, y in r.toggles if q is p], default=a)
        for t in range(a + 1, (b if b is not None else r.end) + 1):
            x = r.seconds.get(t)
            if not x or not x["out"]["urbs"]:
                continue
            inside = [n for n, (q, y) in enumerate(r.toggles) if y["open"] <= x["out_first"] <= x["out_last"]
                      <= y["close"]]
            if not inside and b is None and x["out_first"] > closed:
                continue                              # live: a toggle still open, not yet journaled
            if not inside:
                return False
            per.setdefault(inside[0], []).append(x)
    for n, (p, y) in enumerate(r.toggles):
        if y["close"] > r.end:
            continue                                  # live: its records are not all written yet
        recs = per.get(n, [])
        span = max(x["out_last"] for x in recs) - min(x["out_first"] for x in recs) if recs else 0
        if span < ts - TOGGLE_SHORT or frames_played(recs) < 0.99 * RATE * span:
            return False
    return True


def clean(r):
    """C1 to C7 on a validated run: (name, held)."""
    assert r.valid
    recs = list(r.seconds.values())
    held = [r.seconds[t] for t, o in r.owner.items() if t in r.seconds and o in
            {p["name"] for p, _, _ in r.phases if p["play"] == "held"}]
    in_bad = ("urb_err", "urb_lost", "sub_lost", "pkt_empty", "pkt_err", "pkt_odd", "pkt_unread", "silent",
              "offramp", "unread", "slips", "sf_skip")
    out_bad = ("urb_err", "urb_lost", "sub_lost", "pkt_empty", "pkt_err", "pkt_odd", "pkt_unread")
    first, last = r.board[0], r.board[-1]
    return [
        ("C1 every record's IN URBs, packets and frames all good", all(not any(x["in"][k] for k in in_bad)
                                                                       for x in recs)),
        ("C2 every record's OUT URBs and packets all good", all(not any(x["out"][k] for k in out_bad) for x in recs)),
        ("C3 no other endpoint's error, no usbmon drop",
         all(not x["other_ep_err"] and not x["usbmon_dropped"] for x in recs)),
        ("C4 every record 48000 frames checked in 8000 packets",
         all(abs(x["in"]["checked"] - RATE) <= TOLERANCE and abs(x["in"]["pkts"] - PKTS) <= PKT_TOLERANCE
             for x in recs)),
        ("C5 every held second 48000 frames played in 8000 packets",
         all(abs(x["out"]["frames"] - RATE) <= TOLERANCE and abs(x["out"]["pkts"] - PKTS) <= PKT_TOLERANCE
             for x in held)),
        ("C6 every toggle played through its open interval, and nothing played outside the toggles",
         toggles_played(r)),
        ("C7 no counter rose", all(first[c] == last[c] for c in COUNTERS)),
    ]


def counts_in(text, keys):
    """Each KEY's integer value in a line that may be cut: {key: value}."""
    return {k: int(m.group(1)) for k in keys if (m := re.search(f'"{k}":([0-9]+)', text))}


def seen(r):
    """What failed, in every line, read or not: {what: count}. A count is the larger of the records' sum (a
    partial line's counts added) and the footer's."""
    got = {}

    def add(what, n):
        if type(n) is int and n > 0:
            got[what] = got.get(what, 0) + n

    keys = [(d, k) for d, ks in (("in", IN_FAILED), ("out", OUT_FAILED)) for k in ks] + [("", "other_ep_err")]
    body, footer = {}, {}
    for line in r.text["sec.jsonl"]:
        part = {}
        for d, names in (("in", IN_FAILED), ("out", OUT_FAILED)):
            m = re.search(f'"{d}":{{([^}}]*)', line)
            part.update({(d, k): v for k, v in counts_in(m.group(1), names).items()} if m else {})
        part.update({("", k): v for k, v in counts_in(line, ("other_ep_err",)).items()})
        try:
            is_footer = json.loads(line).get("rec") == "footer"
        except (ValueError, AttributeError):
            is_footer = False
        for key, v in part.items():
            into = footer if is_footer else body
            into[key] = into.get(key, 0) + v
    for d, k in keys:
        add(f"{d} {k}".strip(), max(body.get((d, k), 0), footer.get((d, k), 0)))
    add("slip lines", sum(1 for line in r.text["slips.jsonl"] if line.strip()))
    for c in COUNTERS:                                    # each counter's rises across the samples that hold it
        values = [v[c] for line in r.text["board.jsonl"] if c in (v := counts_in(line, (c,)))]
        add(c, sum(max(0, q - p) for p, q in zip(values, values[1:])))
    return got


def attribute(slip, whole):
    """HOST, BRIDGE or UNRESOLVED for one slip; WHOLE: the capture lost nothing around its gap."""
    s = slip
    if (whole and s["step"] > 0 and not s["silent_in_gap"] and not s["empty_in_gap"] and s["host_pkts"] > 0
            and 5 * s["host_pkts"] <= s["step"] <= 7 * s["host_pkts"] and not s["host_flags"] & NO_SCHEDULE):
        return "HOST"
    if whole and not s["host_pkts"] and not s["host_flags"]:
        return "BRIDGE"
    return "UNRESOLVED"


def capture_whole(r, s):
    """Every record from the one before the gap's first to the one after the slip's is there, with no drop and
    nothing lost (usbmon's count of a drop can come a record early or late)."""
    recs = r.gap_records(s, 1, 1)
    return recs is not None and all(not x["usbmon_dropped"] and not x["in"]["unread"] and
                                    not any(x[d][k] for d in ("in", "out") for k in LOST) for x in recs)


def classes(r, slips):
    n = {"BRIDGE": 0, "HOST": 0, "UNRESOLVED": 0}
    for s in slips:
        n[attribute(s, capture_whole(r, s))] += 1
    return n


def phase_lines(r):
    """One line per owner of records: a view of its records, and what was seen there."""
    out = []
    spans = [("lead", "", r.t0 - 1, r.t0)] + [(p["name"], p, a, b if b is not None else r.end) for p, a, b in r.phases]
    if r.final:
        spans.append(("tail", "", r.end, r.end + 1))
    for name, p, a, b in spans:
        recs = [r.seconds[t] for t in range(a + 1, b + 1) if t in r.seconds]
        tot = lambda d, k: sum(x[d][k] for x in recs)
        bad = {f"{d} {k}": tot(d, k) for d, keys in (("in", IN_FAILED + LOST + ("unread",)), ("out", OUT_FAILED + LOST))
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
        what = ", ".join([f"{k} {v}" for k, v in bad.items()] + [f"{k} +{v}" for k, v in rises.items()] +
                         ([f"slips {len(slips)} (BRIDGE {cl['BRIDGE']}, HOST {cl['HOST']}, UNRESOLVED "
                           f"{cl['UNRESOLVED']}) steps {[s['step'] for s in slips][:10]}"] if slips else []))
        kind = (f", play {p['play']}, load {p['load']}" + (f", {p['bursts']} bursts of {p['dose_us']} us"
                                                            if p["bursts"] else "")) if p else ""
        out.append(f"{'phase ' if p else ''}{name} ({b - a} s{kind}): seen {what or 'nothing'} | IN "
                   f"{tot('in', 'pkts')} packets, {tot('in', 'checked')} frames checked | OUT "
                   f"{tot('out', 'pkts')} packets, {tot('out', 'frames')} frames | usbmon drops "
                   f"{sum(x['usbmon_dropped'] for x in recs)}")
    return out


def verdict(r):
    """(verdict, why) of a final run."""
    found = seen(r)
    conditions = clean(r) if r.valid else []
    unheld = [name for name, held in conditions if not held]
    if r.valid and not unheld:
        return "CLEAN", f"every record valid, {len(conditions)} conditions held"
    why = [f"invalid: {'; '.join(r.bad[:5])}{f' (+{len(r.bad) - 5} more)' if len(r.bad) > 5 else ''}"] if r.bad else []
    why += [f"not held: {'; '.join(unheld)}"] if unheld else []
    if found:
        return "DEFECT", " | ".join(["seen " + ", ".join(f"{k} {v}" for k, v in found.items())] + why)
    return "INCOMPLETE", "nothing seen | " + " | ".join(why)


def run(rundir):
    r = Run(rundir)
    if r.valid:
        print("\n".join(phase_lines(r)))
    v, why = verdict(r)
    plan = ", ".join(f"{p['name']} {p['secs']} s" for p in r.plan["phases"]) if r.plan else "no plan"
    cl = classes(r, r.slips) if r.valid else None
    slips = f"slips {len(r.slips)}: " + ", ".join(f"{k} {n}" for k, n in cl.items()) if cl else "slips not graded"
    print(f"RUN {v}: {why} | plan: {plan} | {slips}")
    return {"CLEAN": 0, "DEFECT": 4, "INCOMPLETE": 5}[v]


def live(rundir, now=None):
    """While the run is written: stop on anything written that does not hold, or evidence too old."""
    r = Run(rundir, final=False)
    why = list(r.bad)
    now = time.time() if now is None else now
    if r.valid and r.phases:
        why += [f"not held: {name}" for name, held in clean(r) if not held]
        if r.end < now - LIVE_LAG:
            why.append(f"the newest record is {now - r.end:.0f} s old")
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
