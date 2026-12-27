#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""test-media-trace.py - media-trace.py on recordings made here: every block, curve and mark at its time, both lanes on one
clock also where gPTP time steps, and no file that is cut or changed. The C compiler (HOSTCC, or cc) says where the fields
of the records lie: a change of them in milan-linux/src that media-trace.py does not know fails here. record.sh gets a
board that is this computer."""
import importlib.util
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("media_trace", HERE / "media-trace.py")
mt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mt)

SLOT_NS = mt.SLOT_NS
LEAD, LATE, EARLY = 125_000, 50_000, 5_000_000
T0 = 1_700_000_000_000_000_000                  # so late a time that a JSON number of us would lose the ns
RAW0 = 5_000_000_000_000                        # the raw clock then
BOOT = b"01234567-89ab-cdef-0123-456789abcdef"
FINE = (1_900_000, 7, 0, 6, mt.PDU_TV)


def slot(number: int, t: int, **is_) -> bytes:
    f = dict(woke=1000, work=20_000, level=144, pad=0, pdus=2, sent=2, jumps=0, flags=mt.SLOT_LOOPS | mt.SLOT_OUTPUT, skipped=0) | is_
    skipped = f.pop("skipped")
    return mt.SLOT.pack(t, *f.values(), number % 2**32, skipped)


def a_pass(number: int, now: int, mono: int, pdus: list = (FINE,), drained: int = 3000, jumps: int = 0) -> bytes:
    words = [mt.PDU.pack(*p) for p in pdus][:mt.PDUS]
    places = mt.PDUS if len(pdus) > mt.FIRST_PDUS else mt.FIRST_PDUS
    head = mt.PASS.pack(now, mono, 2000, drained, number % 2**32, len(pdus), jumps, mt.PASS_TICK)
    return head + b"".join(words + [bytes(mt.PDU.size)] * (places - len(words)))


def number_of(record: bytes) -> int:
    return mt.PASS.unpack_from(record)[4] if len(record) != mt.SLOT.size else mt.SLOT.unpack(record)[9]


def recording(slots: list = (), passes: list = (), **is_) -> bytes:
    f = dict(number=42, gptp_is=1, pad=0, uptime=500 * 10**9, gptp=T0, wall=0, causes=(0, 3, 0, 0, 0), not_saved=7, gone=0, boot=BOOT) | is_
    parts = b""
    for ring, records in enumerate((slots, passes)):
        if records:
            blob = b"".join(records)
            crc = zlib.crc32(mt.PART.pack(ring, len(blob), 0, 0) + blob)
            parts += mt.PART.pack(ring, len(blob), crc, 0) + blob
    causes, not_saved, gone, boot = (f.pop(name) for name in ("causes", "not_saved", "gone", "boot"))
    ends = [(numbers[0], numbers[0] + len(numbers)) if (numbers := [number_of(r) for r in records]) else (0, 0)
            for records in (slots, passes)]
    head = [b"MTF1", 1, 0, mt.HEAD.size, mt.HEAD.size + len(parts), mt.SLOT.size, mt.LINE, mt.PDU.size, mt.FIRST_PDUS, *f.values(),
            LEAD, 125_000, LATE, 83_333, EARLY, *causes, not_saved, *ends[0], gone, *ends[1], 0, boot, b"4.1.0"]
    head[2] = zlib.crc32(mt.HEAD.pack(*head))
    return mt.HEAD.pack(*head) + parts


def trace_of(slots: list = (), passes: list = ()) -> list:
    with tempfile.TemporaryDirectory() as d:
        Path(d, "in.mtf").write_bytes(recording(slots, passes))
        sys.argv = ["media-trace.py", f"{d}/in.mtf", f"{d}/out.json"]
        mt.main()
        return json.loads(Path(d, "out.json").read_text())["traceEvents"]


def marks(events: list) -> list:
    return [(e["tid"], e["name"]) for e in events if e["ph"] == "i"]


def blocks(events: list, tid: int) -> list:
    return [e for e in events if e["ph"] == "X" and e["tid"] == tid]


def test_talker() -> None:
    at = [T0 + k * SLOT_NS for k in range(9)]
    events = trace_of([slot(0, at[0]), slot(1, at[1]),
                       slot(2, at[5], skipped=3, woke=25_000),          # slots 2 to 4 are not sent
                       slot(3, at[6], woke=160_001),                    # 55 us after its time
                       slot(4, at[7], sent=1),
                       slot(5, at[8], skipped=3, flags=mt.SLOT_LOOPS)])  # no output: nothing lost
    made = blocks(events, mt.TALKER)
    assert [b["ts"] for b in made[:4]] == [0, 125, 125 * 5 + 24, 125 * 6 + 159.001], made
    assert {b["dur"] for b in made} == {20}
    left = [e["args"]["us"] for e in events if e["ph"] == "C"]
    assert left[:4] == [104, 104, 80, -55.001], left
    assert marks(events) == [(1, "3 slots skipped"), (1, "sent late"), (1, "1 not taken by the interface")], marks(events)
    told = [(b["args"].get("slots skipped"), b["args"].get("woke late us")) for b in made]
    assert told[1:3] == [(None, 1), (3, None)], told


def test_not_measured() -> None:
    """A send whose end nobody measured has no time left, and is not told late."""
    for is_ in (dict(flags=mt.SLOT_OUTPUT, work=0, woke=200_000), dict(sent=0, pdus=0), dict(work=mt.OVER)):
        events = trace_of([slot(0, T0, **is_)])
        assert not [e for e in events if e["ph"] == "C"] and not marks(events), is_
    refused_sends = [(e["name"], e["args"]) for e in trace_of([slot(0, T0, sent=0, work=0)]) if e["ph"] == "i"]
    assert refused_sends == [("2 not taken by the interface", {})], refused_sends


def test_listener() -> None:
    seen = [[FINE, (1_800_000, 7, 0, 6, mt.PDU_TV | 1)], [],
            [FINE] * 5 + [(-10_000, 9, 1, 0, mt.PDU_TV | mt.PDU_LATE)],         # in the second line
            [(1_900_000, 9, 255, 6, mt.PDU_TV | 1), (EARLY + 1, 10, 0, mt.NOT_PLAYED, mt.PDU_TV)],
            [FINE] * 13]
    events = trace_of(passes=[a_pass(k, T0 + k * SLOT_NS, RAW0 + k * SLOT_NS, pdus) for k, pdus in enumerate(seen)])
    made = [(e["ts"], e["dur"], e["args"]["packets"]) for e in blocks(events, mt.LISTENER)]
    assert made == [(0, 3, 2), (250, 3, 6), (375, 3, 2), (500, 3, 13)], made
    assert marks(events) == [(2, "1 missing before it"), (2, "late"), (2, "sequence went back"), (2, "too early"),
                             (2, "1 packets more, not recorded")], marks(events)
    late = next(e for e in events if e["name"] == "late")
    assert late["args"] == {"input": 0, "sequence": 9, "time left us": -10, "samples played": 0}, late
    left = [(e["name"][-1], e["args"]["us"]) for e in events if e["ph"] == "C"]
    assert left == [("0", 1900), ("1", 1800), ("0", -10), ("1", 1900), ("0", 1900)], left


def test_listener_says() -> None:
    def said(flags: int, written: int, gap: int = 0) -> list:
        events = trace_of(passes=[a_pass(0, T0, RAW0, [(-40_000, 7, gap, written, flags)])])
        return [(e["name"], e["args"]) for e in events if e["ph"] == "i"]

    of = {"input": 0, "sequence": 7}
    assert said(mt.PDU_TV | mt.PDU_SHORT, 0) == [("not all of it played", of | {"time left us": -40, "samples played": 0})]
    assert said(mt.PDU_TV | mt.PDU_LATE, -1) == [("late", of | {"time left us": -40, "samples played": "none: the playout was idle"})]
    assert said(0, 6, gap=1) == [("1 missing before it", of | {"samples played": 6})], "without a stamp there is no time left"
    unsure = trace_of(passes=[a_pass(0, T0, RAW0, [(-40_000, 7, 0, 6, mt.PDU_TV | mt.PDU_TU)])])
    assert not [e for e in unsure if e["ph"] == "C"], "an uncertain stamp makes no curve"


def both(steps: dict, jumps: bool) -> list:
    """20 slots, and passes 10 us after their wakes. steps: what gPTP time moves by before pass k; jumps: it was counted."""
    slots, passes, moved, changed = [], [], 0, 0
    for k in range(20):
        moved, changed = moved + steps.get(k, 0), changed + (jumps and k in steps)
        now = T0 + k * SLOT_NS + moved
        slots.append(slot(k, now + LEAD, woke=0, jumps=changed))
        passes.append(a_pass(k, now + 10_000, RAW0 + k * SLOT_NS + 10_000, drained=0, jumps=changed))
    return trace_of(slots, passes)


def test_one_clock() -> None:
    """Both lanes keep their real order and distance, whatever gPTP time does."""
    for steps in ({}, {7: -2_000_000}, {7: 3_000_000}, {7: -2_000_000, 12: 1_000_000}):
        for jumps in (False, True):
            events = both(steps, jumps)
            talker, listener = ([b["ts"] for b in blocks(events, tid)] for tid in (mt.TALKER, mt.LISTENER))
            assert talker == [k * 125 for k in range(20)], (steps, talker)
            assert listener == [k * 125 + 10 for k in range(20)], (steps, listener)
            assert marks(events) == [(tid, "clock changed") for tid in (1, 2) for _ in steps], (steps, marks(events))
            curves = {e["name"] for e in events if e["ph"] == "C"}
            assert len(curves) == 2 * (len(steps) + 1), curves


def test_clock_set_between() -> None:
    """The slot's count says which clock its time is of. Set back by a slot, a time fits the clock of before as well."""
    at = [T0 + k * SLOT_NS for k in range(8)]
    for back in (SLOT_NS, 3 * SLOT_NS):
        slots = [slot(k, t + LEAD - (back if k >= 5 else 0), woke=0, jumps=int(k >= 5)) for k, t in enumerate(at)]
        passes = [a_pass(k, t - (back if k >= 5 else 0) + 10_000, RAW0 + k * SLOT_NS + 10_000, jumps=int(k >= 5)) for k, t in enumerate(at)]
        events = trace_of(slots, passes)
        assert [b["ts"] for b in blocks(events, mt.TALKER)] == [k * 125 for k in range(8)], blocks(events, mt.TALKER)
        assert [m for m in marks(events) if m[0] == mt.TALKER] == [(mt.TALKER, "clock changed")], marks(events)


