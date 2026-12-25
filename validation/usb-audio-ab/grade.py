#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""Grade a USB audio A/B run from its evidence in RUNDIR (EVIDENCE.md has every record and key).

    grade.py run RUNDIR PLAN          the run's verdict: exit 0 CLEAN, 4 DEFECT, 5 INCOMPLETE
    grade.py live RUNDIR PLAN [NOW]   the run so far, while it is written: exit 0 to go on, 1 to stop
                                      (NOW: the host time to judge freshness at, for tests; default now)

PLAN is the plan the run was ordered with, from outside RUNDIR: {"toggle_secs": N, "phases": [...]}. Run()
validates every record and how they fit together (V1 to V14); it computes no audio result. clean() is the one
positive conjunction (C1 to C7), on a validated run only. seen() names what failed in every line, read or not.
The run is CLEAN when it validated, clean() holds and seen() found nothing; otherwise DEFECT when seen() found
something, else INCOMPLETE. A grader exception is INCOMPLETE. Each slip is attributed by its own rule, which
never changes the verdict. The replay (V3) runs usbiso-ramp: $USBISO_RAMP, else build/usbiso-ramp beside this
file, else usbiso-ramp beside it.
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
PROBE_EVERY = 5                 # probe n >= 1 of a phase is made in its second a + 5 n; probe 0 before a + 5
TOGGLE_SHORT = 0.1              # a toggle's OUT may run this much shorter than toggle_secs
OPEN_LAG = 0.5                  # a playback's first OUT URB ends at most this long after its recorded open
CLOSE_LAG = 0.25                # a toggle's last OUT URB ends at most this long before its close
PPU = 8                         # the packets of each URB of the bench's two endpoints (one a microframe)
LIVE_LAG = 5.0                  # live: the newest record and sample at most this old
STATES = ("RESERVED", "SNAPSHOT", "STAGED", "STACK", "SIM", "FORMAT", "BOUND", "CAPTURE")
COUNTERS = ("playout_underruns", "playout_placements", "playout_jumps", "usb_in_missed", "usb_out_missed",
            "listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked")
FILES = ("sec.jsonl", "slips.jsonl", "board.jsonl", "journal.jsonl")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
KNOWN_FLAGS = 2 | 4 | 8 | 16 | 32
NO_SCHEDULE = 16
CONTRADICTS = 32
READER_RC = {1: "stopped early", 2: "a usage or I/O error", 3: "the capture is malformed or ends before its tail",
             4: "the evidence reached its cap (--evidence-mb, EVIDENCE.md): the capture cannot be read again"}

# ---- the schema: a key's type, or a record (dict), a list of records, or an enum ----
N, I, F, S = "an integer >= 0", "an integer", "a number >= 0", "a string"


def enum(*values):
    return ("enum", values)


DIR = dict.fromkeys(("urbs", "urb_err", "urb_stopped", "urb_lost", "sub_lost", "pkts", "pkt_5", "pkt_6", "pkt_7",
                     "pkt_empty", "pkt_err", "pkt_odd", "pkt_stopped", "pkt_unread", "frames", "frames_odd"), N)
IN = dict(DIR, checked=N, silent=N, offramp=N, unread=N, slips=N, sf_skip=N)
COUNTS = {"in": IN, "out": DIR, "other_ep_err": N, "other_ep_stopped": N, "usbmon_dropped": N}
HEADER = {"rec": enum("header"), "schema": enum(3), "t0": N, "dev": N, "ramp_bits": N, "ppu_in": N, "ppu_out": N,
          "reader": S}
SECOND = {"rec": enum("sec"), "t": N, **COUNTS, "out_first": F, "out_last": F, "stop_first": F, "stop_last": F,
          "stop_inflight": N, "usbmon_stats": enum("read")}
FOOTER = {"rec": enum("footer"), "end": N, "seconds": N, **COUNTS, "rc": N}
SLIP = {"t": F, "gap_from": F, "step": I, "silent_in_gap": N, "empty_in_gap": N, "host_pkts": N, "host_flags": N}
SAMPLE = {"seq": N, "uptime": F, "boot_id": S, **dict.fromkeys(COUNTERS, N)}
YNU = enum("yes", "no", "unknown")
LOADS = ("none", "full", "quiet")
PHASE = {"name": S, "secs": N, "play": enum("held", "none", "toggles"), "load": enum(*LOADS), "bursts": N,
         "dose_us": N, "toggles": N}
