#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""media_tm.py - milan-mediad's telemetry block (src/media_tm.h) against its counters and the wire.

run-netns-media-tm.sh stopped milan-mediad a few ms at a time while it streamed, and then ended it. The block
it left must agree with its own counters: every slot sent has its wake or the slots skipped before it. None of that
needs a host that wakes threads in time. A talker's fault names its slot by the presentation time, without the
output's offset: with it, the PDU of that time is on the wire, and the PDUs missing before it are the slots it says
were skipped.

run-netns-media-tm-listener.sh stops a listener, and the talker it hears. Each fault of a PDU is on the wire by its
sequence number and time, and the sequence numbers it says are missing are missing there.

A busy host makes faults of its own, which push others out of the last four. `watch` therefore keeps every fault of
one side that the block showed, one a line, and they are looked for in those.

usage: media_tm.py watch talker|listener BLOCK FAULTS (until it is killed, or the block is gone)
       media_tm.py talker BLOCK_AT_THE_END BLOCK_WHILE_IT_RAN MILAN_DP_KEYS PCAP LOG FAULTS
       media_tm.py listener BLOCK_AT_THE_END MILAN_DP_KEYS PCAP LOG EARLY_NS FAULTS
"""

import collections
import json
import re
import struct
import sys
import time

HEAD = struct.Struct("<4s7I2q5q")
LOOPS = struct.Struct("<3q4Q3q4Q")
STAT = struct.Struct("<q3Q")
WINDOW = struct.Struct("<3q3I4x")
Window = collections.namedtuple("Window", "min max sum samples covered_us left_out")
INPUT = struct.Struct("<8Q")
SIDE = struct.Struct("<9Q")
FAULT = struct.Struct("<7qIiH5Bx")
SOURCES = ("slack", "wake", "fifo", "work", "in0", "in1", "in2", "in3", "delay", "drain", "listener_work", "clock")
KINDS = ("late_send", "skipped", "send_error", "missing", "back", "late", "early")
LATE_SEND, SKIPPED, SEND_ERROR, MISSING = (1 << KINDS.index(k) for k in ("late_send", "skipped", "send_error", "missing"))
HAVE_PDU, HAVE_STAMP, HAVE_WAKE = 0x001, 0x002, 0x008
KEPT = 4
REPORT_SLOTS = 800              # in one report, a tick of the main thread; one of a stopped milan-mediad holds more
REPORT_US = 100_000
OWN_REPORT_SLOTS = 400          # milan-mediad's own counters are of its last 50 ms
PTO_NS = 300_000                # an output's presentation time offset in run-netns-media-tm.sh
SLOT_NS = 125_000
ONE_FRAME_NS = 20_833            # the default guard
SLOTS_PER_S = 10**9 // SLOT_NS
LOG_LINES, LOG_SPAN_S = 8, 10   # media_tm.c's limit on the faults' lines
WATCH_S = 0.02                  # milan-mediad publishes the block every 100 ms
AAF, CRF = 0x02, 0x04

failures = 0


def check(what: str, ok: bool, detail: str) -> None:
    global failures
    failures += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {what}: {detail}")


def fault(blob: bytes, at: int) -> dict:
    names = ("taken", "gptp", "presentation", "slack", "wake", "delay", "deficit", "missed", "written", "have", "kinds",
             "index", "seq", "last_seq", "tests")
    return dict(zip(names, FAULT.unpack_from(blob, at)))


def side(blob: bytes, at: int) -> dict:
    """One side's faults: its counts by kind, and the records kept, the first ones and then the last ones."""
    counts = SIDE.unpack_from(blob, at)
    s = dict(zip(KINDS, counts), found=counts[7], unseen=counts[8], faults=[])
    at += SIDE.size
    for k in range(min(s["found"], 2 * KEPT)):
        s["faults"].append(fault(blob, at + k * FAULT.size))
    return s


