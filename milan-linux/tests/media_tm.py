#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""media_tm.py - a talker's telemetry block (src/media_tm.h) against milan-mediad's counters and the wire.

run-netns-media-tm.sh stopped milan-mediad a few ms at a time while it streamed, and then ended it. The block
it left must agree with its own counters, which end at its last report, up to 50 ms before: every slot sent has
its slack, every late one is counted. Its own count of late slots also holds those that sent nothing. None of that needs a host that wakes threads in time. Each fault it kept whose
PDU was sent is found on the wire by its stream, sequence number and 32-bit time stamp, and the PDUs missing before it
are the slots it says were skipped.

A busy host makes talker faults of its own, which push a skip out of the last four. `watch` therefore keeps every
fault that the block showed from the stops on, one a line, and the skips are looked for in those.

usage: media_tm.py watch BLOCK FAULTS (until it is killed, or the block is gone)
       media_tm.py BLOCK_AT_THE_END BLOCK_WHILE_IT_RAN MILAN_DP_KEYS PCAP LOG FAULTS
"""

import json
import struct
import sys
import time

HEAD = struct.Struct("<4s5I2q3q3q4Q")
STAT = struct.Struct("<qQqQQII")
WINDOW = struct.Struct("<3q2I")
SIDE = struct.Struct("<5Q")
FAULT = struct.Struct("<3qQ2q2I4B4x")
SOURCES = ("slack", "wake", "fifo", "work", "clock")
LATE, SKIPPED, SEND_ERROR = 1, 2, 4
HAVE_PDU, SENT = 0x01, 0x08
KEPT = 4
REPORT_SLOTS = 400              # milan-mediad's own counters are its last report's
SLOT_NS = 125_000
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
    names = ("taken", "gptp", "presentation", "stream", "slack", "wake", "stamp", "slots", "kinds", "have", "index", "seq")
    return dict(zip(names, FAULT.unpack_from(blob, at)))


def block(path: str) -> dict:
    """The block, its size checked against what is read here."""
    blob = open(path, "rb").read()
    head = HEAD.unpack_from(blob)
    b = {"magic": head[0], "version": head[1], "seq": head[2], "size": head[4], "loops": head[5], "lead": head[8],
         "fixed_delay": head[9], "late": head[10], "stats": {}}
    at = HEAD.size
    for source in SOURCES:
        end, samples, total, left_out, missed, generation, _ = STAT.unpack_from(blob, at)
        windows = [WINDOW.unpack_from(blob, at + STAT.size + k * WINDOW.size) for k in range(2)]
        b["stats"][source] = {"end": end, "samples": samples, "sum": total, "left_out": left_out, "missed": missed,
                              "generation": generation, "windows": windows}
        at += STAT.size + 2 * WINDOW.size
    b["late_sends"], b["skips"], b["send_errors"], b["not_delivered"], b["delivered"] = SIDE.unpack_from(blob, at)
    at += SIDE.size
    n = min(b["delivered"], KEPT)
    b["faults"] = [fault(blob, at + k * FAULT.size) for k in range(n)]
    n = min(max(b["delivered"] - KEPT, 0), KEPT)
    b["faults"] += [fault(blob, at + (KEPT + k) * FAULT.size) for k in range(n)]
    b["read"] = at + 2 * KEPT * FAULT.size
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


def sent(faults: list) -> list:
    return [f for f in faults if f["have"] & HAVE_PDU and f["have"] & SENT]


def watch(path: str, out: str) -> None:
    """Each fault the block shows, once. A copy counts when the block did not change while it was made."""
    seen = set()
    with open(out, "w") as lines:
        while True:
            try:
                before, b, after = open(path, "rb").read(), block(path), open(path, "rb").read()
            except (OSError, struct.error):
                return
            if before == after and b["seq"] % 2 == 0:
                for f in b["faults"]:
                    if (key := tuple(f.values())) not in seen:
                        seen.add(key)
                        print(json.dumps(f), file=lines, flush=True)
            time.sleep(WATCH_S)


def check_skips(shown: list, streams: dict) -> None:
    gaps = []
    for f in sent(shown):
        at = places(f, streams)
        if f["kinds"] & SKIPPED and len(at) == 1 and at[0] > 0:
            gaps.append((f["slots"], missing_before(streams[f["stream"]], at[0])))
    wrong = [(said, is_) for said, is_ in gaps if said != is_]
    check("a skip's slots are the PDUs missing before it", bool(gaps) and not wrong,
          f"{len(gaps)} skips of {len(shown)} faults shown; (recorded, on the wire) not the same: {wrong}")


def check_faults(b: dict, shown: list, streams: dict) -> None:
    of_a_pdu = sent(b["faults"])
    found = sum(len(places(f, streams)) == 1 for f in of_a_pdu)
    check("each fault's PDU is on the wire, once", len(of_a_pdu) >= KEPT and found == len(of_a_pdu),
          f"{found} of {len(of_a_pdu)} by stream, sequence number and stamp")
    check_skips(shown, streams)
    late = [f for f in b["faults"] if f["kinds"] & LATE]
    check("a late send's slack says so", bool(late) and all(f["slack"] < -b["late"] for f in late),
          f"{len(late)} kept, slack {[f['slack'] // 1000 for f in late]} us")
    truncated = [f for f in b["faults"] if f["have"] & HAVE_PDU and f["presentation"] & 0xFFFFFFFF != f["stamp"]]
    check("the stamp is the presentation time's 32 bits", not truncated, f"{len(truncated)} differ")


def main() -> int:
    if sys.argv[1] == "watch":
        watch(sys.argv[2], sys.argv[3])
        return 0
    end, live = block(sys.argv[1]), block(sys.argv[2])
    keys = dict(line.strip().split("=", 1) for line in open(sys.argv[3]) if "=" in line)
    log = open(sys.argv[5]).read()
    check("the layout", end["magic"] == b"MTM1" and end["version"] == 1 and end["size"] == end["read"] and
          end["seq"] % 2 == 0, f"{end['size']} bytes, version {end['version']}")
    slack, wake = end["stats"]["slack"], end["stats"]["wake"]
    slots = int(keys["talker_frames_tx"])
    check("every slot sent has its slack", 0 <= slack["samples"] + slack["left_out"] - slots < REPORT_SLOTS < slots,
          f"{slack['samples']} and {slack['left_out']} left out, of {slots} PDUs of output 0")
    # a stream has one PDU a slot; the recording may have lost some, the block none, up to the last slot of the run
    streams = wire(sys.argv[4])
    recorded = max((len(pdus) for pdus in streams.values()), default=0)
    check("up to the last slot", 0 < recorded <= slack["samples"] + slack["left_out"], f"{recorded} PDUs of a stream recorded")
    check("no bucket missed", all(s["missed"] == 0 for s in end["stats"].values()),
          str({k: s["missed"] for k, s in end["stats"].items()}))
    check("every late slot counted", -end["send_errors"] <= end["late_sends"] - int(keys["talker_late"]) < REPORT_SLOTS and
          end["late_sends"] > 0,
          f"{end['late_sends']}, milan-mediad's own {keys['talker_late']}")
    check("every send error counted", (end["send_errors"] > 0) == (int(keys["talker_send_errors"]) > 0),
          f"{end['send_errors']}, milan-mediad's own {keys['talker_send_errors']}")
    check("the skips", 3 <= end["skips"] <= int(keys["talker_skipped"]) + REPORT_SLOTS,
          f"{end['skips']} wakes skipped slots, {keys['talker_skipped']} slots")
    records = end["delivered"] + end["not_delivered"]
    check("a record of each skip, and of a run of late slots one", end["skips"] <= records <= end["skips"] + end["late_sends"],
          f"{end['delivered']}, and {end['not_delivered']} not delivered")
    # the stops of 12 ms are in the 5 s before the copy that was made while it ran. A report is due every 400 slots
    # sent, so its bucket is longer than 50 ms after a skip
    one, five = live["stats"]["wake"]["windows"]
    check("the windows while it ran", 1_000_000 <= one[4] < five[4] and five[4] >= 5_000_000 and one[3] < five[3] and
          five[1] >= 11_000_000, f"1 s: {one[4]} us; 5 s: {five[4]} us, {five[3]} slots, latest wake {five[1] / 1e6:.1f} ms")
    level = live["stats"]["fifo"]["windows"][1]
    check("the FIFO's window", level[3] > 0 and level[0] <= level[2] / max(level[3], 1) <= level[1],
          f"{level[0]} to {level[1]} frames, {level[2] / max(level[3], 1):.1f} on average")
    check("no loop here: no work, no error of a clock of its own", end["stats"]["work"]["samples"] == 0 and
          end["stats"]["clock"]["samples"] == 0 and end["loops"] == 0, "none")
    check_faults(end, [json.loads(line) for line in open(sys.argv[6])], streams)
    lines = log.count(" us after the slot's time")
    # its length in slots, sent and skipped: a busy host makes it longer
    spans = 1 + (slots + int(keys["talker_skipped"])) // (LOG_SPAN_S * SLOTS_PER_S)
    check("the first faults are in the log, 8 in 10 s at most", 0 < lines <= LOG_LINES * spans,
          f"{lines} lines in {spans} spans of 10 s")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
