#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""edit_startup.py - map edits through milan-mediad's start (run-netns-maps.sh).

A controller may change the maps at any time (Milan v1.2 5.3.9.1, 5.3.10.1).
milan-bridge.sh starts milan-ctrld before milan-mediad, and milan-mediad
creates its media block before it first reports its streams. This controller
waits until the entity answers GET_AUDIO_MAP on the port, touches READY, then
for SECONDS removes and adds back one mapping of the port, one command after
another. Every command must be answered SUCCESS, through the media block's
creation and first reports; at the end the mapping is back.

usage: edit_startup.py IFACE DUT_MAC input|output READY SECONDS
"""
from __future__ import annotations
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import aecp  # noqa: E402
import peer  # noqa: E402

ROW = (0, 7, 7, 0)      # stream 0 channel 7 on cluster offset 7: a default row


def main() -> int:
    iface, mac_text, side, ready, seconds = sys.argv[1:6]
    mac = bytes.fromhex(mac_text.replace(":", ""))
    port = aecp.D_STREAM_PORT_INPUT if side == "input" else aecp.D_STREAM_PORT_OUTPUT
    name = "STREAM_PORT_INPUT 0" if side == "input" else "STREAM_PORT_OUTPUT 0"
    wire = peer.Wire(iface, mac)
    wire.control_only()
    ctl = aecp.Controller(wire, mac, peer.mac_int(mac[:3] + b"\xff\xfe" + mac[3:]), (peer.CONTROLLER,))
    try:
        end = time.monotonic() + 10
        while aecp.audio_map(ctl, port, 0) is None and time.monotonic() < end:
            time.sleep(0.1)
        if aecp.audio_map(ctl, port, 0) is None:
            print(f"[FAIL] edits through milan-mediad's start, {name}: the entity never answered GET_AUDIO_MAP")
            return 1
        Path(ready).touch()
        statuses, n, t0 = {}, 0, time.monotonic()
        while time.monotonic() - t0 < float(seconds) or n % 2:
            cmd = aecp.REMOVE_AUDIO_MAPPINGS if n % 2 == 0 else aecp.ADD_AUDIO_MAPPINGS
            st = aecp.map_edit(ctl, cmd, port, 0, [ROW])
            statuses[st] = statuses.get(st, 0) + 1
            n += 1
        rows = aecp.audio_map(ctl, port, 0)
        ok = set(statuses) == {aecp.SUCCESS} and rows is not None and ROW in rows
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {n} edits (REMOVE_AUDIO_MAPPINGS and ADD_AUDIO_MAPPINGS in turn) "
              f"through milan-mediad's start, every one SUCCESS, the mapping back at the end: statuses {statuses}, "
              f"{'back' if rows is not None and ROW in rows else 'not back'}")
        return 0 if ok else 1
    finally:
        ctl.stop = wire.stop = True


if __name__ == "__main__":
    sys.exit(main())
