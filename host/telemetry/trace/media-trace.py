#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""media-trace.py - what the media threads did, pass by pass, as a file for a trace viewer.

usage: media-trace.py [--note TEXT] [--now BOOT_ID UPTIME_S TIME_S] RECORDING.mtf OUT.json

RECORDING is what avb-tm-save made on the board (milan-linux/src/tm_save.h): at a fault, or by hand (record.sh). --now, the
board's boot and uptime and this computer's time at one moment, dates it when the board has not started again since.

The file has the Trace Event Format (JSON): a lane for each thread with a block for each pass, a curve for how much time
was left, and marks. It shows what the records say and judges nothing anew. It names no stream, address or board."""
import argparse
import bisect
import json
import struct
import sys
import time
import zlib
from collections import namedtuple

HEAD = struct.Struct("<4sIIIQ4IQIIqqq5q5QQ6Q40s64s")       # struct save_head
PART = struct.Struct("<IIII")                              # struct save_part
SLOT = struct.Struct("<qiiHHBBBBII")
PASS = struct.Struct("<qqiiIHBB")
PDU = struct.Struct("<iBBbB")
LINE = 64
FIRST_PDUS, PDUS = 4, 12
SLOT_LOOPS, SLOT_OUTPUT = 0x01, 0x02
PASS_TICK, PASS_READS = 0x01, 0x04
PDU_INPUT, PDU_TV, PDU_TU, PDU_SHORT, PDU_LATE = 0x03, 0x04, 0x08, 0x10, 0x80
OVER = 2 ** 31 - 1                              # a time cut to its field: over 2 s, the program was stopped
NOT_PLAYED = -128
SLOT_NS = 125_000
APART_NS = 10_000                               # gPTP time and the raw clock move apart by less from one pass to the next
TALKER, LISTENER = 1, 2                         # the lanes

CAUSES = ("a slot sent late, skipped or refused", "a packet missing, out of order, late or early",
          "too few frames from the USB host", "an input lost its lock or its stream", "a USB audio packet missed")
GPTP_IS = ("not locked", "locked", "from this board", "not known")     # enum save_gptp

UNSURE = {"its time is uncertain": True}

Slot = namedtuple("Slot", "t woke work level pad pdus sent jumps flags serial skipped")
Pass = namedtuple("Pass", "now mono wake_late drained serial pdus jumps flags seen")
Pdu = namedtuple("Pdu", "margin seq gap written flags")
Settings = namedtuple("Settings", "lead fixed_delay late guard early")


def damaged() -> None:
    sys.exit("the recording is damaged, or was cut short")


class Recording:
    """A file of the board's. One that is cut, changed or of another format is refused, not guessed at."""

    def __init__(self, blob: bytes):
        if len(blob) < HEAD.size or blob[:4] != b"MTF1":
            sys.exit("not a recording of the media threads, or one cut short")
        f = HEAD.unpack_from(blob)
        if (f[1], *f[3:4], *f[5:9]) != (1, HEAD.size, SLOT.size, LINE, PDU.size, FIRST_PDUS):
            sys.exit("a recording of another format")
        if f[4] != len(blob) or zlib.crc32(blob[:8] + bytes(4) + blob[12:HEAD.size]) != f[2]:
            damaged()
        self.number, gptp_is, _, self.uptime, _, self.wall = f[9:15]
        self.gptp_is = GPTP_IS[min(gptp_is, len(GPTP_IS) - 1)]
        self.settings, self.causes, self.not_saved = Settings(*f[15:20]), f[20:25], f[25]
        self.gone = f[28] + f[31]
        self.empty = [name for name, last in (("talker", f[27]), ("listener", f[30])) if last == 0]
        self.boot = f[32].rstrip(b"\0").decode("ascii", "replace")
        self.slots, self.passes = {}, {}        # by number
        self.ends = f[26:28], f[29:31]          # of each ring: the first record's number, and the one after the last's
        at = HEAD.size
        while at < len(blob):
            at = self.part(blob, at)

    def part(self, blob: bytes, at: int) -> int:
        if at + PART.size > len(blob):
            damaged()
        ring, size, crc, _ = PART.unpack_from(blob, at)
        end = at + PART.size + size
        if ring > 1 or end > len(blob) or zlib.crc32(blob[at:at + 8] + bytes(4) + blob[at + 12:end]) != crc:
            damaged()
        at += PART.size
        while at < end:
            at = self.listener_pass(blob, at) if ring else self.slot(blob, at)
        return end

    def slot(self, blob: bytes, at: int) -> int:
        self.keep(self.slots, self.ends[0], Slot(*SLOT.unpack_from(blob, at)))
        return at + SLOT.size

    def listener_pass(self, blob: bytes, at: int) -> int:
        fields = PASS.unpack_from(blob, at)
        n, at = min(fields[5], PDUS), at + PASS.size
        self.keep(self.passes, self.ends[1], Pass(*fields, [Pdu(*PDU.unpack_from(blob, at + k * PDU.size)) for k in range(n)]))
        return at + (PDUS if fields[5] > FIRST_PDUS else FIRST_PDUS) * PDU.size

    def keep(self, records: dict, ends: tuple, record) -> None:
        """A record has its number's low half. Out of order, or not of the file's numbers: of another recording."""
        number = ends[0] + (record.serial - ends[0]) % (1 << 32)
        if number >= ends[1] or (records and number <= next(reversed(records))):
            damaged()
        records[number] = record

    def date(self, now: list) -> str:
        if self.wall:
            at = self.wall / 1e9
        elif now and now[0] == self.boot:
            at = float(now[2]) - (float(now[1]) - self.uptime / 1e9)
        else:
            return "date unknown"
        return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(at))

    def note(self, now: list) -> str:
        name = f"fault {self.number}" if self.number else "by hand"
        why = "".join(f"; {cause}, {n}" for cause, n in zip(CAUSES, self.causes) if n)
        lost = f"; {self.gone} records written over" if self.gone else ""
        more = f"; {self.not_saved} faults before it have no trace" if self.not_saved else ""
        none = "".join(f"; no recording of the {thread}" for thread in self.empty)
        return f"{name}: {self.date(now)}{why}; gPTP {self.gptp_is}{none}{lost}{more}"


