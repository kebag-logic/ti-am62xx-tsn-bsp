#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""shaper.py - the class A cbs qdisc's idle slope follows what SRP admits.

SRP admits each declared Talker's bandwidth, and the sum is the idle slope of the class A credit-based shaper
(IEEE 802.1Q-2018 34.3, 8.6.8.2; Milan v1.2 4.3.3.2). milan-ctrld -Q sets it on the cbs qdisc avb-shaper.sh
creates; here run-netns-shaper.sh creates it on veth0 (software, offload 0), at a marker rate no step expects.

Steps: nothing declared, so the slope is 0; a PROBE_TX_COMMAND to STREAM_OUTPUT 0 declares it (16576 kb/s, Milan
v1.2 Table 4.4); to the four others too (71936 kb/s in all). At each step the qdisc's idle slope, send slope and
credits (Annex L, 1522-octet frames, the -L 1000 link) must match the idle slope milan-ctrld published. Then a
Listener Ready licenses source 0: the slope already carries its bandwidth, and licensing leaves it as it was. Last,
the Listener leaves and the probes' answers age out (15 s, acmp.c acmp_declaring), so every declaration is withdrawn
and the published slope falls to 0. The qdisc's must fall about 1 s later, not at once: the withdrawn streams' last
frames leave at the slope that carries them first (milan-ctrld SHAPER_DECREASE_HOLD_MS).

milan-ctrld then runs once more without -L, so it reads the link rate itself, and the link goes down and up with all
five declared. The line it logs for the return must name the slope the qdisc has then, which it still holds, and beside
it the 0 b/s SRP admits.

