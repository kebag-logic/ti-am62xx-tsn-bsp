#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""faults.py: the grader's failure model (EVIDENCE.md#failure-model), a fixed row for each fault with its verdict.

    faults.py WORK_DIR      exit 0: both controls CLEAN, every fault and window graded as stated

The controls, CLEAN from the command line (grade.py run): fixture.py's HELD and NONE runs, and HELD with the
playback's URBs as the bench's host sends them. FAULTS: loss,
truncation, a crash, a clock, real faults and a run not as planned, each at the lead, mid-phase, in the load
start's first second and in the tail where its place matters. WINDOWS: each edge of the six windows a time may
lie in, just inside it (CLEAN) and just outside (INCOMPLETE). regress.py describes a case and runs them; it holds
the counterexamples of the earlier graders. Needs what regress.py needs.
"""
import os
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fixture  # noqa: E402
import regress  # noqa: E402
from regress import anchors, as_error, case, dropped, journal, patched, renumber, samples, second  # noqa: E402

T0, UPTIME, HELD, NONE = fixture.T0, fixture.UPTIME, fixture.HELD, fixture.NONE
IN, OUT, FEEDBACK = 0x82, 0x01, 0x83
PLACES = (("in the lead", -500), ("mid-phase", 4500), ("in the load start's first second", 2500), ("in the tail", 7500))
BENCH = ["--out-period=400"]       # the playback as the bench's host sends it: URBs of 7 packets and of 1
OTHER_BOOT = "11111111-2222-4333-8444-555555555555"


# ---- damage to the capture, at URB U ----
def odd_packet(u):
    """IN URB U's last packet 2 frames short: 4 frames."""
    def damage(recs):
        i = fixture.find(recs, IN, "C", u)
        length = struct.unpack_from("<I", recs[i][1], 32)[0]
        recs[i] = fixture.patched(fixture.patched(recs[i], 32, "<I", length - 256), 64 + 7 * 16 + 8, "<I", 512)
        return recs
    return damage


def missed_microframes(u):
    """The start frames of the IN URBs from U on 2 microframes later."""
    def damage(recs):
        for i in range(fixture.find(recs, IN, "C", u), len(recs)):
            b = recs[i][1]
            if b[8] == ord("C") and b[10] == IN:
                recs[i] = fixture.patched(recs[i], 52, "<i", (struct.unpack_from("<i", b, 52)[0] + 2) % 16384)
        return recs
    return damage


def feedback_urb(rec, length=4, status=0, second=None):
    """IN URB event REC as one of a feedback endpoint: one packet, of LENGTH bytes and STATUS, or with a SECOND one,
    empty and of that status."""
    n = 1 if second is None else 2
    rec = fixture.cut([rec[0], rec[1].ljust(64 + 16 * n, b"\0")], 64 + 16 * n, True)
    for offset, fmt, value in ((0, "<Q", 123456), (10, "<B", FEEDBACK), (32, "<I", length), (44, "<i", n),
                               (60, "<I", n), (64, "<i", status), (72, "<I", length),
                               *(((80, "<i", second), (88, "<I", 0)) if n == 2 else ())):
        rec = fixture.patched(rec, offset, fmt, value)
    return rec


def feedback(u, end, length=4):
    """A feedback endpoint's URB beside IN URB U, one packet as the bench's, ended as END: "packet" (its packet -71,
    the URB 0, as xHCI reports one), "stop" (unlinked), "failed" (at its submission) or "good", its packet LENGTH
    bytes (a feedback value: 4)."""
    def damage(recs):
        i = fixture.find(recs, IN, "C", u)
        sub, done = (feedback_urb(recs[j], length) for j in (fixture.find(recs, IN, "S", u), i))
        if end == "failed":
            done = as_error(sub)
        elif end != "good":
            done = fixture.patched(done, *((64, "<i", -71) if end == "packet" else (28, "<i", -2)))
        recs[i:i] = [sub, done]
        return recs
    return damage


def a_packet_short(u):
    """OUT URB U ends with a packet fewer than it was submitted with."""
    def damage(recs):
        i = fixture.find(recs, OUT, "C", u)
        n = struct.unpack_from("<i", recs[i][1], 44)[0] - 1
        rec = fixture.cut(recs[i], 64 + 16 * n, True)
        for offset, fmt, value in ((32, "<I", n * 768), (44, "<i", n), (60, "<I", n)):
            rec = fixture.patched(rec, offset, fmt, value)
        recs[i] = rec
        return recs
    return damage