def block(path: str) -> dict:
    """The block, its size checked against what is read here."""
    blob = open(path, "rb").read()
    head = HEAD.unpack_from(blob)
    b = {"magic": head[0], "version": head[1], "seq": head[2], "size": head[4], "loops": head[5], "talks": head[6],
         "n_inputs": head[7], "lead": head[10], "fixed_delay": head[11], "late": head[12], "guard": head[13], "early": head[14],
         "stats": {}}
    at = HEAD.size + LOOPS.size
    for source in SOURCES:
        end, samples, left_out, lost = STAT.unpack_from(blob, at)
        windows = [Window._make(WINDOW.unpack_from(blob, at + STAT.size + k * WINDOW.size)) for k in range(2)]
        b["stats"][source] = {"end": end, "samples": samples, "left_out": left_out, "lost": lost, "windows": windows}
        at += STAT.size + 2 * WINDOW.size
    b["inputs"] = [INPUT.unpack_from(blob, at + i * INPUT.size) for i in range(4)]
    at += 4 * INPUT.size
    side_size = SIDE.size + 2 * KEPT * FAULT.size
    b["talker"], b["listener"] = side(blob, at), side(blob, at + side_size)
    b["read"] = at + 2 * side_size
    return b


def wire(path: str) -> dict:
    """Each stream's PDUs in order: {stream ID: [(sequence number, 32-bit stamp), ...]}, None the stamp of a CRF PDU."""
    d, at, streams = open(path, "rb").read(), 24, {}
    while at + 16 <= len(d):
        cap = struct.unpack_from("<I", d, at + 8)[0]
        frame = d[at + 16: at + 16 + cap]
        at += 16 + cap
        pdu = frame[18:] if frame[12:14] == b"\x81\x00" else frame[14:]
        if len(pdu) < 28 or pdu[0] not in (AAF, CRF):
            continue
        # a CRF PDU's time stamps are 64 bits long, after its header (IEEE 1722-2016 10.4)
        stamp = struct.unpack_from(">I", pdu, 12)[0] if pdu[0] == AAF else struct.unpack_from(">Q", pdu, 20)[0] & 0xFFFFFFFF
        streams.setdefault(struct.unpack_from(">Q", pdu, 4)[0], []).append((pdu[2], stamp))
    return streams


def missing_before(pdus: list, at: int) -> int:
    """How many PDUs are missing before pdus[at], one a slot: by the stamps, as a stop of over 32 ms is more than the
    sequence numbers count. -1 if these say otherwise."""
    missing = ((pdus[at][1] - pdus[at - 1][1]) % (1 << 32)) // SLOT_NS - 1
    return missing if (pdus[at][0] - pdus[at - 1][0] - 1) % 256 == missing % 256 else -1


def places(f: dict, pdus: list) -> list:
    """Where the fault's PDU is in its stream on the wire: a talker's by its time, a listener's by its sequence number too."""
    if f["have"] & HAVE_PDU:
        return [k for k, p in enumerate(pdus) if p == (f["seq"], f["presentation"] % (1 << 32))]
    return [k for k, p in enumerate(pdus) if p[1] == (f["presentation"] + PTO_NS) % (1 << 32)]


def check_on_the_wire(faults: list, pdus: list) -> None:
    found = sum(len(places(f, pdus)) == 1 for f in faults)
    check("each fault's PDU is on the wire, once", len(faults) >= KEPT and found == len(faults), f"{found} of {len(faults)}")


def check_gaps(faults: list, gap_kind: int, pdus: list, wraps: int) -> None:
    """The faults of gap_kind have their `missed` missing before them on the wire, and there is one. A count that goes
    round at `wraps` says no more than the rest: a busy host makes a stop longer than a sequence number counts."""
    gaps = []
    for f in faults:
        at = places(f, pdus)
        if f["kinds"] & gap_kind and len(at) == 1 and at[0] > 0:
            gaps.append((f["missed"], missing_before(pdus, at[0])))
    check("the PDUs missing before it are missing there", bool(gaps) and all(said == is_ % wraps for said, is_ in gaps),
          f"(recorded, on the wire): {gaps}, of {len(faults)} faults")


