#!/usr/bin/env python3
# Usage: python3 talker-return.py --dut IFACE --peer IFACE --build DIRECTORY --entity FILE --tmp DIRECTORY
# Requires the isolated veth namespace prepared by its run-netns harness.
# Reads wire traffic, daemon state and logs; reports checks.
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""talker-return.py - a talker that comes back, on its old address or a new one, is heard again (#269).

The peer plays a talker with five STREAM_OUTPUTs, bound to STREAM_INPUT 0 to 4, the CRF input too, and its ADP. It
"restarts" by sending an available_index that did not go up, departs with ENTITY_DEPARTING, or falls silent past its
valid_time (Milan v1.2 5.6.4.5.2 to 5.6.4.5.4). It answers PROBE_TX_COMMAND with the addresses it has at that moment.

Without SRP (milan-ctrld -n), milan-mediad receiving outputs 0 and 1:

  missed ADP      the index goes up by two: no probe, nothing moves
  restart         outputs 0 and 2 keep their address, the others move: each input probes once within PROBE_S. The
                  inputs whose address stayed never stop, and STREAM_INPUT 0's counters show no gap in a stream that
                  went on
  departed        no probe while it is away, the streams still received; back on new addresses, output 3 at first
                  without one (TALKER_DEST_MAC_FAIL, its MAAP still probing): all five follow
  silent          past its valid_time, then back on the same addresses: probed again, nothing moves; and once more
                  when it sends the same available_index twice, a restart right after its first ENTITY_AVAILABLE
  hidden          a restart or departure with the next ENTITY_AVAILABLE right behind it, both waiting when milan-ctrld
                  looks: probed once, and the new address followed. So for a valid_time that ran out just before the
                  next ENTITY_AVAILABLE (to the millisecond: test_talker_watch.c)
  and bound       a restart and a BIND_RX of one input in one go: the restart is not news for the new binding
  refused         a restart in an ADPDU ACMP refuses, on another interface of the talker, or lost before ACMP: no
                  probe, and the next good one does it. A restart naming another grandmaster is a departure (5.6.4.5.2):
                  no probe until the talker is discovered again
  bound anew      while the talker is away and answers nothing: UNBIND_RX, BIND_RX to another output of it, to another
                  talker and back, and UNBIND_RX with BIND_RX to the same output each end the stream at once, the last
                  two served in one go

With SRP, the talker's Advertise is what counts: a restart in ADP alone probes nothing, and an Advertise withdrawn for
one on a new address moves the input there.

Exit 0 and "talker-return: PASS" when every check passes.
"""
import argparse
import importlib.util
import os
import re
import runpy
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
wait_exit = runpy.run_path(str(HERE / "process_exit.py"))["wait_exit"]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


counters = load("counters")
srp = load("srp")
aecp, peer = counters.aecp, counters.peer

INPUTS = range(5)                               # the four AAF inputs and the CRF input
OTHER_TALKER = peer.TALKER_PEER + 0x100         # answers nothing
VALID_LONG, VALID_SHORT = 31, 1                 # valid_time, in units of 2 s
PROBE_S = 1.5                                   # TMR_DELAY draws 0 to 1 s (Milan v1.2 Table 5.29), and the host's share
RETRY_S = 6.0                                   # TMR_RETRY, 4 s, and the draw after it
QUIET_S = 1.5                                   # longer than the longest draw: a probe owed would have left
MEDIA_UNLOCKED, STREAM_INTERRUPTED, SEQ_NUM_MISMATCH, FRAMES_RX = 1, 2, 3, 11


def stream_of(uid: int) -> int:
    return peer.PEER_STREAM + uid


def address(uid: int, move: int) -> int:
    """Output uid's destination after `move` changes of the talker's MAAP range."""
    return peer.PEER_STREAM_DMAC + 0x10 * move + uid


class ReturningTalker:
    """The peer's talker: its ADP on request, and an answer to each probe with the address the output has then."""

    def __init__(self, wire: peer.Wire, listener: int, gm: int, domain: int):
        self.wire, self.listener, self.gm, self.domain = wire, listener, gm, domain
        self.dmac = {k: address(k, 0) for k in INPUTS}
        self.no_address: set[int] = set()       # outputs that answer their next probe TALKER_DEST_MAC_FAIL
        self.mute = False                       # answers no probe
        self.streams: dict[int, counters.Stream] = {}   # the outputs that send, on the address each has
        self.probes: list[tuple[float, int]] = []       # when, and the STREAM_INPUT
        self.stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def move(self, outputs, n: int) -> None:
        """These outputs on the address of the talker's nth MAAP range from now on."""
        for k in outputs:
            self.dmac[k] = address(k, n)
            if k in self.streams:
                self.streams[k].dmac = self.dmac[k].to_bytes(6, "big")

    def adp(self, msg: int, index: int, valid_time: int = VALID_LONG, gm: int | None = None, interface: int = 0,
            version: int = 0) -> float:
        """Send one ADPDU; the time just before it."""
        pdu = bytearray(peer.adpdu(msg, peer.TALKER_PEER))
        pdu[1] |= version << 4
        struct.pack_into(">H", pdu, 2, (valid_time << 11) | 56)
        struct.pack_into(">IQB", pdu, 36, index, self.gm if gm is None else gm, self.domain)
        struct.pack_into(">H", pdu, 54, interface)
        t = time.monotonic()
        self.wire.send(peer.ADP_ACMP_MC, bytes(pdu))
        return t

    def _answer(self, q: dict) -> None:
        uid = q["tuid"]
        found = uid not in self.no_address
        self.no_address.discard(uid)
        self.wire.send(peer.ADP_ACMP_MC, peer.acmpdu(
            peer.PROBE_TX_RSP, status=0 if found else 3, stream_id=stream_of(uid) if found else 0,
            controller=q["controller"], talker=peer.TALKER_PEER, listener=self.listener, tuid=uid, luid=q["luid"],
            dmac=self.dmac[uid] if found else 0, seq=q["seq"], vlan=2 if found else 0))

    def _run(self) -> None:
        seen = 0
        while not self.stop:
            with self.wire.lock:
                frames, seen = self.wire.frames[seen:], len(self.wire.frames)
            for t, f in frames:
                if not peer.is_sub(peer.SUB_ACMP, peer.PROBE_TX_CMD)(f):
                    continue
                q = peer.parse_acmp(f[14:])
                self.probes.append((t, q["luid"]))
                if q["talker"] == peer.TALKER_PEER and not self.mute:
                    self._answer(q)
            time.sleep(0.005)

    def probed(self, since: float) -> list[int]:
        return sorted(luid for t, luid in self.probes if t >= since)

    def close(self) -> None:
        self.stop = True
        self.thread.join(timeout=1)


class Listener:
    """milan-ctrld under test: what it publishes for each input, and what its log says of it."""

    def __init__(self, a, name: str, gptp_name: str, *options: str):
        self.a, self.shm, self.media = a, f"/milan-dp-{name}-{os.getpid()}", f"/milan-media-{name}-{os.getpid()}"
        self.log_path = os.path.join(a.tmp, f"ctrld-{name}.log")
        self.log = open(self.log_path, "w")
        self.proc = subprocess.Popen([os.path.join(a.build, "milan-ctrld"), "-i", a.dut, "-e", a.entity, "-g",
                                      gptp_name, "-d", self.shm, "-m", self.media, "-N", "none", "-v", *options],
                                     stdout=self.log, stderr=self.log)

    def sinks(self) -> dict[int, tuple[int, int]]:
        """Each input's (listening, destination)."""
        dp = peer.milan_dp(os.path.join(self.a.build, "milan-dp"), self.shm)
        found = {k: re.search(r"dest_mac:([0-9a-f]+) .*listening:(\d)", dp.get(f"sink{k}", "")) for k in INPUTS}
        return {k: (int(m[2]), int(m[1], 16)) if m else (0, 0) for k, m in found.items()}

    def wait_sinks(self, want: dict[int, tuple[int, int]], timeout: float) -> tuple[bool, float]:
        """Whether the inputs named come to be as wanted, and after how long."""
        t = time.monotonic()
        while time.monotonic() - t < timeout:
            now = self.sinks()
            if all(now[k] == v for k, v in want.items()):
                return True, time.monotonic() - t
            time.sleep(0.02)
        return False, timeout

    def moves(self) -> dict[int, int]:
        """How often each input's stream went away or moved until now, however shortly: from the log, where the same
        stream published again is no move."""
        text = Path(self.log_path).read_text()
        said = {k: re.findall(rf"^sink {k}: (stopped|listening to stream .*)$", text, re.M) for k in INPUTS}
        return {k: sum(a != b for a, b in zip(["stopped", *v], v)) for k, v in said.items()}

    def in_one_go(self, send) -> None:
        """Hold milan-ctrld while `send` puts its frames on the wire, so they all wait when it looks again."""
        self.proc.send_signal(signal.SIGSTOP)
        os.waitpid(self.proc.pid, os.WUNTRACED)
        try:
            send()
            time.sleep(0.02)
        finally:
            self.proc.send_signal(signal.SIGCONT)

    def close(self) -> None:
        self.proc.terminate()
        try:
            wait_exit(self.proc, 5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()
        for name in (self.shm, self.media):
            Path("/dev/shm" + name).unlink(missing_ok=True)


def send_command(wire: peer.Wire, eid: int, msg: int, talker: int, k: int, output: int, seq: int) -> None:
    wire.send(peer.ADP_ACMP_MC, peer.acmpdu(msg, controller=peer.CONTROLLER, talker=talker, listener=eid, tuid=output,
                                            luid=k, seq=seq))


def answered(wire: peer.Wire, msg: int, seq: int, since: float) -> bool:
    r = wire.wait(lambda f: peer.is_sub(peer.SUB_ACMP, msg + 1)(f) and peer.parse_acmp(f[14:])["seq"] == seq, 1.0,
                  since)
    return r is not None and peer.parse_acmp(r[1][14:])["status"] == 0


def command(wire: peer.Wire, eid: int, msg: int, talker: int, k: int, output: int, seq: int) -> bool:
    """A BIND_RX or UNBIND_RX of STREAM_INPUT k and this output of the talker, answered with SUCCESS."""
    t = time.monotonic()
    send_command(wire, eid, msg, talker, k, output, seq)
    return answered(wire, msg, seq, t)


def received(dmacs: dict[int, int]) -> dict[int, tuple[int, int]]:
    return {k: (1, d) for k, d in dmacs.items()}


def check_missed(g, dut: Listener, talker: ReturningTalker) -> None:
    before = dut.moves()
    t = talker.adp(peer.ADP_AVAILABLE, 11)
    talker.adp(peer.ADP_AVAILABLE, 13)
    time.sleep(QUIET_S)
    g.check("one ENTITY_AVAILABLE missed: no probe, no input moves", not talker.probed(t) and dut.moves() == before,
            f"probed {talker.probed(t)}, moves {before} -> {dut.moves()}")


def check_restart(g, dut: Listener, talker: ReturningTalker, c) -> None:
    """Outputs 1, 3 and 4 come back on another address. The stream of output 0 goes on through it all, so whatever its
    counters show would be a gap the listener made."""
    before, was = dut.moves(), counters.read(c, 0)
    talker.move((1, 3, 4), 1)
    t = talker.adp(peer.ADP_AVAILABLE, 0)
    ok, took = dut.wait_sinks(received(talker.dmac), PROBE_S)
    time.sleep(max(0.0, t + QUIET_S - time.monotonic()))
    g.check(f"restart: each input probes its talker once within {PROBE_S} s", talker.probed(t) == list(INPUTS),
            f"probed {talker.probed(t)}")
    g.check(f"restart: the inputs of the moved outputs receive the new address within {PROBE_S} s", ok,
            f"after {took:.2f} s: {dut.sinks()}")
    now = dut.moves()
    g.check("restart: the inputs whose address stayed never stopped", now[0] == before[0] and now[2] == before[2],
            f"moves {before} -> {now}")
    time.sleep(0.5)
    then = counters.read(c, 0)
    same = len(was) == len(then) == 12 and all(was[j] == then[j] for j in (MEDIA_UNLOCKED, STREAM_INTERRUPTED,
                                                                        SEQ_NUM_MISMATCH))
    g.check("restart: STREAM_INPUT 0, its stream going on: no unlock, no interruption, no PDU missing",
            same and then[FRAMES_RX] > was[FRAMES_RX], f"{was} -> {then}")
    first = counters.read(c, 1)
    time.sleep(1.0)
    second = counters.read(c, 1)
    g.check("restart: STREAM_INPUT 1 receives frames on the new address",
            len(first) == len(second) == 12 and second[FRAMES_RX] > first[FRAMES_RX], f"{first} -> {second}")


def check_departed(g, dut: Listener, talker: ReturningTalker) -> None:
    before, was = dut.moves(), dut.sinks()
    t = talker.adp(peer.ADP_DEPARTING, 0)
    time.sleep(QUIET_S)
    g.check("departed: no probe while the talker is away, every stream still received",
            not talker.probed(t) and dut.moves() == before and dut.sinks() == was,
            f"probed {talker.probed(t)}, {dut.sinks()}")
    talker.move(INPUTS, 2)
    talker.no_address = {3}
    talker.adp(peer.ADP_AVAILABLE, 0)
    ok, took = dut.wait_sinks(received({k: talker.dmac[k] for k in (0, 1, 2, 4)}), PROBE_S)
    g.check(f"back on new addresses: received within {PROBE_S} s", ok, f"after {took:.2f} s: {dut.sinks()}")
    ok, took = dut.wait_sinks(received(talker.dmac), RETRY_S)
    g.check(f"back, output 3 without an address at first: received within {RETRY_S} s", ok,
            f"after {took:.2f} s: {dut.sinks()}")


def check_silent(g, dut: Listener, talker: ReturningTalker) -> None:
    before = dut.moves()
    talker.adp(peer.ADP_AVAILABLE, 1, VALID_SHORT)
    time.sleep(2 * VALID_SHORT + 0.5)
    t = talker.adp(peer.ADP_AVAILABLE, 5)
    time.sleep(PROBE_S)
    g.check("silent past its valid_time, then back on the same addresses: probed again, no input moves",
            talker.probed(t) == list(INPUTS) and dut.moves() == before,
            f"probed {talker.probed(t)}, moves {before} -> {dut.moves()}")
    t = talker.adp(peer.ADP_AVAILABLE, 5)
    time.sleep(PROBE_S)
    g.check("an available_index that did not go up is a restart too: probed again, no input moves",
            talker.probed(t) == list(INPUTS) and dut.moves() == before,
            f"probed {talker.probed(t)}, moves {before} -> {dut.moves()}")


def check_hidden(g, dut: Listener, talker: ReturningTalker) -> None:
    """Two ADPDUs in one look of milan-ctrld's: the second shows a talker that is there and counting up."""
    available, departing = peer.ADP_AVAILABLE, peer.ADP_DEPARTING
    # the last index heard is 0: after the first pair, no index tells of the restart
    talker.adp(available, 0)
    time.sleep(QUIET_S)
    for n, (what, first, second) in enumerate((("a restart, then its next index", (available, 0), (available, 1)),
                                               ("a departure, then a higher index", (departing, 0), (available, 9)),
                                               ("a higher index, then a restart", (available, 10), (available, 0)))):
        talker.move(INPUTS, 3 + n)
        t = time.monotonic()
        dut.in_one_go(lambda: (talker.adp(*first), talker.adp(*second)))
        ok, took = dut.wait_sinks(received(talker.dmac), PROBE_S)
        time.sleep(max(0.0, t + QUIET_S - time.monotonic()))
        g.check(f"{what}, in one go: each input probes once, all on the new addresses within {PROBE_S} s",
                ok and talker.probed(t) == list(INPUTS), f"after {took:.2f} s, probed {talker.probed(t)}")


def check_hidden_expiry(g, dut: Listener, talker: ReturningTalker) -> None:
    """The talker's valid_time runs out and its next ENTITY_AVAILABLE comes, in one look: that renewal hides it."""
    talker.adp(peer.ADP_AVAILABLE, 1, VALID_SHORT)
    time.sleep(2 * VALID_SHORT - 0.4)
    talker.move(INPUTS, 6)
    t = time.monotonic()
    dut.in_one_go(lambda: (time.sleep(0.8), talker.adp(peer.ADP_AVAILABLE, 2)))
    ok, took = dut.wait_sinks(received(talker.dmac), 0.8 + PROBE_S)
    time.sleep(QUIET_S)
    g.check("silent past its valid_time, then the next index, in one go: each input probes once, all on the new "
            "addresses", ok and talker.probed(t) == list(INPUTS), f"after {took:.2f} s, probed {talker.probed(t)}")


def check_restart_and_bind(g, dut: Listener, talker: ReturningTalker, wire, eid: int) -> None:
    """A restart is news for the binding it finds, not for one made in the same look."""
    t = time.monotonic()
    dut.in_one_go(lambda: (talker.adp(peer.ADP_AVAILABLE, 0),
                           send_command(wire, eid, peer.BIND_RX_CMD, peer.TALKER_PEER, 2, 3, 0x7700)))
    bound = answered(wire, peer.BIND_RX_CMD, 0x7700, t)
    # the bind's probe leaves at once, a second one within the longest draw after its answer
    time.sleep(2 * QUIET_S)
    g.check("a restart and a BIND_RX of STREAM_INPUT 2 to another output, in one go: each input probes once",
            bound and talker.probed(t) == list(INPUTS), f"probed {talker.probed(t)}")
    bound = command(wire, eid, peer.BIND_RX_CMD, peer.TALKER_PEER, 2, 2, 0x7701)
    ok, _ = dut.wait_sinks(received(talker.dmac), 1.0)
    talker.adp(peer.ADP_AVAILABLE, 1)
    time.sleep(0.2)
    g.check("STREAM_INPUT 2 bound to its output again", bound and ok, str(dut.sinks()))


def check_refused(g, dut: Listener, talker: ReturningTalker) -> None:
    """A restart that ACMP does not take: no probe for it, and one for the next that it takes."""
    before = dut.moves()

    def lost() -> None:
        # the ADP channel admits 8 records at once, then one each 10 ms (its rate): the restart is behind them
        for index in range(100, 130):
            talker.adp(peer.ADP_AVAILABLE, index)
        talker.adp(peer.ADP_AVAILABLE, 0)

    for what, send in (("of another AVTP version", lambda: talker.adp(peer.ADP_AVAILABLE, 0, version=1)),
                       ("on the talker's other interface", lambda: talker.adp(peer.ADP_AVAILABLE, 0, interface=1)),
                       ("lost to the channel's rate", lambda: dut.in_one_go(lost))):
        t = time.monotonic()
        send()
        time.sleep(QUIET_S)
        quiet = talker.probed(t)
        t = talker.adp(peer.ADP_AVAILABLE, 0)
        time.sleep(PROBE_S)
        g.check(f"a restart in an ADPDU {what}: no probe; the next good one: probed once, no input moves",
                not quiet and talker.probed(t) == list(INPUTS) and dut.moves() == before,
                f"probed {quiet}, then {talker.probed(t)}, moves {before} -> {dut.moves()}")
    t = talker.adp(peer.ADP_AVAILABLE, 0, gm=peer.GM_B)
    time.sleep(QUIET_S)
    quiet = talker.probed(t)
    t = talker.adp(peer.ADP_AVAILABLE, 1)
    time.sleep(PROBE_S)
    g.check("a restart naming another grandmaster: no probe; the next naming ours: probed once, no input moves",
            not quiet and talker.probed(t) == list(INPUTS) and dut.moves() == before,
            f"probed {quiet}, then {talker.probed(t)}, moves {before} -> {dut.moves()}")


def check_bound_anew(g, dut: Listener, talker: ReturningTalker, c, wire, eid: int) -> None:
    bind, unbind, ours = peer.BIND_RX_CMD, peer.UNBIND_RX_CMD, peer.TALKER_PEER
    talker.adp(peer.ADP_DEPARTING, 0)
    talker.mute = True
    time.sleep(0.2)
    was = dut.sinks()
    g.check("away: every input still receives its stream", was == received(talker.dmac), str(was))

    def ended(k: int, what: str, done: bool) -> None:
        ok, took = dut.wait_sinks({k: (0, 0)}, 0.5)
        g.check(f"away, then {what}: STREAM_INPUT {k}'s stream ends at once", done and ok,
                f"after {took:.2f} s: {dut.sinks()[k]}")

    def pair(k: int, first: tuple, second: tuple, seq: int) -> bool:
        t = time.monotonic()
        dut.in_one_go(lambda: [send_command(wire, eid, msg, eid_, k, k, seq + n)
                               for n, (msg, eid_) in enumerate((first, second))])
        return answered(wire, first[0], seq, t) and answered(wire, second[0], seq + 1, t)

    ended(3, "UNBIND_RX", command(wire, eid, unbind, ours, 3, 3, 0x7601))
    ended(1, "BIND_RX to another output of the same talker", command(wire, eid, bind, ours, 1, 2, 0x7602))
    ended(2, "BIND_RX to another talker and back, in one go", pair(2, (bind, OTHER_TALKER), (bind, ours), 0x7610))
    ended(0, "UNBIND_RX and BIND_RX to the same output, in one go", pair(0, (unbind, ours), (bind, ours), 0x7620))
    time.sleep(0.5)
    frames = counters.read(c, 0)
    time.sleep(0.5)
    g.check("the old stream still sent: STREAM_INPUT 0's new binding counts none of it",
            frames == counters.read(c, 0) == [0] * 12, str(frames))
    g.check("STREAM_INPUT 4, not bound anew, still receives its stream", dut.sinks()[4] == was[4], str(dut.sinks()[4]))


def settle(g, dut: Listener, talker: ReturningTalker, wire, eid: int, inputs) -> bool:
    ok = all([command(wire, eid, peer.BIND_RX_CMD, peer.TALKER_PEER, k, k, 0x7500 + k) for k in inputs])
    ok = dut.wait_sinks(received({k: talker.dmac[k] for k in inputs}), 2.0)[0] and ok
    talker.adp(peer.ADP_AVAILABLE, 10)
    time.sleep(0.2)
    return g.check(f"{len(inputs)} input(s) bound to one talker, each receiving its stream", ok, str(dut.sinks()))


def without_srp(g, a, gptp_name: str, wire, dut_mac: bytes, eid: int, talker: ReturningTalker) -> None:
    dut = Listener(a, "return", gptp_name, "-n")
    c = aecp.Controller(wire, dut_mac, eid, (peer.CONTROLLER,))
    talker.streams = {k: counters.Stream(stream_of(k), talker.dmac[k]) for k in (0, 1)}
    # a Talker sends an AAF and a CRF stream; nothing is bound to the CRF one
    senders = [counters.Talker(a.peer, s, counters.Stream(stream_of(k + 8), address(k + 8, 0)))
               for k, s in talker.streams.items()]
    log = open(os.path.join(a.tmp, "mediad-return.log"), "w")
    mediad = None
    try:
        wire.wait(lambda f: peer.is_sub(peer.SUB_ADP, peer.ADP_AVAILABLE)(f), 7.0, time.monotonic())
        mediad = subprocess.Popen([os.path.join(a.build, "milan-mediad"), "-i", a.dut, "-r", "listener", "-c", "32",
                                   "-l", "8,8,8,8", "-S", "0", "-P", "0", "-Q", "20000000",
                                   "-o", str(counters.PTO_NS), "-e", str(counters.EARLY_NS),
                                   "-T", str(counters.INTERRUPT_NS), "-d", dut.shm, "-m", dut.media],
                                  stdout=log, stderr=log)
        time.sleep(1.0)
        if not settle(g, dut, talker, wire, eid, INPUTS):
            return
        time.sleep(2.0)
        check_missed(g, dut, talker)
        check_restart(g, dut, talker, c)
        check_departed(g, dut, talker)
        check_silent(g, dut, talker)
        check_hidden(g, dut, talker)
        check_hidden_expiry(g, dut, talker)
        check_restart_and_bind(g, dut, talker, wire, eid)
        check_refused(g, dut, talker)
        check_bound_anew(g, dut, talker, c, wire, eid)
    finally:
        for s in senders:
            s.close()
        if mediad is not None:
            mediad.terminate()
            wait_exit(mediad, 5)
        c.stop = True
        log.close()
        dut.close()


def advertise(dmac: int, event: int) -> bytes:
    first = struct.pack(">Q", stream_of(0)) + dmac.to_bytes(6, "big") + struct.pack(">HHHBI", 2, 217, 1,
                                                                                    srp.PRIORITY_AND_RANK, 0)
    return srp.msrp_message(srp.TALKER_ADVERTISE, 25, srp.vector(first, [event]))


def with_srp(g, a, gptp_name: str, wire, dut_mac: bytes, eid: int, talker: ReturningTalker) -> None:
    mrp = srp.Mrp(a.peer, dut_mac)
    dut = Listener(a, "return-srp", gptp_name)
    domain = srp.msrp_message(srp.DOMAIN, 4, srp.vector(struct.pack(">BBH", 6, 3, 2), [srp.JOIN_IN]))
    talker.mute = False
    talker.move((0,), 0)

    def ready(since: float) -> bool:
        return mrp.wait(srp.MSRP, lambda v: v["attr"] == srp.LISTENER and v["stream_id"] == stream_of(0)
                        and srp.declared(v) and v["decl"] == srp.READY, 3.0, since) is not None

    try:
        wire.wait(lambda f: peer.is_sub(peer.SUB_ADP, peer.ADP_AVAILABLE)(f), 7.0, time.monotonic())
        t = time.monotonic()
        mrp.send(srp.MSRP, srp.msrpdu(domain, advertise(talker.dmac[0], srp.JOIN_IN)))
        if not settle(g, dut, talker, wire, eid, (0,)) or not g.check("SRP: Listener Ready for its stream", ready(t)):
            return
        before = dut.moves()
        t = talker.adp(peer.ADP_AVAILABLE, 0)
        time.sleep(QUIET_S)
        g.check("SRP: the talker restarts in ADP, its Advertise registered: no probe, the input stays",
                not talker.probed(t) and dut.moves() == before, f"probed {talker.probed(t)}, moves {dut.moves()}")
        old, talker.dmac[0] = talker.dmac[0], address(0, 1)
        t = time.monotonic()
        mrp.send(srp.MSRP, srp.msrpdu(advertise(old, srp.LV)))
        ok, took = dut.wait_sinks(received({0: talker.dmac[0]}), 5.0)
        g.check("SRP: the Advertise withdrawn, the talker on a new address: received there within 5 s", ok,
                f"after {took:.2f} s: {dut.sinks()[0]}, probed {talker.probed(t)}")
    finally:
        mrp.stop = True
        dut.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("--dut", "--peer", "--build", "--entity", "--tmp"):
        ap.add_argument(k, required=True)
    a = ap.parse_args()
    g = peer.Grader()
    probe = peer.socket.socket(peer.socket.AF_PACKET, peer.socket.SOCK_RAW, 0)
    probe.bind((a.dut, 0))
    dut_mac = probe.getsockname()[4]
    probe.close()
    eid = peer.mac_int(dut_mac[:3] + b"\xff\xfe" + dut_mac[3:])
    gptp_name = f"flexptpd-return-{os.getpid()}"
    ptp = aecp.Flexptpd(gptp_name, eid)
    wire = peer.Wire(a.peer, dut_mac)
    wire.control_only()
    talker = ReturningTalker(wire, eid, peer.GM_A, 0)
    try:
        without_srp(g, a, gptp_name, wire, dut_mac, eid, talker)
        with_srp(g, a, gptp_name, wire, dut_mac, eid, talker)
    finally:
        talker.close()
        wire.stop = True
        ptp.close()
    if g.failed:
        for log in sorted(Path(a.tmp).glob("*.log")):
            print(f"--- {log.name} ---\n{log.read_text()[-3000:]}")
    print(f"talker-return: {'FAIL (%d failed)' % g.failed if g.failed else 'PASS'}")
    return 1 if g.failed else 0


if __name__ == "__main__":
    sys.exit(main())