PLAN = {"toggle_secs": N, "phases": ("list", PHASE)}
JOURNAL = {
    "plan": {"seq": N, "rec": S, "schema": enum(3), "toggle_secs": N, "phases": ("list", PHASE)},
    "intent": {"seq": N, "rec": S, "from": S, "to": S, "at": N, "time": F, "undo": S},
    "result": {"seq": N, "rec": S, "to": S, "guard": YNU, "readback": YNU},
    "anchor": {"seq": N, "rec": S, "host_before": F, "uptime": F, "host_after": F, "boot_id": S},
    "probe": {"seq": N, "rec": S, "phase": S, "time": F, "load": enum(*LOADS, "unknown")},
    "dose": {"seq": N, "rec": S, "phase": S, "bursts": N, "dose_us": N},
    "toggle": {"seq": N, "rec": S, "phase": S, "n": N, "open": F, "close": F, "rc": I},
    "playback": {"seq": N, "rec": S, "phase": S, "action": enum("open", "close"), "time": F},
}

# what a record counts as failed (seen) and as lost by the capture (neither proves nor disproves the audio); a
# stopped URB is a failure on IN always, on OUT and the other endpoints outside the record that closed the playback
IN_FAILED = ("urb_err", "urb_stopped", "pkt_empty", "pkt_err", "pkt_odd", "silent", "offramp", "slips", "sf_skip")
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
                                                     "pkt_stopped", "pkt_unread")) for d in ("in", "out"))


def urbs_hold_packets(r, h):
    return all(r[d]["pkts"] == h[ppu] * (r[d]["urbs"] + r[d]["urb_lost"])
               and r[d]["pkt_stopped"] == h[ppu] * r[d]["urb_stopped"]
               and r[d]["urb_err"] + r[d]["urb_stopped"] <= r[d]["urbs"] and r[d]["sub_lost"] <= r[d]["urbs"]
               for d, ppu in (("in", "ppu_in"), ("out", "ppu_out")))


def frames_come_from_packets(r, h):
    def held(x, unread):
        return (x["frames"] == 5 * x["pkt_5"] + 6 * x["pkt_6"] + 7 * x["pkt_7"] + x["frames_odd"] + unread
                and x["frames_odd"] <= ODD_FRAMES * x["pkt_odd"])
    return held(r["in"], r["in"]["unread"]) and held(r["out"], 0)


def ramp_adds_up(r, h):
    x = r["in"]
    return x["frames"] == x["checked"] + x["silent"] + x["offramp"] + x["unread"]


def out_times_in_record(r, h):
    def within(n, first, last):
        return first == last == 0 if not n else r["t"] - 1 <= first <= last < r["t"]
    x = r["out"]
    return (within(x["urbs"] - x["urb_stopped"], r["out_first"], r["out_last"])
            and within(x["urb_stopped"], r["stop_first"], r["stop_last"])
            and (x["urb_stopped"] <= r["stop_inflight"] if x["urb_stopped"] else not r["stop_inflight"]))


RELATIONS = (packets_add_up, urbs_hold_packets, frames_come_from_packets, ramp_adds_up, out_times_in_record)
SUM_RELATIONS = RELATIONS[:4]                     # those that hold on sums too: the footer's


def slips_counted(r, slips):
    return r["in"]["slips"] == sum(1 for s in slips if math.floor(s["t"]) + 1 == r["t"])


def gap_in_records(s, recs):
    """The slip's gap evidence within what the records of its gap counted."""
    total = lambda k: sum(x["in"][k] for x in recs)
    return (s["silent_in_gap"] <= total("silent") and s["empty_in_gap"] <= total("pkt_empty")
            and s["host_pkts"] <= total("pkt_err") + total("sf_skip"))


INTEGRITY = ("footer", "replay")


