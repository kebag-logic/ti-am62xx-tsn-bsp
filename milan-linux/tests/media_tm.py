#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""media_tm.py - milan-mediad's telemetry block (src/media_tm.h) against its counters and the wire.

run-netns-media-tm.sh stopped milan-mediad a few ms at a time while it streamed, and then ended it. The block
it left must agree with its own counters, which end at its last report, up to 50 ms before: every slot sent has
its slack, every late one is counted. Its own count of late slots also holds those that sent nothing. None of that
needs a host that wakes threads in time. Each fault it kept whose PDU was sent is found on the wire by its stream,
sequence number and 32-bit time stamp, and the PDUs missing before it are the slots it says were skipped.

run-netns-media-tm-listener.sh stops a listener, and the talker it hears. Each fault of a PDU that the listener kept
is on the wire too, and the sequence numbers it says are missing are missing there.

A busy host makes talker faults of its own, which push a skip out of the last four. `watch` therefore keeps every
talker fault that the block showed from the stops on, one a line, and the skips are looked for in those.

usage: media_tm.py watch BLOCK FAULTS (until it is killed, or the block is gone)
       media_tm.py talker BLOCK_AT_THE_END BLOCK_WHILE_IT_RAN MILAN_DP_KEYS PCAP LOG FAULTS
       media_tm.py listener BLOCK_AT_THE_END MILAN_DP_KEYS PCAP LOG STOPS_AFTER_NS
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
SIDE = struct.Struct("<10Q")
FAULT = struct.Struct("<3qQ4q2IiH5BxI")
SOURCES = ("slack", "wake", "fifo", "work", "in0", "in1", "in2", "in3", "delay", "drain", "listener_work", "clock")
KINDS = ("late_send", "skipped", "send_error", "missing", "back", "late", "early", "stopped")
LATE_SEND, SKIPPED, MISSING, STOPPED = (1 << KINDS.index(k) for k in ("late_send", "skipped", "missing", "stopped"))
HAVE_STREAM, HAVE_PDU, HAVE_STAMP, SENT = 0x001, 0x002, 0x004, 0x100
KEPT = 4
REPORT_SLOTS = 400              # in one report. milan-mediad's own counters are its last report's
REPORT_US = 50_000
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
    names = ("taken", "gptp", "presentation", "stream", "slack", "wake", "delay", "deficit", "stamp", "missed", "written",
             "have", "kinds", "index", "seq", "last_seq", "tests", "report")
    return dict(zip(names, FAULT.unpack_from(blob, at)))


def side(blob: bytes, at: int) -> dict:
    """One side's faults: its counts by kind, and the records kept, the first ones and then the last ones."""
    counts = SIDE.unpack_from(blob, at)
    s = dict(zip(KINDS, counts), not_delivered=counts[8], delivered=counts[9], faults=[])
    at += SIDE.size
    for k in range(min(s["delivered"], 2 * KEPT)):
        s["faults"].append(fault(blob, at + k * FAULT.size))
    return s