def test_clock_not_known() -> None:
    """No pass has the count of the last two slots: they come after the others, and say that their time is uncertain."""
    slots = [slot(k, T0 + k * SLOT_NS + LEAD - (900_000 if k > 1 else 0), woke=0, jumps=int(k > 1)) for k in range(4)]
    made = blocks(trace_of(slots, [a_pass(0, T0, RAW0), a_pass(1, T0 + SLOT_NS, RAW0 + SLOT_NS)]), mt.TALKER)
    assert [(b["ts"], b["args"].get("its time is uncertain")) for b in made] == [(3, None), (128, None), (253, True), (378, True)], made


def test_clock_set_in_a_read() -> None:
    """The time before the read is of one clock, the read's of another: what lies between is no duration."""
    for step, drained in ((2_000_000, 2_003_000), (-2_000_000, -1_997_000)):
        made = blocks(trace_of(passes=[a_pass(0, T0, RAW0), a_pass(1, T0 + SLOT_NS + step, RAW0 + SLOT_NS, drained=drained, jumps=1)]),
                      mt.LISTENER)
        told = [(b["ts"], b["dur"], b["args"].get("its time is uncertain")) for b in made]
        assert told == [(0, 3, None), (128, 0, True)], told


def test_talker_alone() -> None:
    events = trace_of([slot(0, T0), slot(1, T0 + SLOT_NS), slot(2, T0 - 10 * SLOT_NS, jumps=1), slot(3, T0 - 9 * SLOT_NS, jumps=1)])
    at = [b["ts"] for b in blocks(events, mt.TALKER)]
    assert at == sorted(at) and marks(events) == [(1, "clock changed")], (at, marks(events))
    assert all(b["args"].get("its time is uncertain") for b in blocks(events, mt.TALKER)), "gPTP time alone does not tell"