class Run:
    """The evidence of RUNDIR, run with the plan PLAN (a dict, as the PLAN file holds). .bad lists what does not
    hold; .valid is True only once every check ran and found nothing. INTEGRITY: the V3 checks to make, both by
    default; the desk tests' mutation closure leaves them out, so that it stands on the relations."""

    def __init__(self, rundir, plan, final=True, integrity=INTEGRITY):
        self.rundir, self.final, self.bad, self.valid = rundir, final, [], False
        self.reference = plan
        bad = self.bad
        if (why := mismatch(plan, PLAN, "PLAN")):
            bad.append(why)
        self.text = {name: read_lines(rundir, name, final, bad) for name in FILES}
        self.sec = typed(self.text["sec.jsonl"], self.sec_spec, "sec.jsonl", bad)
        self.slips = typed(self.text["slips.jsonl"], lambda r: SLIP, "slips.jsonl", bad)
        self.board = typed(self.text["board.jsonl"], lambda r: SAMPLE, "board.jsonl", bad)
        self.journal = typed(self.text["journal.jsonl"], lambda r: JOURNAL.get(r.get("rec")), "journal.jsonl", bad)
        self.header = self.footer = self.plan = self.t0 = self.end = self.offset = None
        self.seconds, self.owner, self.phases, self.toggles, self.anchors, self.at = {}, {}, [], [], [], {}
        self.entered = set()                      # the states whose transition was read back
        self.probes = {}                          # each phase's probes, by its name
        self.playback = {}                        # V14: the state each playback record was journaled in: the record
        self.closing = {}                         # the record t that closed the playback: (its intent's time,
                                                  # the close)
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
        if h["ppu_in"] != PPU or h["ppu_out"] != PPU:
            bad.append(f"sec.jsonl:1: {h['ppu_in']} and {h['ppu_out']} packets a URB, the bench's endpoints {PPU}")
        body = recs[1:]
        if body and body[-1]["rec"] == "footer":
            self.footer = foot = body.pop()
            if foot["rc"]:
                bad.append(f"sec.jsonl: the reader's rc {foot['rc']}: {READER_RC.get(foot['rc'], 'not known')}")
            broken = [f.__name__ for f in SUM_RELATIONS if not f(foot, h)]
            if broken:
                bad.append(f"sec.jsonl: the footer: {', '.join(broken)} do not hold")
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
        if not self.bad and {k: plan[k] for k in PLAN} != self.reference:
            self.bad.append("journal.jsonl: the plan is not PLAN, the plan the run was ordered with")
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
            elif kind == "playback" and r["phase"] == state and (state == "CAPTURE" or state in names):
                if state in self.playback:
                    bad.append(f"{where}: a second playback change in {state}")
                self.playback[state] = r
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
        self.validate_playback(plan["phases"], pending or state)

    def validate_playback(self, phases, current):
        """V14: a held playback is opened where the plan starts holding it (CAPTURE for a first held phase) and
        closed in the phase that ends it, each change once, in its phase's first second after its intent (an open
        in CAPTURE before the lead record). Live, a change of the phase just entered may still be to come: a close
        to come allows stops from its intent on."""
        bad, want = self.bad, {}
        for i, p in enumerate(phases):
            before = phases[i - 1]["play"] == "held" if i else False
            if (p["play"] == "held") != before:
                want["CAPTURE" if i == 0 else p["name"]] = "open" if p["play"] == "held" else "close"
        for where, r in self.playback.items():
            intent = self.at[where]
            limit = self.t0 - 1 if where == "CAPTURE" else intent["at"] + 1
            if want.get(where) != r["action"] or not intent["time"] <= r["time"] < limit:
                bad.append(f"journal.jsonl: a playback {r['action']} in {where} at {r['time']}, not where and when "
                           f"the plan changes its playback")
            elif r["action"] == "close":
                self.closing[intent["at"] + 1] = (intent["time"], r["time"])
        if not self.final and want.get(current) == "close" and current not in self.playback and current in self.at:
            self.closing[self.at[current]["at"] + 1] = (self.at[current]["time"], math.inf)   # its close to come
        missing = [w for w in want if w not in self.playback and w in self.at and (self.final or w != current)]
        if missing:
            bad.append(f"journal.jsonl: no playback change journaled in {', '.join(missing)}")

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
        times MADE: live, only what is written so far, and the probes whose time has passed once the phase
        was entered."""
        bad, name, ts = self.bad, p["name"], self.plan["toggle_secs"]
        upto = b if b is not None else self.end
        n = math.ceil(p["secs"] / PROBE_EVERY)   # probe 0 after the intent, before a + 5 and the phase's end
        windows = [(made[0], min(a + PROBE_EVERY, made[1]))]
        windows += [(a + PROBE_EVERY * k, a + PROBE_EVERY * k + 1) for k in range(1, n)]
        due = [w for w in windows if b is not None or (name in self.entered and w[1] <= upto)]
        probes = self.probes[name] = got["probe"]
        if not len(due) <= len(probes) <= len(windows) or any(
                not lo <= y["time"] < hi or y["load"] != p["load"] for (lo, hi), y in zip(windows, probes)):
            bad.append(f"phase {name}: probes at {[round(y['time'] - a, 2) for y in probes]} s with "
                       f"{[y['load'] for y in probes]}, want one before 5 s and the phase's end, then one in each "
                       f"second {[PROBE_EVERY * k for k in range(1, n)]} with {p['load']}")
        doses = [(x["bursts"], x["dose_us"]) for x in got["dose"]]
        if doses != ([(p["bursts"], p["dose_us"])] if p["bursts"] else []) and (b is not None or doses):
            bad.append(f"phase {name}: doses {doses}, the plan {p['bursts']} of {p['dose_us']} us")
        tg = got["toggle"]
        if len(tg) != p["toggles"] and (b is not None or len(tg) > p["toggles"]):
            bad.append(f"phase {name}: {len(tg)} of {p['toggles']} toggles")
        first = a + 1 if self.closes(p) else made[0]      # the record that closes the playback holds no toggle
        for k, x in enumerate(tg):
            after_last = k == 0 or math.floor(x["open"]) > math.floor(tg[k - 1]["close"])
            if (x["n"] != k or not first <= x["open"] < x["close"] <= made[1]
                    or not ts <= x["close"] - x["open"] < ts + 1 or not after_last or x["rc"] != 0):
                bad.append(f"phase {name}: toggle {k} out of order or place, {x['close'] - x['open']:.2f} s, "
                           f"rc {x['rc']}")
            self.toggles.append((p, x))

    def closes(self, p):
        """The phase P ends a held playback (the plan's: V14 checks the journal's)."""
        ph = self.plan["phases"]
        i = ph.index(p)
        return i > 0 and ph[i - 1]["play"] == "held" and p["play"] != "held"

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
            bad.append("no anchor before the first phase: the samples cannot be placed")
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
        # V9: from the last sample surely before the first phase to the first surely after END's transition
        u = [s["uptime"] for s in self.board]
        if u[0] + hi > self.phases[0][1] or (self.final and len(u) > 1 and u[1] + hi <= self.phases[0][1]):
            bad.append("the first counter sample is not the last one before the first phase")
        end = self.at["END"]["time"] if "END" in self.at else None
        if self.final and (u[-1] + lo < end or (len(u) > 1 and u[-2] + lo >= end)):
            bad.append("the last counter sample is not the first one after END's transition")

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
        try:
            rc, out = replayed(reader(), f"{self.rundir}/evidence.pcap", f"{self.rundir}/evidence.drops",
                               (h["dev"], h["ramp_bits"], h["ppu_in"], h["ppu_out"], self.t0, self.end))
            ours = [open(f"{self.rundir}/{name}", "rb").read() for name in ("sec.jsonl", "slips.jsonl")]
        except (OSError, subprocess.SubprocessError) as e:
            bad.append(f"the replay of evidence.pcap failed: {e}")
            return
        theirs = out[0].split(b"\n", 1)[0]
        if rc != 0:
            bad.append(f"the replay of evidence.pcap exited {rc}: {READER_RC.get(rc, 'not known')}")
        elif json.loads(theirs or b"{}").get("reader") != h["reader"]:
            bad.append(f"evidence.pcap replayed by another reader ({json.loads(theirs).get('reader')}; the run's "
                       f"{h['reader']}): grade it with the reader that wrote it")
        elif out != ours:
            bad.append("the replay of evidence.pcap does not give sec.jsonl and slips.jsonl")


def reader():
    """The reader the replay runs: $USBISO_RAMP, else build/usbiso-ramp beside this file, else usbiso-ramp."""
    here = os.path.dirname(os.path.abspath(__file__))
    built = os.path.join(here, "build", "usbiso-ramp")
    return os.environ.get("USBISO_RAMP") or (built if os.path.exists(built) else os.path.join(here, "usbiso-ramp"))


_REPLAYS = {}


def replayed(path, pcap, drops, args):
    """The reader at PATH on PCAP and DROPS with the header's ARGS: (its exit status, [sec.jsonl, slips.jsonl]).
    Kept per input files and arguments: the desk tests grade many edits of one capture's other files."""
    key = (path, args) + tuple((os.path.realpath(f), os.stat(f).st_size, os.stat(f).st_mtime_ns) for f in (pcap, drops))
    if key not in _REPLAYS:
        dev, bits, ppu_in, ppu_out, t0, end = args
        with tempfile.TemporaryDirectory(prefix="usb-audio-replay-") as d:
            argv = (path, "--pcap", pcap, "--pcap-drops", drops, "--dev", dev, "--ramp-bits", bits, "--ppu-in", ppu_in,
                    "--ppu-out", ppu_out, "--t0", t0, "--end", end, "--no-evidence", "--out", d)
            p = subprocess.run([str(a) for a in argv],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3600)
            out = []
            for name in ("sec.jsonl", "slips.jsonl"):
                with open(f"{d}/{name}", "rb") as f:
                    out.append(f.read())
        _REPLAYS[key] = (p.returncode, out)
    return _REPLAYS[key]