def block(path: str) -> dict:
    """The block, its size checked against what is read here."""
    blob = open(path, "rb").read()
    head = HEAD.unpack_from(blob)
    b = {"magic": head[0], "version": head[1], "seq": head[2], "size": head[4], "loops": head[5], "talks": head[6],
         "n_inputs": head[7], "lead": head[10], "fixed_delay": head[11], "late": head[12], "guard": head[13], "stop": head[14],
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


def places(f: dict, streams: dict) -> list:
    """Where the fault's PDU is in its stream on the wire."""
    return [k for k, p in enumerate(streams.get(f["stream"], [])) if p == (f["seq"], f["stamp"])]


def check_on_the_wire(faults: list, streams: dict) -> None:
    found = sum(len(places(f, streams)) == 1 for f in faults)
    check("each fault's PDU is on the wire, once", len(faults) >= KEPT and found == len(faults),
          f"{found} of {len(faults)} by stream, sequence number and stamp")


def check_gaps(faults: list, gap_kind: int, streams: dict) -> None:
    """The faults of gap_kind have their `missed` missing before them on the wire, and there is one."""
    gaps = []
    for f in faults:
        at = places(f, streams)
        if f["kinds"] & gap_kind and len(at) == 1 and at[0] > 0:
            gaps.append((f["missed"], missing_before(streams[f["stream"]], at[0])))
    check("the PDUs missing before it are missing there", bool(gaps) and all(said == is_ for said, is_ in gaps),
          f"(recorded, on the wire): {gaps}, of {len(faults)} faults")


def sent(faults: list) -> list:
    return [f for f in faults if f["have"] & HAVE_PDU and f["have"] & SENT]


def watch(path: str, out: str) -> None:
    """Each talker fault the block shows, once. A copy counts when the block did not change while it was made."""
    seen = set()
    with open(out, "w") as lines:
        while True:
            try:
                before, b, after = open(path, "rb").read(), block(path), open(path, "rb").read()
            except (OSError, struct.error):
                return
            if before == after and b["seq"] % 2 == 0:
                for f in b["talker"]["faults"]:
                    if (key := tuple(f.values())) not in seen:
                        seen.add(key)
                        print(json.dumps(f), file=lines, flush=True)
            time.sleep(WATCH_S)


def check_stamps(faults: list) -> None:
    truncated = [f for f in faults if f["have"] & HAVE_STAMP and f["presentation"] & 0xFFFFFFFF != f["stamp"]]
    check("the stamp is the presentation time's 32 bits", not truncated, f"{len(truncated)} differ")


def check_faults(b: dict, shown: list, streams: dict) -> None:
    faults = b["talker"]["faults"]
    check_on_the_wire(sent(faults), streams)
    check_gaps(sent(shown), SKIPPED, streams)
    late = [f for f in faults if f["kinds"] & LATE_SEND]
    check("a late send's slack says so", bool(late) and all(f["slack"] < -b["late"] for f in late),
          f"{len(late)} kept, slack {[f['slack'] // 1000 for f in late]} us")
    check_stamps(faults)


def all_there(stat: dict, n: int, reports_open: int = 1) -> bool:
    """The samples are n, less those of the reports left out, and more by those since milan-mediad's own last report."""
    return stat["left_out"] < 10 and -reports_open * REPORT_SLOTS < n - stat["samples"] <= REPORT_SLOTS * stat["left_out"] < n


def layout(b: dict) -> None:
    check("the layout", b["magic"] == b"MTM1" and b["version"] == 1 and b["size"] == b["read"] and b["seq"] % 2 == 0,
          f"{b['size']} bytes, version {b['version']}")


def keys_of(path: str) -> dict:
    return dict(line.strip().split("=", 1) for line in open(path) if "=" in line)


def grade_talker(at_end: str, while_it_ran: str, keys_path: str, pcap: str, log_path: str,
                 shown_path: str) -> None:
    end, live, keys, log = block(at_end), block(while_it_ran), keys_of(keys_path), open(log_path).read()
    faults = end["talker"]
    layout(end)
    slack, wake = end["stats"]["slack"], end["stats"]["wake"]
    slots = int(keys["talker_frames_tx"])
    check("every slot sent has its slack", all_there(slack, slots),
          f"{slack['samples']}, and {slack['left_out']} reports left out, of {slots} PDUs of output 0")
    # a stream has one PDU a slot; the recording may have lost some, the block none, up to the last slot of the run
    streams = wire(pcap)
    recorded = max((len(pdus) for pdus in streams.values()), default=0)
    check("up to the last slot", 0 < recorded <= slack["samples"] + REPORT_SLOTS * slack["left_out"], f"{recorded} PDUs of a stream recorded")
    check("no report lost", all(s["lost"] == 0 for s in end["stats"].values()),
          str({k: s["lost"] for k, s in end["stats"].items()}))
    check("every late slot counted", -faults["send_error"] <= faults["late_send"] - int(keys["talker_late"]) < REPORT_SLOTS and
          faults["late_send"] > 0, f"{faults['late_send']}, milan-mediad's own {keys['talker_late']}")
    check("every send error counted", (faults["send_error"] > 0) == (int(keys["talker_send_errors"]) > 0),
          f"{faults['send_error']}, milan-mediad's own {keys['talker_send_errors']}")
    check("the skips", 3 <= faults["skipped"] <= int(keys["talker_skipped"]) + REPORT_SLOTS,
          f"{faults['skipped']} wakes skipped slots, {keys['talker_skipped']} slots")
    records = faults["delivered"] + faults["not_delivered"]
    check("a record of each skip, and of a run of late slots one", faults["skipped"] <= records <= faults["skipped"] + faults["late_send"],
          f"{faults['delivered']}, and {faults['not_delivered']} not delivered")
    # the stops of 12 ms are in the 5 s before the copy that was made while it ran. A report is due every 400 slots
    # sent, so it is longer than 50 ms after a skip
    one, five = live["stats"]["wake"]["windows"]
    whole = [w.covered_us + 2 * REPORT_US * w.left_out >= us for w, us in ((one, 1_000_000), (five, 5_000_000))]
    check("the windows while it ran", all(whole) and 0 < one.covered_us < five.covered_us and one.samples < five.samples and
          five.max >= 11_000_000, f"1 s: {one.covered_us} us, {one.left_out} reports left out; 5 s: {five.covered_us} us, "
          f"{five.left_out}, {five.samples} slots, latest wake {five.max / 1e6:.1f} ms")
    level = live["stats"]["fifo"]["windows"][1]
    check("the FIFO's window", level.samples > 0 and level.min <= level.sum / max(level.samples, 1) <= level.max,
          f"{level.min} to {level.max} frames, {level.sum / max(level.samples, 1):.1f} on average")
    check("no loop here: no work, no error of a clock of its own", end["stats"]["work"]["samples"] == 0 and
          end["stats"]["clock"]["samples"] == 0 and end["loops"] == 0, "none")
    check_faults(end, [json.loads(line) for line in open(shown_path)], streams)
    lines = log.count(" us after the slot's time")
    # its length in slots, sent and skipped: a busy host makes it longer
    spans = 1 + (slots + int(keys["talker_skipped"])) // (LOG_SPAN_S * SLOTS_PER_S)
    check("the first faults are in the log, 8 in 10 s at most", 0 < lines <= LOG_LINES * spans,
          f"{lines} lines in {spans} spans of 10 s")


def grade_listener(at_end: str, keys_path: str, pcap: str, log_path: str, stops_after: str) -> None:
    b, keys, log = block(at_end), keys_of(keys_path), open(log_path).read()
    layout(b)
    check("a listener alone", b["talks"] == 0 and b["n_inputs"] > 0 and b["stats"]["slack"]["samples"] == 0,
          f"{b['n_inputs']} inputs, no talker")
    lead = re.search(r"plays PDUs that arrive (\d+) ns or more before", log)
    check("the guard and the stop time are this run's", lead is not None and b["guard"] == int(lead[1]) > ONE_FRAME_NS and
          b["stop"] == int(stops_after), f"{b['guard']} ns and {b['stop']} ns, milan-mediad's own {lead and lead[1]} ns")
    faults, counts, slack = b["listener"], b["inputs"][0], b["stats"]["in0"]
    received = int(keys["listener_frames_rx"])
    check("every PDU received has its slack", all_there(slack, received, 2),
          f"{slack['samples']}, and {slack['left_out']} reports left out, of {received} PDUs")
    check("none for an input that is not bound", all(b["stats"][f"in{i}"]["samples"] == 0 for i in (1, 2, 3)), "inputs 1 to 3")
    late, late_by_delay = faults["late"], sum(counts[2:5])
    check("every late PDU counted, by the delay as unknown: the packet socket has no tick",
          late > 0 and late == late_by_delay == counts[4] and 0 <= late - int(keys["listener_late_timestamp"]) < 2 * REPORT_SLOTS,
          f"{late}, milan-mediad's own {keys['listener_late_timestamp']}")
    check("and by at least one test", sum(counts[5:8]) >= late, f"held {counts[5]}, idle {counts[6]}, short write {counts[7]}")
    check("the losses", faults["missing"] >= 1 and counts[0] >= faults["missing"], f"{counts[0]} PDUs at {faults['missing']} places")
    of_a_pdu = [f for f in faults["faults"] if f["have"] & HAVE_PDU]
    streams = wire(pcap)
    check_on_the_wire(of_a_pdu, streams)
    check_gaps(of_a_pdu, MISSING, streams)
    check_stamps(of_a_pdu)
    stops = [f for f in faults["faults"] if f["kinds"] & STOPPED]
    check("the talker's end stops the input: a record without a packet", bool(stops) and stops[-1] is faults["faults"][-1] and
          stops[-1]["have"] & (HAVE_STREAM | HAVE_PDU) == HAVE_STREAM, f"{faults['stopped']} stops")
    check("the first faults are in the log", "\nlistener: " in log, f"{log.count(chr(10) + 'listener: ')} lines")


def main() -> int:
    mode = {"talker": grade_talker, "listener": grade_listener, "watch": watch}[sys.argv[1]]
    mode(*sys.argv[2:])
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