def watch(which: str, path: str, out: str) -> None:
    """Each fault of one side the block shows, once. A copy counts when the block did not change while it was made."""
    seen = set()
    with open(out, "w") as lines:
        while True:
            try:
                before, b, after = open(path, "rb").read(), block(path), open(path, "rb").read()
            except (OSError, struct.error):
                return
            if before == after and b["seq"] % 2 == 0:
                for f in b[which]["faults"]:
                    if (key := tuple(f.values())) not in seen:
                        seen.add(key)
                        print(json.dumps(f), file=lines, flush=True)
            time.sleep(WATCH_S)


def shown(path: str) -> list:
    return [json.loads(line) for line in open(path)]


def stream_of(keys: dict, key: str) -> int:
    """The stream ID in `source0=stream_id:... dest_mac:...`, or a sink's."""
    return int(re.search(r"stream_id:([0-9a-f]+)", keys[key])[1], 16)


def all_there(samples: int, n: int) -> bool:
    """One for each of the n, but for the first, and more by those since milan-mediad's own last report."""
    return -2 * OWN_REPORT_SLOTS < n - samples <= 1


def layout(b: dict) -> None:
    check("the layout", b["magic"] == b"MTM1" and b["version"] == 1 and b["size"] == b["read"] and b["seq"] % 2 == 0,
          f"{b['size']} bytes, version {b['version']}")


def keys_of(path: str) -> dict:
    return dict(line.strip().split("=", 1) for line in open(path) if "=" in line)


def grade_talker(at_end: str, while_it_ran: str, keys_path: str, pcap: str, log_path: str, shown_path: str) -> None:
    end, live, keys, log = block(at_end), block(while_it_ran), keys_of(keys_path), open(log_path).read()
    faults, wake, slots = end["talker"], end["stats"]["wake"], int(keys["talker_frames_tx"])
    layout(end)
    told = wake["samples"] + faults["skipped"]
    check("every slot sent has its wake, or slots skipped before it", all_there(told, slots) and wake["left_out"] == 0,
          f"{wake['samples']} and {faults['skipped']}, {wake['left_out']} reports left out, of {slots} PDUs of output 0")
    # a stream has one PDU a slot; the recording may have lost some, the block none, up to the last slot of the run
    pdus = wire(pcap).get(stream_of(keys, "source0"), [])
    check("up to the last slot", 0 < len(pdus) <= told + 1, f"{len(pdus)} PDUs of output 0 recorded")
    check("no record lost", all(s["lost"] == 0 for s in end["stats"].values()), str({k: s["lost"] for k, s in end["stats"].items()}))
    check("every send error counted", (faults["send_error"] > 0) == (int(keys["talker_send_errors"]) > 0),
          f"{faults['send_error']}, milan-mediad's own {keys['talker_send_errors']}")
    check("the skips", 3 <= faults["skipped"] <= int(keys["talker_skipped"]) + REPORT_SLOTS,
          f"{faults['skipped']} wakes skipped slots, {keys['talker_skipped']} slots")
    check("a record of each fault", max(faults["skipped"], faults["late_send"]) <= faults["found"] <=
          faults["skipped"] + faults["late_send"] + faults["send_error"], f"{faults['found']}")
    # a tick covers its own time at most, and the slots before and after it may be of the next one
    one, five = live["stats"]["wake"]["windows"]
    check("the windows while it ran", 800_000 <= one.covered_us < five.covered_us >= 4_500_000 and 0 < one.samples < five.samples,
          f"1 s: {one.covered_us} us; 5 s: {five.covered_us} us, {five.samples} slots, latest wake {five.max / 1e6:.1f} ms")
    level = live["stats"]["fifo"]["windows"][1]
    check("the FIFO's window", level.samples > 0 and level.min <= level.sum / max(level.samples, 1) <= level.max,
          f"{level.min} to {level.max} frames, {level.sum / max(level.samples, 1):.1f} on average")
    check("no loop here: no work, no slack, no error of a clock of its own", end["loops"] == 0 and
          all(end["stats"][k]["samples"] == 0 for k in ("work", "slack", "clock")), "none")
    seen = [f for f in shown(shown_path) if not f["kinds"] & SEND_ERROR]
    check_on_the_wire(seen, pdus)
    check_gaps(seen, SKIPPED, pdus, 1 << 32)
    check("a count of skipped slots or a wake, never both", all(bool(f["missed"]) != bool(f["have"] & HAVE_WAKE) for f in seen),
          f"{sum(bool(f['missed']) for f in seen)} with a count, of {len(seen)}")
    # each span of 10 s from a first fault: its lines, then how many more there were
    lines = [len(re.findall(r"^talker: (?:late|skipped|a PDU)", part, re.M)) for part in log.split(" more faults, not logged")]
    seconds = (slots + int(keys["talker_skipped"])) / SLOTS_PER_S
    check("the first faults are in the log, 8 in 10 s at most", 0 < max(lines) <= LOG_LINES and
          len(lines) <= 2 + seconds / LOG_SPAN_S, f"{lines} lines in {seconds:.1f} s")