def test_wrap() -> None:
    first = 2**32 - 2
    r = mt.Recording(recording([slot(first + k, T0 + k * SLOT_NS) for k in range(4)],
                               [a_pass(first + k, T0 + k * SLOT_NS, RAW0 + k * SLOT_NS) for k in range(4)]))
    assert list(r.slots) == list(r.passes) == [first + k for k in range(4)], (list(r.slots), list(r.passes))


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
            | {"struct mtm_pass, pdu": mt.PASS.size, "struct save_head, size": 16, "struct save_head, number": 40,
               "struct save_head, gptp_is": 48, "struct save_head, uptime_ns": 56, "struct save_head, wall_ns": 72,
               "struct save_head, lead_ns": 80, "struct save_head, early_ns": 112, "struct save_head, cause": 120,
               "struct save_head, not_saved": 160, "struct save_head, ring": 168, "struct save_head, boot_id": 216,
               "struct save_ring, last": 8, "struct save_ring, gone": 16, "struct save_part, crc": 8})
    values = {name: getattr(mt, name[4:]) for name in ("MTM_SLOT_LOOPS", "MTM_SLOT_OUTPUT", "MTM_PASS_TICK", "MTM_PASS_READS",
                                                       "MTM_PDU_INPUT", "MTM_PDU_TV", "MTM_PDU_TU", "MTM_PDU_SHORT", "MTM_PDU_LATE",
                                                       "MTM_FIRST_PDUS", "MTM_PDUS")}
    values |= {"sizeof(struct save_head)": mt.HEAD.size, "sizeof(struct save_part)": mt.PART.size, "SAVE_FORMAT": 1,
               "SAVE_CAUSES": len(mt.CAUSES), "SAVE_GPTP_UNLOCKED": 0, "SAVE_GPTP_LOCKED": 1, "SAVE_GPTP_GRANDMASTER": 2,
               "SAVE_GPTP_UNKNOWN": 3}
    asks = [f"offsetof({place})" for place in here] + list(values)
    source = '#include <stdio.h>\n#include "tm_save.h"\nint main(void)\n{\n' + "".join(
        f'\tprintf("%zu\\n", (size_t)({ask}));\n' for ask in asks) + "}\n"
    with tempfile.TemporaryDirectory() as d:
        Path(d, "layout.c").write_text(source)
        subprocess.run([os.environ.get("HOSTCC", "cc"), "-std=gnu11", "-I", HERE.parents[2] / "milan-linux/src", "-o",
                        f"{d}/layout", f"{d}/layout.c"], check=True)
        said = subprocess.run([f"{d}/layout"], check=True, capture_output=True, text=True).stdout.split()
    wrong = [f"{ask}: {c} in C, {py} here" for ask, c, py in zip(asks, said, [*here.values(), *values.values()], strict=True)
             if int(c) != py]
    assert not wrong, wrong


