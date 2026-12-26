#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""rate-readmit.py - outputs refused at a low link rate are admitted when the rate rises, with no link loss (#272).

run-netns-rate-readmit.sh puts a file of its own where milan-ctrld reads veth0's speed. It says 10 Mb/s when the
outputs are declared, so no audio stream fits (Milan v1.2 4.3.3.2) and each is declared Talker Failed. Then it says
1000 Mb/s, and the link stays up throughout.

Two runs of milan-ctrld:
one: STREAM_OUTPUT 0 alone, with a Listener that waits for it (Asking Failed). Nothing else is declared or withdrawn,
     so only the new rate can make SRP look again. Its Listener then turns Ready and the output is licensed.
all: all five STREAM_OUTPUTs, no Listener. The four audio outputs are refused; CRF fits at either rate.

In each, within WITHIN_S of the new rate every declared output is a Talker Advertise on the wire, the refused ones'
Talker Failed is withdrawn, and the slope SRP admits and the cbs qdisc's are the sum. The log shows no link loss.

usage: rate-readmit.py --dut IF --peer IF --ctrld PATH --dp PATH --entity PATH --tmp DIR --speed FILE
Prints "rate-readmit: PASS" or "rate-readmit: FAIL (n failed)"; the exit status is 0 only for PASS.
"""
import argparse
import os
import re
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import peer  # noqa: E402
import shaper  # noqa: E402
import srp  # noqa: E402

ASKING_FAILED = 1
# the rate is read again 1 s after the last reading, the declarations go out with the next JoinTime (0.2 s)
WITHIN_S = 3.0
DOMAIN = srp.msrp_message(srp.DOMAIN, 4, srp.vector(struct.pack(">BBH", 6, 3, 2), [srp.JOIN_IN]))


class Outputs:
    """What the wire shows of the first `count` outputs' Talker declarations since a moment."""

    def __init__(self, mrp, mac: int, count: int):
        self.mrp, self.streams = mrp, [mac << 16 | n for n in range(count)]

    def _sent(self, attr: int, events: tuple, since: float) -> list:
        return [n for n, stream in enumerate(self.streams)
                if any(v["attr"] == attr and v["event"] in events and v["stream_id"] == stream
                       for v in self.mrp.values(srp.MSRP, since) if v["attr"] in (srp.TALKER_ADVERTISE, srp.TALKER_FAILED))]

    def advertised(self, since: float) -> list:
        return self._sent(srp.TALKER_ADVERTISE, srp.DECLARED, since)

    def failed(self, since: float) -> list:
        return self._sent(srp.TALKER_FAILED, srp.DECLARED, since)

    def failed_withdrawn(self, since: float) -> list:
        return self._sent(srp.TALKER_FAILED, (srp.LV,), since)