def grade_listener(at_end: str, keys_path: str, pcap: str, log_path: str, early: str, shown_path: str) -> None:
    b, keys, log = block(at_end), keys_of(keys_path), open(log_path).read()
    layout(b)
    check("a listener alone", b["talks"] == 0 and b["n_inputs"] > 0 and b["stats"]["wake"]["samples"] == 0,
          f"{b['n_inputs']} inputs, no talker")
    lead = re.search(r"plays PDUs that arrive (\d+) ns or more before", log)
    check("the guard and the early limit are this run's", lead is not None and b["guard"] == int(lead[1]) > ONE_FRAME_NS and
          b["early"] == int(early), f"{b['guard']} ns and {b['early']} ns, milan-mediad's own {lead and lead[1]} ns")
    faults, counts, slack = b["listener"], b["inputs"][0], b["stats"]["in0"]
    received, unseen = int(keys["listener_frames_rx"]), faults["unseen"]
    # one read can find more PDUs than a record has places: after a stop, and as often as the host keeps the thread waiting
    check("every PDU received has its slack, or is counted as unseen", all_there(slack["samples"] + unseen, received) and
          slack["samples"] > 0, f"{slack['samples']}, and {unseen} unseen, of {received} PDUs")
    check("none for an input that is not bound", all(b["stats"][f"in{i}"]["samples"] == 0 for i in (1, 2, 3)), "inputs 1 to 3")
    late, own = faults["late"], int(keys["listener_late_timestamp"])
    check("every late PDU counted, by the delay as unknown: the packet socket has no tick",
          late > 0 and late == sum(counts[2:5]) == counts[4] and late - 2 * OWN_REPORT_SLOTS < own <= late + unseen,
          f"{late}, milan-mediad's own {own}")
    check("and by at least one test", sum(counts[5:8]) >= late, f"held {counts[5]}, idle {counts[6]}, short write {counts[7]}")
    check("the losses", faults["missing"] >= 1 and counts[0] >= faults["missing"], f"{counts[0]} PDUs at {faults['missing']} places")
    pdus, seen = wire(pcap).get(stream_of(keys, "sink0"), []), shown(shown_path)
    check_on_the_wire(seen, pdus)
    check_gaps(seen, MISSING, pdus, 256)
    check("the first faults are in the log", "\nlistener: " in log, f"{log.count(chr(10) + 'listener: ')} lines")


def main() -> int:
    mode = {"talker": grade_talker, "listener": grade_listener, "watch": watch}[sys.argv[1]]
    mode(*sys.argv[2:])
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
