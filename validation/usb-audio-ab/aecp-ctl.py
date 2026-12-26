#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""aecp-ctl.py: one AECP or ACMP operation from a Linux host to Milan entities.

usage: aecp-ctl.py [--controller ID] IF OUT OP [args]   (needs CAP_NET_RAW: raw AF_PACKET on IF)
  getfmt E in|out IDX         GET_STREAM_FORMAT
  setfmt E in|out IDX FMT     SET_STREAM_FORMAT, then GET_STREAM_FORMAT (read back)
  cnt E in|out IDX            GET_COUNTERS on a stream descriptor
  bind TE TU LE LU            BIND_RX: listener LE input LU to talker TE output TU
  unbind TE TU LE LU          UNBIND_RX
  rx LE LU                    GET_RX_STATE

E, TE and LE are 16-hex-digit entity IDs whose MAC is EUI-64 derived. ID is the
controller's entity ID, 16 hex digits; without it each call makes a fresh, locally
administered one. A response counts only when it answers this controller's
command: its sequence ID, its command or message type, and its target, descriptor
type and index (AECP) or listener and input (ACMP). A command without a response
is sent again, but a BIND_RX: the caller retries a bind, after a SET and a GET of
the format. Every frame is logged to OUT/frames.jsonl, every operation to
OUT/events.jsonl. Each operation prints one JSON object; the exit status is 0 when
its status was SUCCESS and a read back matched.
"""
import json, os, select, socket, struct, sys, time

MC = bytes.fromhex("91e0f0010000")
DT = {"in": 5, "out": 6}
ACMP = {6: "BIND_RX", 7: "BIND_RX_RSP", 8: "UNBIND_RX", 9: "UNBIND_RX_RSP", 10: "GET_RX_STATE", 11: "GET_RX_STATE_RSP"}
TIMEOUT = {6: 4.5, 8: 0.5, 10: 0.5}
SI = ["MEDIA_LOCKED", "MEDIA_UNLOCKED", "STREAM_INTERRUPTED", "SEQ_NUM_MISMATCH", "MEDIA_RESET", "TIMESTAMP_UNCERTAIN",
      None, None, "UNSUPPORTED_FORMAT", "LATE_TIMESTAMP", "EARLY_TIMESTAMP", "FRAMES_RX"]
SO = ["STREAM_START", "STREAM_STOP", "MEDIA_RESET", "TIMESTAMP_UNCERTAIN", "FRAMES_TX"]


def mac_of(eid_hex):
    eid = bytes.fromhex(eid_hex)
    if eid[3:5] != b"\xff\xfe":
        raise SystemExit(f"entity ID {eid_hex} is not MAC-derived (no fffe in bytes 3-4)")
    return eid[:3] + eid[5:8]


def fresh_controller():
    """A random unicast, locally administered EUI-64."""
    b = bytearray(os.urandom(8))
    b[0] = (b[0] & 0xFC) | 0x02
    return int.from_bytes(b, "big")


class Ctl:
    def __init__(self, ifname, out, controller):
        self.controller = controller
        os.makedirs(out, exist_ok=True)
        self.s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x22F0))
        self.s.bind((ifname, 0x22F0))
        self.s.setblocking(False)
        self.mac = self.s.getsockname()[4]
        self.flog = open(os.path.join(out, "frames.jsonl"), "a", buffering=1)
        self.elog = open(os.path.join(out, "events.jsonl"), "a", buffering=1)
        self.resp = []
        self.seq = (int(time.time() * 1000) ^ os.getpid()) & 0xFFFF

    def ev(self, **k):
        k["t"] = round(time.time(), 6)
        self.elog.write(json.dumps(k) + "\n")
        return k

    def handle(self, d, addr, t):
        if len(d) < 18 or d[12:14] != b"\x22\xf0":
            return
        out = addr[2] == socket.PACKET_OUTGOING
        sub, mt, st = d[14], d[15] & 0x0F, d[16] >> 3
        rec = {"t": round(t, 6), "dir": "tx" if out else "rx", "src": d[6:12].hex()}
        if sub == 0xFC and len(d) >= 70:
            sid, ctl, tk, ls = struct.unpack_from(">QQQQ", d, 18)
            tu, lu = struct.unpack_from(">HH", d, 50)
            cnt, seq, fl = struct.unpack_from(">HHH", d, 60)
            rec.update(k="acmp", m=ACMP.get(mt, mt), st=st, sid=f"{sid:016x}", ctl=f"{ctl:016x}", tk=f"{tk:016x}",
                       ls=f"{ls:016x}", tu=tu, lu=lu, cnt=cnt, seq=seq, fl=fl)
            if not out and mt in (7, 9, 11) and ctl == self.controller:
                self.resp.append((t, st, rec))
        elif sub == 0xFB and len(d) >= 38:
            tgt, ctl = struct.unpack_from(">QQ", d, 18)
            seq, ct = struct.unpack_from(">HH", d, 34)
            rec.update(k="aecp", mt=mt, st=st, tgt=f"{tgt:016x}", ctl=f"{ctl:016x}", seq=seq, ct=ct & 0x7FFF)
            if not out and mt == 1 and ctl == self.controller:
                self.resp.append((t, st, dict(rec, payload=d[38:])))
        else:
            return
        self.flog.write(json.dumps(rec) + "\n")

    def pump(self, until, want):
        """The first response WANT accepts, or None at UNTIL."""
        while True:
            hit = [r for r in self.resp if want(r[2])]
            if hit:
                return hit[0]
            now = time.monotonic()
            if now >= until:
                return None
            r, _, _ = select.select([self.s], [], [], min(until - now, 0.05))
            if not r:
                continue
            while True:
                try:
                    d, addr = self.s.recvfrom(2048)
                except BlockingIOError:
                    break
                self.handle(d, addr, time.time())

    def nseq(self):
        self.seq = (self.seq + 1) & 0xFFFF
        return self.seq

    def aem(self, eid, cmd, pl, tries=3):
        eid, mac = int(eid, 16), mac_of(eid)
        for n in range(tries):
            seq = self.nseq()
            pdu = struct.pack(">BBHQQHH", 0xFB, 0x00, (12 + len(pl)) & 0x7FF, eid, self.controller, seq, cmd) + pl
            f = mac + self.mac + b"\x22\xf0" + pdu
            self.s.send(f + b"\0" * max(0, 60 - len(f)))
            # each command here names a descriptor (type, index) first, and its response echoes them
            want = lambda r: (r["k"] == "aecp" and r["seq"] == seq and r["tgt"] == f"{eid:016x}" and r["ct"] == cmd
                              and r["payload"][:4] == pl[:4])
            r = self.pump(time.monotonic() + 0.4, want)
            if r is not None:
                return r[1], r[2]["payload"]
        return None, b""

    def getfmt(self, e, dt, idx):
        st, p = self.aem(e, 0x09, struct.pack(">HH", DT[dt], idx))
        if st == 0 and len(p) < 12:
            return {"st": None, "fmt": None}             # SUCCESS without a format is no answer
        return {"st": st, "fmt": f"{struct.unpack_from('>Q', p, 4)[0]:016x}" if st == 0 else None}

    def setfmt(self, e, dt, idx, fmt):
        st, p = self.aem(e, 0x08, struct.pack(">HHQ", DT[dt], idx, int(fmt, 16)))
        rb = self.getfmt(e, dt, idx)
        return {"st": st, "set": fmt, "rsp": f"{struct.unpack_from('>Q', p, 4)[0]:016x}" if len(p) >= 12 else None,
                "readback": rb["fmt"], "ok": st == 0 and rb["fmt"] == fmt}

    def counters(self, e, dtype, idx, names):
        st, p = self.aem(e, 0x29, struct.pack(">HH", dtype, idx))
        if st != 0 or len(p) < 136:
            return {"st": st or None}                    # SUCCESS without all 32 counters is no answer
        valid = struct.unpack_from(">I", p, 4)[0]
        q = struct.unpack_from(">32I", p, 8)
        c = {(names[k] if k < len(names) and names[k] else f"q{k}"): q[k] for k in range(32) if valid >> k & 1}
        c.update(st=st, valid=f"{valid:08x}")
        return c

    def acmp(self, msg, te, tu, le, lu):
        talker = int(te, 16)
        listener = int(le, 16)
        seq = self.nseq()
        pdu = (struct.pack(">BBHQQQQHH", 0xFC, msg, 44, 0, self.controller, talker, listener, tu, lu)
               + b"\0" * 6 + struct.pack(">HHHHH", 0, seq, 0, 0, 0))
        f = MC + self.mac + b"\x22\xf0" + pdu
        f += b"\0" * max(0, 60 - len(f))
        t0 = time.time()
        for attempt in range(1 if msg == 6 else 2):  # a BIND once: the caller repeats it, after SET and GET
            self.s.send(f)
            want = lambda r: (r["k"] == "acmp" and r["m"] == ACMP[msg + 1] and r["seq"] == seq
                              and r["ls"] == f"{listener:016x}" and r["lu"] == lu)
            r = self.pump(time.monotonic() + TIMEOUT[msg], want)
            if r is not None:
                return {"st": r[1], "ms": round((r[0] - t0) * 1000, 2), "tries": attempt + 1,
                        "tk": r[2]["tk"], "tu": r[2]["tu"], "sid": r[2]["sid"], "fl": r[2]["fl"]}
        return {"st": None, "tries": attempt + 1}


def main():
    argv = sys.argv[1:]
    controller = fresh_controller()
    if argv[:1] == ["--controller"] and len(argv) > 1:
        controller = int(argv[1], 16)
        argv = argv[2:]
    try:
        ifname, out, op = argv[:3]
    except ValueError:
        print(__doc__, file=sys.stderr)
        return 2
    a = argv[3:]
    c = Ctl(ifname, out, controller)
    if op == "getfmt":
        r = c.getfmt(a[0], a[1], int(a[2])); ok = r["st"] == 0
    elif op == "setfmt":
        r = c.setfmt(a[0], a[1], int(a[2]), a[3]); ok = r["ok"]
    elif op == "cnt":
        r = c.counters(a[0], DT[a[1]], int(a[2]), SI if a[1] == "in" else SO); ok = r["st"] == 0
    elif op in ("bind", "unbind"):
        r = c.acmp(6 if op == "bind" else 8, a[0], int(a[1]), a[2], int(a[3])); ok = r["st"] == 0
    elif op == "rx":
        r = c.acmp(10, "0000000000000000", 0, a[0], int(a[1])); ok = r["st"] == 0
    else:
        print(__doc__, file=sys.stderr)
        return 2
    r["op"] = " ".join([op] + a)
    r["ctl"] = f"{controller:016x}"
    c.ev(**r)
    print(json.dumps(r), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
