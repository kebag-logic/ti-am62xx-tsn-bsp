#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""regress.py: every way an earlier grader passed a run it should not have, on the evidence of today.

    regress.py WORK_DIR      exit 0: every case graded as stated

Each case is fixture.py's HELD run (control, load-start, B0.3, quiet: 7 s) or another plan, with one change: an
option of synth-usbmon.py, damage to the capture before usbiso-ramp reads it, an edit of the evidence files, or
another reader. Each must grade as stated with the PLAN the run was ordered with, and its slips be attributed as
stated. A case that edits sec.jsonl or slips.jsonl is graded without the integrity checks (V3), so that the
relations must refuse it; a capture read by usbiso-ramp is graded with them. The fixture's URB u completes in
the second fixture.T0 + u // 1000: the lead holds URBs -1000 to -1, control 0-1999, load-start 2000-2999, B0.3
3000-4999, quiet 5000-6999 and the tail 7000-7999. Board sample i is taken 0.7 s before the second i of the run.
The cases of one capture run in one process, the captures in parallel. faults.py uses this file's edits, damage
and main(). Needs usbiso-ramp built at WORK_DIR/usbiso-ramp, or $USBISO_RAMP, and cc (a second build: another
reader).
"""
import concurrent.futures
import json
import multiprocessing
import os
import shutil
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fixture  # noqa: E402
import grade  # noqa: E402

T0 = fixture.T0
HDR = fixture.HDR


# ---- edits of the evidence ----
def samples(fs, key, value, frm, to=None):
    """KEY = VALUE in board samples FRM to TO (not included; None: to the last)."""
    for s in fs["board.jsonl"][frm:to]:
        s[key] = value


def second(fs, t):
    return next(r for r in fs["sec.jsonl"] if r.get("t") == T0 + t)


def records(fs):
    return [r for r in fs["sec.jsonl"] if r.get("rec") == "sec"]


def journal(fs, rec, **match):
    return next(r for r in fs["journal.jsonl"] if r["rec"] == rec and all(r.get(k) == v for k, v in match.items()))


def drop_key(rec, key):
    del rec[key]


def renumber(recs):
    for n, r in enumerate(recs):
        r["seq"] = n


def without_quiet(fs):
    del fs["journal.jsonl"][0]["phases"][-1]


def anchors(fs):
    return [r for r in fs["journal.jsonl"] if r["rec"] == "anchor"]


def anchors_moved(fs, first, last):
    for r, by in zip(anchors(fs), (first, last)):
        r.update({k: r[k] + by for k in ("host_before", "uptime", "host_after")})


def anchors_swapped(fs):
    a, b = anchors(fs)
    for k in ("host_before", "uptime", "host_after"):
        a[k], b[k] = b[k], a[k]


def boot_ids(fs, value):
    for r in fs["board.jsonl"] + anchors(fs):
        r["boot_id"] = value


def no_packets(fs):
    for r in records(fs):
        for d in ("in", "out"):
            r[d].update(urbs=0, pkts=0, pkt_6=0)


def one_out_packet(fs):
    for r in records(fs):
        if r["out"]["frames"]:
            r["out"].update(urbs=1, pkts=1, pkt_6=1)


def minimal(fs):
    fs["sec.jsonl"].clear()
    fs["journal.jsonl"].clear()
    fs["slips.jsonl"][:] = [None]
    del fs["board.jsonl"][1:]


def hidden_reset(fs):
    samples(fs, "playout_underruns", 1, 3, 4)
    fs["slips.jsonl"].append(None)


def counter_missing_then_risen(fs):
    drop_key(fs["board.jsonl"][3], "playout_jumps")
    samples(fs, "playout_jumps", 1, 4)


LONG = fixture.plan("held", fixture.phase("long", 19))   # its probes at 0, 5, 10 and 15 s


def probes(times):
    """The phase long's probes made at TIMES s into it instead."""
    def edit(fs):
        j = fs["journal.jsonl"]
        first = journal(fs, "probe", phase="long")
        at = j.index(first)
        j[at:at + 4] = [dict(first, time=T0 + x) for x in times]
        renumber(j)
    return edit


def host_claimed(fs):
    fs["slips.jsonl"][0]["host_pkts"] = 2


def spaced(name):
    """NAME written with JSON's default spacing ("key": value, ...), as any JSON writer may."""
    def edit(fs):
        fs.setdefault("spaced", set()).add(name)
    return edit


def footer(fs):
    return fs["sec.jsonl"][-1]


def end_late(fs):
    """END's intent at 7.85 s and the last anchor after it: the last sample, at 7.3 s, is before END."""
    journal(fs, "intent", to="END").update(time=T0 + 7.85)
    anchors(fs)[1].update(host_before=T0 + 7.9, host_after=T0 + 7.99, uptime=fixture.UPTIME + 7.95)