def test_note() -> None:
    r = mt.Recording(recording([slot(0, T0)], [a_pass(0, T0, RAW0)]))
    assert r.note(None) == "fault 42: date unknown; a packet missing, out of order, late or early, 3; gPTP locked; " \
                           "7 faults before it have no trace", r.note(None)
    alone = mt.Recording(recording([slot(0, T0)], number=0, causes=(0,) * 5, not_saved=0, gone=5, gptp_is=2)).note(None)
    assert alone == "by hand: date unknown; gPTP from this board; no recording of the listener; 5 records written over", alone
    assert [mt.Recording(recording(gptp_is=n)).gptp_is for n in range(5)] == ["not locked", "locked", "from this board", "not known", "not known"]
    assert r.date([BOOT.decode(), "560", "1800000060"]) == "2027-01-15 08:00:00 UTC"
    assert r.date(["another", "560", "1800000060"]) == "date unknown"
    assert mt.Recording(recording(wall=1_800_000_000 * 10**9)).date(["another", "560", "1"]) == "2027-01-15 08:00:00 UTC"


def refused(blob: bytes) -> str:
    try:
        mt.Recording(blob)
    except SystemExit as why:
        return str(why)
    return ""


def test_damaged() -> None:
    whole = recording([slot(0, T0), slot(1, T0 + SLOT_NS)], [a_pass(0, T0, RAW0, [FINE] * 5)])
    assert not refused(whole)
    for at in range(len(whole)):
        assert refused(whole[:at]) and refused(whole[:at] + bytes([whole[at] ^ 1]) + whole[at + 1:]), f"taken, wrong at byte {at}"
    for wrong in ([1, 0], [0, 0]):
        assert refused(recording([slot(k, T0) for k in wrong])), "out of order"
    mine, foreign = recording([slot(2048 + k, T0) for k in range(2)]), recording([slot(k, T0) for k in range(2)])
    assert not refused(mine) and refused(mine[:mt.HEAD.size] + foreign[mt.HEAD.size:]), "a part of another recording"
    other = bytearray(whole)
    other[4] = 2
    assert "another format" in refused(bytes(other)) and "not a recording" in refused(bytes(1000))