class Trace:
    """Times are ns of the raw clock, which nothing sets. The file's are us from its first event: a JSON number holds no more."""

    def __init__(self):
        self.events = []

    def write(self, path: str, note: str) -> None:
        first = min((at for at, _ in self.events if at is not None), default=0)
        process = {"ph": "M", "name": "process_name", "args": {"name": note}}
        with open(path, "w") as out:
            out.write('{"displayTimeUnit":"ns","traceEvents":[\n' + json.dumps({"pid": 1, **process}, separators=(",", ":")))
            for at, event in self.events:
                ts = {} if at is None else {"ts": (at - first) / 1000}
                out.write(",\n" + json.dumps({"pid": 1, **event, **ts}, separators=(",", ":")))
            out.write("\n]}\n")


class Lane:
    """One thread's. Where the clock changed its curves end, and others begin."""

    def __init__(self, trace: Trace, tid: int, name: str, says: str):
        self.events, self.tid, self.name, self.changes = trace.events, tid, name, 0
        self.events.append((None, {"ph": "M", "tid": tid, "name": "thread_name", "args": {"name": f"{name}: {says}"}}))

    def clock_changed(self, at: int) -> None:
        self.changes += 1
        self.mark("clock changed", at, {})

    def block(self, name: str, start: int, ns: int, args: dict) -> None:
        self.events.append((start, {"ph": "X", "tid": self.tid, "name": name, "dur": max(ns, 0) / 1000, "args": args}))

    def curve(self, of: str, at: int, ns: int) -> None:
        after = f", clock change {self.changes}" if self.changes else ""
        self.events.append((at, {"ph": "C", "name": f"{self.name}: time left{of}{after}", "args": {"us": ns / 1000}}))

    def mark(self, name: str, at: int, args: dict) -> None:
        self.events.append((at, {"ph": "i", "s": "t", "tid": self.tid, "name": name, "args": args}))


class Clock:
    """gPTP time on the raw clock, from the passes, which have both. Where gPTP time was set, or the two moved apart, another
    stretch begins. Both threads read one clock, so its count of steps names the stretch of a slot too."""

    def __init__(self, passes: dict):
        self.stretches = []                     # of (gPTP time, raw time), each in order
        self.jumps = []                         # the count in each
        for p in passes.values():
            if not self.stretches or p.jumps != self.jumps[-1] or self.apart(p.now, p.mono):
                self.stretches.append(([], []))
                self.jumps.append(p.jumps)
            self.stretches[-1][0].append(p.now)
            self.stretches[-1][1].append(p.mono)
        self.at = 0                             # the stretch that the talker has come to

    def apart(self, now: int, mono: int) -> bool:
        gptp, raw = (times[-1] for times in self.stretches[-1])
        return abs((now - gptp) - (mono - raw)) > APART_NS + (mono - raw) // 1000

    def raw(self, stretch: int, gptp: int) -> int:
        gptps, raws = self.stretches[stretch]
        k = min(bisect.bisect_left(gptps, gptp), len(gptps) - 1)
        return raws[k] + gptp - gptps[k]

    def place(self, gptp: int, jumps: int, after: int) -> tuple:
        """A slot's time, which has gPTP alone, and whether it is known: in the first stretch of its count that holds it after
        the slot before. Where no pass has its count, only the order is known."""
        if not self.stretches:
            return (gptp if after is None else max(gptp, after)), False
        may = [k for k in range(self.at, len(self.stretches)) if self.jumps[k] == jumps]
        for k in may:
            at = self.raw(k, gptp)
            if (after is None or at > after - APART_NS) and (k == may[-1] or at < self.stretches[k][1][-1] + SLOT_NS):
                self.at = k
                return at, True
        return (self.stretches[0][1][0] if after is None else after + SLOT_NS), False