def appended(name, data):
    """DATA appended to the case's NAME (its own copy)."""
    def files(d):
        p = f"{d}/{name}"
        body = open(p, "rb").read()
        os.remove(p)
        with open(p, "wb") as f:
            f.write(body + data)
    return files


HELD_ONLY = fixture.plan("held", fixture.phase("control", 2))      # its tail: URBs 2000-2999


# ---- damage to the capture ----
def dropped(ep, kind, urb):
    def damage(recs):
        del recs[fixture.find(recs, ep, kind, urb)]
        return recs
    return damage


def patched(ep, urb, offset, fmt, value):
    def damage(recs):
        i = fixture.find(recs, ep, "C", urb)
        recs[i] = fixture.patched(recs[i], offset, fmt, value)
        return recs
    return damage


def payload_cut(urb):
    def damage(recs):
        i = fixture.find(recs, 0x82, "C", urb)
        recs[i] = fixture.cut(recs[i], 64 + 8 * 16)       # the header and descriptors only, len_cap as it was
        return recs
    return damage


def submission_cut(ep, urb):
    def damage(recs):
        i = fixture.find(recs, ep, "S", urb)
        recs[i] = fixture.cut(recs[i], 64)
        return recs
    return damage


def last_frame_zeroed(recs):
    i = fixture.find(recs, 0x82, "C", 6999)
    b = bytearray(recs[i][1])
    b[-128:] = bytes(128)
    recs[i] = [recs[i][0], bytes(b)]
    return recs


def as_error(rec):
    """REC as usbmon's E: its URB failed at submission, status -71, no descriptor."""
    h = list(HDR.unpack_from(rec[1]))
    h[1], h[6], h[7], h[10:] = ord("E"), ord("-"), ord("E"), [-71, 0, 0, 0, 0, 0, 0, 0, 0]
    return [struct.pack("<IIII", *struct.unpack("<IIII", rec[0])[:2], 64, 64), HDR.pack(*h)]


def submission_error(ep, urb):
    """URB's completion replaced by usbmon's E."""
    def damage(recs):
        i = fixture.find(recs, ep, "C", urb)
        recs[i] = as_error(recs[i])
        return recs
    return damage


def submission_error_before(ep, urb):
    """usbmon's E for URB, then its completion as well."""
    def damage(recs):
        i = fixture.find(recs, ep, "C", urb)
        return recs[:i] + submission_error(ep, urb)(recs[:i] + [recs[i]])[i:] + recs[i:]
    return damage


def seven_packets(urb):
    """IN URB's completion with 7 packets, its last descriptor and payload gone: the 8th is unread."""
    def damage(recs):
        i = fixture.find(recs, 0x82, "C", urb)
        b = recs[i][1]
        h = list(HDR.unpack_from(b))
        descs = [struct.unpack_from("<iII", b, 64 + 16 * k) for k in range(7)]
        payload = b[64 + 8 * 16:][:max(o + n for _, o, n in descs)]
        h[11], h[12], h[13], h[14], h[18] = (sum(n for _, _, n in descs), 7 * 16 + len(payload),
                                             sum(1 for st, _, _ in descs if st), 7, 7)
        data = HDR.pack(*h) + b[64:64 + 7 * 16] + payload
        recs[i] = [struct.pack("<IIII", *struct.unpack("<IIII", recs[i][0])[:2], len(data), len(data)), data]
        return recs
    return damage