def until(seen, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while not seen():
        if time.monotonic() >= end:
            return False
        time.sleep(0.02)
    return True


def listen(mrp, stream: int, declaration: int) -> None:
    mrp.send(srp.MSRP, srp.msrpdu(DOMAIN, srp.msrp_message(
        srp.LISTENER, 8, srp.vector(struct.pack(">Q", stream), [srp.JOIN_IN], [declaration]))))


def check_run(g, a, name: str, count: int, waiting: bool, wire, mrp, mac: int, gptp: str) -> None:
    """One run: `count` outputs declared at 10 Mb/s, then the rate rises; `waiting`: a Listener for output 0."""
    shm = f"/milan-dp-readmit-{name}-{os.getpid()}"
    log_path = os.path.join(a.tmp, f"ctrld-{name}.log")
    speed, outputs = Path(a.speed), Outputs(mrp, mac, count)
    eid = (mac >> 24) << 40 | 0xFFFE << 24 | mac & 0xFFFFFF
    kbps = shaper.SOURCE_KBPS[:count]
    refused = [n for n, k in enumerate(kbps) if k > 7500]       # three quarters of 10 Mb/s
    fits = sum(k for k in kbps if k <= 7500)

    def slope() -> int:
        return int(peer.milan_dp(a.dp, shm).get("idle_slope_bps", -1))

    def source0(word: str) -> bool:
        return word in peer.milan_dp(a.dp, shm).get("source0", "")

    speed.write_text("10\n")
    with open(log_path, "w") as log:
        proc = subprocess.Popen([a.ctrld, "-i", a.dut, "-e", a.entity, "-g", gptp, "-d", shm, "-N", "none", "-v",
                                 "-Q", shaper.PARENT], stdout=log, stderr=log)
        try:
            until(lambda: peer.milan_dp(a.dp, shm).get("maap_valid") == "1", 10.0)
            start = time.monotonic()
            shaper.probe_outputs(wire, eid, count, 0x7300)
            if waiting:
                listen(mrp, outputs.streams[0], ASKING_FAILED)
            until(lambda: outputs.failed(start) == refused and slope() == fits * 1000, 3.0)
            time.sleep(1.5)         # past a second reading of the unchanged rate
            g.check(f"{name}: at 10 Mb/s outputs {refused} are declared Talker Failed and the slope is {fits} kb/s",
                    outputs.failed(start) == refused and slope() == fits * 1000 and
                    not set(outputs.advertised(start)) & set(refused),
                    f"failed {outputs.failed(start)}, advertised {outputs.advertised(start)}, slope {slope()}")
            if waiting:
                listen(mrp, outputs.streams[0], ASKING_FAILED)
            rise = time.monotonic()
            speed.write_text("1000\n")
            came = until(lambda: set(refused) <= set(outputs.advertised(rise)) and slope() == sum(kbps) * 1000,
                         WITHIN_S)
            took = time.monotonic() - rise
            g.check(f"{name}: within {WITHIN_S:.0f} s of 1000 Mb/s they are declared Talker Advertise, the slope is "
                    f"{sum(kbps)} kb/s", came, f"{took:.2f} s, {outputs.advertised(rise)}, slope {slope()}")
            g.check(f"{name}: their Talker Failed is withdrawn", until(
                lambda: outputs.failed_withdrawn(rise) == refused, 1.0), str(outputs.failed_withdrawn(rise)))
            qdisc = shaper.wait_cbs(a.dut, shaper.expected(sum(kbps)))
            g.check(f"{name}: the cbs qdisc has that slope", qdisc is not None and qdisc["idleslope"] == sum(kbps),
                    str(qdisc))
            if waiting:
                listen(mrp, outputs.streams[0], srp.READY)
                g.check(f"{name}: the Listener turns Ready and output 0 is licensed",
                        until(lambda: source0("licensed:1"), 2.0), "source0 not licensed" if source0("licensed:0") else "")
        finally:
            proc.terminate()
            shaper.wait_exit(proc, 5)
            Path("/dev/shm" + shm).unlink(missing_ok=True)
    said = re.findall(r"^SRP: link (up|down), (\d+) Mb/s", Path(log_path).read_text(), re.M)
    g.check(f"{name}: the link was never lost: one line for the new rate", said == [("up", "1000")], str(said))


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("--dut", "--peer", "--ctrld", "--dp", "--entity", "--tmp", "--speed"):
        ap.add_argument(k, required=True)
    a = ap.parse_args()
    g = peer.Grader()
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0) as probe:
        probe.bind((a.dut, 0))
        dut_mac = probe.getsockname()[4]
    mac = peer.mac_int(dut_mac)
    gptp = f"flexptpd-readmit-{os.getpid()}"
    ptp = peer.FakeFlexptpd(gptp, peer.mac_int(dut_mac[:3] + b"\xff\xfe" + dut_mac[3:]))  # noqa: F841 (kept alive)
    wire, mrp = peer.Wire(a.peer, dut_mac), srp.Mrp(a.peer, dut_mac)
    try:
        check_run(g, a, "one", 1, True, wire, mrp, mac, gptp)
        check_run(g, a, "all", len(shaper.SOURCE_KBPS), False, wire, mrp, mac, gptp)
    finally:
        mrp.stop = True
    print(f"rate-readmit: {'FAIL (%d failed)' % g.failed if g.failed else 'PASS'}")
    return 1 if g.failed else 0


if __name__ == "__main__":
    sys.exit(main())