def slot_marks(s: Slot, late: bool) -> list:
    return [name for name, is_so in ((f"{s.skipped} slots skipped", s.skipped and s.flags & SLOT_OUTPUT),
                                     ("sent late", late),
                                     (f"{s.pdus - s.sent} not taken by the interface", s.sent < s.pdus)) if is_so]


def add_talker(trace: Trace, slots: dict, clock: Clock, is_: Settings) -> None:
    lane = Lane(trace, TALKER, "talker", "wake to the end of the send")
    at, before, first = None, None, next(iter(slots.values())).t
    for s in slots.values():
        stretch = clock.at
        at, known = clock.place(s.t - is_.lead + s.woke, s.jumps, at)
        if before and (s.jumps != before.jumps or clock.at != stretch):
            lane.clock_changed(at)
        slack = is_.lead - s.woke - s.work
        # the end of a send is known where the loop owns its core, and something was sent
        measured = s.flags & SLOT_LOOPS and s.sent and OVER not in (s.woke, s.work)
        left = {"time left us": slack / 1000} if measured else {}
        # after skipped slots the wake was for one of those: their count tells how long it was
        woke = {"slots skipped": s.skipped} if s.skipped else {"woke late us": s.woke / 1000}
        unsure = {} if known else UNSURE
        lane.block("slot", at, s.work, {"packets": s.sent, **woke, "in the FIFO": s.level, "gPTP us": (s.t - first) / 1000, **unsure})
        if measured:
            lane.curve("", at + s.work, slack)
        for mark in slot_marks(s, measured and slack < -is_.late):
            lane.mark(mark, at + s.work, left)
        before = s


def pdu_marks(p: Pdu, early: int) -> list:
    return [name for name, is_so in ((f"{p.gap} missing before it", 0 < p.gap < 127), ("sequence went back", p.gap >= 127),
                                     ("late", p.flags & PDU_LATE), ("not all of it played", p.flags & PDU_SHORT),
                                     ("too early", p.flags & PDU_TV and p.margin > early)) if is_so]


def pdu_says(p: Pdu) -> dict:
    left = {"time left us": p.margin / 1000} if p.flags & PDU_TV else {}
    unsure = UNSURE if p.flags & PDU_TU else {}
    played = {"samples played": p.written} if p.written >= 0 else {"samples played": "none: the playout was idle"} if p.written == -1 else {}
    return {"input": p.flags & PDU_INPUT, "sequence": p.seq, **left, **unsure, **played}


def add_listener(trace: Trace, passes: dict, clock: Clock, is_: Settings) -> None:
    lane = Lane(trace, LISTENER, "listener", "wake to the first read")
    first = next(iter(passes.values())).now
    begins = {raw[0] for _, raw in clock.stretches[1:]}
    for p in passes.values():
        changed = p.mono in begins
        if changed:
            lane.clock_changed(p.mono)
        if p.pdus:
            woke = {"woke late us": p.wake_late / 1000} if p.flags & PASS_TICK else {}
            # from one gPTP reading to another: across a change of the clock it is no duration
            lasted, unsure = (0, UNSURE) if changed or p.drained < 0 else (p.drained, {})
            lane.block("read", p.mono - lasted, lasted, {"packets": p.pdus, **woke, "read again": bool(p.flags & PASS_READS),
                                                         "gPTP us": (p.now - first) / 1000, **unsure})
        if p.pdus > PDUS:
            lane.mark(f"{p.pdus - PDUS} packets more, not recorded", p.mono, {})
        left = {}
        for pdu in p.seen:
            source = pdu.flags & PDU_INPUT
            if pdu.flags & (PDU_TV | PDU_TU) == PDU_TV and pdu.written != NOT_PLAYED:
                left[source] = min(pdu.margin, left.get(source, pdu.margin))
            for mark in pdu_marks(pdu, is_.early):
                lane.mark(mark, p.mono, pdu_says(pdu))
        for source, margin in left.items():
            lane.curve(f", input {source}", p.mono, margin)


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--note", help="what the viewer calls it")
    args.add_argument("--now", nargs=3, metavar=("BOOT_ID", "UPTIME_S", "TIME_S"), help="for the date")
    args.add_argument("recording")
    args.add_argument("out")
    a = args.parse_args()
    r = Recording(open(a.recording, "rb").read())
    note = a.note or r.note(a.now)
    trace, clock = Trace(), Clock(r.passes)
    if r.slots:
        add_talker(trace, r.slots, clock, r.settings)
    if r.passes:
        add_listener(trace, r.passes, clock, r.settings)
    trace.write(a.out, note)
    print(f"{a.out}: {note}: {len(r.slots)} slots, {len(r.passes)} passes, {sum(e['ph'] == 'i' for _, e in trace.events)} marks")


if __name__ == "__main__":
    main()
