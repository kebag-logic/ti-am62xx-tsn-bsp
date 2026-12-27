#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""test-media-trace.py - media-trace.py on rings made here: every block, curve and mark at its time, each fault once, a
ring that was written over while it was copied, and two copies joined. The C compiler (HOSTCC, or cc) says where the fields
of the records lie: a change of milan-linux/src/media_tm_thread.h that media-trace.py does not know fails here. record.sh
gets a board that is this computer."""
import importlib.util
import json
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("media_trace", HERE / "media-trace.py")
mt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mt)

RECORDS = 16
SLOT_NS = 125_000
LEAD, LATE, EARLY = 125_000, 50_000, 5_000_000
T0 = 1_700_000_000_000_000_000                  # so late a time that a JSON number of us would lose the ns
BLOCK = mt.BLOCK_HEAD.pack(b"MTM1", 1, 0, 1, 0, 1, 1, 1, 0, 0, LEAD, 125_000, LATE, 83_333, EARLY)


def slot(number: int, t: int, **is_) -> bytes:
    f = dict(woke=1000, work=20_000, level=144, skipped=0, pdus=2, sent=2, jumps=0, flags=mt.SLOT_OUTPUT) | is_
    skipped = f.pop("skipped")
    f = dict(woke=f.pop("woke"), work=f.pop("work"), level=f.pop("level"), pad=0) | f
    return mt.SLOT.pack(t, *f.values(), number, skipped)


def talker_ring(slots: list, head: int) -> bytes:
    blob = bytearray(RECORDS * mt.SLOT.size)
    for number, record in slots:
        at = number % RECORDS * mt.SLOT.size
        blob[at:at + mt.SLOT.size] = record
    return mt.RING_HEAD.pack(head, mt.SLOTS_MAGIC, RECORDS) + bytes(blob)


def listener_ring(passes: list) -> bytes:
    first, more = bytearray(RECORDS * mt.LINE), bytearray(RECORDS * mt.LINE)
    for number, (now, drained, pdus, *flags) in enumerate(passes):
        at = number * mt.LINE
        words = [mt.PDU.pack(*p) for p in pdus]
        head = mt.PASS.pack(now, 0, 2000, drained, number, len(pdus), 0, *(flags or [mt.PASS_TICK]))
        line = head + b"".join(words[:mt.FIRST_PDUS])
        first[at:at + len(line)] = line
        line = b"".join(words[mt.FIRST_PDUS:mt.PDUS])
        more[at:at + len(line)] = line
    return mt.RING_HEAD.pack(len(passes), mt.PASSES_MAGIC, RECORDS) + bytes(first) + bytes(more)


def trace_of(*rings: bytes) -> list:
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for k, blob in enumerate((BLOCK, *rings)):
            paths.append(Path(d) / str(k))
            paths[-1].write_bytes(blob)
        sys.argv = ["media-trace.py", f"{d}/out.json", *map(str, paths)]
        mt.main()
        return json.loads(Path(d, "out.json").read_text())["traceEvents"]


def marks(events: list) -> list:
    return [(e["tid"], e["name"]) for e in events if e["ph"] == "i"]


def test_talker() -> None:
    at = [T0 + k * SLOT_NS for k in range(9)]
    events = trace_of(talker_ring([(0, slot(0, at[0])), (1, slot(1, at[1])),
                                   (2, slot(2, at[5], skipped=3, woke=25_000)),        # slots 2 to 4 are not sent
                                   (3, slot(3, at[6], woke=160_001)),       # 55 us after its time
                                   (4, slot(4, at[7], sent=1)),
                                   (5, slot(5, at[8], skipped=3, flags=0))], 6))        # no output: nothing lost
    blocks = [e for e in events if e["ph"] == "X"]
    assert [b["ts"] for b in blocks[:4]] == [0, 125, 125 * 5 + 24, 125 * 6 + 159.001], blocks
    assert {b["dur"] for b in blocks} == {20}
    left = [e["args"]["us"] for e in events if e["ph"] == "C"]
    assert left[:4] == [104, 104, 80, -55.001], left
    assert marks(events) == [(1, "3 slots skipped"), (1, "sent late"), (1, "1 not taken by the interface")], marks(events)


def test_talker_skips() -> None:
    stopped = T0 + 70_000 * SLOT_NS
    events = trace_of(talker_ring([(0, slot(0, T0, skipped=2)),
                                   (1, slot(1, stopped, skipped=69_999)),
                                   (2, slot(2, stopped - 10 * SLOT_NS, jumps=1)),
                                   (3, slot(3, stopped, skipped=5, jumps=1)),
                                   (4, slot(4, stopped + SLOT_NS, jumps=1, work=mt.OVER)),
                                   (5, slot(5, stopped + 2 * SLOT_NS, jumps=1, woke=200_000,
                                            flags=mt.SLOT_OUTPUT | mt.SLOT_TU))], 6))
    assert marks(events) == [(1, "2 slots skipped"), (1, "69999 slots skipped"), (1, "gPTP time stepped"),
                             (1, "5 slots skipped"), (1, "sent late")], marks(events)
    told = [(e["args"].get("slots skipped"), e["args"].get("woke late us")) for e in events if e["ph"] == "X"]
    assert told[:3] == [(2, None), (69_999, None), (None, 1)], told
    assert len([e for e in events if e["ph"] == "C"]) == 5, "a time that was cut has no curve"


def test_listener() -> None:
    fine = (1_900_000, 7, 0, 6, mt.PDU_TV)
    passes = [(T0, 3000, [fine, (1_800_000, 7, 0, 6, mt.PDU_TV | 1)]),
              (T0 + 125_000, 3000, []),
              (T0 + 250_000, 3000, [fine] * 5 + [(-10_000, 9, 1, 0, mt.PDU_TV | mt.PDU_LATE)]),       # in the second line
              (T0 + 375_000, 3000, [(1_900_000, 9, 255, 6, mt.PDU_TV | 1), (EARLY + 1, 10, 0, mt.NOT_PLAYED, mt.PDU_TV)])]
    events = trace_of(listener_ring(passes))
    blocks = [(e["ts"], e["dur"], e["args"]["packets"]) for e in events if e["ph"] == "X"]
    assert blocks == [(0, 3, 2), (250, 3, 6), (375, 3, 2)], blocks
    assert marks(events) == [(2, "1 missing before it"), (2, "late"), (2, "sequence went back"), (2, "too early")], marks(events)
    late = next(e for e in events if e.get("name") == "late")
    assert late["args"] == {"input": 0, "sequence": 9, "time left us": -10, "samples taken": 0}, late
    left = [(e["name"][-1], e["args"]["us"]) for e in events if e["ph"] == "C"]
    assert left == [("0", 1900), ("1", 1800), ("0", -10), ("1", 1900), ("0", 5000.001)], left


def test_listener_plays() -> None:
    passes = [(T0, 3000, [(-40_000, 7, 0, 3, mt.PDU_TV | mt.PDU_HELD_LATE | mt.PDU_SHORT)], mt.PASS_TICK | mt.PASS_READS)]
    events = trace_of(listener_ring(passes))
    assert marks(events) == [(2, "late by its stamp, played"), (2, "played in part")], marks(events)
    assert [e["args"]["all of one read"] for e in events if e["ph"] == "X"] == [False]


def test_copies() -> None:
    def of(number: int) -> tuple:
        return number, slot(number, T0 + number * SLOT_NS)
    # copied at 20 records: 4 to 19 are there, 4 and 5 may be torn, and 20 and 21 came after the head was read
    first = talker_ring([of(k) for k in range(6, 22)], 20)
    second = talker_ring([of(k) for k in range(12, 28)], 28)
    _, records = mt.records_of(first)
    assert list(records) == list(range(8, 20)), list(records)
    events = trace_of(first, second)
    assert len([e for e in events if e["ph"] == "X"]) == 20 and not marks(events), marks(events)


def places(record: str, layout: struct.Struct, fields: tuple) -> dict:
    """Where media-trace.py reads each field."""
    found, at = {}, 0
    for field, code in zip(fields, layout.format.lstrip("<"), strict=True):
        found[f"{record}, {field}"] = at
        at += struct.calcsize("<" + code)
    return found


def test_layout() -> None:
    here = (places("struct mtm_slot", mt.SLOT, mt.Slot._fields) | places("struct mtm_pass", mt.PASS, mt.Pass._fields[:-1])
            | places("struct mtm_pdu", mt.PDU, mt.Pdu._fields)
            | {"struct mtm_pass, pdu": mt.PASS.size, "struct mtm_slots, slot": mt.RING_HEAD.size,
               "struct mtm_slots, is.magic": 8, "struct mtm_slots, is.records": 12, "struct mtm_passes, first": mt.RING_HEAD.size,
               "struct mtm_passes, more": mt.RING_HEAD.size + 65536 * mt.LINE,
               "struct media_tm, lead_ns": struct.calcsize("<4s7I2q"), "struct media_tm, early_ns": mt.BLOCK_HEAD.size - 8})
    flags = {name: getattr(mt, name[4:]) for name in ("MTM_SLOT_OUTPUT", "MTM_SLOT_TU", "MTM_PASS_TICK", "MTM_PASS_READS",
                                                      "MTM_PDU_INPUT", "MTM_PDU_TV", "MTM_PDU_SHORT", "MTM_PDU_HELD_LATE",
                                                      "MTM_PDU_LATE", "MTM_FIRST_PDUS", "MTM_PDUS", "MTM_PASSES_MAGIC",
                                                      "MTM_SLOTS_MAGIC")}
    asks = [f"offsetof({place})" for place in here] + list(flags)
    source = '#include <stdio.h>\n#include "media_tm.h"\n#include "media_tm_thread.h"\nint main(void)\n{\n' + "".join(
        f'\tprintf("%zu\\n", (size_t)({ask}));\n' for ask in asks) + "}\n"
    with tempfile.TemporaryDirectory() as d:
        Path(d, "layout.c").write_text(source)
        subprocess.run([os.environ.get("HOSTCC", "cc"), "-std=gnu11", "-I", HERE.parents[2] / "milan-linux/src", "-o",
                        f"{d}/layout", f"{d}/layout.c"], check=True)
        said = subprocess.run([f"{d}/layout"], check=True, capture_output=True, text=True).stdout.split()
    wrong = [f"{ask}: {c} in C, {py} here" for ask, c, py in zip(asks, said, [*here.values(), *flags.values()], strict=True)
             if int(c) != py]
    assert not wrong, wrong


# In place of ssh: the board's two folders are the test's, and it does not wait
SSH = """#!/bin/sh
shift
exec sh -c "$(printf '%s' "$*" | sed "s|/dev/shm/|$BOARD_SHM/|g; s|/run/media-trace.X|$BOARD_RUN/media-trace.X|; s|sleep 5|:|")"
"""


def test_record() -> None:
    with tempfile.TemporaryDirectory() as d:
        shm, run, tools, out = (Path(d, name) for name in ("shm", "run", "bin", "out.json"))
        for folder in (shm, run, tools):
            folder.mkdir()
        (tools / "ssh").write_text(SSH)
        (tools / "ssh").chmod(0o755)
        env = os.environ | {"PATH": f"{tools}:{os.environ['PATH']}", "BOARD_SHM": str(shm), "BOARD_RUN": str(run)}

        def record(*args) -> int:
            done = subprocess.run(["sh", HERE / "record.sh", "board", out, *args], env=env, capture_output=True, text=True)
            assert not list(run.iterdir()), f"left on the board: {list(run.iterdir())}"
            return done.returncode

        assert record() == 1, "a board that records nothing"
        (shm / "milan-media-tm").write_bytes(BLOCK)
        (shm / "milan-media-tm-talker").write_bytes(talker_ring([(k, slot(k, T0 + k * SLOT_NS)) for k in range(9)], 9))
        assert record() == 1 and not out.exists(), "a ring that is not there"
        (shm / "milan-media-tm-listener").write_bytes(listener_ring([(T0, 3000, [(1_900_000, 7, 0, 6, mt.PDU_TV)])]))
        for copies in ((), ("1",), ("9",)):
            assert record(*copies) == 0
            blocks = [e["tid"] for e in json.loads(out.read_text())["traceEvents"] if e["ph"] == "X"]
            assert sorted(blocks) == [mt.TALKER] * 9 + [mt.LISTENER], blocks
        assert record("0") == record("10") == record("x") == 2, "the copies"


def test_no_identity() -> None:
    events = trace_of(talker_ring([(0, slot(0, T0))], 1))
    assert str(T0)[:6] not in json.dumps(events)


for name, test in list(globals().items()):
    if name.startswith("test_"):
        test()
        print(f"[PASS] {name}")
