#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""media-trace.py - what the media threads did, pass by pass, as a file for a trace viewer.

usage: media-trace.py [--note TEXT] OUT.json BLOCK RING...

BLOCK is a copy of /dev/shm/milan-media-tm, and each RING one of -tm-talker or -tm-listener beside it, as
milan-linux/src/media_tm_thread.h lays them out. Several copies of a ring, some seconds apart, make one longer trace.

The file has the Trace Event Format (JSON): a lane for each thread with a block for each pass, a curve for how much time
was left, and a mark for each fault. It names no stream, address or board."""
import argparse
import json
import struct
import sys
from collections import namedtuple

RING_HEAD = struct.Struct("<QII48x")
PASSES_MAGIC, SLOTS_MAGIC = 0x31504D54, 0x32534D54
MAGIC = {PASSES_MAGIC: "listener", SLOTS_MAGIC: "talker"}
SLOT = struct.Struct("<qiiHHBBBBII")
PASS = struct.Struct("<qqiiIHBB")
PDU = struct.Struct("<iBBbB")
LINE = 64
FIRST_PDUS, PDUS = 4, 12
BLOCK_HEAD = struct.Struct("<4s7I7q")           # struct media_tm, down to its settings
SLOT_OUTPUT, SLOT_TU = 0x02, 0x04
PASS_TICK, PASS_READS = 0x01, 0x04
PDU_INPUT, PDU_TV, PDU_SHORT, PDU_HELD_LATE, PDU_LATE = 0x03, 0x04, 0x10, 0x40, 0x80
OVER = 2 ** 31 - 1                              # a time cut to its field: over 2 s, the program was stopped
NOT_PLAYED = -128
TALKER, LISTENER = 1, 2                         # the lanes

Slot = namedtuple("Slot", "t woke work level pad pdus sent jumps flags serial skipped")
Pass = namedtuple("Pass", "now mono wake_late drained serial pdus jumps flags seen")
Pdu = namedtuple("Pdu", "margin seq gap written flags")
Settings = namedtuple("Settings", "lead fixed_delay late guard early")


def settings_of(blob: bytes) -> Settings:
    head = BLOCK_HEAD.unpack_from(blob)
    if head[:2] != (b"MTM1", 1):
        sys.exit("the block is not one of the media telemetry, or of another version")
    return Settings(*head[10:15])


def pass_of(blob: bytes, records: int, at: int) -> Pass:
    line = RING_HEAD.size + at * LINE
    fields = PASS.unpack_from(blob, line)
    n = min(fields[5], PDUS)
    more = RING_HEAD.size + (records + at) * LINE
    places = [line + PASS.size + k * PDU.size if k < FIRST_PDUS else more + (k - FIRST_PDUS) * PDU.size for k in range(n)]
    return Pass(*fields, [Pdu(*PDU.unpack_from(blob, p)) for p in places])


def slot_of(blob: bytes, _records: int, at: int) -> Slot:
    return Slot(*SLOT.unpack_from(blob, RING_HEAD.size + at * SLOT.size))


def records_of(blob: bytes) -> tuple:
    """The thread, and its records by number. The thread wrote on while the ring was copied: what it wrote over, and the
    two oldest left, which it may have been writing over, are not taken."""
    head, magic, records = RING_HEAD.unpack_from(blob)
    thread = MAGIC.get(magic) or sys.exit("not a ring of the media telemetry")
    read = slot_of if thread == "talker" else pass_of
    found = {}
    for number in range(max(0, head - records), head):
        r = read(blob, records, number % records)
        if r.serial == number % (1 << 32):
            found[number] = r
    whole = head <= records and len(found) == head
    return thread, found if whole else dict(sorted(found.items())[2:])


class Trace:
    """Times are ns of gPTP time; the file's are us from its first event, as a JSON number holds no more."""

    def __init__(self):
        self.events = []

    def lane(self, tid: int, name: str) -> None:
        self.events.append((None, {"ph": "M", "pid": 1, "tid": tid, "name": "thread_name", "args": {"name": name}}))

    def block(self, tid: int, name: str, start: int, ns: int, args: dict) -> None:
        self.events.append((start, {"ph": "X", "pid": 1, "tid": tid, "name": name, "dur": max(ns, 0) / 1000, "args": args}))

    def curve(self, name: str, at: int, ns: int) -> None:
        self.events.append((at, {"ph": "C", "pid": 1, "name": name, "args": {"us": ns / 1000}}))

    def mark(self, tid: int, name: str, at: int, args: dict) -> None:
        self.events.append((at, {"ph": "i", "s": "t", "pid": 1, "tid": tid, "name": name, "args": args}))

    def write(self, path: str, note: str) -> None:
        first = min((at for at, _ in self.events if at is not None), default=0)
        process = {"ph": "M", "pid": 1, "name": "process_name", "args": {"name": note}}
        with open(path, "w") as out:
            out.write('{"displayTimeUnit":"ns","traceEvents":[\n' + json.dumps(process, separators=(",", ":")))
            for at, event in self.events:
                if at is not None:
                    event["ts"] = (at - first) / 1000
                out.write(",\n" + json.dumps(event, separators=(",", ":")))
            out.write("\n]}\n")