def frames_played(recs):
    return sum(x["out"]["frames"] for x in recs)


def stops_allowed(closing, x):
    """The record X's stopped URBs (OUT and the other endpoints) are the playback's close: X holds a journaled
    close (CLOSING: {record: (its transition's intent time, the close's time)}); its stopped OUT URBs ended after
    the intent and by the close, after every other OUT URB of X (the stream's last), and were at most those in
    flight (a relation)."""
    o = x["out"]
    if not o["urb_stopped"] and not x["other_ep_stopped"]:
        return True
    if x["t"] not in closing:
        return False
    intent, close = closing[x["t"]]
    return not o["urb_stopped"] or (intent <= x["stop_first"] and x["stop_last"] <= close
                                    and (o["urbs"] == o["urb_stopped"] or x["out_last"] <= x["stop_first"]))


def held_played(r, p, a, x):
    """C5 for the record X of the held phase P from A: a full second; the phase's first record, when the phase
    opened the playback, full from its first OUT URB, which ended at most OPEN_LAG after the open."""
    opened = r.playback.get(p["name"])
    if x["t"] != a + 1 or not opened:
        return abs(x["out"]["frames"] - RATE) <= TOLERANCE and abs(x["out"]["pkts"] - PKTS) <= PKT_TOLERANCE
    part = x["t"] - x["out_first"]
    return (opened["time"] <= x["out_first"] <= opened["time"] + OPEN_LAG
            and abs(x["out"]["frames"] - RATE * part) <= TOLERANCE
            and abs(x["out"]["pkts"] - PKTS * part) <= PKT_TOLERANCE)