# In place of ssh: the board's folders are the test's
SSH = """#!/bin/sh
shift
printf '%s\\n' "$*" >> "$BOARD_ROOT/asked"
case "$*" in *avb-tm-save\\ -1) [ ! -e "$BOARD_ROOT/cut" ] || { avb-tm-save -1; exit 255; } ;; esac
exec sh -c "$(printf '%s' "$*" | sed "s|/run/|$BOARD_ROOT/memory/|g; s|/data/log/|$BOARD_ROOT/data/|g; s|/etc/init.d/|$BOARD_ROOT/bin/|g")"
"""


class Board:
    """This computer in a board's place, for record.sh"""

    def __init__(self, folder: str):
        self.root = Path(folder, "board")
        for name in ("memory/avb-traces", "data/avb-traces", "bin", "tmp"):
            (self.root / name).mkdir(parents=True)
        self.program("ssh", SSH)
        self.saver_runs(False)

    def program(self, name: str, text: str) -> None:
        (self.root / "bin" / name).write_text(text)
        (self.root / "bin" / name).chmod(0o755)

    def saver_runs(self, it_does: bool) -> None:
        self.program("S98telemetry", f"#!/bin/sh\necho 'telemetry: avb-tm-save {'' if it_does else 'not '}running'\n")

    def record(self, *args) -> subprocess.CompletedProcess:
        env = os.environ | {"PATH": f"{self.root}/bin:{os.environ['PATH']}", "BOARD_ROOT": str(self.root),
                            "TMPDIR": str(self.root / "tmp")}
        done = subprocess.run(["sh", HERE / "record.sh", *args], env=env, capture_output=True, text=True)
        assert not list((self.root / "tmp").iterdir()), "something is left on the computer"
        return done