usage: shaper.py --dut IF --peer IF --ctrld PATH --dp PATH --entity PATH --tmp DIR [--no-shaper]
--no-shaper runs milan-ctrld without -Q: the plant. The qdisc then keeps its marker rate, and every qdisc
check must fail.
Prints "shaper: PASS" or "shaper: FAIL (n failed)"; the exit status is 0 only for PASS.
"""
import argparse
import json
import os
import re
import socket
import struct
import runpy
from pathlib import Path as _ExitPath
wait_exit = runpy.run_path(str(_ExitPath(__file__).with_name("process_exit.py")))["wait_exit"]
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import peer  # noqa: E402
import srp  # noqa: E402

PARENT = "100:2"
LINK_KBPS = 1_000_000
MAX_FRAME_OCTETS = 1522
# Milan v1.2 Table 4.4 at 48 kHz, class A: AAF PCM32 8 channels each, and CRF
SOURCE_KBPS = (16576, 16576, 16576, 16576, 5632)


def reserved_bps(dp: dict) -> list:
    """Each source's reserved rate in milan-dp's view, in bit/s: what SRP holds of the link for it."""
    lines = [dp.get(f"source{n}", "") for n in range(len(SOURCE_KBPS))]
    return [int(line.partition(" reserved:")[2].split()[0]) if " reserved:" in line else None for line in lines]


def publications(shm: str) -> int:
    """How often the datapath block was written: its sequence number (shmblk.h), 2 a time."""
    with open("/dev/shm" + shm, "rb") as f:
        return struct.unpack_from("<I", f.read(12), 8)[0] // 2


def probe_outputs(wire, eid: int, count: int, seq: int) -> None:
    """A PROBE_TX_COMMAND to each of the first `count` STREAM_OUTPUTs: it declares their Talkers."""
    for n in range(count):
        wire.send(peer.ADP_ACMP_MC, peer.acmpdu(peer.PROBE_TX_CMD, controller=peer.CONTROLLER, talker=eid,
                                                listener=peer.LISTENER_PEER, tuid=n, luid=0, seq=seq + n))


def check_link_loss(g, a, shm: str, wire, eid: int) -> None:
    """All five declared again, then the cable is out: in every reading the reservations add up to the slope, and once
    that is 0 no source holds anything. The declarations may be gone a reading before."""
    full = [k * 1000 for k in SOURCE_KBPS]
    probe_outputs(wire, eid, len(full), 0x7180)
    end = time.monotonic() + 5.0
    while time.monotonic() < end and reserved_bps(peer.milan_dp(a.dp, shm)) != full:
        time.sleep(0.02)
    before = reserved_bps(peer.milan_dp(a.dp, shm))
    subprocess.run(["ip", "link", "set", a.peer, "down"], check=True)
    readings = []
    end = time.monotonic() + 10.0
    while time.monotonic() < end and (not readings or readings[-1][1] != 0):
        dp = peer.milan_dp(a.dp, shm)
        readings.append((reserved_bps(dp), int(dp["idle_slope_bps"])))
    subprocess.run(["ip", "link", "set", a.peer, "up"], check=True)     # for the next run on this pair
    g.check("the link is lost with all five declared: each reading's reservations are its slope, at 0 all are gone",
            before == full and all(sum(held) == slope for held, slope in readings) and
            readings[-1] == ([0] * len(full), 0), f"{before}, then {len(readings)} readings to {readings[-1]}")


def check_rate_line(g, a, args: list, shm: str, wire, eid: int) -> None:
    """The slope in the line for a changed link rate, against the qdisc's, while the two slopes milan-ctrld knows differ:
    the link is back inside the hold before the lower one."""
    path = os.path.join(a.tmp, "ctrld-rate.log")

    def lines() -> list:
        return re.findall(r"^SRP: link (up|down), (\d+) Mb/s, class A idle slope (\d+) b/s(?:, (\d+) b/s admitted)?$",
                          open(path).read(), re.M)

    def wait_lines(n: int) -> None:
        end = time.monotonic() + 3.0
        while time.monotonic() < end and len(lines()) < n:
            time.sleep(0.01)

    full = sum(SOURCE_KBPS)
    with open(path, "w") as log:
        proc = subprocess.Popen(args, stdout=log, stderr=log)
        try:
            for _ in range(200):
                if peer.milan_dp(a.dp, shm).get("maap_valid") == "1":
                    break
                time.sleep(0.05)
            probe_outputs(wire, eid, len(SOURCE_KBPS), 0x7280)
            wait_cbs(a.dut, expected(full))
            subprocess.run(["ip", "link", "set", a.peer, "down"], check=True)
            wait_lines(1)
            time.sleep(0.15)                # SRP withdraws the declarations; the qdisc holds their slope for 1 s
            subprocess.run(["ip", "link", "set", a.peer, "up"], check=True)
            wait_lines(2)
            at_return = cbs_of(a.dut)
        finally:
            proc.terminate()
            wait_exit(proc, 5)
    said = lines()
    g.check("the link is back within the hold: one line for the loss, at 10 Mb/s, and one for the return, with the "
            "qdisc's slope and the 0 b/s admitted",
            [x[:2] for x in said] == [("down", "10"), ("up", "1000")] and at_return is not None
            and at_return["idleslope"] == full and said[1][2:] == (str(full * 1000), "0"), f"{said}, {at_return}")


def cbs_of(dev: str) -> dict | None:
    """The cbs qdisc at PARENT on dev, as tc reports it."""
    out = subprocess.run(["tc", "-j", "qdisc", "show", "dev", dev], capture_output=True, text=True, check=True)
    for q in json.loads(out.stdout):
        if q.get("kind") == "cbs" and q.get("parent") == PARENT:
            return q["options"]
    return None


def expected(idle_kbps: int) -> dict:
    """The qdisc's parameters for an idle slope, as 802.1Q-2018 Annex L derives them."""
    send = idle_kbps - LINK_KBPS
    return {"idleslope": idle_kbps, "sendslope": send,
            "hicredit": -(-MAX_FRAME_OCTETS * idle_kbps // LINK_KBPS),
            "locredit": MAX_FRAME_OCTETS * send // LINK_KBPS}


def wait_cbs(dev: str, want: dict, timeout: float = 3.0) -> dict | None:
    """The cbs options once they match want, or the last seen after timeout."""
    end = time.monotonic() + timeout
    got = cbs_of(dev)
    while time.monotonic() < end:
        got = cbs_of(dev)
        if got is not None and all(got.get(k) == v for k, v in want.items()):
            break
        time.sleep(0.05)
    return got


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("--dut", "--peer", "--ctrld", "--dp", "--entity", "--tmp"):
        ap.add_argument(k, required=True)
    ap.add_argument("--no-shaper", action="store_true")
    a = ap.parse_args()
    g = peer.Grader()
    probe = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0)
    probe.bind((a.dut, 0))
    dut_mac = probe.getsockname()[4]
    probe.close()
    eid = peer.mac_int(dut_mac[:3] + b"\xff\xfe" + dut_mac[3:])
    shm = f"/milan-dp-shaper-{os.getpid()}"
    gptp_name = f"flexptpd-shaper-{os.getpid()}"
    ptp = peer.FakeFlexptpd(gptp_name, eid)  # noqa: F841 (kept alive for the run)
    wire = peer.Wire(a.peer, dut_mac)
    mrp = srp.Mrp(a.peer, dut_mac)
    args = [a.ctrld, "-i", a.dut, "-e", a.entity, "-g", gptp_name, "-d", shm, "-N", "none", "-L", "1000", "-v"]
    if not a.no_shaper:
        args += ["-Q", PARENT]
    log_path = os.path.join(a.tmp, "ctrld-shaper.log")
    log = open(log_path, "w")
    proc = subprocess.Popen(args, stdout=log, stderr=log)
    try:
        for _ in range(200):
            if peer.milan_dp(a.dp, shm).get("maap_valid") == "1":
                break
            time.sleep(0.05)
        got = wait_cbs(a.dut, expected(0))
        g.check("nothing declared: the class A idle slope is 0", got is not None and got["idleslope"] == 0, str(got))
        steps = ((1, "STREAM_OUTPUT 0 declared"), (5, "all five STREAM_OUTPUTs declared"))
        for probed, what in steps:
            probe_outputs(wire, eid, probed, 0x7100 + 8 * probed)
            kbps = sum(SOURCE_KBPS[:probed])
            want = expected(kbps)
            got = wait_cbs(a.dut, want)
            dp = peer.milan_dp(a.dp, shm)
            published = dp.get("idle_slope_bps")
            g.check(f"{what}: the cbs qdisc's idle slope, send slope and credits for {kbps} kb/s "
                    "(802.1Q-2018 34.3, Annex L)", got is not None and all(got.get(k) == v for k, v in want.items()),
                    f"{got} against {want}")
            g.check(f"{what}: the idle slope milan-ctrld published, {kbps} kb/s", published == str(kbps * 1000),
                    str(published))
            each = [k * 1000 if n < probed else 0 for n, k in enumerate(SOURCE_KBPS)]
            held = reserved_bps(dp)
            g.check(f"{what}: each source's reserved rate {each} b/s, together the slope of the same reading",
                    held == each and str(sum(held)) == published, f"{held}, slope {published}")
        # each publication makes the media threads copy the block: none without a change
        before = publications(shm)
        time.sleep(1.0)
        more = publications(shm) - before
        g.check("nothing changes for 1 s: the datapath block is not written again", more == 0, f"{more} times")
        # a Listener Ready for STREAM_OUTPUT 0 licenses it, under a slope that already has its bandwidth
        domain = srp.msrp_message(srp.DOMAIN, 4, srp.vector(struct.pack(">BBH", 6, 3, 2), [srp.JOIN_IN]))
        ready = srp.msrp_message(srp.LISTENER, 8, srp.vector(struct.pack(">Q", peer.mac_int(dut_mac) << 16),
                                                             [srp.JOIN_IN], [srp.READY]))
        licensed = False
        for _ in range(60):
            mrp.send(srp.MSRP, srp.msrpdu(domain, ready))
            time.sleep(0.05)
            licensed = "licensed:1" in peer.milan_dp(a.dp, shm).get("source0", "")
            if licensed:
                break
        got = cbs_of(a.dut)
        g.check("a Listener Ready licenses source 0 under the slope of the five declared, unchanged",
                licensed and got is not None and got["idleslope"] == sum(SOURCE_KBPS),
                f"licensed {licensed}, {got}")
        # the Listener leaves; with the probes' answers aged out, every declaration is withdrawn
        leave = srp.msrp_message(srp.LISTENER, 8, srp.vector(struct.pack(">Q", peer.mac_int(dut_mac) << 16),
                                                             [srp.LV], [srp.READY]))
        for _ in range(3):
            mrp.send(srp.MSRP, srp.msrpdu(domain, leave))
            time.sleep(0.1)
        published_at = lowered_at = left = None
        end = time.monotonic() + 30.0
        # the qdisc first: milan-ctrld publishes the slope before it sets the qdisc, so a qdisc seen at 0 before the
        # published slope is a fall with no hold
        while time.monotonic() < end and (published_at is None or lowered_at is None):
            now = time.monotonic()
            got = cbs_of(a.dut)
            if lowered_at is None and got is not None and got["idleslope"] == 0:
                lowered_at = now
            if published_at is None:
                dp = peer.milan_dp(a.dp, shm)
                if dp.get("idle_slope_bps") == "0":
                    published_at, left = now, reserved_bps(dp)
            time.sleep(0.02)
        g.check("every declaration withdrawn: the published slope falls to 0", published_at is not None,
                "it did not in 30 s" if published_at is None else "it did")
        g.check("and in the first reading with it at 0 no source holds anything of the link",
                left == [0] * len(SOURCE_KBPS), str(left))
        held = lowered_at - published_at if published_at is not None and lowered_at is not None else None
        g.check("the qdisc's slope falls 0.8 to 2.5 s after the published one, once the withdrawn streams' frames "
                "have left", held is not None and 0.8 <= held <= 2.5,
                f"{held:+.2f} s after it" if held is not None else f"the qdisc did not fall: {got}")
        check_link_loss(g, a, shm, wire, eid)
    finally:
        mrp.stop = True
        proc.terminate()
        wait_exit(proc, 5)
        log.close()
        try:
            os.unlink("/dev/shm" + shm)
        except OSError:
            pass
    if not a.no_shaper:
        check_rate_line(g, a, [x for x in args if x not in ("-L", "1000")], shm, wire, eid)
        os.unlink("/dev/shm" + shm)
    if g.failed:
        print(open(log_path).read()[-2000:], end="")
    print(f"shaper: {'FAIL (%d failed)' % g.failed if g.failed else 'PASS'}")
    return 1 if g.failed else 0


if __name__ == "__main__":
    sys.exit(main())