def failed_urb_more_ramp(recs):
    """IN URB 1500 fails (-71) with its start frames contiguous; the ramp then jumps 48 frames more."""
    i = fixture.find(recs, 0x82, "C", 1500)
    recs[i] = fixture.patched(recs[i], 28, "<i", -71)
    for j in range(i + 1, len(recs)):
        b = recs[j][1]
        if b[8] == ord("C") and b[10] == 0x82:
            z = bytearray(b)
            for k in range(8 * 6):
                pos = 64 + 8 * 16 + (k // 6) * 896 + (k % 6) * 128 + 32
                struct.pack_into("<8I", z, pos, *(v + 48 * 8 for v in struct.unpack_from("<8I", z, pos)))
            recs[j] = [recs[j][0], bytes(z)]
    return recs


def usbmon_lost(lo, hi, sf_jump):
    """usbmon lost every event in [T0 + LO, T0 + HI); SF_JUMP: the start frames after it jump as the time did."""
    def t_of(r):
        s, us = struct.unpack_from("<II", r[0])
        return s + us / 1e6

    def damage(recs):
        out = []
        for r in recs:
            if T0 + lo <= t_of(r) < T0 + hi:
                continue
            if not sf_jump and t_of(r) >= T0 + hi and r[1][10] == 0x82 and r[1][8] == ord("C"):
                sf = struct.unpack_from("<i", r[1], 52)[0]
                r = fixture.patched(r, 52, "<i", (sf - 8 * round((hi - lo) * 1000)) % 16384)
            out.append(r)
        return out
    return damage


def feedback(submitted):
    """Endpoint 0x83's URB (a feedback endpoint's) failed at submission, beside IN URB 1500: usbmon's E, after
    its submission if SUBMITTED."""
    def damage(recs):
        i = fixture.find(recs, 0x82, "C", 1500)
        sub = recs[fixture.find(recs, 0x82, "S", 1500)]
        sub = fixture.patched(fixture.patched(sub, 10, "<B", 0x83), 0, "<Q", 123456)
        recs[i:i] = [sub, as_error(sub)] if submitted else [as_error(sub)]
        return recs
    return damage


def submission_zeroed(recs):
    """IN URB 1500's submission cut to its header, its capture length and descriptor counts 0."""
    i = fixture.find(recs, 0x82, "S", 1500)
    r = fixture.cut(recs[i], 64, True)
    for offset in (44, 60):
        r = fixture.patched(r, offset, "<I", 0)
    recs[i] = r
    return recs


def split_out(recs):
    """OUT URBs 1500 and 1501 with 7 and 9 packets, submission and completion: 16 packets between them."""
    for u, nd in ((1500, 7), (1501, 9)):
        for kind in "SC":
            i = fixture.find(recs, 0x01, kind, u)
            h = list(HDR.unpack_from(recs[i][1]))
            h[11], h[12], h[14], h[18] = 768 * nd, 16 * nd, nd, nd
            body = HDR.pack(*h) + b"".join(struct.pack("<iIII", -18 if kind == "S" else 0, 768 * k, 768, 0)
                                           for k in range(nd))
            recs[i] = [recs[i][0][:8] + struct.pack("<II", len(body), len(body)), body]
    return recs


HOST = {"BRIDGE": 0, "HOST": 1, "UNRESOLVED": 0}           # one slip, of this class
BRIDGE = {"BRIDGE": 1, "HOST": 0, "UNRESOLVED": 0}
UNRESOLVED = {"BRIDGE": 0, "HOST": 0, "UNRESOLVED": 1}
NO_SLIP = {"BRIDGE": 0, "HOST": 0, "UNRESOLVED": 0}


def case(tag, name, want, check, opts=(), damage=None, edit=None, plan=None, files=None, reader=None,
         reader_opts=(), integrity=None, counts=None):
    """TAG: the review that found it; WANT the verdict, CHECK a text its line holds or the slips' classes.
    PLAN: the plan instead of fixture.HELD. FILES: a change to the case's files themselves; READER: the replay's
    reader, "another" (built from the same source with another hash), "exit 2" (the reader, then exit 2) or "killed";
    READER_OPTS: more options of the first read; INTEGRITY: the V3 checks to make, if not those of the edit;
    COUNTS: the footer's values by key."""
    return dict(tag=tag, name=name, want=want, check=check, opts=list(opts), damage=damage, edit=edit,
                plan=plan or fixture.HELD, files=files, reader=reader, reader_opts=list(reader_opts),
                integrity=integrity, counts=counts or {})


CASES = [
    case("control", "the clean run", "CLEAN", "conditions held"),
    # ---- the earlier grader's rounds ----
    case("194/1", "an empty IN packet beside an error packet", "DEFECT", "in pkt_empty 1",
         ["--zlp", "1500:3", "--errpk", "1500:4"]),
    case("194/1", "an empty IN packet in the run's first millisecond", "DEFECT", "in pkt_empty 1", ["--zlp", "0:0"]),
    case("194/1", "an empty IN packet in the run's last millisecond", "DEFECT", "in pkt_empty 1",
         ["--zlp", "6999:7"]),
    case("194/1", "an empty IN packet in the load start's first millisecond", "DEFECT", "in pkt_empty 1",
         ["--zlp", "2000:0"]),
    case("194/1", "the ramp silent from 6.5 s to the end", "DEFECT", "in silent", ["--silent-from", "6500"]),
    case("194/1", "no IN URB from 6.5 s to the tail", "DEFECT", "slip lines 1", ["--gap", "6500:7001"]),
    case("194/1", "an off-ramp frame in the load start, between the steps", "DEFECT", "in offramp 1",
         ["--offramp", "2500"]),
    case("194/1", "silence in the quiet phase", "DEFECT", "in silent 48", ["--silent", "6000:6001"]),
    case("194/1", "the next run appended to the same journal", "INCOMPLETE", "seq 0",
         edit=lambda fs: fs["journal.jsonl"].extend(json.loads(json.dumps(fs["journal.jsonl"])))),
    case("194/1", "the board's samples without a wire counter", "INCOMPLETE", "keys",
         edit=lambda fs: [drop_key(s, "listener1_seq_mismatch") for s in fs["board.jsonl"]]),
    case("194/2", "no playback in a held phase", "INCOMPLETE", "C5", ["--no-play", "0:5000"]),
    case("194/2", "a usbmon drop inside the run", "INCOMPLETE", "C3", ["--drop", "3:7"]),
    case("194/2", "the slips file empty after its slip", "DEFECT", "in slips 1", ["--scenario", "internal"],
         edit=lambda fs: fs["slips.jsonl"].clear()),
    case("194/2", "an underrun, then the counter reset", "DEFECT", "playout_underruns 1",
         edit=lambda fs: samples(fs, "playout_underruns", 1, 5, 6)),
    case("194/2", "a wire gap at the load start", "DEFECT", "listener1_seq_mismatch 1",
         edit=lambda fs: samples(fs, "listener1_seq_mismatch", 1, 3)),
    case("194/2", "a packet error well before a bridge jump", "DEFECT", BRIDGE,
         ["--scenario", "internal", "--errpk", "1400:0"]),
    case("194/2", "a burst step short of its dose", "INCOMPLETE", "doses",
         edit=lambda fs: journal(fs, "dose").update(bursts=1)),
    case("194/3", "an underrun in a sample that misses a key", "DEFECT", "playout_underruns 1",
         edit=lambda fs: (samples(fs, "playout_underruns", 1, 5, 6), drop_key(fs["board.jsonl"][5], "playout_jumps"))),
    case("194/3", "a missed IN slot counted, then reset", "INCOMPLETE", "decreased",
         edit=lambda fs: samples(fs, "usb_in_missed", 5, 0, 6)),
    case("194/3", "a missed IN slot counted", "DEFECT", "usb_in_missed 1",
         edit=lambda fs: samples(fs, "usb_in_missed", 1, 6)),
    case("194/3", "a record's usbmon drops removed", "INCOMPLETE", "keys", ["--drop", "3:7"],
         edit=lambda fs: drop_key(second(fs, 3), "usbmon_dropped")),
    case("194/3", "a clean copy of a record with drops", "INCOMPLETE", "not the record", ["--drop", "3:7"],
         edit=lambda fs: fs["sec.jsonl"].insert(4, dict(second(fs, 3), usbmon_dropped=0))),
    case("194/3", "a second with no completion, the next with two", "INCOMPLETE", "C4", ["--cgap", "2000:1000"]),
    case("194/3", "a slip behind an IN payload the capture cut", "INCOMPLETE", "C1", ["--silent", "5499:5500"],
         damage=payload_cut(5499)),
    case("194/3", "a second of playback lost across a phase boundary", "INCOMPLETE", "C5",
         ["--no-play", "2500:3500"]),
    case("194/3", "the quiet phase gone from the journal's plan", "INCOMPLETE", "not PLAN",
         edit=without_quiet),
    case("194/3", "a failed OUT URB", "DEFECT", "out urb_err 1", damage=patched(0x01, 3000, 28, "<i", -71)),
    case("194/3", "error packets, then silent packets received", "DEFECT", UNRESOLVED,
         ["--silent", "1500:1501"] + [x for p in range(4) for x in ("--errpk", f"1500:{p}")]),
    case("194/3", "a bridge silence, then a start-frame gap", "DEFECT", UNRESOLVED,
         ["--scenario", "sfgap", "--silent", "1400:1500"]),
    case("control", "packets the host missed", "DEFECT", HOST, ["--scenario", "hostmiss"]),
    case("control", "a start-frame gap", "DEFECT", HOST, ["--scenario", "sfgap"]),
    case("control", "the bridge's empty packets", "DEFECT", BRIDGE, ["--scenario", "devlate"]),
    case("control", "the bridge's jump inside full packets", "DEFECT", BRIDGE, ["--scenario", "internal"]),
    case("control", "a dry ring", "DEFECT", UNRESOLVED, ["--scenario", "ringdry"]),
    # ---- this grader's round 1 ----
    case("200/1", "a null line after a defect", "DEFECT", "not a known record",
         ["--zlp", "1500:3", "--errpk", "1500:4"], edit=lambda fs: fs["slips.jsonl"].append(None)),
    case("200/1", "the plan a null line", "INCOMPLETE", "not a known record",
         edit=lambda fs: fs["journal.jsonl"].__setitem__(0, None)),
    case("200/1", "a null sample", "INCOMPLETE", "not a known record",
         edit=lambda fs: fs["board.jsonl"].__setitem__(4, None)),
    case("200/1", "a null record", "INCOMPLETE", "not a known record",
         edit=lambda fs: fs["sec.jsonl"].__setitem__(2, None)),
    case("200/1", "no record, no journal, one sample and a null slip", "DEFECT", "slip lines 1", edit=minimal),
    case("200/1", "an underrun reset, behind a null slip", "DEFECT", "playout_underruns 1", edit=hidden_reset),
    case("200/1", "no packet at all, 48000 frames a second", "INCOMPLETE", "frames_come_from_packets",
         edit=no_packets),
    case("200/1", "one OUT packet claims a second's frames", "INCOMPLETE", "frames_come_from_packets",
         edit=one_out_packet),
    case("200/1", "a played frame from no packet, the footer agreeing", "INCOMPLETE", "frames_come_from_packets",
         edit=lambda fs: (second(fs, 6)["out"].update(frames=48001), fs["sec.jsonl"][-1]["out"].update(
             frames=fs["sec.jsonl"][-1]["out"]["frames"] + 1))),
    # an OUT URB holds 1 to 8 packets: one URB more is the replay's to refuse, more URBs than packets the relation's
    *[case("200/1", f"{more} OUT URBs more, the footer agreeing", "INCOMPLETE", check, integrity=checks,
           edit=lambda fs, n=more: (second(fs, 3)["out"].update(urbs=1000 + n), fs["sec.jsonl"][-1]["out"].update(
               urbs=fs["sec.jsonl"][-1]["out"]["urbs"] + n)))
      for more, check, checks in ((1, "the replay of evidence.pcap", ("footer", "replay")),
                                  (7001, "urbs_hold_packets", ("footer",)))],
    case("200/1", "an IN URB more, the footer agreeing", "INCOMPLETE", "urbs_hold_packets",
         edit=lambda fs: (second(fs, 2)["in"].update(urbs=1001), fs["sec.jsonl"][-1]["in"].update(
             urbs=fs["sec.jsonl"][-1]["in"]["urbs"] + 1))),
    case("200/1", "the last IN completion before END lost", "INCOMPLETE", "C1", damage=dropped(0x82, "C", 6999)),
    case("200/1", "an OUT completion at B0.3's end lost", "INCOMPLETE", "C2", damage=dropped(0x01, "C", 4999)),
    case("200/1", "the first IN submission lost", "INCOMPLETE", "C1", damage=dropped(0x82, "S", 0)),
    case("200/1", "the first OUT submission lost", "INCOMPLETE", "C2", damage=dropped(0x01, "S", 0)),
    case("200/1", "no IN URB in the plan's first 10 ms", "DEFECT", "slip lines 1", ["--gap", "0:10"]),
    case("200/1", "no IN URB in the plan's last 10 ms", "DEFECT", "slip lines 1", ["--gap", "6990:7000"]),
    case("200/1", "the plan's last IN frame zeroed", "DEFECT", "in silent 1", damage=last_frame_zeroed),
    case("200/1", "an IN error count the descriptors do not show", "DEFECT", "in pkt_err 8",
         damage=patched(0x82, 1500, 40, "<i", 1)),
    case("200/1", "an OUT error count the descriptors do not show", "DEFECT", "out pkt_err 8",
         damage=patched(0x01, 1500, 40, "<i", 1)),
    case("200/1", "an IN length the descriptors do not add up to", "DEFECT", "in pkt_err 8",
         damage=patched(0x82, 1500, 32, "<I", 0)),
    case("200/1", "an OUT length the descriptors do not add up to", "DEFECT", "out pkt_err 8",
         damage=patched(0x01, 1500, 32, "<I", 0)),
    case("200/1", "an IN submission cut to its header", "INCOMPLETE", "C1", damage=submission_cut(0x82, 1500)),
    case("200/1", "an OUT submission cut to its header", "INCOMPLETE", "C2", damage=submission_cut(0x01, 1500)),
    case("200/1", "the last IN URB before END failed at submission", "DEFECT", "in urb_err 1",
         damage=submission_error(0x82, 6999)),
    case("200/1", "an OUT URB at B0.3's end failed at submission", "DEFECT", "out urb_err 1",
         damage=submission_error(0x01, 4999)),
    case("200/1", "the anchors' readings swapped", "INCOMPLETE", "anchor", edit=anchors_swapped),
    case("200/1", "both anchors 500 s stale", "INCOMPLETE", "anchor", edit=lambda fs: anchors_moved(fs, -500, -500)),
    case("200/1", "the anchors 12 s later and earlier", "INCOMPLETE", "anchor",
         edit=lambda fs: anchors_moved(fs, 12, -12)),
    case("200/1", "empty boot identities", "INCOMPLETE", "UUID", edit=lambda fs: boot_ids(fs, "")),
    case("200/1", "blank boot identities", "INCOMPLETE", "UUID", edit=lambda fs: boot_ids(fs, " ")),
    case("200/1", "a usbmon drop count of 2^32", "INCOMPLETE", "sec.jsonl",
         opts=["--drop", "2:4294967296"]),
    case("200/1", "a failed IN URB counted once", "DEFECT", HOST, damage=patched(0x82, 1500, 28, "<i", -71)),
    case("200/1", "a failed IN URB, then the ramp 48 frames further", "DEFECT", UNRESOLVED,
         damage=failed_urb_more_ramp),
    case("200/1", "host packets claimed with no error anywhere", "DEFECT", "gap_in_records",
         ["--scenario", "internal", "--cgap", "1499:6"], edit=host_claimed),
    case("200/1", "a bridge jump, usbmon's drops counted the record before", "DEFECT", UNRESOLVED,
         ["--scenario", "internal", "--drop", "1:7"]),
    case("200/1", "a bridge jump, an OUT completion lost beside it", "DEFECT", UNRESOLVED,
         ["--scenario", "internal"], damage=dropped(0x01, "C", 1500)),
    case("200/1", "usbmon lost 30 ms of events, start frames jumping", "INCOMPLETE", NO_SLIP,
         damage=usbmon_lost(2.0, 2.03, True)),
    case("200/1", "usbmon lost 30 ms of events, start frames contiguous", "INCOMPLETE", NO_SLIP,
         damage=usbmon_lost(2.0, 2.03, False)),
    case("200/1", "a quiet probe that found no load", "INCOMPLETE", "probes",
         edit=lambda fs: journal(fs, "probe", phase="quiet").update(load="unknown")),
    case("control", "a 19 s phase, probed every 5 s", "CLEAN", "conditions held", plan=LONG),
    case("200/1", "a 19 s phase with one probe", "INCOMPLETE", "probes", plan=LONG, edit=probes([0.1])),
    case("200/1", "a 19 s phase with two probes at one time", "INCOMPLETE", "probes", plan=LONG,
         edit=probes([0.1, 0.1])),
    case("200/1", "a 19 s phase's probes all in its first second", "INCOMPLETE", "probes", plan=LONG,
         edit=probes([0.1, 0.2, 0.3, 0.4])),
    case("200/1", "a 19 s phase's probes 10 s apart", "INCOMPLETE", "probes", plan=LONG,
         edit=probes([0.1, 10.1])),
    case("200/1", "bursts of 0 us, in the plan and the dose", "INCOMPLETE", "the plan does not hold together",
         edit=lambda fs: (fs["journal.jsonl"][0]["phases"][2].update(dose_us=0),
                          journal(fs, "dose").update(dose_us=0))),
    case("200/1", "the defective record gone, the footer still counting it", "DEFECT", "in pkt_err 1",
         ["--zlp", "1500:3", "--errpk", "1500:4"], edit=lambda fs: fs["sec.jsonl"].remove(second(fs, 2))),
    case("200/1", "a counter missing in one sample, risen after it", "DEFECT", "playout_jumps 1",
         edit=counter_missing_then_risen),
    case("200/1", "a record header cut at the capture's end", "INCOMPLETE", "rc", damage=lambda recs: recs + [
        [recs[-1][0][:12], b""]]),
    case("200/1", "END's transition after the last anchor's reading began", "INCOMPLETE", "anchor",
         edit=lambda fs: journal(fs, "intent", to="END").update(time=T0 + 7.95)),
    case("200/1", "a submission error, then the same URB's completion", "DEFECT", "in urb_err 1",
         damage=submission_error_before(0x82, 1500)),
    case("200/1", "an IN URB completed with 7 of its 8 packets", "INCOMPLETE", "rc 3",
         damage=seven_packets(1500)),
    # ---- this grader's round 2 ----
    case("200/2", "the plan's bursts and the dose both 3, PLAN 2", "INCOMPLETE", "not PLAN",
         edit=lambda fs: (fs["journal.jsonl"][0]["phases"][2].update(bursts=3), journal(fs, "dose").update(bursts=3))),
    case("200/2", "the plan's dose and the dose both 301 us, PLAN 300", "INCOMPLETE", "not PLAN",
         edit=lambda fs: (fs["journal.jsonl"][0]["phases"][2].update(dose_us=301),
                          journal(fs, "dose").update(dose_us=301))),
    case("200/2", "9 OUT packets a URB claimed, on a run with no playback", "INCOMPLETE", "packets a URB",
         plan=fixture.plan("none", fixture.phase("none", 2)), edit=lambda fs: fs["sec.jsonl"][0].update(ppu_out=9)),
    case("200/2", "the footer's IN urb_err 1, the relations alone", "DEFECT", "in urb_err 1",
         edit=lambda fs: footer(fs)["in"].update(urb_err=1)),
    case("200/2", "a feedback endpoint's URB failed at submission", "DEFECT", "other_ep_err 1", plan=HELD_ONLY,
         damage=feedback(True)),
    case("200/2", "a feedback endpoint's error alone", "DEFECT", "other_ep_err 1", plan=HELD_ONLY,
         damage=feedback(False)),
    case("200/2", "an IN error count of -1", "INCOMPLETE", "rc 3", plan=HELD_ONLY,
         damage=patched(0x82, 1500, 40, "<i", -1)),
    case("200/2", "an IN submission of no packet before a completion of 8", "INCOMPLETE", "rc 3", plan=HELD_ONLY,
         damage=submission_zeroed),
    case("200/2", "OUT URBs of 7 and 9 packets", "INCOMPLETE", "rc 3", plan=HELD_ONLY, damage=split_out),
    case("200/2", "a record header cut after the tail's events", "INCOMPLETE", "exited 3",
         files=appended("evidence.pcap", bytes(12))),
    case("200/2", "the reader exits 2 after a whole replay", "INCOMPLETE", "exited 2", reader="exit 2"),
    case("200/2", "the tail's last IN completion lost", "INCOMPLETE", "C1", plan=HELD_ONLY,
         damage=dropped(0x82, "C", 2999)),
    case("200/2", "packets the host missed, the tail's last IN completion lost", "DEFECT", UNRESOLVED,
         ["--scenario", "hostmiss"], plan=HELD_ONLY, damage=dropped(0x82, "C", 2999)),
    case("200/2", "the bridge's jump, the tail's last IN completion lost", "DEFECT", UNRESOLVED,
         ["--scenario", "internal"], plan=HELD_ONLY, damage=dropped(0x82, "C", 2999)),
    case("200/2", "an IN error count with every descriptor good", "DEFECT", UNRESOLVED, plan=HELD_ONLY,
         damage=patched(0x82, 1500, 40, "<i", 1)),
    case("200/2", "an IN length of 0 with every descriptor good", "DEFECT", UNRESOLVED, plan=HELD_ONLY,
         damage=patched(0x82, 1500, 32, "<I", 0)),
    case("200/2", "a counter risen, the samples spaced", "DEFECT", "playout_jumps 1",
         edit=lambda fs: (samples(fs, "playout_jumps", 1, 4), spaced("board.jsonl")(fs))),
    case("200/2", "an error in the footer only, spaced", "DEFECT", "in pkt_err 1",
         edit=lambda fs: (footer(fs)["in"].update(pkt_err=1), spaced("sec.jsonl")(fs))),
    case("200/2", "a counter risen in a cut sample, spaced", "DEFECT", "playout_jumps 1",
         files=appended("board.jsonl", b'{"seq": 9, "playout_jumps": 1,')),
    case("200/2", "the last sample before END's transition", "INCOMPLETE", "END's transition", edit=end_late),
    case("200/2", "the probes 5 s apart from a probe 0 at 3 s", "CLEAN", "conditions held", plan=LONG,
         edit=probes([3.0, 5.1, 10.1, 15.1])),
    case("200/2", "probe 0 at 5.2 s", "INCOMPLETE", "probes", plan=LONG, edit=probes([5.2, 5.4, 10.1, 15.1])),
    case("200/2", "probe 0 of a 1 s phase after its end", "INCOMPLETE", "probes",
         edit=lambda fs: journal(fs, "probe", phase="load-start").update(time=T0 + 3.1)),
    case("200/2", "a stray unlinked OUT URB in held playback", "DEFECT", "out urb_stopped 1",
         damage=patched(0x01, 1500, 28, "<i", -2)),
    case("200/2", "the evidence capped", "INCOMPLETE", "the evidence reached its cap",
         reader_opts=["--evidence-mb", "8"]),
    case("200/2", "evidence replayed by another reader", "INCOMPLETE", "another reader", reader="another"),
]

def load(d):
    out = {}
    for f in grade.FILES:
        out[f] = [json.loads(line) for line in open(f"{d}/{f}")]
    return out


def capture(w, group, base):
    """BASE: the capture the cases of GROUP share, read by usbiso-ramp once, and the evidence that fits it."""
    c = group[0]
    fixture.capture(base, c["plan"], c["opts"], damage=c["damage"], check=False, reader_opts=c["reader_opts"])
    fixture.evidence(base, c["plan"])
    for c in group:                                 # each case's directory: a copy, but the capture
        d = f"{w}/case{c['n']}"
        os.makedirs(d, exist_ok=True)
        for f in grade.FILES + ("plan.json",):
            if os.path.exists(f"{base}/{f}"):
                shutil.copy(f"{base}/{f}", d)
        for f in ("evidence.pcap", "evidence.drops", "events.jsonl"):
            if not os.path.lexists(f"{d}/{f}"):
                os.symlink(os.path.abspath(f"{base}/{f}"), f"{d}/{f}")


def readers(w):
    """The case's readers by name: the one built, the same source built as another, the one, then exit 2, and one
    that is killed."""
    first = os.environ.get("USBISO_RAMP") or f"{w}/usbiso-ramp"
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "usbiso-ramp.c")
    subprocess.run(["cc", "-O2", '-DREADER_SRC="another"', "-o", f"{w}/another-reader", src], check=True)
    with open(f"{w}/exit2-reader", "w") as f:
        f.write(f'#!/bin/sh\n"{first}" "$@" || exit 3\nexit 2\n')
    with open(f"{w}/killed-reader", "w") as f:
        f.write("#!/bin/sh\nkill -9 $$\n")
    for name in ("exit2-reader", "killed-reader"):
        os.chmod(f"{w}/{name}", 0o755)
    return {None: first, "another": f"{w}/another-reader", "exit 2": f"{w}/exit2-reader",
            "killed": f"{w}/killed-reader"}


