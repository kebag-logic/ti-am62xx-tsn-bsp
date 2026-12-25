#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""aecp-ctl-test.py: what aecp-ctl.py puts on the wire when no response comes, with no socket or network.

    aecp-ctl-test.py      exit 0: each operation sent as stated

A BIND_RX is sent once: a lost reply must not make a second bind without its SET and GET (the runner's
retry repeats both). UNBIND_RX and GET_RX_STATE are sent twice; each AECP command three times, a
SET_STREAM_FORMAT then its read back.
"""
import os
import runpy
import sys
import types

H = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TALKER, LISTENER = "020000fffe000003", "020000fffe000002"


def controller():
    """aecp-ctl's Ctl with its socket a list of the frames sent, and no response ever."""
    ctl = runpy.run_path(os.path.join(H, "aecp-ctl.py"))["Ctl"]
    c = object.__new__(ctl)
    c.controller, c.seq, c.mac, c.resp, sent = 1, 0, bytes(6), [], []
    c.s = types.SimpleNamespace(send=sent.append)
    c.pump = lambda until, want: None
    return c, sent


def kinds(sent):
    """Each frame's subtype and message type: ACMP 0xfc with its message, AECP 0xfb with its command."""
    return [("acmp", f[15] & 0x0f) if f[14] == 0xFC else ("aecp", int.from_bytes(f[36:38], "big") & 0x7FFF)
            for f in sent]


def main():
    bad = 0
    for name, call, want in [
            ("bind", lambda c: c.acmp(6, TALKER, 0, LISTENER, 1), [("acmp", 6)]),
            ("unbind", lambda c: c.acmp(8, TALKER, 0, LISTENER, 1), [("acmp", 8)] * 2),
            ("rx", lambda c: c.acmp(10, "0" * 16, 0, LISTENER, 1), [("acmp", 10)] * 2),
            ("setfmt", lambda c: c.setfmt(LISTENER, "in", 1, "0205022002006000"), [("aecp", 8)] * 3 + [("aecp", 9)] * 3),
            ("getfmt", lambda c: c.getfmt(LISTENER, "in", 1), [("aecp", 9)] * 3)]:
        c, sent = controller()
        r = call(c)
        got = kinds(sent)
        ok = got == want and r.get("st") is None
        bad += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name}: sent {got}" + ("" if ok else f", want {want}; answered {r}"))
    print(f"aecp-ctl-test: {'all as stated' if not bad else f'{bad} not as stated'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