def toggles_played(r):
    """C6: in a toggles or none phase, each record's OUT ends inside one toggle, but in the record that closed the
    playback, where it ends by the close; each toggle's OUT runs from at most OPEN_LAG after its open to at most
    CLOSE_LAG before its close, at least toggle_secs - TOGGLE_SHORT long, with toggle_secs of frames and 99 % of
    48000 frames a second of its span. Live, a record may wait for a toggle still open in a toggles phase."""
    ts, per = r.plan["toggle_secs"], {}
    for p, a, b in r.phases:
        if p["play"] == "held":
            continue
        mine = [y for q, y in r.toggles if q is p]
        closed = max([y["close"] for y in mine], default=a)
        for t in range(a + 1, (b if b is not None else r.end) + 1):
            x = r.seconds.get(t)
            if not x or x["out"]["urbs"] == x["out"]["urb_stopped"]:
                continue
            if t in r.closing:
                if x["out_last"] > r.closing[t][1]:
                    return False
                continue
            inside = [n for n, (q, y) in enumerate(r.toggles) if y["open"] <= x["out_first"] <= x["out_last"]
                      <= y["close"]]
            pending = p["play"] == "toggles" and len(mine) < p["toggles"]
            if not inside and not r.final and pending and x["out_first"] > closed:
                continue
            if not inside:
                return False
            per.setdefault(inside[0], []).append(x)
    for n, (p, y) in enumerate(r.toggles):
        if not r.final and y["close"] > r.end:
            continue                                  # live: its records are not all written yet
        recs = per.get(n, [])
        if not recs:
            return False
        first, last = min(x["out_first"] for x in recs), max(x["out_last"] for x in recs)
        if (last - first < ts - TOGGLE_SHORT or frames_played(recs) < 0.99 * RATE * max(last - first, ts)
                or first > y["open"] + OPEN_LAG or last < y["close"] - CLOSE_LAG):
            return False
    return True


