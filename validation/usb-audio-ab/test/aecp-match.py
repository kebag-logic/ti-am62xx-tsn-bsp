#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""aecp-ctl.py's response matching, no socket or entity needed: a fake bridge answers each AEM command it
is sent, as asked (for the descriptor asked, or for another index), and a response counts only when it
answers the command sent. usage: test/aecp-match.py      exit 0: every case as expected"""
import importlib.util
import io
import os
import select
import socket
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("aecp_ctl", os.path.join(HERE, "..", "aecp-ctl.py"))
aecp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aecp)

BRIDGE = "020000fffe000002"
FMT = "0205022002006000"


class FakeBridge:
    """The socket: each AEM command sent gets the response the bridge would give, its descriptor index
    changed by SKEW (0: the one asked for)."""

    def __init__(self, skew):
        self.skew = skew
        self.fmt = {}
        self.queue = []

    def send(self, f):
        if f[14] != 0xFB:
            return len(f)
        tgt, ctl, seq, cmd = struct.unpack_from(">QQHH", f, 18)
        dtype, index = struct.unpack_from(">HH", f, 38)
        if cmd == 0x08:
            self.fmt[(dtype, index)] = struct.unpack_from(">Q", f, 42)[0]
        payload = struct.pack(">HHQ", dtype, index ^ self.skew, self.fmt.get((dtype, index), 0))
        pdu = struct.pack(">BBHQQHH", 0xFB, 0x01, (12 + len(payload)) & 0x7FF, tgt, ctl, seq, cmd) + payload
        self.queue.append(f[6:12] + f[0:6] + b"\x22\xf0" + pdu)
        return len(f)

    def recvfrom(self, _n):
        if not self.queue:
            raise BlockingIOError
        return self.queue.pop(0), ("fake0", 0x22F0, socket.PACKET_HOST, 1, b"")


def controller(skew):
    c = aecp.Ctl.__new__(aecp.Ctl)
    c.controller, c.mac, c.resp, c.seq = 0x0200000000000001, b"\x02\0\0\0\0\x01", [], 0
    c.flog, c.elog, c.s = io.StringIO(), io.StringIO(), FakeBridge(skew)
    return c


def main():
    select.select = lambda r, w, x, t: (r if r[0].queue else [], [], [])
    fail = 0
    cases = (
        ("getfmt-answered", lambda: controller(0).getfmt(BRIDGE, "in", 1)["st"], 0),
        ("getfmt-answered-for-another-input", lambda: controller(1).getfmt(BRIDGE, "in", 1)["st"], None),
        ("setfmt-answered", lambda: controller(0).setfmt(BRIDGE, "in", 1, FMT)["ok"], True),
        ("setfmt-answered-for-another-input", lambda: controller(1).setfmt(BRIDGE, "in", 1, FMT)["ok"], False),
    )
    for name, run, want in cases:
        got = run()
        if got == want:
            print(f"ok   {name}: {want}")
        else:
            print(f"FAIL {name}: want {want}, got {got}")
            fail = 1
    print("aecp-match: all as expected" if not fail else "aecp-match: FAILED")
    return fail


if __name__ == "__main__":
    sys.exit(main())
