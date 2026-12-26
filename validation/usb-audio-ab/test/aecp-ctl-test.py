#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""aecp-ctl-test.py: aecp-ctl.py when no response comes, or a short one, with no network; exit 0: all as stated.

A BIND_RX is sent once: a lost reply must not make a second bind. UNBIND_RX and GET_RX_STATE are sent twice; an AECP
command three times, a SET_STREAM_FORMAT then its read back. A SUCCESS without all its fields is no answer.
"""
import pathlib
import runpy
import sys
import types

CTL = runpy.run_path(str(pathlib.Path(__file__).resolve().parent.parent / "aecp-ctl.py"))["Ctl"]
TALKER, LISTENER, FMT = "020000fffe000003", "020000fffe000002", "0205022002006000"
SENT = {                                     # with no response: each frame's ACMP message type or AECP command
    "bind": (lambda c: c.acmp(6, TALKER, 0, LISTENER, 1), [6]),
    "unbind": (lambda c: c.acmp(8, TALKER, 0, LISTENER, 1), [8, 8]),
    "rx": (lambda c: c.acmp(10, "0" * 16, 0, LISTENER, 1), [10, 10]),
    "setfmt": (lambda c: c.setfmt(LISTENER, "in", 1, FMT), [8, 8, 8, 9, 9, 9]),
    "getfmt": (lambda c: c.getfmt(LISTENER, "in", 1), [9, 9, 9])}
CUT = {"getfmt": (lambda c: c.getfmt(LISTENER, "in", 1), 12), "cnt": (lambda c: c.counters(LISTENER, 5, 1, []), 136)}


def answers(call, response):
    """CALL's status and the frames it sent, on a Ctl whose socket is a list and whose every answer is RESPONSE."""
    c, sent = object.__new__(CTL), []
    c.controller, c.seq, c.mac, c.resp, c.pump = 1, 0, bytes(6), [], lambda until, want: response
    c.s = types.SimpleNamespace(send=sent.append)
    status = call(c).get("st")
    return status, [f[15] & 0x0F if f[14] == 0xFC else int.from_bytes(f[36:38], "big") & 0x7FFF for f in sent]


def main():
    rows = [(f"{name}, no response", answers(call, None), (None, want)) for name, (call, want) in SENT.items()]
    rows += [(f"{name}, SUCCESS with {n} bytes", answers(call, (0, 0, {"payload": bytes(n)}))[0], want)
             for name, (call, whole) in CUT.items() for n, want in ((whole, 0), (whole - 1, None))]
    for name, got, want in rows:
        print(f"{'ok  ' if got == want else 'FAIL'} {name}: {got}, want {want}")
    return 1 if any(got != want for _, got, want in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
