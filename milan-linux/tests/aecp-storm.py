#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""aecp-storm.py - a controller-like AECP enumeration load on one entity, measured (IEEE 1722.1-2021 9.2.1).

Like a pipelined controller: up to WINDOW commands in flight per controller, one sent per SEND_MS,
a response due within 250 ms (Table 9.1's AEM command timeout), one retry, then the command is missing.
Each enumeration: READ_DESCRIPTOR of ENTITY and CONFIGURATION 0, then of every descriptor the
configuration counts and of AUDIO_UNIT 0's stream ports, then the dynamic GETs the controller asks after (GET_STREAM_INFO, GET_COUNTERS, GET_AVB_INFO,
GET_AS_PATH, GET_CLOCK_SOURCE, GET_AUDIO_MAP of every map of every stream port), and
REGISTER_UNSOLICITED_NOTIFICATION. Exit 1 on a retry, a missing answer, or a map read short or not SUCCESS.

usage: sudo python3 -I aecp-storm.py IFACE EID MAC [--window 10] [--send-ms 1] [--rounds 1]
       [--controllers 1] [--dynamic-info] [--json OUT]
Prints a summary; --json writes every command's record (first send, answer, retries, status, latency).
"""
import argparse
import json
import socket
import struct
import sys
import time

AVTP = 0x22F0
TIMEOUT_NS = 250_000_000
READ_DESCRIPTOR, GET_STREAM_INFO, GET_CLOCK_SOURCE, GET_AVB_INFO, GET_AS_PATH, GET_COUNTERS = 0x04, 0x0F, 0x17, 0x27, 0x28, 0x29
GET_AUDIO_MAP, REGISTER_UNSOL, GET_DYNAMIC_INFO = 0x2B, 0x24, 0x4B
D_ENTITY, D_CONFIGURATION, D_STREAM_INPUT, D_STREAM_OUTPUT, D_AVB_INTERFACE, D_CLOCK_DOMAIN = 0, 1, 5, 6, 9, 0x24
D_AUDIO_UNIT, D_STREAM_PORT_INPUT, D_STREAM_PORT_OUTPUT = 0x02, 0x0E, 0x0F
PAGE_IN, PAGE_OUT = 8, 176      # the clusters of a GET_AUDIO_MAP page, input and output ports
MAP_REQUESTS = {}               # a GET_AUDIO_MAP command's name: its port type, index and map_index


class Storm:
    def __init__(self, ifname, eid, mac, window, send_ms, controllers):
        self.s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(AVTP))
        self.s.bind((ifname, AVTP))
        self.s.setblocking(False)
        self.me = self.s.getsockname()[4]
        self.eid, self.mac = eid, mac
        self.window, self.send_ns = window, int(send_ms * 1e6)
        self.ctls = [0x020053544F524D00 + k for k in range(controllers)]
        self.seq = {c: 0x1000 * (k + 1) for k, c in enumerate(self.ctls)}
        self.records = []

    def frame(self, ctl, seq, cmd, payload):
        body = struct.pack(">QQHH", self.eid, ctl, seq, cmd) + payload
        pdu = struct.pack(">BBH", 0xFB, 0x00, len(body) - 8) + body
        f = self.mac + self.me + struct.pack(">H", AVTP) + pdu
        return f + b"\0" * max(0, 60 - len(f))

    def drain(self, inflight, now):
        while True:
            try:
                f = self.s.recv(2048)
            except BlockingIOError:
                return
            t = time.monotonic_ns()
            p = 18 if f[12:14] == b"\x81\x00" else 14
            a = f[p:]
            if len(a) < 24 or a[0] != 0xFB or (a[1] & 0x0F) != 1:
                continue
            tgt, ctl, sq = struct.unpack_from(">QQH", a, 4)
            r = inflight.pop((ctl, sq), None)
            if r is None or tgt != self.eid:
                continue
            r["answered_ns"] = t
            r["status"] = a[2] >> 3
            r["latency_ms"] = (t - r["first_ns"]) / 1e6
            r["last_try_ms"] = (t - r["sent_ns"]) / 1e6
            r["payload"] = a[24:]

    def run(self, commands):
        """commands: list of (ctl, cmd, payload, name). Returns the records."""
        pending = list(commands)
        inflight = {}
        per_ctl = {c: 0 for c in self.ctls}
        next_send = time.monotonic_ns()
        out = []
        while pending or inflight:
            now = time.monotonic_ns()
            self.drain(inflight, now)
            now = time.monotonic_ns()
            # timeouts: one retry, then missing (la_avdecc)
            for key, r in list(inflight.items()):
                if now - r["sent_ns"] >= TIMEOUT_NS:
                    if r["retries"] == 0:
                        r["retries"] = 1
                        r["sent_ns"] = now
                        self.s.send(r["frame"])
                    else:
                        inflight.pop(key)
                        r["missing"] = True
            # free slots of each controller, at most one send per interval
            if pending and now >= next_send:
                for i, (ctl, cmd, payload, name) in enumerate(pending):
                    if per_ctl_inflight(inflight, ctl) < self.window:
                        self.seq[ctl] = (self.seq[ctl] + 1) & 0xFFFF
                        f = self.frame(ctl, self.seq[ctl], cmd, payload)
                        r = {"ctl": f"{ctl:016x}", "seq": self.seq[ctl], "cmd": cmd, "name": name, "frame": f,
                             "first_ns": now, "sent_ns": now, "retries": 0, "missing": False}
                        inflight[(ctl, self.seq[ctl])] = r
                        out.append(r)
                        self.s.send(f)
                        pending.pop(i)
                        next_send = now + self.send_ns
                        break
            time.sleep(0.0002)
        return out


def per_ctl_inflight(inflight, ctl):
    return sum(1 for (c, _s) in inflight if c == ctl)


def read_counts(st):
    """READ_DESCRIPTOR CONFIGURATION 0, W=1: the descriptor counts; with AUDIO_UNIT 0's stream ports, its children
    (IEEE 1722.1-2021 7.2.3), and each port's GET_AUDIO_MAP number_of_maps (7.4.44): {(port type, index): maps}."""
    ctl = st.ctls[0]
    recs = st.run([(ctl, READ_DESCRIPTOR, struct.pack(">HHHH", 0, 0, D_CONFIGURATION, 0), "cfg")])
    r = recs[0]
    if r.get("status") != 0:
        sys.exit(f"no CONFIGURATION from the entity: {r}")
    c = r["payload"][4:]
    n, off = struct.unpack_from(">HH", c, 70)
    counts = {}
    for k in range(n):
        t, cnt = struct.unpack_from(">HH", c, off + 4 * k)
        counts[t] = cnt
    pages = {}
    if counts.get(D_AUDIO_UNIT, 0):
        r = st.run([(ctl, READ_DESCRIPTOR, struct.pack(">HHHH", 0, 0, D_AUDIO_UNIT, 0), "unit")])[0]
        u = r["payload"][4:] if r.get("status") == 0 else b""
        if len(u) < 80:
            sys.exit(f"no AUDIO_UNIT 0 from the entity: {r}")
        # number_of_stream_input_ports and base_stream_input_port, then the output ones (IEEE 1722.1-2021 7.2.3)
        n_in, base_in, n_out, base_out = struct.unpack_from(">HHHH", u, 72)
        counts[D_STREAM_PORT_INPUT], counts[D_STREAM_PORT_OUTPUT] = n_in, n_out
        bases = {D_STREAM_PORT_INPUT: base_in, D_STREAM_PORT_OUTPUT: base_out}
        # each port's pages from its number_of_clusters (IEEE 1722.1-2021 7.2.13), not from the GET_AUDIO_MAP
        # responses under test: the generated models page an input map PAGE_IN clusters a page, an output map
        # PAGE_OUT (config/aecp_entity_gen.h), so 5 and 1 on the PocketBeagle 2 and the SK
        for t in (D_STREAM_PORT_INPUT, D_STREAM_PORT_OUTPUT):
            for i in range(bases[t], bases[t] + counts[t]):
                r = st.run([(ctl, READ_DESCRIPTOR, struct.pack(">HHHH", 0, 0, t, i), "port")])[0]
                port = r["payload"][4:] if r.get("status") == 0 else b""
                if len(port) < 16:
                    sys.exit(f"no stream port {t:#06x}/{i} from the entity: {r}")
                per = PAGE_IN if t == D_STREAM_PORT_INPUT else PAGE_OUT
                pages[(t, i)] = -(-struct.unpack_from(">H", port, 12)[0] // per)
    return counts, pages


def map_reply_ok(r, t, i, m, maps):
    """A GET_AUDIO_MAP response for map_index m of port (t, i): SUCCESS, its own port and index, `maps` maps, and
    exactly its number_of_mappings rows (IEEE 1722.1-2021 7.4.44.2)."""
    p = r.get("payload", b"")
    if r.get("status") != 0 or len(p) < 12:
        return False
    dtype, index, map_index, number, count = struct.unpack_from(">HHHHH", p, 0)
    return (dtype, index, map_index, number) == (t, i, m, maps) and len(p) == 12 + 8 * count


def enumeration(ctl, counts, pages, dynamic_info, register=True):
    cmds = [(ctl, READ_DESCRIPTOR, struct.pack(">HHHH", 0, 0, D_ENTITY, 0), "read ENTITY"),
            (ctl, READ_DESCRIPTOR, struct.pack(">HHHH", 0, 0, D_CONFIGURATION, 0), "read CONFIGURATION")]
    for t in sorted(counts):
        if t in (D_STREAM_PORT_INPUT, D_STREAM_PORT_OUTPUT):
            continue        # AUDIO_UNIT 0's, from its base_stream_*_port: below, with their maps
        for i in range(counts[t]):
            cmds.append((ctl, READ_DESCRIPTOR, struct.pack(">HHHH", 0, 0, t, i), f"read {t:#06x}/{i}"))
    for t, i in sorted(pages):
        cmds.append((ctl, READ_DESCRIPTOR, struct.pack(">HHHH", 0, 0, t, i), f"read {t:#06x}/{i}"))
    if dynamic_info:
        cmds.append((ctl, GET_DYNAMIC_INFO, struct.pack(">HH", 0, 0), "GET_DYNAMIC_INFO"))
    for t, kind in ((D_STREAM_INPUT, "in"), (D_STREAM_OUTPUT, "out")):
        for i in range(counts.get(t, 0)):
            cmds.append((ctl, GET_STREAM_INFO, struct.pack(">HH", t, i), f"GET_STREAM_INFO {kind} {i}"))
            cmds.append((ctl, GET_COUNTERS, struct.pack(">HH", t, i), f"GET_COUNTERS {kind} {i}"))
    cmds += [(ctl, GET_COUNTERS, struct.pack(">HH", D_ENTITY, 0), "GET_COUNTERS entity"),
             (ctl, GET_COUNTERS, struct.pack(">HH", D_AVB_INTERFACE, 0), "GET_COUNTERS avb_if"),
             (ctl, GET_COUNTERS, struct.pack(">HH", D_CLOCK_DOMAIN, 0), "GET_COUNTERS clock"),
             (ctl, GET_AVB_INFO, struct.pack(">HH", D_AVB_INTERFACE, 0), "GET_AVB_INFO"),
             (ctl, GET_AS_PATH, struct.pack(">HH", 0, 0), "GET_AS_PATH"),
             (ctl, GET_CLOCK_SOURCE, struct.pack(">HH", D_CLOCK_DOMAIN, 0), "GET_CLOCK_SOURCE")]
    # every map_index of every stream port: the one STREAM_PORT_INPUT's 34 or 36 clusters in 5 pages of 8, the
    # STREAM_PORT_OUTPUT's in one
    for (t, i), n in sorted(pages.items()):
        kind = "in" if t == D_STREAM_PORT_INPUT else "out"
        for m in range(n):
            name = f"GET_AUDIO_MAP {kind} {i} map {m}"
            MAP_REQUESTS[name] = (t, i, m)
            cmds.append((ctl, GET_AUDIO_MAP, struct.pack(">HHHH", t, i, m, 0), name))
    if register:
        cmds.append((ctl, REGISTER_UNSOL, b"", "REGISTER_UNSOLICITED_NOTIFICATION"))
    return cmds


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("iface")
    ap.add_argument("eid")
    ap.add_argument("mac")
    ap.add_argument("--window", type=int, default=10)
    ap.add_argument("--send-ms", type=float, default=1.0)
    ap.add_argument("--rounds", type=int, default=1)
    ap.add_argument("--controllers", type=int, default=1)
    ap.add_argument("--dynamic-info", action="store_true")
    ap.add_argument("--no-register", action="store_true", help="read-only: no REGISTER_UNSOLICITED_NOTIFICATION")
    ap.add_argument("--json")
    a = ap.parse_args()
    st = Storm(a.iface, int(a.eid, 16), bytes.fromhex(a.mac.replace(":", "")), a.window, a.send_ms, a.controllers)
    counts, pages = read_counts(st)
    cmds = []
    for _ in range(a.rounds):
        for ctl in st.ctls:
            cmds += enumeration(ctl, counts, pages, a.dynamic_info, not a.no_register)
    t0 = time.monotonic_ns()
    recs = st.run(cmds)
    dur = (time.monotonic_ns() - t0) / 1e9
    lat = sorted(r["latency_ms"] for r in recs if "latency_ms" in r)
    first_try = sorted(r["last_try_ms"] for r in recs if "latency_ms" in r and r["retries"] == 0)
    retried = [r for r in recs if r["retries"]]
    missing = [r for r in recs if r["missing"]]
    status = {}
    for r in recs:
        if "status" in r:
            status[r["status"]] = status.get(r["status"], 0) + 1
    q = lambda v, f: v[min(len(v) - 1, int(f * len(v)))] if v else None
    summary = {"commands": len(recs), "seconds": round(dur, 3), "window": a.window, "send_ms": a.send_ms,
               "controllers": a.controllers, "rounds": a.rounds, "answered": len(lat), "retried": len(retried),
               "missing": len(missing), "over_250ms_first_try": len(recs) - len(first_try) - len(missing),
               "status": status, "latency_ms": {"p50": q(lat, .5), "p99": q(lat, .99), "max": lat[-1] if lat else None},
               "retried_names": [r["name"] for r in retried][:40], "missing_names": [r["name"] for r in missing][:40],
               "map_pages": {f"{t:#06x}/{i}": n for (t, i), n in sorted(pages.items())}}
    maps = [r for r in recs if r["cmd"] == GET_AUDIO_MAP]
    want = a.rounds * len(st.ctls) * sum(pages.values())
    good = sum(1 for r in maps if map_reply_ok(r, *MAP_REQUESTS[r["name"]], pages[MAP_REQUESTS[r["name"]][:2]]))
    maps_ok = want > 0 and len(maps) == want and good == want
    summary["map_reads"] = f"{good} of {want} SUCCESS, each of its own port and map_index, with the expected maps"
    print(json.dumps(summary))
    if a.json:
        with open(a.json, "w") as fh:
            json.dump([{k: v for k, v in r.items() if k not in ("frame", "payload")} for r in recs], fh)
    if not maps_ok:
        print(f"aecp-storm: GET_AUDIO_MAP of every stream port's every map: {summary['map_reads']}", file=sys.stderr)
    return 1 if (retried or missing or not maps_ok) else 0


if __name__ == "__main__":
    sys.exit(main())