def clean(r):
    """C1 to C7 on a validated run: (name, held). C1 to C3 hold on the footer's sums too, once it is written."""
    assert r.valid
    recs = list(r.seconds.values())
    sums = recs + ([r.footer] if r.footer else [])
    held = [(p, a, r.seconds[t]) for p, a, b in r.phases if p["play"] == "held"
            for t in range(a + 1, (b if b is not None else r.end) + 1) if t in r.seconds]
    in_bad = ("urb_err", "urb_stopped", "urb_lost", "sub_lost", "pkt_empty", "pkt_err", "pkt_odd", "pkt_stopped",
              "pkt_unread", "silent", "offramp", "unread", "slips", "sf_skip")
    out_bad = ("urb_err", "urb_lost", "sub_lost", "pkt_empty", "pkt_err", "pkt_odd", "pkt_unread")
    first, last = r.board[0], r.board[-1]
    return [
        ("C1 every record's IN URBs, packets and frames all good", all(not any(x["in"][k] for k in in_bad)
                                                                       for x in sums)),
        ("C2 every record's OUT URBs and packets all good, stopped only where the playback closed",
         all(not any(x["out"][k] for k in out_bad) for x in sums) and all(stops_allowed(r.closing, x) for x in recs)),
        ("C3 no other endpoint's error, no usbmon drop",
         all(not x["other_ep_err"] and not x["usbmon_dropped"] for x in sums)),
        ("C4 every record 48000 frames checked in 8000 packets",
         all(abs(x["in"]["checked"] - RATE) <= TOLERANCE and abs(x["in"]["pkts"] - PKTS) <= PKT_TOLERANCE
             for x in recs)),
        ("C5 every held second 48000 frames played in 8000 packets, from its open in the first",
         all(held_played(r, p, a, x) for p, a, x in held)),
        ("C6 every toggle played through its open interval, and nothing played outside the toggles",
         toggles_played(r)),
        ("C7 no counter rose", all(first[c] == last[c] for c in COUNTERS)),
    ]


def counts_in(text, keys):
    """Each KEY's integer value in a line that may be cut: {key: value}."""
    return {k: int(m.group(1)) for k in keys if (m := re.search(rf'"{k}"\s*:\s*([0-9]+)', text))}


def parsed(line):
    try:
        v = json.loads(line)
    except ValueError:
        return None
    return v if type(v) is dict else None


def line_counts(line, sections, flat):
    """{(section, key): value} of a line: its parsed values, or what a cut line still shows."""
    v, got = parsed(line), {}
    for d, names in sections:
        part = v.get(d) if v is not None else None
        if v is None:
            m = re.search(rf'"{d}"\s*:\s*{{([^}}]*)', line)
            part = counts_in(m.group(1), names) if m else {}
        if type(part) is dict:
            got.update({(d, k): part[k] for k in names if type(part.get(k)) is int})
    flat_v = v if v is not None else counts_in(line, flat)
    got.update({("", k): flat_v[k] for k in flat if type(flat_v.get(k)) is int})
    return got


def journal_closes(r):
    """The playback's closes the journal's lines name, read or not, as Run.closing: what seen() allows stops in."""
    intents, closing = {}, {}
    for v in map(parsed, r.text["journal.jsonl"]):
        try:
            if v and v.get("rec") == "intent":
                intents[v["to"]] = (int(v["at"]), float(v["time"]))
            elif v and v.get("rec") == "playback" and v.get("action") == "close":
                at, intent = intents[v["phase"]]
                closing[at + 1] = (intent, float(v["time"]))
        except (KeyError, TypeError, ValueError):
            continue
    return closing