def test_record() -> None:
    with tempfile.TemporaryDirectory() as d:
        board, out = Board(d), Path(d, "out.json")
        assert board.record("board", out).returncode != 0 and not out.exists(), "a board without the program"
        (board.root / "a.mtf").write_bytes(recording([slot(0, T0)], [a_pass(0, T0, RAW0)], number=0))
        board.program("avb-tm-save", '#!/bin/sh\n[ "$*" = -1 ] && cat "$BOARD_ROOT/a.mtf"\n')
        done = board.record("board", out)
        assert done.returncode == 0 and "by hand" in done.stdout and json.loads(out.read_text()), done
        out.unlink()
        (board.root / "cut").touch()
        assert board.record("board", out).returncode != 0 and not out.exists(), "ssh failed, though the file looks whole"
        assert board.record("board").returncode == board.record("board", out, "3").returncode == 2, "how it is called"


def test_faults() -> None:
    with tempfile.TemporaryDirectory() as d:
        board, out = Board(d), Path(d, "mine")
        on_card, in_ram = board.root / "data/avb-traces", board.root / "memory/avb-traces"
        (on_card / "fault-000042-0123abcd.mtf").write_bytes(recording([slot(0, T0)]))
        (on_card / "fault-000043-0123abcd.mtf").write_bytes(recording([slot(0, T0)], number=43)[:-1])
        (in_ram / "fault-000044-0123abcd.mtf").write_bytes(recording([slot(0, T0)], number=44))
        done = board.record("--faults", "board", out)
        assert done.returncode == 1 and "fault 42: " in done.stdout and "fault 44: " in done.stdout, done
        assert "damaged" in done.stderr and "avb-tm-save does not run" in done.stderr, done
        assert sorted(p.name for p in out.iterdir()) == ["fault-000042-0123abcd.json", "fault-000042-0123abcd.mtf",
                                                         "fault-000043-0123abcd.mtf.part",
                                                         "fault-000044-0123abcd.json", "fault-000044-0123abcd.mtf"]
        (on_card / "fault-000043-0123abcd.mtf").unlink()
        (on_card / "fault-000042-89efcdab.mtf").write_bytes(recording([slot(0, T0)]))
        (board.root / "asked").unlink()
        board.saver_runs(True)
        done = board.record("--faults", "board", out)
        assert done.returncode == 0 and "does not run" not in done.stderr, done
        assert (out / "fault-000042-89efcdab.json").exists(), "the same number, of another start or board"
        assert "fault-000042-0123abcd" not in (board.root / "asked").read_text(), "a file is fetched once"


def test_one_date() -> None:
    """However long the fetch takes: the time of every file comes from one look at both clocks."""
    with tempfile.TemporaryDirectory() as d:
        board, boot = Board(d), Path("/proc/sys/kernel/random/boot_id").read_bytes().strip()
        slow = SSH.replace("shift\n", 'shift\ncase "$*" in *"nice -n 19 cat "*) sleep 1.1 ;; esac\n', 1)
        board.program("ssh", slow.replace('exec sh', 'case "$*" in *uptime*) echo 560; exit ;; esac\nexec sh', 1))
        for n in (1, 2):
            (board.root / f"data/avb-traces/fault-00000{n}-0123abcd.mtf").write_bytes(recording([slot(0, T0)], number=n, boot=boot))
        before = time.time()
        said = board.record("--faults", "board", Path(d, "mine")).stdout
        dates = {line.split(": ")[2].split(";")[0] for line in said.splitlines()}
        near = {time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(before - 60 + k)) for k in (0, 1)}
        assert len(dates) == 1 and dates <= near and said.count("fault ") == 2, said


def test_no_identity() -> None:
    said = json.dumps(trace_of([slot(123_456, T0)], [a_pass(654_321, T0, RAW0)]))
    assert not [what for what in (str(T0)[:6], str(RAW0)[:6], "123456", "654321", BOOT.decode()[:8]) if what in said], said


for name, test in list(globals().items()):
    if name.startswith("test_"):
        test()
        print(f"[PASS] {name}")