def cut_events(d):
    """events.jsonl without its last 10 bytes: a copy, the case's is a link to the capture's."""
    with open(f"{d}/events.jsonl", encoding="utf-8") as f:
        text = f.read()
    os.remove(f"{d}/events.jsonl")
    with open(f"{d}/events.jsonl", "w", encoding="utf-8") as f:
        f.write(text[:-10])


def usec_of(rec):
    return struct.unpack_from("<q", rec[1], 16)[0] * 1000000 + struct.unpack_from("<i", rec[1], 24)[0]


def at_usec(rec, usec):
    r = fixture.patched(fixture.patched(rec, 16, "<q", usec // 1000000), 24, "<i", usec % 1000000)
    return [struct.pack("<II", *divmod(usec, 1000000)) + r[0][8:], r[1]]


def ends(rec, *endpoints):
    return rec[1][8] == ord("C") and rec[1][10] in endpoints


def feedback_stream(recs):
    """A good feedback URB ending with each IN URB: one a millisecond."""
    return [x for r in recs for x in ((r, feedback_urb(r)) if ends(r, IN) else (r,))]


MISSED = ((-18, 0), (-18, 0), (0, 0))              # what the bench's host shows after a stall: missed twice, then empty


def stall(u, ms=8, held=(IN, OUT, FEEDBACK), bad=MISSED, wait=0):
    """The endpoints HELD complete nothing for MS ms from the last completion before IN URB U's, then all at once.
    From WAIT ms after that on, the feedback packets end as BAD: (status, length)."""
    def damage(recs):
        recs = feedback_stream(recs)
        first = usec_of(recs[fixture.find(recs, IN, "C", u)])
        end = max(usec_of(r) for r in recs if ends(r, IN, OUT, FEEDBACK) and usec_of(r) < first) + round(ms * 1000)
        recs = [at_usec(r, end) if ends(r, *held) and first <= usec_of(r) < end else r for r in recs]
        recs.sort(key=usec_of)
        late = [i for i, r in enumerate(recs) if ends(r, FEEDBACK) and usec_of(r) > end + wait * 1000]
        for i, (status, length) in zip(late, bad):
            recs[i] = feedback_urb(recs[i], length, status)
        return recs
    return damage


def pulse(u=4500, delta=500, bad=(-18, 0), second=None, lag=None, missing=None, last=None, urb=None, count=1,
          clock=None):
    """No endpoint completes anything for 8 ms from an OUT URB's end, 400 us after IN URB U's time; then all that
    was due ends at once, and a feedback packet DELTA us after that is BAD: (status, length).
    COUNT: that many such stalls, 20 ms apart.
    SECOND: the status of a second, empty packet in the bad one's URB.
    LAG: the last feedback URB before the stall ends that many us before it.
    MISSING: the endpoint completes nothing in the 10 ms before the stall.
    LAST: the audio endpoint back after the bad packet (DELTA 0).
    URB: a field of the header of the bad packet's URB, changed: (offset, value).
    CLOCK: "split", a good feedback URB behind the first URBs back is dated in the middle of the stall; "back", the
    clock steps back 6 ms 5 ms after the stall, and a feedback packet then is empty."""
    def damage(recs):
        begin, out = T0 * 1000000 + u * 1000 + 400, []
        for r in feedback_stream(recs):
            t = usec_of(r)
            start = begin + min(max((t - begin - 1) // 20000, 0), count - 1) * 20000   # the stall this is near
            end, due = start + 8000, start + 500 + (7500 + max(delta, 0)) // 1000 * 1000
            if ends(r, IN, OUT, FEEDBACK) and start < t <= end:
                r = at_usec(r, end)
            if missing and ends(r, missing) and start - 10000 < t <= start:
                continue
            if lag is not None and ends(r, FEEDBACK) and start - max(lag, 500) <= t < start:
                if t != start - 500:
                    continue
                r = at_usec(r, start - lag)
            if ends(r, FEEDBACK) and t == due and clock != "back":
                r = at_usec(feedback_urb(r, bad[1], bad[0], second), end + delta)
                r = fixture.patched(r, urb[0], "<i", urb[1]) if urb else r
            if clock == "back" and t >= end + 5000:
                r = at_usec(feedback_urb(r, 0) if ends(r, FEEDBACK) and t == end + 5500 else r, t - 6000)
            out.append(r)
        if clock == "back":
            return out
        if delta >= 0:
            out.sort(key=lambda r: (usec_of(r), last is not None and ends(r, last)))
        if clock == "split":
            i = next(i for i, r in enumerate(out) if ends(r, FEEDBACK) and usec_of(r) == begin + 8000)
            out[i] = at_usec(out[i], begin + 4000)
        return out
    return damage


def silent_device(u):
    """The bridge answers nothing for 8 ms: the host ends each IN and feedback URB in time, its packets -71."""
    def damage(recs):
        recs = feedback_stream(recs)
        first = usec_of(recs[fixture.find(recs, IN, "C", u)])
        for i, r in enumerate(recs):
            if first <= usec_of(r) < first + 8000 and ends(r, IN, FEEDBACK):
                for n in range(struct.unpack_from("<I", r[1], 60)[0]):
                    recs[i] = fixture.patched(recs[i], 64 + 16 * n, "<i", -71)
        return recs
    return damage


def clock_stepped(u, by):
    """The host's clock steps BY seconds just before IN URB U ends."""
    def damage(recs):
        for i in range(fixture.find(recs, IN, "C", u), len(recs)):
            recs[i] = at_usec(recs[i], usec_of(recs[i]) + round(by * 1e6))
        return recs
    return damage


# ---- edits of the evidence ----
def stopped_at(name, keep):
    """NAME's writer killed: only the records KEEP says are there."""
    def edit(fs):
        fs[name][:] = [r for r in fs[name] if keep(r)]
    return edit


def journal_until(rec, **match):
    def edit(fs):
        j = fs["journal.jsonl"]
        del j[j.index(journal(fs, rec, **match)) + 1:]
    return edit


def rebooted(fs):
    """The board's samples from the fourth on after a reboot, its uptime and counters from 0 again."""
    for n, s in enumerate(fs["board.jsonl"][4:]):
        s.update(uptime=20.3 + n, boot_id=OTHER_BOOT)


def rose(key, i):
    return lambda fs: samples(fs, key, 1, i)


def moved(rec, by, **match):
    return lambda fs: journal(fs, rec, **match).update(time=journal(fs, rec, **match)["time"] + by)


def journal_later(fs):
    """The journal of the run made 100 s later."""
    for r in fs["journal.jsonl"]:
        r.update({k: r[k] + 100 for k in ("at", "time", "host_before", "host_after", "uptime") if k in r})


def board_of(**other):
    """The samples of another run."""
    def edit(fs):
        for s in fs["board.jsonl"]:
            s.update({k: s[k] + v if type(v) is int else v for k, v in other.items()})
    return edit


def dose_first(fs):
    """B0.3's dose before its probe 0."""
    j = fs["journal.jsonl"]
    dose = journal(fs, "dose")
    j.remove(dose)
    j.insert(j.index(journal(fs, "probe", phase="B0.3")), dose)
    renumber(j)


def without(rec, **match):
    def edit(fs):
        fs["journal.jsonl"].remove(journal(fs, rec, **match))
        renumber(fs["journal.jsonl"])
    return edit


def added(record):
    """RECORD in the journal, after B0.3's probe 0."""
    def edit(fs):
        j = fs["journal.jsonl"]
        j.insert(j.index(journal(fs, "probe", phase="B0.3")) + 1, {"seq": 0, **record})
        renumber(j)
    return edit


def play_changes(fs):
    fs["journal.jsonl"][0]["phases"][2].update(play="none")


def ordered(plan):
    """Another PLAN than the run's."""
    return lambda d: fixture.write(f"{d}/plan.json", [plan])


def cut_to(name, size):
    """NAME, a capture file, cut to SIZE bytes (a function of its bytes): the case's own copy."""
    def files(d):
        body = open(f"{d}/{name}", "rb").read()
        os.remove(f"{d}/{name}")
        with open(f"{d}/{name}", "wb") as f:
            f.write(body[:size(body)])
    return files


def last_event(body):
    """Where the last record of a capture starts."""
    at = pos = 24
    while pos < len(body):
        at, pos = pos, pos + 16 + struct.unpack_from("<I", body, pos + 8)[0]
    return at


def without_event(ep, kind, u):
    """The kept capture without URB U's submission or completion: lost after the reader wrote it."""
    def files(d):
        path = f"{d}/evidence.pcap"
        head, recs = fixture.records(path)
        del recs[fixture.find(recs, ep, kind, u)]
        os.remove(path)
        with open(path, "wb") as f:
            f.write(head + b"".join(a + b for a, b in recs))
    return files


def evidence_of_another(d):
    """The capture of a run with no playback in place of the case's."""
    fixture.capture(f"{d}/other", NONE)
    for name in ("evidence.pcap", "evidence.drops"):
        os.remove(f"{d}/{name}")
        os.rename(f"{d}/other/{name}", f"{d}/{name}")


# ---- the rows ----
def placed(kind, name, want, check, opts=None, damage=None):
    """One row a place: OPTS and DAMAGE functions of the URB there."""
    return [case(kind, f"{name}, {where}", want, check, opts(u) if opts else (), damage(u) if damage else None)
            for where, u in PLACES]


def host_stall(name, errors, missed, damage, opts=(), stalls=1, failed=None):
    """A row on the exception for a host stall: ERRORS in other_ep_err, MISSED in other_ep_stall after STALLS stalls.
    DEFECT with any error or with FAILED, what the verdict names; else INCOMPLETE by C3."""
    stalls = stalls if missed else 0
    text = failed or (f"other_ep_err {errors}" if errors
                      else f"host stalls {stalls}, feedback packets missed after them {missed}")
    return case("host stall", name, "DEFECT" if errors or failed else "INCOMPLETE", text, opts, damage,
                counts={"other_ep_err": errors, "other_ep_stall": missed, "host_stalls": stalls})


FAULTS = [
    *placed("loss", "usbmon drops counted", "INCOMPLETE", "C3", lambda u: [f"--drop={u // 1000 + 1}:7"]),
    *placed("loss", "an IN completion missing", "INCOMPLETE", "C1", damage=lambda u: dropped(IN, "C", u)),
    *placed("loss", "an IN submission missing", "INCOMPLETE", "C1", damage=lambda u: dropped(IN, "S", u)),
    *placed("loss", "an OUT completion missing", "INCOMPLETE", "C2", damage=lambda u: dropped(OUT, "C", u)),
    *placed("loss", "an OUT submission missing", "INCOMPLETE", "C2", damage=lambda u: dropped(OUT, "S", u)),
    case("loss", "the tail's last OUT submission missing from the kept capture", "INCOMPLETE",
         "the replay of evidence.pcap", files=without_event(OUT, "S", 8000)),
    *[case("loss", f"a record missing, {where}", "INCOMPLETE", "sec.jsonl",
           edit=lambda fs, t=u // 1000 + 1: fs["sec.jsonl"].remove(second(fs, t))) for where, u in PLACES],
    *[case("loss", f"sample {i} missing", "INCOMPLETE", check, edit=lambda fs, i=i: fs["board.jsonl"].pop(i))
      for i, check in ((0, "sample 0"), (4, "sample 4"), (8, "last counter sample"))],
    case("loss", "a slip's line missing", "DEFECT", "in slips 1", ["--jump=4500:12"],
         edit=lambda fs: fs["slips.jsonl"].clear()),
    *[case("loss", f"the {rec} of B0.3 missing", "INCOMPLETE", check, edit=without(rec, **match))
      for rec, match, check in (("intent", {"to": "B0.3"}, "a result in"), ("result", {"to": "B0.3"}, "not read back"),
                                ("probe", {"phase": "B0.3"}, "probe 0"), ("dose", {}, "doses"))],

    case("truncation", "the capture cut inside its last event", "INCOMPLETE", "exited 3",
         files=cut_to("evidence.pcap", lambda b: len(b) - 1)),
    case("truncation", "the capture without its last event", "INCOMPLETE", "the replay of evidence.pcap",
         files=cut_to("evidence.pcap", last_event)),
    case("truncation", "the capture cut in half", "INCOMPLETE", "exited 3",
         files=cut_to("evidence.pcap", lambda b: len(b) // 2)),
    case("truncation", "the capture cut inside its file header", "INCOMPLETE", "exited",
         files=cut_to("evidence.pcap", lambda b: 20)),
    case("truncation", "the capture empty", "INCOMPLETE", "exited", files=cut_to("evidence.pcap", lambda b: 0)),
    case("truncation", "the drop counts without their last newline", "INCOMPLETE", "exited",
         files=cut_to("evidence.drops", lambda b: len(b) - 1)),
    case("truncation", "the drop counts without their last line", "INCOMPLETE", "the replay of evidence.pcap",
         files=cut_to("evidence.drops", lambda b: b.rindex(b"\n", 0, -1) + 1)),
    case("truncation", "the drop counts empty", "INCOMPLETE", "the replay of evidence.pcap",
         files=cut_to("evidence.drops", lambda b: 0)),
    case("truncation", "the evidence at its cap", "INCOMPLETE", "the evidence reached its cap",
         reader_opts=["--evidence-mb", "8"]),

    case("crash", "the reader killed mid-phase", "INCOMPLETE", "no footer",
         edit=stopped_at("sec.jsonl", lambda r: r["rec"] == "header" or r.get("t", T0 + 9) <= T0 + 4)),
    case("crash", "the sampler killed mid-phase", "INCOMPLETE", "last counter sample",
         edit=stopped_at("board.jsonl", lambda r: r["seq"] < 5)),
    case("crash", "the runner killed mid-phase", "INCOMPLETE", "did not finish",
         edit=journal_until("probe", phase="B0.3")),
    case("crash", "the runner killed inside a transition", "INCOMPLETE", "has no result",
         edit=journal_until("intent", to="quiet")),
    case("crash", "the runner killed after END", "INCOMPLETE", "did not finish",
         edit=journal_until("result", to="END")),
    case("crash", "the runner killed before it restored the boards", "INCOMPLETE", "did not finish",
         edit=lambda fs: fs["journal.jsonl"].__delitem__(slice(-2, None))),
    case("crash", "the grader's replay killed", "INCOMPLETE", "exited -9", reader="killed"),
    case("crash", "the board rebooted", "INCOMPLETE", "not sample 4", edit=rebooted),

    *[case("clock", f"the host's clock steps {by:+} s, {where}", "INCOMPLETE", check, damage=clock_stepped(u, by))
      for by, check in ((0.5, "C4"), (-0.5, "the reader's rc 3")) for where, u in PLACES[:3]],
    *[case("clock", f"the host's clock steps +0.5 s 5 ms before the tail's end{more}", "INCOMPLETE", "C1", opts,
           damage=clock_stepped(7995, 0.5))
      for more, opts in (("", ()), (", a packet error after it", ["--errpk=7998:3"]))],
    case("clock", "a journal time before the record ahead of it, inside its window", "INCOMPLETE",
         "before the record ahead", edit=moved("probe", -0.06, phase="B0.3")),
    *[case("clock", f"the host and the board {by:+} s apart at the end", "INCOMPLETE", "offsets differ",
           edit=lambda fs, by=by: anchors(fs)[1].update(uptime=anchors(fs)[1]["uptime"] + by)) for by in (0.5, -0.5)],
    case("clock", "the runner 1.2 s late for a transition", "INCOMPLETE", "not in its second",
         edit=lambda fs: (moved("intent", 1.2, to="B0.3")(fs), moved("probe", 1.2, phase="B0.3")(fs))),
    case("clock", "the runner late for a 1 s phase's probe 0: at its end", "INCOMPLETE", "probes",
         edit=moved("probe", 0.9, phase="load-start")),

    *placed("real", "a slip in full packets", "DEFECT", "in slips 1", lambda u: [f"--jump={u}:12"]),
    *placed("real", "a silent frame a packet, for 1 ms", "DEFECT", "in silent 48", lambda u: [f"--silent={u}:{u + 1}"]),
    *placed("real", "an off-ramp frame", "DEFECT", "in offramp 1", lambda u: [f"--offramp={u}"]),
    *placed("real", "an empty IN packet", "DEFECT", "in pkt_empty 1", lambda u: [f"--zlp={u}:3"]),
    *placed("real", "an IN packet of 4 frames", "DEFECT", "in pkt_odd 1", damage=odd_packet),
    *placed("real", "an IN packet error", "DEFECT", "in pkt_err 1", lambda u: [f"--errpk={u}:3"]),
    *placed("real", "missed microframes", "DEFECT", "in sf_skip 2", damage=missed_microframes),
    *placed("real", "a failed IN URB", "DEFECT", "in urb_err 1", damage=lambda u: patched(IN, u, 28, "<i", -71)),
    *placed("real", "an unlinked IN URB", "DEFECT", "in urb_stopped 1", damage=lambda u: patched(IN, u, 28, "<i", -2)),
    *placed("real", "an OUT packet error", "DEFECT", "out pkt_err 1",
            damage=lambda u: patched(OUT, u, 64 + 3 * 16, "<i", -18)),
    *placed("real", "a failed OUT URB", "DEFECT", "out urb_err 1", damage=lambda u: patched(OUT, u, 28, "<i", -71)),
    *placed("real", "an unlinked OUT URB", "DEFECT", "out urb_stopped 1",
            damage=lambda u: patched(OUT, u, 28, "<i", -2)),
    *placed("real", "a feedback packet error, its URB's status 0", "DEFECT", "other_ep_err 1",
            damage=lambda u: feedback(u, "packet")),
    *placed("real", "a failed feedback URB", "DEFECT", "other_ep_err 1", damage=lambda u: feedback(u, "failed")),
    *placed("real", "an unlinked feedback URB", "DEFECT", "other_ep_stopped 1", damage=lambda u: feedback(u, "stop")),
    *placed("real", "an empty feedback packet, its status 0", "DEFECT", "other_ep_err 1",
            damage=lambda u: feedback(u, "good", 0)),
    case("real", "a feedback packet of 2 bytes", "DEFECT", "other_ep_err 1", damage=feedback(4500, "good", 2)),
    case("real", "a good feedback packet", "CLEAN", "conditions held", damage=feedback(4500, "good")),
    case("real", "a feedback stream", "CLEAN", "conditions held", damage=feedback_stream),
    *[host_stall(f"feedback missed after 8 ms with no completion, {where}", 0, 3, stall(u)) for where, u in PLACES],
    case("host stall", "no packet missed after it", "CLEAN", "conditions held", damage=stall(4500, bad=()),
         counts={"other_ep_err": 0, "other_ep_stall": 0, "host_stalls": 0}),
    *[host_stall(f"feedback missed after {us} us with no completion, at {u} ms", *((0, 3) if us > 4000 else (3, 0)),
                 stall(u, us / 1000))
      for u in (4500, 4502) for us in (3999, 4000, 4001)],
    *[host_stall(f"feedback missed {us} us after it, at {u} ms", *((0, 1) if us < 4000 else (1, 0)), pulse(u, us))
      for u in (4500, 4504) for us in (3999, 4000, 4001)],
    *[host_stall(f"the feedback before it {us} us old", *((0, 1) if us < 4000 else (1, 0)), pulse(lag=us))
      for us in (3999, 4000, 4001)],
    *[host_stall(f"feedback missed while {who} still completes", 3, 0, stall(4500, held=held))
      for who, held in (("IN", (OUT, FEEDBACK)), ("OUT", (IN, FEEDBACK)), ("the feedback endpoint", (IN, OUT)))],
    *[host_stall(f"no {who} URB in the 10 ms before it", 1, 0, pulse(missing=ep))
      for who, ep in (("IN", IN), ("OUT", OUT), ("feedback", FEEDBACK))],
    *[host_stall(f"feedback missed before {who} comes back", 1, 0, pulse(delta=0, last=ep))
      for who, ep in (("IN", IN), ("OUT", OUT))],
    host_stall("feedback missed behind both, in the same microsecond", 0, 1, pulse(delta=0)),
    host_stall("the playback does not come back after it", 3, 0, stall(4500), ["--no-play=4500:4520"]),
    host_stall("the playback stopped 20 ms before it", 3, 0, stall(4500), ["--no-play=4480:4501"]),
    host_stall("a missed packet dated 1 us before its end", 1, 0, pulse(delta=-1)),
    host_stall("a good packet dated in the middle of it", 1, 0, pulse(clock="split")),
    host_stall("an empty packet 5.5 ms after it, the clock 6 ms back", 1, 0, pulse(clock="back")),
    *[host_stall(f"a feedback packet of status {st} and {n} bytes after it", *((1, 0) if st == -71 or n else (0, 1)),
                 pulse(bad=(st, n)))
      for st, n in ((-18, 0), (0, 0), (-18, 1), (0, 2), (-71, 0))],
    host_stall("its URB failed", 2, 0, pulse(urb=(28, -71))),
    host_stall("its URB with 2 errors counted for 1 packet", 2, 0, pulse(urb=(40, 2))),
    host_stall("a packet with no answer in the URB of a missed one", 2, 0, pulse(second=-71)),
    host_stall("a packet with no answer among the missed", 1, 2, stall(4500, bad=((-18, 0), (0, 0), (-71, 0)))),
    host_stall("20 of them, a packet missed after each", 0, 20, pulse(count=20), stalls=20),
    host_stall("20 of them, a packet with no answer after each", 20, 0, pulse(bad=(-71, 0), count=20)),
    host_stall("an IN packet lost in it", 0, 3, stall(4500), ["--zlp=4502:3"], failed="in pkt_empty 1"),
    host_stall("a silent IN millisecond in it", 0, 3, stall(4500), ["--silent=4502:4503"], failed="in silent 48"),
    host_stall("a slip in it", 0, 3, stall(4500), ["--jump=4502:12"], failed="in slips 1"),
    case("real", "the bridge silent for 8 ms, its URBs ending in error", "DEFECT", "other_ep_err 8",
         damage=silent_device(4500)),
    *placed("real", "20 ms of playback missing", "INCOMPLETE", "C5", lambda u: [f"--no-play={u}:{u + 20}"]),
    case("real", "20 ms of playback missing, split by the load's start", "INCOMPLETE", "C5", ["--no-play=2990:3010"]),
    case("real", "20 ms of the bench's playback missing, split by the load's start", "INCOMPLETE", "C5",
         [*BENCH, "--no-play=2990:3010"]),
    case("real", "a URB of the bench's playback ended a packet short", "INCOMPLETE", "C2", BENCH,
         damage=a_packet_short(5000)),
    case("real", "a URB of the bench's playback missing its end", "INCOMPLETE", "C2", BENCH,
         damage=dropped(OUT, "C", 5000)),
    case("real", "no playback at all", "INCOMPLETE", "C5", ["--no-play=-1600:8020"]),
    case("real", "the playback dead from mid-phase on", "INCOMPLETE", "C5", ["--no-play=4500:8020"]),
    *[case("real", f"a playback URB in a run with none, {where}", "INCOMPLETE", "C5",
           [f"--no-play=-1600:{u}", f"--no-play={u + 1}:7020"], plan=NONE)
      for where, u in (("in the lead", -500), ("mid-phase", 3500), ("in the tail", 6500))],
    case("real", "the playback opened 4 ms before the tail's end in a run with none", "INCOMPLETE", "C5",
         ["--no-play=-1600:7000"], plan=NONE),
    *[case("real", f"{what} before the lead", "DEFECT", f"{kind} before the lead 1", opts) for what, kind, opts in (
        ("20 silent ms", "silent_start", ["--silent=-1300:-1280"]), ("a slip", "slip", ["--jump=-1300:12"]),
        ("an off-ramp frame", "offramp", ["--offramp=-1300"]), ("an empty packet", "zlp", ["--zlp=-1300:3"]),
        ("a failed packet", "pkterr", ["--errpk=-1300:3"]))],
    *[case("truncation", f"events.jsonl {what}", "INCOMPLETE", "events.jsonl", files=change) for what, change in (
        ("missing", lambda d: os.remove(f"{d}/events.jsonl")), ("cut in its last line", cut_events))],
    case("real", "a ramp that starts 0.2 s before the lead", "CLEAN", "conditions held", ["--lead=-1200"]),
    *[case("real", f"{key} risen", "DEFECT", f"{key} 1", edit=rose(key, 4)) for key in regress.grade.COUNTERS],
    case("real", "a counter risen in the load start's first second", "DEFECT", "usb_in_missed 1",
         edit=rose("usb_in_missed", 3)),
    case("real", "a counter risen across the first phase's start", "DEFECT", "usb_in_missed 1",
         edit=rose("usb_in_missed", 1)),
    case("real", "a counter risen across END", "DEFECT", "usb_in_missed 1", edit=rose("usb_in_missed", 8)),
    case("real", "a feedback stop the footer does not count", "DEFECT", "the footer is not the records' sums",
         edit=lambda fs: second(fs, 4).update(other_ep_stopped=1), integrity=("footer",)),
    *[case("real", f"{key} the footer does not count", "INCOMPLETE", "the footer is not the records' sums",
           edit=lambda fs, key=key: second(fs, 4).update({key: 1}), integrity=("footer",))
      for key in ("other_ep_stall", "host_stalls")],

    case("plan", "ordered with no playback", "INCOMPLETE", "not PLAN", files=ordered(dict(HELD, play="none"))),
    case("plan", "ordered with other phases", "INCOMPLETE", "not PLAN",
         files=ordered(fixture.plan("held", *HELD["phases"][:3]))),
    case("plan", "ordered with a playback change in a phase", "INCOMPLETE", "PLAN",
         files=ordered(dict(HELD, phases=[dict(p, play="held") for p in HELD["phases"]]))),
    case("plan", "ordered with a playback that toggles", "INCOMPLETE", "PLAN.play",
         files=ordered(dict(HELD, play="toggles"))),
    case("plan", "the journal's plan names a playback change", "INCOMPLETE", "keys", edit=play_changes),
    case("plan", "the journal's plan toggles the playback", "INCOMPLETE", "play",
         edit=lambda fs: fs["journal.jsonl"][0].update(play="toggles")),
    case("plan", "a toggle in the journal", "INCOMPLETE", "not a known record",
         edit=added({"rec": "toggle", "phase": "B0.3", "n": 0, "open": T0 + 3.2, "close": T0 + 4.2, "rc": 0})),
    case("plan", "a playback change in the journal", "INCOMPLETE", "not a known record",
         edit=added({"rec": "playback", "phase": "B0.3", "action": "close", "time": T0 + 3.2})),
    *[case("plan", f"the load of {name} found {load}", "INCOMPLETE", f"phase {name}: probes",
           edit=lambda fs, n=name, x=load: journal(fs, "probe", phase=n).update(load=x))
      for name, load in (("control", "full"), ("load-start", "none"), ("B0.3", "unknown"), ("quiet", "full"))],
    case("plan", "a dose of 1 burst of 2", "INCOMPLETE", "doses",
         edit=lambda fs: journal(fs, "dose").update(bursts=1)),
    case("plan", "a dose before its phase's probe 0", "INCOMPLETE", "before B0.3's probe 0", edit=dose_first),
    case("plan", "the journal of a run 100 s later", "INCOMPLETE", "the first phase starts", edit=journal_later),
    case("plan", "the samples of a run 100 s later", "INCOMPLETE", "counter sample", edit=board_of(uptime=100)),
    case("plan", "the samples of another boot", "INCOMPLETE", "another boot", edit=board_of(boot_id=OTHER_BOOT)),
    case("plan", "the capture of another run", "INCOMPLETE", "the replay of evidence.pcap", files=evidence_of_another),
]


def intent_at(to, by):
    return lambda fs: journal(fs, "intent", to=to).update(time=journal(fs, "intent", to=to)["at"] + by)


def anchor_at(n, key, bound, by):
    """Anchor N moved, its offset kept, so that its host time KEY is BY from the intent to BOUND."""
    def edit(fs):
        a = anchors(fs)[n]
        d = journal(fs, "intent", to=bound)["time"] + by - a[key]
        a.update({k: a[k] + d for k in ("host_before", "uptime", "host_after")})
    return edit


def probe_at(n, at):
    """The one phase's probe N at T0 + AT."""
    return lambda fs: [r for r in fs["journal.jsonl"] if r["rec"] == "probe"][n].update(time=T0 + at)


def sample_at(i, uptime):
    return lambda fs: fs["board.jsonl"][i].update(uptime=UPTIME + uptime)


def window(name, inside, outside, check, plan=HELD):
    return [case("window", f"{name}, just inside", "CLEAN", "conditions held", edit=inside, plan=plan),
            case("window", f"{name}, just outside", "INCOMPLETE", check, edit=outside, plan=plan)]


# The anchors' two host times are 0.1 s apart: a sample's host time is known to 0.05 s either way. END's intent is
# at 7.05 s.
WINDOWS = [
    *window("an intent at its second's start", intent_at("READY", 0.0), intent_at("READY", -0.001),
            "not in its second"),
    *window("an intent at its second's end", intent_at("READY", 0.999), intent_at("READY", 1.0), "not in its second"),
    *window("the first anchor after CAPTURE's intent", anchor_at(0, "host_before", "CAPTURE", 0.001),
            anchor_at(0, "host_before", "CAPTURE", -0.001), "the anchor's time"),
    *window("the first anchor before the first phase's intent", anchor_at(0, "host_after", "control", -0.001),
            anchor_at(0, "host_after", "control", 0.001), "the intent's time"),
    *window("the last anchor after END's intent", anchor_at(1, "host_before", "END", 0.001),
            anchor_at(1, "host_before", "END", -0.001), "the anchor's time"),
    *window("the last anchor before SAVED's intent", anchor_at(1, "host_after", "SAVED", -0.001),
            anchor_at(1, "host_after", "SAVED", 0.001), "the intent's time"),
    *window("probe 0 after its phase's intent", probe_at(0, 0.051), probe_at(0, 0.049), "the probe's time", NONE),
    *window("probe 0 before 5 s", probe_at(0, 4.999), probe_at(0, 5.0), "probes", NONE),
    *window("probe 1 at its second's start", probe_at(1, 5.0), probe_at(1, 4.999), "probes", NONE),
    *window("probe 1 at its second's end", probe_at(1, 5.999), probe_at(1, 6.0), "probes", NONE),
    *window("the first sample before the first phase", sample_at(0, -0.051), sample_at(0, -0.049),
            "first counter sample"),
    *window("the last sample after END's intent", sample_at(8, 7.101), sample_at(8, 7.099), "last counter sample"),
]


def controls(w):
    """The controls from the command line, and a grader that cannot run its replay."""
    good = 0
    os.environ.setdefault("USBISO_RAMP", f"{w}/usbiso-ramp")
    grader = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "grade.py")
    for name, plan, opts in (("held", HELD, ()), ("held-bench", HELD, BENCH), ("none", NONE, ())):
        d = f"{w}/{name}"
        fixture.capture(d, plan, opts)
        fixture.evidence(d, plan)
        for what, reader, want in ((name, os.environ["USBISO_RAMP"], 0),
                                   (f"{name}, no reader for the replay", "/no", 5)):
            p = subprocess.run([sys.executable, "-I", grader, "run", d, f"{d}/plan.json"], text=True,
                               env=dict(os.environ, USBISO_RAMP=reader), stdout=subprocess.PIPE)
            good += p.returncode == want
            print(f"{'ok  ' if p.returncode == want else 'FAIL'} control {what}: exit {p.returncode}: "
                  f"{p.stdout.splitlines()[-1][:90]}")
        os.truncate(f"{d}/evidence.pcap", 0)
    return good == 6


if __name__ == "__main__":
    held = len(sys.argv) != 2 or controls(sys.argv[1])
    rows = regress.main("faults", FAULTS + WINDOWS, __doc__)
    sys.exit(rows or (0 if held else 1))