def seen(r):
    """What failed, in every line, read or not: {what: count}. A count is the larger of the records' sum (a
    partial line's counts added) and the footer's. A stopped OUT or other endpoint's URB counts where it was not
    the playback's close the journal names (any, when it names none): the footer's stops beyond the records'
    allowed ones count too."""
    got, closing = {}, journal_closes(r)

    def add(what, n):
        if type(n) is int and n > 0:
            got[what] = got.get(what, 0) + n

    keys = [(d, k) for d, ks in (("in", IN_FAILED), ("out", OUT_FAILED)) for k in ks] + [("", "other_ep_err")]
    body, footer, allowed_n = {}, {}, {}
    stops = (("out", "urb_stopped"), ("", "other_ep_stopped"))
    for line in r.text["sec.jsonl"]:
        part = line_counts(line, (("in", IN_FAILED), ("out", OUT_FAILED + ("urb_stopped",))),
                           ("other_ep_err", "other_ep_stopped"))
        v = parsed(line)
        if v is not None and v.get("rec") == "footer":
            for key, n in part.items():
                footer[key] = footer.get(key, 0) + n
            continue
        try:
            allowed = v is not None and v.get("rec") == "sec" and stops_allowed(closing, v)
        except (KeyError, TypeError):
            allowed = False
        for key, n in part.items():
            into = allowed_n if key in stops and allowed else body
            into[key] = into.get(key, 0) + n
    for d, k in keys:
        add(f"{d} {k}".strip(), max(body.get((d, k), 0), footer.get((d, k), 0)))
    for key in stops:
        add(f"{key[0]} {key[1]}".strip() + " outside the close",
            max(body.get(key, 0), footer.get(key, 0) - allowed_n.get(key, 0)))
    add("slip lines", sum(1 for line in r.text["slips.jsonl"] if line.strip()))
    for c in COUNTERS:                                    # each counter's rises across the samples that hold it
        values = [v[("", c)] for line in r.text["board.jsonl"] if ("", c) in (v := line_counts(line, (), (c,)))]
        add(c, sum(max(0, q - p) for p, q in zip(values, values[1:])))
    return got


def attribute(slip, whole):
    """HOST, BRIDGE or UNRESOLVED for one slip; WHOLE: the capture lost nothing around its gap."""
    s = slip
    if (whole and s["step"] > 0 and not s["silent_in_gap"] and not s["empty_in_gap"] and s["host_pkts"] > 0
            and 5 * s["host_pkts"] <= s["step"] <= 7 * s["host_pkts"]
            and not s["host_flags"] & (NO_SCHEDULE | CONTRADICTS)):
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
        probes = r.probes.get(name) if p else None
        loaded = f", loaded from probe 0 at {probes[0]['time'] - a:.1f} s" if probes and p["load"] != "none" else ""
        kind = (f", play {p['play']}, load {p['load']}{loaded}" + (f", {p['bursts']} bursts of {p['dose_us']} us"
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
    if r.valid and not unheld and not found:
        return "CLEAN", f"every record valid, {len(conditions)} conditions held"
    why = [f"invalid: {'; '.join(r.bad[:5])}{f' (+{len(r.bad) - 5} more)' if len(r.bad) > 5 else ''}"] if r.bad else []
    why += [f"not held: {'; '.join(unheld)}"] if unheld else []
    if found:
        return "DEFECT", " | ".join(["seen " + ", ".join(f"{k} {v}" for k, v in found.items())] + why)
    return "INCOMPLETE", "nothing seen | " + " | ".join(why)


def read_plan(path):
    """The PLAN file: the plan the run was ordered with."""
    with open(path, encoding="utf-8") as f:
        return json.load(f, object_pairs_hook=no_duplicates, parse_constant=no_constant)


def run(rundir, plan):
    r = Run(rundir, read_plan(plan))
    if r.valid:
        print("\n".join(phase_lines(r)))
    v, why = verdict(r)
    plan = ", ".join(f"{p['name']} {p['secs']} s" for p in r.plan["phases"]) if r.plan else "no plan"
    cl = classes(r, r.slips) if r.valid else None
    slips = f"slips {len(r.slips)}: " + ", ".join(f"{k} {n}" for k, n in cl.items()) if cl else "slips not graded"
    print(f"RUN {v}: {why} | plan: {plan} | {slips}")
    return {"CLEAN": 0, "DEFECT": 4, "INCOMPLETE": 5}[v]


def live(rundir, plan, now=None):
    """While the run is written: stop on anything written that does not hold, or evidence too old."""
    r = Run(rundir, read_plan(plan) if isinstance(plan, str) else plan, final=False)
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
    if not (args[:1] == ["run"] and len(args) == 3 or args[:1] == ["live"] and len(args) in (3, 4)):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        return (run(args[1], args[2]) if args[0] == "run" else
                live(args[1], args[2], float(args[3]) if len(args) == 4 else None))
    except Exception as e:                                # fail closed: a grader that cannot grade says so
        print(f"{'RUN INCOMPLETE' if args[0] == 'run' else 'live: stop'}: the grader failed: {e!r}")
        return 5 if args[0] == "run" else 1


if __name__ == "__main__":
    sys.exit(main())