def written(d, fs, before):
    """The files of FS the edit changed (BEFORE: each file's JSON before it) back to D, each in the reader's
    spacing, or JSON's default where FS["spaced"] names it. The others stay as written, byte for byte."""
    spaced = fs.pop("spaced", set())
    for f, recs in fs.items():
        if f not in spaced and json.dumps(recs) == before[f]:
            continue
        if f in spaced:
            with open(f"{d}/{f}", "w") as out:
                out.write("".join(json.dumps(r) + "\n" for r in recs))
        else:
            fixture.write(f"{d}/{f}", recs)


def graded(w, c, by_name):
    """The case C in its directory: (as stated, its line)."""
    d, integrity = f"{w}/case{c['n']}", grade.INTEGRITY
    if c["edit"]:
        fs = load(d)
        before = {f: json.dumps(recs) for f, recs in fs.items()}
        c["edit"](fs)
        if any(json.dumps(fs[f]) != before[f] for f in ("sec.jsonl", "slips.jsonl")):
            integrity = ()                         # what the reader wrote, edited: the relations must refuse it
        written(d, fs, before)
    if c["files"]:
        c["files"](d)
    os.environ["USBISO_RAMP"] = by_name[c["reader"]]
    try:
        r = grade.Run(d, grade.read_plan(f"{d}/plan.json"), integrity=c["integrity"] or integrity)
        v, why = grade.verdict(r)
        got = grade.classes(r, r.slips) if isinstance(c["check"], dict) and r.valid else why
        off = {k: r.footer[k] for k, n in c["counts"].items() if r.footer[k] != n}
    except Exception as e:                         # a grader exception is INCOMPLETE
        v, why, got, off = "INCOMPLETE", repr(e), repr(e), {}
    os.environ["USBISO_RAMP"] = by_name[None]
    ok = v == c["want"] and (got == c["check"] if isinstance(c["check"], dict) else c["check"] in why) and not off
    return ok, (f"{'ok  ' if ok else 'FAIL'} {c['name']} ({c['tag']}): {v}"
                + ("" if ok else f", want {c['want']} with {c['check']}: {why[:300]} "
                                 f"{got if got != why else ''} {off or ''}"))