def slot_faults(s: Slot, slack: int, late: int) -> list:
    timed = s.sent and s.work and not s.flags & SLOT_TU
    return [name for name, is_so in ((f"{s.skipped} slots skipped", s.skipped and s.flags & SLOT_OUTPUT),
                                     ("sent late", timed and slack < -late),
                                     (f"{s.pdus - s.sent} not taken by the interface", s.sent < s.pdus)) if is_so]


def add_talker(trace: Trace, slots: dict, is_: Settings) -> None:
    trace.lane(TALKER, "talker: wake to the end of the send")
    before = None
    for number, s in sorted(slots.items()):
        before = before if number - 1 in slots else None
        wake = s.t - is_.lead + s.woke
        slack = is_.lead - s.woke - s.work
        # after skipped slots the wake was for one of those: their count tells how long it was
        late = {"slots skipped": s.skipped} if s.skipped else {"woke late us": s.woke / 1000}
        trace.block(TALKER, "slot", wake, s.work, {"packets": s.sent, **late, "in the FIFO": s.level})
        if s.work and OVER not in (s.woke, s.work):
            trace.curve("talker: time left", wake + s.work, slack)
        if before and s.jumps != before.jumps:
            trace.mark(TALKER, "gPTP time stepped", wake, {})
        for fault in slot_faults(s, slack, is_.late):
            trace.mark(TALKER, fault, wake + s.work, {"time left us": slack / 1000})
        before = s


def pdu_faults(p: Pdu, early: int) -> list:
    stamped = p.flags & PDU_TV
    return [name for name, is_so in ((f"{p.gap} missing before it", 0 < p.gap < 127), ("sequence went back", p.gap >= 127),
                                     ("late", p.flags & PDU_LATE), ("late by its stamp, played", p.flags & PDU_HELD_LATE),
                                     ("played in part", p.flags & PDU_SHORT),
                                     ("too early", stamped and p.margin > early)) if is_so]


def add_listener(trace: Trace, passes: dict, is_: Settings) -> None:
    trace.lane(LISTENER, "listener: wake to the read")
    for number, p in sorted(passes.items()):
        before = passes.get(number - 1)
        if before and p.jumps != before.jumps:
            trace.mark(LISTENER, "gPTP time stepped", p.now, {})
        if p.pdus:
            trace.block(LISTENER, "read", p.now - p.drained, p.drained,
                        {"packets": p.pdus, "woke late us": p.wake_late / 1000 if p.flags & PASS_TICK else None,
                         "all of one read": not p.flags & PASS_READS})
        left = {}
        for pdu in p.seen:
            source = pdu.flags & PDU_INPUT
            if pdu.flags & PDU_TV:
                left[source] = min(pdu.margin, left.get(source, pdu.margin))
            for fault in pdu_faults(pdu, is_.early):
                trace.mark(LISTENER, fault, p.now, {"input": source, "sequence": pdu.seq, "time left us": pdu.margin / 1000,
                                                    "samples taken": None if pdu.written == NOT_PLAYED else pdu.written})
        for source, margin in left.items():
            trace.curve(f"listener: time left, input {source}", p.now, margin)


def main() -> None:
    args = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    args.add_argument("--note", default="media threads", help="what the viewer calls this recording")
    args.add_argument("out")
    args.add_argument("block")
    args.add_argument("ring", nargs="+")
    a = args.parse_args()
    is_ = settings_of(open(a.block, "rb").read())
    found = {"talker": {}, "listener": {}}
    for path in a.ring:
        thread, records = records_of(open(path, "rb").read())
        found[thread].update(records)
    trace = Trace()
    add_talker(trace, found["talker"], is_)
    add_listener(trace, found["listener"], is_)
    trace.write(a.out, a.note)
    print(f"{a.out}: {len(found['talker'])} slots, {len(found['listener'])} passes, "
          f"{sum(e['ph'] == 'i' for _, e in trace.events)} faults")


if __name__ == "__main__":
    main()