JOB = {}       # main()'s work, for its forked workers: a case's functions cannot be sent to them, a number can


def group_graded(k):
    w, group, base = JOB["w"], JOB["todo"][k], f"{JOB['w']}/capture{k}"
    capture(w, group, base)
    out = {c["n"]: graded(w, c, JOB["by_name"]) for c in group}
    if os.path.exists(f"{base}/evidence.pcap"):
        os.truncate(f"{base}/evidence.pcap", 0)    # graded: the disk back
    return out


def main(name, cases, doc):
    if len(sys.argv) != 2:
        print(doc, file=sys.stderr)
        return 2
    w = sys.argv[1]
    os.makedirs(w, exist_ok=True)
    by_name = readers(w)
    os.environ["USBISO_RAMP"] = by_name[None]
    groups = {}                                    # the cases by capture
    for n, c in enumerate(cases):
        c["n"] = n
        key = (tuple(c["opts"]), c["damage"], json.dumps(c["plan"]), tuple(c["reader_opts"]))
        groups.setdefault(key, []).append(c)
    todo, out = list(groups.values()), {}
    JOB.update(w=w, todo=todo, by_name=by_name)
    with concurrent.futures.ProcessPoolExecutor(min(12, len(os.sched_getaffinity(0))),
                                                multiprocessing.get_context("fork")) as pool:
        for part in pool.map(group_graded, range(len(todo))):
            out.update(part)
    print("\n".join(out[n][1] for n in range(len(cases))))
    fails = sum(not ok for ok, _ in out.values())
    print(f"{name}: {len(cases)} cases, {len(todo)} captures " + ("FAILED" if fails else "all as expected"))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main("regress", CASES, __doc__))
