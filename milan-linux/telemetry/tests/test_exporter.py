# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""The exporter as a client meets it: the daemon on the loopback device, reading fixture blocks and a fixture tree.

Usage: python3 tests/test_exporter.py BUILD_DIR      (make check runs it)

BUILD_DIR holds milan-telemetryd-test (the daemon under the address and UB sanitizers) and fixture-blocks. Each test
starts its own daemon on 127.0.0.1 of "lo", bound as on the board (one address, SO_BINDTODEVICE), and checks what
design 3.1 promises a client: a whole page or a clean refusal, the connection table and its deadlines, the limiter,
the token, stale sources left out, and no identity on the page by default.
"""

import collections
import errno
import math
import os
import re
import resource
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import promtext  # noqa: E402

BUILD = Path(sys.argv.pop(1) if len(sys.argv) > 1 else "build").resolve()
DAEMON = BUILD / "milan-telemetryd-test"
SHORT = BUILD / "milan-telemetryd-short"         # the same, with short sends (tests/short_send.c)
BLOCKS = BUILD / "fixture-blocks"
PREFIX = f"/tmtest{os.getpid()}-"
LAST_LINE = "milan_exporter_snapshot_age_seconds"
TIMING_SOURCES = ("talker_slack", "talker_wake", "talker_fifo", "talker_work", "listener_slack_0", "listener_slack_1",
                  "listener_slack_2", "listener_slack_3", "listener_delay", "listener_drain", "listener_work", "media_clock")
TM_REQUEST_MAX = 1024                               # tm_request.h: a request's whole room
# Under this, seconds from its own connect, a silent client's end is no deadline's: that comes 2 s after its taking.
BEFORE_ANY_DEADLINE = 1.8
# The wait before the next build, in a build's CPU time: 1 here, not the board's 50, unless a test names its own
# (-F). A slow host's builds cost more: at 50 times that, a page over a second old was refused with 429 between two
# steps of tests that are not about the limiter.
BUILD_WAIT_FACTOR = ["-F", "1"]
SANITIZER = re.compile(r"AddressSanitizer|LeakSanitizer|runtime error:")
# The counters the board's switch driver has for each port (am65-cpsw-ethtool.c): p0_ before a name is the host port's.
BOTH_PORTS = """
    rx_good_frames rx_broadcast_frames rx_multicast_frames rx_crc_errors rx_oversized_frames rx_undersized_frames
    ale_drop ale_overrun_drop rx_octets tx_good_frames tx_broadcast_frames tx_multicast_frames tx_octets tx_64B_frames
    tx_65_to_127B_frames tx_128_to_255B_frames tx_256_to_511B_frames tx_512_to_1023B_frames tx_1024B_frames net_octets
    rx_bottom_fifo_drop rx_port_mask_drop rx_top_fifo_drop ale_rate_limit_drop ale_vid_ingress_drop ale_da_eq_sa_drop
    ale_block_drop ale_secure_drop ale_auth_drop ale_unknown_ucast ale_unknown_ucast_bytes ale_unknown_mcast
    ale_unknown_mcast_bytes ale_unknown_bcast ale_unknown_bcast_bytes ale_pol_match ale_pol_match_red
    ale_pol_match_yellow ale_mcast_sa_drop ale_dual_vlan_drop ale_len_err_drop ale_ip_next_hdr_drop
    ale_ipv4_frag_drop tx_mem_protect_err""".split() + [f"tx_pri{q}{what}" for what in ("", "_bcnt", "_drop", "_drop_bcnt")
                                     for q in range(8)]
WIRE_PORT_ONLY = """
    rx_pause_frames rx_align_code_errors rx_jabber_frames rx_fragments tx_pause_frames tx_deferred_frames
    tx_collision_frames tx_single_coll_frames tx_mult_coll_frames tx_excessive_collisions tx_late_collisions rx_ipg_error
    tx_carrier_sense_errors iet_rx_assembly_err iet_rx_assembly_ok iet_rx_smd_err iet_rx_frag iet_tx_hold
    iet_tx_frag""".split()
# What the page takes for a loss.
LOSSES = {"rx_crc_errors", "rx_align_code_errors", "rx_oversized_frames", "rx_undersized_frames", "rx_jabber_frames",
          "rx_fragments", "rx_bottom_fifo_drop", "rx_top_fifo_drop", "ale_overrun_drop", "tx_mem_protect_err",
          "tx_carrier_sense_errors", "iet_rx_smd_err", "iet_rx_assembly_err"}


def crc16(data):
    """CRC-16/CCITT-FALSE, as tm_token.c: the token of an identity."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def token_of(identity):
    return f"{crc16(struct.pack('>Q', identity)):04x}"


def port_of(s):
    return s.getsockname()[1]


def reserved_port():
    """A port held for one daemon: bound with SO_REUSEADDR and never listening. The daemon, which binds with
    SO_REUSEADDR too, still takes it. An ordinary bind or connect does not: a run alongside, which takes its own
    ports so, cannot take this one, nor answer the probe meant for this daemon. A socket that also asks for
    SO_REUSEADDR could still bind it; none of the suite's does. Close it when the daemon has stopped."""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", 0))
    return s


def blocks(mode):
    subprocess.run([str(BLOCKS), PREFIX, mode], check=True)


class Daemon:
    """One milan-telemetryd on 127.0.0.1 of lo, on a port of its own."""

    def __init__(self, root, *extra, address="127.0.0.1", binary=DAEMON, env=None, files=None):
        self.reservation = reserved_port()
        self.port = port_of(self.reservation)
        factor = [] if "-F" in extra else BUILD_WAIT_FACTOR
        args = [str(binary), "-i", "lo", "-L", "-a", address, "-p", str(self.port), "-r", str(root),
                "-s", PREFIX, *factor, *extra]
        limit = (lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (files, files))) if files else None
        self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                     env={**os.environ, **(env or {})}, preexec_fn=limit)

    def cpu_seconds(self):
        """The daemon's user and system time so far."""
        fields = Path(f"/proc/{self.proc.pid}/stat").read_text().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")

    def wait_listening(self, seconds=5.0):
        """Once the daemon has taken a probe and closed it. The probe says nothing and shuts its side; the daemon's
        close (its EOF here) shows it took the probe and let its slot go. A probe only connected could still be in
        the accept backlog, and take a slot later beside a test's own connections."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                probe = socket.create_connection(("127.0.0.1", self.port), timeout=0.2)
            except OSError:
                time.sleep(0.05)
                continue
            with probe:
                probe.shutdown(socket.SHUT_WR)
                probe.settimeout(max(end - time.monotonic(), 0.1))
                try:
                    read_to_end(probe)
                except socket.timeout:
                    break
                return
        raise AssertionError("the daemon never took and closed a probe")

    def catches_sigterm(self):
        """True once the daemon has its SIGTERM handler: SigCgt in /proc/PID/status, bit 15 counted from 1."""
        for line in Path(f"/proc/{self.proc.pid}/status").read_text().splitlines():
            if line.startswith("SigCgt:"):
                return int(line.split()[1], 16) >> (signal.SIGTERM - 1) & 1 == 1
        return False

    def stop(self):
        """SIGTERM, once the daemon catches it: one stopped as it starts was killed instead, exit -15. The exit
        status and the sanitizers' verdict."""
        if self.proc.poll() is None:
            wait_until(lambda: self.proc.poll() is not None or self.catches_sigterm(), "a SIGTERM handler")
        self.proc.send_signal(signal.SIGTERM)
        out, err = self.proc.communicate(timeout=10)
        self.reservation.close()
        return self.proc.returncode, err


def request(port, text, timeout=5.0):
    """Send text, read to the end: (status, headers, body), the body as received.

    A refusal's connection may end in a reset once its answer is in (a ninth connection's request reaches a closed
    socket); what came before the reset is the answer.
    """
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        s.sendall(text.encode())
        data = b""
        try:
            while chunk := s.recv(65536):
                data += chunk
        except ConnectionResetError:
            if not data:
                raise
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    status = int(lines[0].split()[1])
    headers = dict(line.split(": ", 1) for line in lines[1:])
    return status, headers, body.decode()


def raw(port, text, timeout=5.0):
    """Send text, read to the end: every byte the daemon sent, a reset after them included."""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        s.sendall(text.encode())
        data = b""
        try:
            while chunk := s.recv(65536):
                data += chunk
        except ConnectionResetError:
            pass
    return data


def read_to_end(s):
    """Every byte until the daemon closes, a reset after them included."""
    data = b""
    try:
        while chunk := s.recv(65536):
            data += chunk
    except ConnectionResetError:
        pass
    return data


def silent_end(s):
    """How a connection that never asks ends: "closed" with nothing said, at its deadline or at once when not even
    a spare slot was free, or a "503" for a full table."""
    data = read_to_end(s)
    if data == b"":
        return "closed"
    return "503" if data.startswith(b"HTTP/1.0 503") else repr(data[:40])


def whole_200(data):
    """Whether a 200's bytes came whole: a head that ends, one Content-Length that is the body's length, and a
    body in UTF-8 whose last line is the tail's closing sample, with a value."""
    head, sep, body = data.partition(b"\r\n\r\n")
    lengths = re.findall(rb"\r\nContent-Length: (\d+)(?=\r\n|$)", head)
    if not sep or len(lengths) != 1 or int(lengths[0]) != len(body) or not body.endswith(b"\n"):
        return False
    try:
        name, value = body.decode().splitlines()[-1].split(" ")
        return name == LAST_LINE and math.isfinite(float(value))
    except (UnicodeDecodeError, ValueError):
        return False


def scrape(port, timeout=2.0):
    """One scrape, judged from its raw bytes before anything is parsed: "whole"; "cut 200" for a 200 short or
    wrong in its head, length, body or closing sample; a refusal's status; "refused" for a connection refused,
    closed or reset before any status; "garbled" for bytes with no status; "client timeout", the client's own."""
    data = b""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            s.sendall(REQUEST)
            while chunk := s.recv(65536):
                data += chunk
    except socket.timeout:
        return "client timeout"
    except ConnectionError:
        pass                                            # what came before a reset is judged as it is
    status = re.match(rb"HTTP/1\.[01] (\d{3}) ", data)
    if status is None:
        return "refused" if data == b"" else "garbled"
    if status.group(1) != b"200":
        return int(status.group(1))
    return "whole" if whole_200(data) else "cut 200"


def abandon(port):
    """A request, and the client gone at once: what a timed-out scraper leaves behind."""
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall(b"GET /metrics HTTP/1.1\r\n\r\n")
    s.close()


REQUEST = b"GET /metrics HTTP/1.1\r\n\r\n"
# One side of a TCP connection on lo, as the kernel holds it: its state (TCP_*), the bytes received and not read, the
# bytes sent and not yet acknowledged, and its inode: 0 until a process has accepted it, and again once closed.
Side = collections.namedtuple("Side", "state unread queued inode")
TCP_ESTABLISHED, TCP_FIN_WAIT1, TCP_FIN_WAIT2, TCP_LISTEN = 1, 4, 5, 10
NETLINK_SOCK_DIAG, SOCK_DIAG_BY_FAMILY, NLM_F_REQUEST, NLMSG_ERROR = 4, 20, 1, 2
LOOPBACK = socket.inet_aton("127.0.0.1") + bytes(12)     # an inet_diag address: IPv4 in the first of four words
LO = socket.if_nametoindex("lo")
NO_COOKIE = 0xFFFFFFFF


def tcp_side(local, remote):
    """The side of the 127.0.0.1 connection from port local to port remote: a Side, or None when there is none.

    One SOCK_DIAG_BY_FAMILY request for the four numbers: the kernel looks them up in its hash table, so the cost
    is the same whatever else the host holds. With no such connection the lookup falls back to a listener on
    local, which is read as none too. The lookup names lo: the daemon's sockets are bound to it (SO_BINDTODEVICE),
    and the kernel matches those only for their own device."""
    sockid = struct.pack("!HH", local, remote) + LOOPBACK + LOOPBACK + struct.pack("=III", LO, NO_COOKIE, NO_COOKIE)
    request = struct.pack("=BBBBI", socket.AF_INET, socket.IPPROTO_TCP, 0, 0, 0xFFFFFFFF) + sockid   # every state
    message = struct.pack("=IHHII", 16 + len(request), SOCK_DIAG_BY_FAMILY, NLM_F_REQUEST, 1, 0) + request
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, NETLINK_SOCK_DIAG) as nl:
        nl.sendto(message, (0, 0))
        answer = nl.recv(65536)
    if struct.unpack_from("=H", answer, 4)[0] == NLMSG_ERROR:
        error = -struct.unpack_from("=i", answer, 16)[0]     # the kernel's negative errno, after the header
        if error == errno.ENOENT:                           # no such connection
            return None
        raise OSError(error, f"sock_diag lookup of 127.0.0.1:{local} to :{remote}: {os.strerror(error)}")
    state = answer[16 + 1]                              # after the netlink header and the family
    if state == TCP_LISTEN:
        return None
    _, unread, queued, _, inode = struct.unpack_from("=IIIII", answer, 16 + 4 + 48)    # after the socket's id
    return Side(state, unread, queued, inode)


def side(d, client):
    """The daemon's side of client's connection, or None. client is the socket, or its port once closed."""
    return tcp_side(d.port, client if isinstance(client, int) else port_of(client))


def taken(d, client):
    """The daemon has accepted client's connection: it has a file for it."""
    s = side(d, client)
    return s is not None and s.inode != 0


def released(d, client):
    """The daemon has closed client's connection, once taken: no file for it any more."""
    s = side(d, client)
    return s is None or s.inode == 0


def unread(d, client):
    """The bytes from client the daemon's side holds unread, or -1 with no connection."""
    s = side(d, client)
    return -1 if s is None else s.unread


# A setup that queues requests for one turn of the daemon must end well before the daemon's 2 s for them run out.
# The longest of these setups took SETUP_WORST s in 100 runs under load: 48 busy loops on 48 CPUs, then 64 with
# 25,000 TIME_WAIT sockets on lo. The deadline is three times that.
SETUP_WORST = 0.064
SETUP_SECONDS = 3 * SETUP_WORST


class HarnessTimeout(AssertionError):
    """A setup barrier not reached by the setup's deadline. The host stalled the test, so the daemon is not
    judged: the test fails with this message, never passes, and is never set up again."""


def setup_deadline():
    """The deadline of a setup that starts now, before its first connection."""
    return time.monotonic() + SETUP_SECONDS


def in_time(deadline, what):
    """HarnessTimeout if the setup is past its deadline at what."""
    if time.monotonic() > deadline:
        raise HarnessTimeout(f"HARNESS TIMEOUT: {what}, past the setup's {SETUP_SECONDS:.2f} s; the host "
                             "stalled the test, and the daemon is not judged")


def wait_until(condition, what, seconds=5.0, deadline=None):
    """Until condition holds: a failure after seconds. With deadline (a setup_deadline()): HarnessTimeout once past
    it, and when the condition holds only past it too, as a stall before the look can leave it."""
    end = time.monotonic() + seconds
    while not condition():
        if deadline is not None:
            in_time(deadline, what)
        if time.monotonic() > end:
            raise AssertionError(f"not within {seconds} s: {what}")
        time.sleep(0.01)
    if deadline is not None:
        in_time(deadline, what)


def stopped(pid):
    """True once SIGSTOP has taken: the state in /proc/PID/stat is T."""
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "T"


def send_in_one_turn(d, clients, text=REQUEST, deadline=None):
    """Each client's request in the daemon's socket before it looks again: the daemon stopped, the requests sent,
    each seen queued whole on the daemon's side, then the daemon let go, whatever failed. Its next turn reads them
    all. The deadline is looked at once more after the daemon goes on, as a stall before then spends the
    requests' time too."""
    os.kill(d.proc.pid, signal.SIGSTOP)
    try:
        wait_until(lambda: stopped(d.proc.pid), "the daemon stopped", deadline=deadline)
        for s in clients:
            s.sendall(text)
        wait_until(lambda: all(unread(d, s) == len(text) for s in clients), "each request queued whole",
                   deadline=deadline)
    finally:
        os.kill(d.proc.pid, signal.SIGCONT)
    if deadline is not None:
        in_time(deadline, "the daemon let go with the requests queued")


def whole_answer(test, data):
    """The body of a whole 200 answer, which test asserts it is."""
    head, _, body = data.partition(b"\r\n\r\n")
    test.assertEqual(head.split()[1:2], [b"200"], data[:80])
    test.assertEqual(len(body), int(re.search(rb"Content-Length: (\d+)", head).group(1)))
    return body.decode()


def get(port, path="/metrics", extra=""):
    return request(port, f"GET {path} HTTP/1.1\r\nHost: board\r\n{extra}\r\n")


def samples(page, name):
    """{labels: value} of a family's samples."""
    return {labels: value for (family, labels), value in promtext.parse(page).items() if family == name}


def scripted(counters):
    """The driver's counters, {name: value}, as TM_SHORT_ETHTOOL takes them."""
    return ",".join(f"{name}={value}" for name, value in counters.items())


def sample(page, name, **labels):
    return promtext.parse(page)[(name, tuple(sorted(labels.items())))]


class ExporterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="tm-test-"))
        cls.root = cls.tmp / "root"
        subprocess.run(["sh", str(HERE / "make-fixture-root.sh"), str(cls.root)], check=True)

    @classmethod
    def tearDownClass(cls):
        blocks("clean")
        shutil.rmtree(cls.tmp)

    def setUp(self):
        blocks("fresh")
        self.daemons = []

    def tearDown(self):
        for d in self.daemons:
            if d.proc.poll() is None:
                rc, err = d.stop()
                self.assertEqual(rc, 0, err)
            else:
                err = d.proc.communicate()[1]       # one that exited by itself: its verdict is the test's
                d.reservation.close()
            self.assertIsNone(SANITIZER.search(err), err)

    def assert_whole_refusal(self, data, code):
        """Headers ending in the empty line, Content-Length 0, Connection close, and no body."""
        head, sep, body = data.partition(b"\r\n\r\n")
        self.assertEqual((sep, body), (b"\r\n\r\n", b""), data)
        lines = head.decode().split("\r\n")
        self.assertEqual(lines[0].split()[:2], ["HTTP/1.0", str(code)], data)
        headers = dict(line.split(": ", 1) for line in lines[1:])
        self.assertEqual((headers["Content-Length"], headers["Connection"]), ("0", "close"), data)

    def start(self, *extra, **kw):
        d = Daemon(self.root, *extra, **kw)
        self.daemons.append(d)
        d.wait_listening()
        return d

    def page(self, *extra):
        """One page printed with -P: the collectors without the server."""
        run = subprocess.run([str(DAEMON), "-P", "-r", str(self.root), "-s", PREFIX, *extra],
                             capture_output=True, text=True, check=True)
        self.assertIsNone(SANITIZER.search(run.stderr), run.stderr)
        self.assertEqual(promtext.check(run.stdout), [])
        return run.stdout

    # ---- the page --------------------------------------------------------------------

    def test_whole_page(self):
        d = self.start()
        status, headers, body = get(d.port)
        self.assertEqual(status, 200)
        self.assertEqual(int(headers["Content-Length"]), len(body.encode()))
        self.assertEqual(headers["Connection"], "close")
        self.assertTrue(headers["Content-Type"].startswith("text/plain; version=0.0.4"))
        self.assertEqual(promtext.check(body), [])
        self.assertTrue(body.splitlines()[-1].startswith(LAST_LINE + " "), "the page must end with its age")
        for source in ("gptp", "media", "timing", "datapath", "system", "net"):
            self.assertEqual(sample(body, "milan_exporter_source_up", source=source), 1, source)

    def test_system_values(self):
        p = self.page()
        self.assertEqual(sample(p, "board_cpu_seconds_total", cpu="0", mode="user"), 10.0)
        self.assertEqual(sample(p, "board_cpu_seconds_total", cpu="3", mode="steal"), 0.73)
        self.assertEqual(sample(p, "board_boot_time_seconds"), 1700000000)
        self.assertEqual(sample(p, "board_memory_bytes", kind="available"), 300000 * 1024)
        self.assertEqual(sample(p, "board_memory_bytes", kind="cached"), 50000 * 1024)    # not SwapCached
        self.assertEqual(sample(p, "board_memory_bytes", kind="huge_free"), 3 * 2048 * 1024)
        self.assertEqual(sample(p, "board_temperature_celsius", zone="0", type="main0_thermal"), 45.123)
        self.assertEqual(sample(p, "board_irq_total", **{"class": "usb", "cpu": "3"}), 41)  # dwc3 + xhci
        self.assertEqual(sample(p, "board_irq_total", **{"class": "mmc", "cpu": "0"}), 14)  # mmc0 + mmc1
        self.assertEqual(sample(p, "board_disk_written_bytes_total", device="mmcblk1"), 777 * 512)
        self.assertEqual(sample(p, "board_boot_stage_seconds", stage="S95avb"), 2.25)
        self.assertNotIn('stage="S99bootgood"', p)      # begun, not ended
        self.assertEqual(sample(p, "board_usb_net_cap_bits_per_second"), 50e6)
        self.assertEqual(sample(p, "board_net_carrier_changes_total", dev="eth0", direction="down"), 4)
        self.assertEqual(sample(p, "board_net_speed_bits_per_second", dev="eth0"), 100e6)
        events = {(group, event): value for ((_, event), (_, group)), value
                  in samples(p, "board_cgroup_memory_events_total").items()}
        self.assertEqual(events, {("sessions", "high"): 11, ("sessions", "oom_kill"): 1, ("system", "high"): 0,
                                  ("system", "oom_kill"): 0, ("bulk", "high"): 22, ("bulk", "oom_kill"): 2,
                                  ("telemetry", "high"): 33, ("telemetry", "oom_kill"): 0})
        self.assertEqual(self.groups_up(p), {"sessions": 1, "system": 1, "bulk": 1, "telemetry": 1})
        # the model, never "board": that label is the USB host's alias for the board
        self.assertEqual(sample(p, "milan_exporter_build_info", version="test", model="pocketbeagle2"), 1)
        self.assertIn('model="pocketbeagle2"', re.search(r"^board_build_info\{.*$", p, re.M).group(0))
        self.assertNotIn('board="', p)

    def groups_up(self, page):
        return {dict(labels)["group"]: value for labels, value in samples(page, "board_cgroup_memory_up").items()}

    def variant_page(self, closed=None, **files):
        """One page from a copy of the fixture tree with these files replaced (name: text, '/' as '__'), or
        removed (None). closed: a folder of the tree the daemon's user may not enter."""
        root = self.tmp / "variant"
        shutil.rmtree(root, ignore_errors=True)
        shutil.copytree(self.root, root, symlinks=True)
        for name, text in files.items():
            path = root / name.replace("__", "/")
            path.unlink() if text is None else path.write_text(text)
        if closed:
            (root / closed).chmod(0)
        try:
            run = subprocess.run([str(DAEMON), "-P", "-r", str(root), "-s", PREFIX],
                                 capture_output=True, text=True, check=True)
        finally:
            if closed:
                (root / closed).chmod(0o755)
        self.assertIsNone(SANITIZER.search(run.stderr), run.stderr)
        self.assertEqual(promtext.check(run.stdout), [])
        return run.stdout

    def test_cpu_total_line_is_no_cpu(self):
        """A total line whose first field is a small number must not read as that CPU's row."""
        stat = (self.root / "proc/stat").read_text().replace("cpu  4006 ", "cpu  2 ")
        p = self.variant_page(proc__stat=stat)
        self.assertEqual(sample(p, "board_cpu_seconds_total", cpu="2", mode="user"), 10.02)
        cpus = set(re.findall(r'^board_cpu_seconds_total\{cpu="(\d+)"', p, re.M))
        self.assertEqual(cpus, {"0", "1", "2", "3"})

    def speed_page(self, carrier, speed):
        return self.variant_page(sys__class__net__eth0__carrier=carrier, sys__class__net__eth0__speed=speed)

    def test_a_speed_only_with_a_carrier(self):
        """With no link the PHY driver still gives a speed: 10 Mb/s, or that of the link before."""
        for carrier, speed in (("0\n", "10\n"), ("0\n", "1000\n"), (None, "1000\n"), ("1\n", "-1\n"),
                               ("1\n", "0\n")):
            with self.subTest(carrier=carrier, speed=speed):
                self.assertNotIn("board_net_speed", self.speed_page(carrier, speed))
        self.assertEqual(sample(self.speed_page("1\n", "1000\n"), "board_net_speed_bits_per_second", dev="eth0"), 1e9)

    def test_file_over_its_buffer_is_counted(self):
        rows = "".join(f"{n:4}: {'0 ' * 4} GICv3 {n} Level  dev{n}\n" for n in range(1000))    # about 40 kB
        p = self.variant_page(proc__interrupts="           CPU0       CPU1       CPU2       CPU3\n" + rows)
        self.assertNotIn("board_irq_total", p)
        self.assertEqual(sample(p, "milan_exporter_read_overflows_total"), 1)
        self.assertEqual(sample(self.page(), "milan_exporter_read_overflows_total"), 0)

    def test_daemon_threads(self):
        p = self.page()
        self.assertEqual(sample(p, "board_thread_cpu_seconds_total", process="milan-mediad", thread="milan-rx"), 0.88)
        self.assertEqual(sample(p, "board_thread_cpu_seconds_total", process="milan-mediad", thread="milan-rx-2"),
                         0.99)
        self.assertIn('thread="bad_name__"', p)          # the quote and backslash never reach the page
        self.assertNotIn("sshd", p)
        self.assertEqual(sample(p, "board_loop_preemptions_total", loop="listener"), 22)
        self.assertEqual(sample(p, "board_process_resident_bytes", process="flexptpd"), 300 * os.sysconf("SC_PAGE_SIZE"))

    def test_milan_counters(self):
        p = self.page()
        self.assertEqual(sample(p, "milan_stream_input_counter_total", index="1", counter="FRAMES_RX"), 111)
        # STREAM_INPUT 2's counters belong to its previous binding: zero, as GET_COUNTERS reads them
        for counter in ("MEDIA_LOCKED", "FRAMES_RX", "LATE_TIMESTAMP"):
            self.assertEqual(sample(p, "milan_stream_input_counter_total", index="2", counter=counter), 0)
        self.assertEqual(sample(p, "milan_stream_input_counter_total", index="4", counter="FRAMES_RX"), 1011)
        self.assertNotIn('counter="6"', p)               # unused quadlets are never shown
        self.assertEqual(sample(p, "milan_stream_output_counter_total", index="4", counter="FRAMES_TX"), 2004)
        self.assertEqual(sample(p, "milan_stream_input_binds_total", index="2"), 4)
        self.assertEqual(sample(p, "milan_stream_output_pto_seconds", index="4"), 0.0025)
        # what SRP holds of the link for each output: AAF, a Talker Failed, CRF; the idle slope is their sum
        reserved = [sample(p, "milan_stream_output_reserved_bits_per_second", index=str(k)) for k in range(5)]
        self.assertEqual(reserved, [16576000, 16576000, 16576000, 0, 5632000])
        self.assertEqual(sum(reserved), sample(p, "milan_class_a_idle_slope_bits_per_second"))
        self.assertEqual(sample(p, "milan_usb_rate_ratio", path="playout", index="0"), 1.00002)
        self.assertEqual(sample(p, "milan_gptp_offset_seconds"), -12e-9)
        self.assertEqual(sample(p, "milan_gptp_phc_steps_total"), 2)

    def test_memory_events_cut_short(self):
        """A group whose file ends early, or holds no whole number, shows the events it has and no zero for the
        others: a number cut before its end of line may lack digits."""
        for rest in ("ma", "oom_kill", "oom_kill ", "oom_kill 1", "oom_kill x\n", "oom_kill -1\n", "oom_kill 1x\n",
                     "oom_kill 99999999999999999999999\n"):
            with self.subTest(rest=rest):
                p = self.variant_page(**{"sys__fs__cgroup__telemetry__memory.events": "low 0\nhigh 5\n" + rest})
                self.assertEqual(sample(p, "board_cgroup_memory_events_total", group="telemetry", event="high"), 5)
                self.assertNotIn('board_cgroup_memory_events_total{group="telemetry",event="oom_kill"}', p)
                self.assertEqual(sample(p, "board_cgroup_memory_events_total", group="bulk", event="oom_kill"), 2)

    def assert_group_down(self, page, group, families):
        """The group's own row says 0, these families have none for it, and the other groups are untouched."""
        self.assertEqual(self.groups_up(page), {name: int(name != group)
                                                for name in ("sessions", "system", "bulk", "telemetry")})
        for family in families:
            shown = {dict(labels)["group"] for labels in samples(page, family)}
            self.assertEqual(shown, {"sessions", "system", "bulk", "telemetry"} - {group}, family)

    @unittest.skipIf(os.geteuid() == 0, "root enters every folder")
    def test_a_group_closed_to_the_exporter(self):
        """A group's folder that its maker left closed to the exporter's user shows as such: it does not vanish."""
        p = self.variant_page(closed="sys/fs/cgroup/telemetry")
        self.assert_group_down(p, "telemetry", ("board_cgroup_memory_bytes", "board_cgroup_memory_events_total"))

    def test_a_group_with_a_file_missing(self):
        for name, family in (("memory.current", "board_cgroup_memory_bytes"),
                             ("memory.events", "board_cgroup_memory_events_total")):
            with self.subTest(name=name):
                p = self.variant_page(**{f"sys__fs__cgroup__bulk__{name}": None})
                self.assert_group_down(p, "bulk", (family,))

    def test_media_readings(self):
        p = self.page()
        self.assertEqual(sample(p, "milan_listener_late_pdus_total", index="3"), 903)
        self.assertEqual(sample(p, "milan_listener_late_pdus_total", index="4"), 904)       # the CRF input
        self.assertEqual(sample(p, "milan_talker_late_seconds", index="1", stat="worst_wake"), 30001e-9)
        self.assertEqual(sample(p, "milan_playout_post_seconds"), 0.001)
        self.assertEqual(sample(p, "milan_crf_step_error_max_seconds"), 120e-9)
        self.assertEqual(sample(p, "milan_crf_margin_min_seconds"), 0.0015)
        self.assertEqual(sample(p, "milan_media_mode_info", mode="threads", why="bind"), 1)
        self.assertEqual(sample(p, "milan_media_pto_short"), 1)
        self.assertEqual(self.faults(p), {"napi": 0, "talker_xsk": 1, "listener_xsk": 0})
        self.assertEqual(sample(p, "milan_talker_send_errors_total", index="3"), 403)
        self.assertEqual(sample(p, "milan_talker_send_errors_total", index="4"), 13)        # the CRF output

    def faults(self, page):
        return {dict(labels)["fault"]: value for labels, value in samples(page, "milan_media_fault").items()}

    def test_the_loops_mode(self):
        blocks("loops")
        p = self.page()
        self.assertEqual(samples(p, "milan_media_mode_info"), {(("mode", "loops"), ("why", "none")): 1})
        self.assertEqual(sample(p, "milan_media_pto_short"), 0)
        self.assertEqual(self.faults(p), {"napi": 1, "talker_xsk": 0, "listener_xsk": 0})

    def test_the_listeners_fault(self):
        blocks("listener-fault")
        self.assertEqual(self.faults(self.page()), {"napi": 0, "talker_xsk": 0, "listener_xsk": 1})

    def test_both_sockets_faults(self):
        blocks("socket-faults")
        self.assertEqual(self.faults(self.page()), {"napi": 0, "talker_xsk": 1, "listener_xsk": 1})

    def test_figures_without_samples_left_out(self):
        """An interval with no sample holds INT32_MAX, or zeros where no stream ever ran: neither is a reading."""
        blocks("no-samples")
        p = self.page()
        self.assertNotRegex(p, r"2\.14748|2147483")
        self.assertEqual(sample(p, "milan_talker_fifo_frames", index="0", stat="target"), 96)
        for gone in ('milan_talker_fifo_frames{index="0",stat="min"', 'milan_talker_fifo_frames{index="0",stat="avg"',
                     'milan_listener_align_seconds{index="0"', 'milan_listener_align_seconds{index="1"',
                     'milan_listener_margin_min_seconds{index="0"', 'milan_listener_margin_min_seconds{index="1"',
                     "milan_playout_error_seconds", "milan_crf_step_error_max_seconds", "milan_crf_margin_min_seconds",
                     "milan_media_mode_info", "milan_media_pto_short", "milan_media_fault"):
            self.assertNotIn(gone, p)
        self.assertEqual(sample(p, "milan_listener_align_seconds", index="2", stat="avg"), 2e-9)
        self.assertEqual(sample(p, "milan_talker_fifo_frames", index="1", stat="avg"), 100.501)
        # one that ran dry as the interval ended: its extrema, and no average of 0
        self.assertEqual(sample(p, "milan_talker_fifo_frames", index="2", stat="min"), 92)
        self.assertNotIn('milan_talker_fifo_frames{index="2",stat="avg"}', p)

    def test_without_the_diagnostics(self):
        """With the audio tracing alone the media source is up. What only the diagnostics measure is left out: its zeros
        and sentinels would read as a talker that is never late, and as no event at all."""
        blocks("diag-off")
        p = self.page()
        for source in ("media", "timing"):
            self.assertEqual(sample(p, "milan_exporter_source_up", source=source), 1, source)
        self.assertTrue(0 <= sample(p, "milan_exporter_source_age_seconds", source="media") < 2)
        for family, index, value in (("milan_talker_underruns_total", "1", 101), ("milan_talker_skipped_total", "3", 503),
                                     ("milan_talker_send_errors_total", "4", 13), ("milan_listener_late_pdus_total", "2", 902),
                                     ("milan_listener_jumps_total", "0", 600)):
            self.assertEqual(sample(p, family, index=index), value, family)
        self.assertEqual(sample(p, "milan_playout_underruns_total"), 11)
        self.assertEqual(sample(p, "milan_media_clock_locked"), 1)
        self.assertEqual(sample(p, "milan_gptp_phc_rate_ppb"), -1234)
        self.assertEqual(self.stats_shown(p, "milan_talker_fifo_frames"), {"target"})
        self.assertNotRegex(p, r"2\.14748|2147483")
        for gone in ("milan_talker_late_total", "milan_talker_late_seconds", "milan_media_events_total",
                     "milan_listener_align_seconds", "milan_listener_margin_min_seconds", "milan_playout_error_seconds",
                     "milan_crf_step_error_max_seconds", "milan_crf_margin_min_seconds"):
            self.assertNotIn(gone, p)

    def test_a_talker_alone_shows_no_figure_of_what_does_not_run(self):
        """milan-mediad -r talker leaves the playout and the CRF input all zeros: a pitch of 0 and a rate of exactly
        gPTP's would both read as measured."""
        blocks("talker-only")
        p = self.page()
        self.assertEqual(sample(p, "milan_exporter_source_up", source="media"), 1)
        self.assertEqual({dict(labels)["path"] for labels in samples(p, "milan_usb_rate_ratio")}, {"capture"})
        self.assertNotIn("milan_crf_rate_ppb", p)

    def test_a_crf_input_has_a_rate_once_it_is_locked(self):
        """Its first few steps give one too, too short a run to mean anything."""
        blocks("fresh")
        self.assertIn("milan_crf_rate_ppb", self.page())
        blocks("crf-unlocked")
        self.assertNotIn("milan_crf_rate_ppb", self.page())

    def test_no_hold(self):
        p = self.page()
        self.assertEqual({(dict(k)["index"], dict(k)["reason"]): v for k, v in samples(p, "milan_media_hold").items()},
                         {(str(k), "none"): 0 for k in range(5)})
        self.assertEqual(sample(p, "milan_media_clock_rate_held"), 0)

    def test_a_hold_through_a_change_of_the_grandmaster(self):
        """Which input holds and whose time it is for; the CRF input's step of 0 is none measured, not a perfect one."""
        blocks("hold")
        p = self.page()
        self.assertEqual({(dict(k)["index"], dict(k)["reason"]): v for k, v in samples(p, "milan_media_hold").items()},
                         {("0", "none"): 0, ("1", "talker_uncertain"): 1, ("2", "own_time_uncertain"): 2,
                          ("3", "none"): 0, ("4", "both_uncertain"): 1})
        self.assertEqual(sample(p, "milan_media_clock_rate_held"), 1)
        self.assertNotIn("milan_crf_step_error_max_seconds", p)
        self.assertIn("milan_crf_margin_min_seconds", p)

    def stats_shown(self, page, family):
        return {dict(labels)["stat"] for labels in samples(page, family)}

    def test_nothing_ran_yet(self):
        """Before the first stream the block holds zeros: settings and counters are real, no measurement is."""
        blocks("idle")
        p = self.page()
        self.assertEqual(self.stats_shown(p, "milan_talker_fifo_frames"), {"target"})
        for gone in ("milan_talker_late_seconds", "milan_listener_align_seconds", "milan_listener_margin_min_seconds",
                     "milan_playout_error_seconds", "milan_playout_post_seconds", "milan_playout_queue_frames",
                     "milan_crf_step_error_max_seconds", "milan_crf_margin_min_seconds", "milan_crf_rate_ppb"):
            self.assertNotIn(gone, p)
        # the receive paths are open and count: their 0 is a count
        self.assertEqual(list(samples(p, "milan_listener_late_pdus_total").values()), [0] * 5)

    def test_streams_that_stopped_leave_no_figure(self):
        """The block keeps the last interval's values. The worst slot since the start is still that."""
        blocks("stopped")
        p = self.page()
        self.assertEqual(self.stats_shown(p, "milan_talker_fifo_frames"), {"target"})
        self.assertEqual(self.stats_shown(p, "milan_talker_late_seconds"), {"worst", "worst_wake"})
        for gone in ("milan_playout_error_seconds", "milan_playout_queue_frames", "milan_crf_step_error_max_seconds",
                     "milan_crf_margin_min_seconds", "milan_listener_align_seconds"):
            self.assertNotIn(gone, p)
        self.assertEqual(sample(p, "milan_playout_post_seconds"), 0.001)                    # a setting
        self.assertEqual(sample(p, "milan_talker_send_errors_total", index="4"), 13)        # a count, of before

    def test_a_path_that_never_opened_counts_nothing(self):
        blocks("no-receive")
        p = self.page()
        self.assertNotIn("milan_listener_late_pdus_total", p)
        self.assertNotIn('milan_talker_send_errors_total{index="4"}', p)                    # no CRF output

    def test_a_fifo_run_dry_is_shown(self):
        """A run whose levels are all 0 is what the page is for: its zeros are readings. An output that streams or
        a slot sent late tells it from a talker that never ran."""
        for mode, late, wake in (("fifo-drained", 75e-6, 200e-6), ("fifo-resumed", 875e-6, 1e-3),
                                 ("fifo-empty-aaf", 0, None), ("fifo-empty-crf", 0, None)):
            with self.subTest(mode=mode):
                blocks(mode)
                p = self.page()
                for index in "0123":
                    levels = {stat: sample(p, "milan_talker_fifo_frames", index=index, stat=stat)
                              for stat in ("target", "min", "max", "avg")}
                    self.assertEqual(levels, {"target": 96, "min": 0, "max": 0, "avg": 0})
                    self.assertEqual(sample(p, "milan_talker_late_seconds", index=index, stat="interval_max"), late)
                    self.assertEqual(sample(p, "milan_talker_late_seconds", index=index, stat="worst"), late)
                wakes = [value for labels, value in samples(p, "milan_talker_late_seconds").items()
                         if dict(labels)["stat"] == "worst_wake"]
                self.assertEqual(wakes, [] if wake is None else [wake] * 4)

    def test_a_real_zero_is_shown(self):
        """A path that works can read 0: slots on time, exact steps, no error on average. Never a gap then."""
        blocks("true-zeros")
        p = self.page()
        for index in "0123":
            self.assertEqual(sample(p, "milan_talker_fifo_frames", index=index, stat="min"), 0)
            self.assertEqual(sample(p, "milan_talker_fifo_frames", index=index, stat="max"), 110 + int(index))
            self.assertEqual(sample(p, "milan_talker_late_seconds", index=index, stat="interval_max"), 0)
            self.assertEqual(sample(p, "milan_talker_late_seconds", index=index, stat="worst"), 0)
            self.assertEqual(sample(p, "milan_listener_align_seconds", index=index, stat="avg"), 0)
            self.assertEqual(sample(p, "milan_listener_margin_min_seconds", index=index), 0)
        self.assertEqual(sample(p, "milan_playout_error_seconds", stat="avg"), 0)
        self.assertEqual(sample(p, "milan_playout_queue_frames"), 0)
        self.assertEqual(self.faults(p), {"napi": 0, "talker_xsk": 0, "listener_xsk": 0})
        self.assertEqual(sample(p, "milan_crf_step_error_max_seconds"), 0)
        self.assertEqual(sample(p, "milan_crf_margin_min_seconds"), 0)
        self.assertEqual(sample(p, "milan_crf_rate_ppb"), 0)

    def test_uncertain_crf_stamps_give_no_step_error(self):
        """Uncertain PDUs give a margin and no step: a 0 is left out, a step error measured beside them is shown.
        test_units.c follows the reports one after the other."""
        blocks("crf-uncertain")
        p = self.page()
        self.assertNotIn("milan_crf_step_error_max_seconds", p)
        self.assertEqual(sample(p, "milan_crf_margin_min_seconds"), 0.0015)
        blocks("fresh")
        self.assertEqual(sample(self.page(), "milan_crf_step_error_max_seconds"), 120e-9)

    # ---- the timing block (src/media_tm.h) --------------------------------------------

    def test_timing_windows(self):
        p = self.page()
        slack = lambda window, stat: sample(p, "milan_talker_slack_seconds", window=window, stat=stat)  # noqa: E731
        self.assertEqual((slack("1s", "min"), slack("1s", "max"), slack("1s", "avg")), (-1000e-9, 3000e-9, -7e-9))
        self.assertEqual((slack("5s", "min"), slack("5s", "max"), slack("5s", "avg")), (-1001e-9, 3001e-9, 1000e-9))
        self.assertEqual(samples(p, "milan_talker_wake_late_seconds"),      # its max alone (src/media_tm.h)
                         {(("stat", "max"), ("window", "1s")): 6000e-9, (("stat", "max"), ("window", "5s")): 6001e-9})
        self.assertEqual(sample(p, "milan_talker_fifo_window_frames", window="1s", stat="min"), -3000)
        self.assertEqual(sample(p, "milan_talker_fifo_window_frames", window="1s", stat="avg"), 3000.5)  # 3000.500875, cut
        self.assertEqual(sample(p, "milan_loop_work_seconds", loop="talker", window="1s", stat="max"), 12000e-9)
        self.assertEqual(sample(p, "milan_media_clock_error_seconds", window="1s", stat="avg"), 12000e-9)
        for window, covered, left_out in (("1s", 1.0001, 0), ("5s", 4.9505, 1)):
            self.assertEqual(sample(p, "milan_timing_window_covered_seconds", source="talker_wake", window=window), covered)
            self.assertEqual(sample(p, "milan_timing_window_reports_left_out", source="talker_wake", window=window), left_out)
        self.assertEqual(sample(p, "milan_timing_window_samples", source="media_clock", window="5s"), 40000)
        self.assertTrue(0.04 <= sample(p, "milan_timing_age_seconds", source="talker_slack") < 2)
        self.assertEqual(sample(p, "milan_timing_samples_total", source="talker_fifo"), 1000002)
        self.assertEqual(sample(p, "milan_timing_reports_left_out_total", source="talker_wake"), 21)
        lost = {(("source", source),): 30 + k for k, source in enumerate(TIMING_SOURCES) if source != "listener_slack_3"}
        self.assertEqual(samples(p, "milan_timing_records_lost_total"), lost)       # each its own; this run has three inputs
        self.assertEqual(sample(p, "milan_loop_passes_total", loop="talker"), 70000)
        over = {t: sample(p, "milan_loop_passes_over_total", loop="talker", threshold_us=t) for t in ("60", "100", "150")}
        self.assertEqual(over, {"60": 140, "100": 100, "150": 50})
        self.assertEqual(sample(p, "milan_talker_lead_seconds"), 0.003)
        self.assertEqual(sample(p, "milan_talker_late_limit_seconds"), 50e-6)

    def test_timing_faults(self):
        p = self.page()
        at = lambda name, rank: sample(p, "milan_fault_" + name, side="talker", rank=rank)  # noqa: E731
        # 11 records: the first four and the last four, oldest first, by the values the fixture gave each
        for rank, k in (("first_1", 0), ("first_4", 3), ("last_1", 7), ("last_4", 10)):
            self.assertEqual(at("slack_seconds", rank), -(2000000 + k) / 1e9, rank)
            self.assertEqual(at("wake_late_seconds", rank), (1900000 + k) / 1e9, rank)
            self.assertEqual(at("skipped_slots", rank), 10 + k if k % 2 else 0, rank)
            self.assertEqual(at("presentation_seconds", rank), 1700000000, rank)
            self.assertEqual(at("presentation_nanoseconds", rank), 123456789 + k, rank)
            self.assertAlmostEqual(at("age_seconds", rank), 100 - k, delta=2)
            self.assertEqual(at("time_sure", rank), int(k != 3), rank)
            self.assertEqual(at("after_time_step", rank), int(k == 3), rank)
        self.assertEqual(sample(p, "milan_fault_kind", side="talker", rank="first_2", kind="skipped"), 1)
        self.assertNotIn('rank="first_1",kind="skipped"', p)
        self.assertEqual(sample(p, "milan_talker_fault_slots_total", kind="send_error"), 502)
        for state, n in (("kept", 8), ("left_out", 3)):
            self.assertEqual(sample(p, "milan_fault_records_total", side="talker", state=state), n)

    def test_listener_timing(self):
        p = self.page()
        # the fixture's sources in their order (src/media_tm.h): the k-th one's mean is k us; it has 3 inputs
        for index, mean in ((0, 5000), (1, 6000), (2, 7000)):
            at = lambda stat: sample(p, "milan_listener_slack_seconds", index=str(index), window="1s", stat=stat)  # noqa: E731,B023
            self.assertEqual((at("min"), at("max"), at("avg")), (-mean / 1e9, 3 * mean / 1e9, mean / 1e9))
            self.assertEqual(sample(p, "milan_timing_samples_total", source=f"listener_slack_{index}"), 1000004 + index)
        self.assertNotIn('milan_listener_slack_seconds{index="3"', p)
        self.assertNotIn("listener_slack_3", p)
        delay = {stat: sample(p, "milan_listener_tick_to_drain_seconds", window="5s", stat=stat) for stat in ("max", "avg")}
        self.assertEqual(delay, {"max": 27001e-9, "avg": 9000e-9})
        self.assertNotIn('milan_listener_tick_to_drain_seconds{window="5s",stat="min"', p)
        self.assertEqual(sample(p, "milan_listener_drain_pdus", window="1s", stat="max"), 30000)
        self.assertEqual(sample(p, "milan_listener_drain_pdus", window="1s", stat="avg"), 10000.5)
        self.assertEqual(sample(p, "milan_loop_work_seconds", loop="listener", window="1s", stat="max"), 33000e-9)
        self.assertEqual(p.count("# TYPE milan_loop_work_seconds "), 1)
        self.assertEqual(sample(p, "milan_loop_passes_total", loop="listener"), 70001)
        self.assertEqual(sample(p, "milan_loop_passes_over_total", loop="listener", threshold_us="100"), 110)
        self.assertEqual(sample(p, "milan_listener_guard_seconds"), 20833e-9)
        self.assertEqual(sample(p, "milan_listener_early_limit_seconds"), 0.01)
        for k, (name, labels) in enumerate((
                ("missing_sequence_numbers", {}), ("sequence_back", {}),
                ("late_by_delay", {"delay": "covers"}), ("late_by_delay", {"delay": "short"}), ("late_by_delay", {"delay": "unknown"}),
                ("late_by_test", {"test": "held"}), ("late_by_test", {"test": "idle"}), ("late_by_test", {"test": "short_write"}))):
            self.assertEqual(sample(p, f"milan_listener_{name}_total", index="2", **labels), 3000 + k, name)
            self.assertNotIn(f'milan_listener_{name}_total{{index="3"', p)

    def test_listener_faults(self):
        p = self.page()
        at = lambda name, rank, **more: sample(p, "milan_fault_" + name, side="listener", rank=rank, **more)  # noqa: E731
        for kind, n in (("missing", 603), ("back", 604), ("late", 605), ("early", 606)):
            self.assertEqual(sample(p, "milan_listener_faults_total", kind=kind), n)
        self.assertNotIn('milan_listener_faults_total{kind="skipped"', p)
        self.assertEqual(sample(p, "milan_listener_unseen_pdus_total"), 2)
        # the third: late, after a loss, found by two tests, and the listener's own delay was long enough for it
        for name, value in (("slack_seconds", 19998e-9), ("tick_to_drain_seconds", 80002e-9), ("deficit_seconds", 835e-9),
                            ("frames_taken", -4), ("missing_sequence_numbers", 42), ("sequence", 102), ("last_sequence", 52),
                            ("presentation_seconds", 1700000100), ("presentation_nanoseconds", 20002)):
            self.assertAlmostEqual(at(name, "first_3"), value, 12, name)
        for label, names in (("kind", ("missing", "late")), ("test", ("held", "short_write"))):
            family = "kind" if label == "kind" else "late_test"
            for name in names:
                self.assertEqual(at(family, "first_3", **{label: name}), 1)
        self.assertNotIn('rank="first_3",test="idle"', p)
        self.assertEqual((at("input", "first_3"), at("time_sure", "first_3")), (2, 1))
        # each has what it has: another subtype no time stamp, the last ones no delay
        for rank, gone in (("first_2", ("slack", "presentation_seconds", "tick_to_drain", "deficit")),
                           ("last_1", ("missing_sequence_numbers", "last_sequence")),
                           ("last_2", ("tick_to_drain", "missing_sequence_numbers")), ("first_1", ("deficit", "frames_taken"))):
            for name in gone:
                self.assertNotRegex(p, rf'\nmilan_fault_{name}\w*\{{side="listener",rank="{rank}"\}}', name)
        self.assertEqual(at("sequence", "first_2"), 101)
        # gPTP time stepped in the last one's pass: its slack is not known, and its time is not sure
        self.assertEqual((at("after_time_step", "last_4"), at("after_time_step", "last_3")), (1, 0))
        self.assertNotIn('milan_fault_slack_seconds{side="listener",rank="last_4"}', p)
        # what only the other side has
        self.assertNotRegex(p, r'milan_fault_(wake_late_seconds|skipped_slots)\{side="listener"')
        self.assertNotRegex(p, r'milan_fault_(tick_to_drain|deficit|missing|frames|input|sequence|last)\w*\{side="talker"')

    def test_timing_of_one_side(self):
        """A side that a run does not have is absent, not zero."""
        blocks("timing-no-talker")
        p = self.page()
        self.assertNotRegex(p, r'milan_talker_(lead|fixed_delay|late_limit|fault_slots)|side="talker"|milan_loop_\w+\{loop="talker"')
        self.assertNotRegex(p, r'source="talker_|milan_talker_(slack|wake|fifo)_\w+\{window')
        self.assertNotRegex(p, r'milan_loop_(work|passes)|_work"')            # nor has this run the loops
        self.assertEqual(sample(p, "milan_listener_sequence_back_total", index="3"), 4001)
        blocks("timing-no-tick")
        p = self.page()
        self.assertNotRegex(p, r'\nmilan_listener_(drain|tick_to_drain)|source="listener_(delay|drain)"')
        self.assertEqual(sample(p, "milan_listener_sequence_back_total", index="3"), 4001)
        # too little of input 1's last second is covered: no figures of it, and the page says so
        self.assertNotRegex(p, r'milan_listener_slack_seconds\{index="1",window="1s"')
        self.assertIn('milan_listener_slack_seconds{index="1",window="5s"', p)
        ground = lambda name, window: sample(p, "milan_timing_window_" + name, source="listener_slack_1", window=window)  # noqa: E731
        self.assertEqual([ground(name, "1s") for name in ("covered_seconds", "reports_left_out", "samples")], [0, 12, 0])
        self.assertEqual([ground(name, "5s") for name in ("covered_seconds", "reports_left_out")], [4.4, 12])
        self.assertGreater(sample(p, "milan_timing_samples_total", source="listener_slack_1"), 0)
        blocks("timing-quiet")
        p = self.page()
        self.assertNotRegex(p, r'milan_listener_(slack|guard|early|unseen|faults|missing|late_by|drain|tick)|side="listener"|milan_loop_\w+\{loop="listener"')
        self.assertNotIn('source="listener_', p)
        self.assertEqual(sample(p, "milan_talker_lead_seconds"), 0.003)

    def test_quiet_timing_sources_left_out(self):
        """A source that stands still, one with no window, one with no sample, and a run without the loops."""
        blocks("timing-quiet")
        p = self.page()
        self.assertEqual(sample(p, "milan_exporter_source_up", source="timing"), 1)
        for gone in ("milan_talker_slack_seconds", "milan_talker_wake_late_seconds", "milan_talker_fifo_window_frames",
                     "milan_loop_work_seconds", "milan_loop_passes", "milan_media_clock_error_seconds", "9223372036",
                     'source="talker_work"', 'source="media_clock"', 'rank="first_3"', 'rank="last_'):
            self.assertNotIn(gone, p)
        self.assertGreater(sample(p, "milan_timing_age_seconds", source="talker_slack"), 3)     # why it is not there
        self.assertNotIn('milan_timing_window_covered_seconds{source="talker_slack"', p)
        self.assertEqual(sample(p, "milan_timing_window_samples", source="talker_fifo", window="1s"), 0)
        self.assertEqual(sample(p, "milan_timing_samples_total", source="talker_slack"), 1000000)
        # the second record has no slack, only its wake
        self.assertEqual(sample(p, "milan_fault_wake_late_seconds", side="talker", rank="first_2"), 1900001e-9)
        self.assertNotIn('milan_fault_slack_seconds{side="talker",rank="first_2"}', p)
        self.assertEqual(sample(p, "milan_fault_kind", side="talker", rank="first_2", kind="send_error"), 1)
        self.assertEqual(sample(p, "milan_fault_records_total", side="talker", state="left_out"), 0)

    def test_a_side_that_stands_still(self):
        """Its totals stay on the page and look like calm: the page says that its thread gives no reports."""
        sides = lambda p: {dict(labels)["side"]: value for labels, value in samples(p, "milan_timing_side_reports").items()}  # noqa: E731
        self.assertEqual(sides(self.page()), {"talker": 1, "listener": 1})
        blocks("timing-listener-stands")
        p = self.page()
        self.assertEqual(sides(p), {"talker": 1, "listener": 0})
        self.assertEqual(sample(p, "milan_exporter_source_up", source="timing"), 1)     # the main thread still writes
        self.assertEqual(sample(p, "milan_listener_missing_sequence_numbers_total", index="0"), 1000)
        self.assertEqual(sample(p, "milan_loop_passes_total", loop="listener"), 70001)
        self.assertNotIn("milan_listener_slack_seconds{", p)
        self.assertIn("milan_talker_slack_seconds{", p)
        # the other side the same: a listener that runs is no report of the talker's
        blocks("timing-talker-stands")
        p = self.page()
        self.assertEqual(sides(p), {"talker": 0, "listener": 1})
        self.assertEqual(sample(p, "milan_loop_passes_total", loop="talker"), 70000)
        self.assertNotIn("milan_talker_slack_seconds{", p)
        self.assertIn("milan_listener_slack_seconds{", p)
        # one source at rest is not the thread's: the talker's others go on. No loops, and no listener
        blocks("timing-quiet")
        self.assertEqual(sides(self.page()), {"talker": 1})
        # the packet socket gives no delay and no count, but each packet is a report
        blocks("timing-no-tick")
        self.assertEqual(sides(self.page()), {"listener": 1})

    def test_equal_thresholds_once(self):
        """The slow pass set to a fixed threshold: one series for both (page() finds a doubled one)."""
        for slow in ("100", "150"):
            blocks("timing-slow-" + slow)
            self.assertEqual(samples(self.page(), "milan_loop_passes_over_total"),
                             {(("loop", loop), ("threshold_us", t)): 200 - int(t) + more
                              for loop, more in (("talker", 0), ("listener", 10)) for t in ("100", "150")}, slow)
        blocks("timing-loop-starts")
        self.assertNotIn("milan_loop_passes", self.page())

    def test_timing_off_is_not_down(self):
        """A run without the block has no up flag for it, or every board with it off would read as missing one."""
        blocks("no-timing")
        p = self.page()
        self.assertNotRegex(p, r'milan_exporter_source_\w+\{source="timing"')
        self.assertNotRegex(p, r"\nmilan_(timing|fault|talker_slack)_")
        self.assertEqual(sample(p, "milan_exporter_source_up", source="media"), 1)

    @unittest.skipIf(os.geteuid() == 0, "root reads every block")
    def test_a_block_that_may_not_be_read_is_down(self):
        """It is there, so it is no run without it."""
        for source, name in (("timing", "milan-media-tm"), ("media", "milan-media"), ("datapath", "milan-datapath")):
            blocks("fresh")
            block = Path("/dev/shm" + PREFIX + name)
            self.assertEqual(block.stat().st_mode & 0o777, 0o644, name)
            block.chmod(0o200)                  # of the test's own user, whom the others' bits do not concern
            try:
                p = self.page()
            finally:
                block.chmod(0o644)
            self.assertEqual(sample(p, "milan_exporter_source_up", source=source), 0)
            self.assertEqual(sample(p, "milan_exporter_read_retries_total", source=source), 0)
            self.assertNotIn(f'milan_exporter_source_age_seconds{{source="{source}"}}', p)

    def test_a_block_under_any_umask(self):
        """Its readers are other users than its writer: the mode is not left to the umask of whoever starts that one."""
        for umask in (0o077, 0o777, 0):
            blocks("clean")
            subprocess.run([str(BLOCKS), PREFIX, "fresh"], check=True, umask=umask)
            for name in ("milan-media-tm", "milan-media", "milan-datapath"):
                self.assertEqual(Path("/dev/shm" + PREFIX + name).stat().st_mode & 0o777, 0o644, (oct(umask), name))

    def test_dead_timing_left_out(self):
        for mode in ("stale-timing", "timing-future", "timing-wrong-writer", "timing-old-version", "timing-short",
                     "timing-busy", "timing-unpublished", "timing-other-size", "timing-bad-publication"):
            blocks(mode)
            p = self.page()
            self.assertEqual(sample(p, "milan_exporter_source_up", source="timing"), 0, mode)
            self.assertNotRegex(p, r"\nmilan_(timing|fault|talker_slack)_", mode)
            self.assertEqual(sample(p, "milan_exporter_source_up", source="media"), 1, mode)
        blocks("stale-timing")
        self.assertGreater(sample(self.page(), "milan_exporter_source_age_seconds", source="timing"), 4)

    def test_an_exited_writer(self):
        """One that its parent has not waited for keeps its PID and its name: its blocks are not of now, nor is it up."""
        running = (self.root / "proc/4242/stat").read_text()
        for state, up in (("S", 1), ("R", 1), ("D", 1), ("Z", 0), ("X", 0)):
            for _ in range(5):          # a busy host can let the block grow old before the page is made
                blocks("fresh")
                p = self.variant_page(proc__4242__stat=running.replace(") S ", f") {state} "))
                if sample(p, "milan_exporter_source_up", source="timing") == up:
                    break
            for source in ("timing", "media"):
                self.assertEqual(sample(p, "milan_exporter_source_up", source=source), up, (state, source))
            self.assertEqual("milan_talker_slack_seconds{" in p, bool(up), state)
            self.assertEqual('process="milan-mediad"' in p, bool(up), state)             # nor its threads
            self.assertIn('process="milan-ctrld"', p)

    def test_impossible_timing_figures(self):
        """A report and a fault dated before any clock started have no age, its source totals only; nine inputs are four."""
        blocks("timing-bad-figures")
        p = self.page()
        self.assertEqual(sample(p, "milan_exporter_source_up", source="timing"), 1)
        self.assertNotRegex(p, r'milan_talker_wake_late_seconds\{|milan_timing_(age|window)_\w+\{source="talker_wake"')
        self.assertEqual(sample(p, "milan_timing_samples_total", source="talker_wake"), 1000001)
        self.assertNotIn('milan_fault_age_seconds{side="talker",rank="first_2"}', p)
        self.assertEqual(sample(p, "milan_fault_skipped_slots", side="talker", rank="first_2"), 11)
        self.assertEqual({dict(labels)["index"] for labels in samples(p, "milan_listener_sequence_back_total")}, set("0123"))

    # ---- the switch's own counters (tm_ethtool.h) --------------------------------------

    def switch_page(self, counters):
        """One page with the driver's counters scripted (TM_SHORT_ETHTOOL)."""
        run = subprocess.run([str(SHORT), "-P", "-r", str(self.root), "-s", PREFIX], capture_output=True, text=True,
                             check=True, env={**os.environ, "TM_SHORT_ETHTOOL": counters})
        self.assertIsNone(SANITIZER.search(run.stderr), run.stderr)
        self.assertEqual(promtext.check(run.stdout), [])
        return run.stdout

    def test_every_switch_counter_on_its_series(self):
        """Every counter of the board's driver, each with a value of its own, and only those the page takes."""
        names = ["p0_" + name for name in BOTH_PORTS] + BOTH_PORTS + WIRE_PORT_ONLY
        driver = {name: 1000 + k for k, name in enumerate(names)}
        expected = {"frames": {}, "priority_frames": {}, "priority_drops": {}, "losses": {}}
        for name, value in driver.items():
            port, counter = ("host", name[3:]) if name.startswith("p0_") else ("wire", name)
            if counter in ("rx_good_frames", "tx_good_frames"):
                expected["frames"][(("direction", counter[:2]), ("port", port))] = value
            elif match := re.fullmatch(r"tx_pri(\d)(_drop)?", counter):
                family = "priority_drops" if match.group(2) else "priority_frames"
                expected[family][(("port", port), ("priority", match.group(1)))] = value
            elif counter in LOSSES:
                expected["losses"][(("port", port), ("reason", counter))] = value
        self.assertEqual([len(series) for series in expected.values()], [4, 16, 16, 20])
        p = self.switch_page(scripted(driver))
        for family, series in expected.items():
            self.assertEqual(samples(p, f"board_eth_port_{family}_total"), series, family)
            self.assertIn(f"# TYPE board_eth_port_{family}_total counter\n", p)

    def test_switch_counters_absent_or_too_many(self):
        """A driver without the names, one with more counters than the buffers hold, and one that refuses: no
        family, no zero."""
        for counters in ("other=1", "many", "fail", ""):
            self.assertNotIn("board_eth_port", self.switch_page(counters), counters)

    def test_switch_counters_read_afresh_for_each_page(self):
        """One process, a page a second: a driver that then has another list, then refuses, then changes in the
        middle of a reading, then is back. Never a value under another's name or from the reading before, and no
        descriptor left open."""
        first = {"rx_good_frames": 1, "tx_good_frames": 2}
        second = {"rx_crc_errors": 3, "rx_good_frames": 4, "tx_good_frames": 5}
        d = self.start(binary=SHORT, env={"TM_SHORT_ETHTOOL": ";".join(
            (scripted(first), scripted(second), "fail", "no-names," + scripted(first), "no-values," + scripted(first),
             scripted(first)))})
        shown, opened = [], []
        for _ in range(6):
            _, _, p = get(d.port)
            frames, losses = samples(p, "board_eth_port_frames_total"), samples(p, "board_eth_port_losses_total")
            shown.append((sorted(frames.values()), sorted(losses.values())))
            time.sleep(1.1)                             # past the limiter's second: a new build
            opened.append(len(os.listdir(f"/proc/{d.proc.pid}/fd")))
        self.assertEqual(shown, [([1, 2], []), ([4, 5], [3]), ([], []), ([], []), ([], []), ([1, 2], [])])
        self.assertEqual(len(set(opened)), 1, opened)

    # ---- privacy (design 7.3) ---------------------------------------------------------

    def test_tokens_not_identities(self):
        p = self.page()
        self.assertEqual(sample(p, "milan_gptp_gm_info", gm=token_of(0x0200000000000002)), 1)
        self.assertEqual(sample(p, "milan_stream_input_talker_info", index="0",
                                talker=token_of(0x0200000000000400)), 1)
        for identity in ("0200000000000002", "0200000000000001", "0200000000000400", "020000000001"):
            self.assertNotIn(identity, p)

    def test_identity_mode(self):
        p = self.page("-I")
        self.assertEqual(sample(p, "milan_gptp_gm_info", gm="0200000000000002"), 1)
        self.assertEqual(sample(p, "milan_stream_input_talker_info", index="0", talker="0200000000000400"), 1)

    # ---- stale and absent sources (design 3.6) ---------------------------------------

    def test_stale_media_left_out(self):
        blocks("stale-media")
        p = self.page()
        self.assertEqual(sample(p, "milan_exporter_source_up", source="media"), 0)
        self.assertGreater(sample(p, "milan_exporter_source_age_seconds", source="media"), 2)
        for family in ("milan_talker_late_total", "milan_listener_late_pdus_total", "milan_stream_input_counter_total", "milan_gptp_phc_rate"):
            self.assertNotIn(family, p)
        self.assertIn("milan_stream_input_bound", p)    # the datapath block is still current
        self.assertIn("milan_gptp_locked", p)

    def test_busy_media_retried_then_down(self):
        blocks("busy-media")
        p = self.page()
        self.assertEqual(sample(p, "milan_exporter_source_up", source="media"), 0)
        self.assertEqual(sample(p, "milan_exporter_read_retries_total", source="media"), 3)

    def test_absent_media(self):
        blocks("no-media")
        p = self.page()
        self.assertEqual(sample(p, "milan_exporter_source_up", source="media"), 0)
        self.assertEqual(sample(p, "milan_exporter_read_retries_total", source="media"), 0)  # absent: no retry

    # ---- refusals and the table (design 3.1) -----------------------------------------

    def test_refusals_have_no_body(self):
        d = self.start()
        cases = [("POST /metrics HTTP/1.1\r\n\r\n", 405), ("GET /other HTTP/1.1\r\n\r\n", 404),
                 ("nonsense\r\n\r\n", 400)]
        for text, code in cases:
            status, headers, body = request(d.port, text)
            self.assertEqual((status, body, headers["Content-Length"]), (code, "", "0"), text)
        status, headers, _ = request(d.port, "PUT /metrics HTTP/1.1\r\n\r\n")
        self.assertEqual(headers.get("Allow"), "GET")
        _, _, body = get(d.port)
        self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="method"), 2)
        self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="not_found"), 1)

    def test_cached_page_states_its_age(self):
        d = self.start()
        _, _, first = get(d.port)
        time.sleep(0.3)
        _, _, second = get(d.port)
        strip = lambda page: page.split("# TYPE milan_exporter_scrapes_total")[0]  # noqa: E731
        self.assertEqual(strip(first), strip(second), "within a second the same body is served")
        self.assertGreaterEqual(sample(second, LAST_LINE), 0.3)
        self.assertEqual(sample(second, "milan_exporter_scrapes_total"), 2)

    def test_limiter_refuses_with_429(self):
        d = self.start("-F", "100000")                  # a build's CPU time x 100000: seconds of wait
        self.assertEqual(get(d.port)[0], 200)
        time.sleep(1.1)
        status, headers, body = get(d.port)
        self.assertEqual((status, body, headers["Content-Length"]), (429, "", "0"))

    def test_ninth_connection_gets_503(self):
        d = self.start()
        time.sleep(0.2)                                 # the start probe's slot is free again
        silent = [socket.create_connection(("127.0.0.1", d.port)) for _ in range(8)]
        time.sleep(0.2)
        status, _, body = get(d.port)
        self.assertEqual((status, body), (503, ""))
        for s in silent:
            s.close()
        time.sleep(0.2)
        self.assertEqual(get(d.port)[0], 200)

    def test_a_flood_past_the_spare_slots(self):
        """Refusals have a pace of their own and wait for it in the spare slots. An arrival that finds those busy
        too is closed at once with nothing said, and counted with the 503s; a deadline's close is a timeout."""
        d = self.start()
        before = get(d.port)[2]
        ends = []

        def watch(s, opened):
            with s:
                ends.append((silent_end(s), time.monotonic() - opened))

        watchers = []
        for _ in range(48):                             # 8 slots, 4 spare ones, 14 refusals at once
            s = socket.create_connection(("127.0.0.1", d.port), timeout=10)
            watchers.append(threading.Thread(target=watch, args=(s, time.monotonic()), daemon=True))
            watchers[-1].start()
        for w in watchers:
            w.join(timeout=15)
        after = get(d.port)[2]
        full, timeouts = (sample(after, "milan_exporter_rejected_total", reason=why) -
                          sample(before, "milan_exporter_rejected_total", reason=why) for why in ("full", "timeout"))
        self.assertEqual(len(ends), 48)
        self.assertLessEqual({end for end, _ in ends}, {"503", "closed"})
        refused = sum(end == "503" or seconds < BEFORE_ANY_DEADLINE for end, seconds in ends)
        self.assertEqual((full, timeouts), (refused, 48 - refused), sorted(ends))

    def test_silent_client_closed_after_2_s(self):
        d = self.start()
        with socket.create_connection(("127.0.0.1", d.port), timeout=5) as s:
            t0 = time.monotonic()
            self.assertEqual(s.recv(100), b"")
            self.assertGreater(time.monotonic() - t0, 1.5)
        _, _, body = get(d.port)
        self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="timeout"), 1)

    def test_request_over_1k_closed(self):
        d = self.start()
        status, _, _ = request(d.port, "GET /metrics HTTP/1.1\r\nX: " + "a" * 1100 + "\r\n\r\n")
        self.assertEqual(status, 400)

    def test_slow_reader_reset_and_others_served(self):
        d = self.start()
        slow = socket.socket()
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        slow.connect(("127.0.0.1", d.port))
        slow.sendall(b"GET /metrics HTTP/1.1\r\n\r\n")
        t0 = time.monotonic()
        # a second client waits behind the slow one and still gets a whole page in time
        status, headers, body = get(d.port)
        self.assertEqual(status, 200)
        self.assertEqual(int(headers["Content-Length"]), len(body.encode()))
        self.assertLess(time.monotonic() - t0, 4.0)
        data = b""
        try:
            while chunk := slow.recv(65536):
                data += chunk
        except ConnectionResetError:
            pass
        slow.close()
        head, _, got = data.partition(b"\r\n\r\n")
        length = int(re.search(rb"Content-Length: (\d+)", head).group(1))
        self.assertLess(len(got), length, "a cut answer must look cut")
        _, _, body = get(d.port)
        self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="reset"), 1)

    def test_wrong_writers_and_dead_reports(self):
        """A block whose writer is not its daemon, or whose report is not there yet, late or ahead, is down."""
        for mode, source in (("media-wrong-writer", "media"), ("dp-wrong-writer", "datapath"),
                             ("media-no-time", "media"), ("future-media", "media"), ("far-future-media", "media"),
                             ("media-old-version", "media"), ("media-short", "media")):
            blocks(mode)
            p = self.page()
            self.assertEqual(sample(p, "milan_exporter_source_up", source=source), 0, mode)
            other = "datapath" if source == "media" else "media"
            self.assertEqual(sample(p, "milan_exporter_source_up", source=other), 1, mode)
            if source == "media":
                self.assertNotIn("milan_talker_late_total", p, mode)
                self.assertNotIn('source_age_seconds{source="media"} -', p, mode)
                if "future" in mode:
                    self.assertNotIn('source_age_seconds{source="media"}', p, mode)     # no age from it at all
            else:
                self.assertNotIn("milan_stream_input_bound", p, mode)
        blocks("media-no-time")
        self.assertNotIn('source_age_seconds{source="media"}', self.page())

    def test_counters_shown_only_when_valid(self):
        blocks("partial-valid")
        p = self.page()
        self.assertEqual(sample(p, "milan_stream_input_counter_total", index="0", counter="FRAMES_RX"), 11)
        self.assertNotIn('milan_stream_input_counter_total{index="1",counter="FRAMES_RX"}', p)
        self.assertEqual(sample(p, "milan_stream_input_counter_total", index="1", counter="MEDIA_LOCKED"), 100)
        self.assertNotIn('milan_stream_output_counter_total{index="0",counter="FRAMES_TX"}', p)
        self.assertEqual(sample(p, "milan_stream_output_counter_total", index="1", counter="FRAMES_TX"), 14)

    def test_gptp_stale_without_movement(self):
        d = self.start("-G", "500")                     # stale after 0.5 s instead of 15 s
        self.assertEqual(sample(get(d.port)[2], "milan_exporter_source_up", source="gptp"), 1)
        time.sleep(1.1)                                 # past the limiter's second: a new build
        _, _, p = get(d.port)
        self.assertEqual(sample(p, "milan_exporter_source_up", source="gptp"), 0)
        self.assertNotIn("milan_gptp_offset_seconds", p)
        blocks("gptp-moved")
        time.sleep(1.1)
        self.assertEqual(sample(get(d.port)[2], "milan_exporter_source_up", source="gptp"), 1)

    def test_block_replaced_under_a_running_reader(self):
        """Each block is written once the limiter's second has passed, just before the build that reads it. The
        fresh one's report is then under media's 2 s however long the wait took; written before it, a slow host's
        wait made it stale."""
        d = self.start()
        self.assertEqual(sample(get(d.port)[2], "milan_exporter_source_up", source="media"), 1)
        time.sleep(1.1)                                 # past the limiter's second: a new build
        blocks("no-media")
        self.assertEqual(sample(get(d.port)[2], "milan_exporter_source_up", source="media"), 0)
        time.sleep(1.1)
        blocks("fresh")
        self.assertEqual(sample(get(d.port)[2], "milan_exporter_source_up", source="media"), 1)

    # ---- the page's caps (design 3.1) ------------------------------------------------

    def test_line_cap_both_sides(self):
        lines = len(self.page().splitlines())
        ok = subprocess.run([str(DAEMON), "-P", "-r", str(self.root), "-s", PREFIX, "-M", str(lines)],
                            capture_output=True, text=True)
        cut = subprocess.run([str(DAEMON), "-P", "-r", str(self.root), "-s", PREFIX, "-M", str(lines - 1)],
                             capture_output=True, text=True)
        self.assertEqual((ok.returncode, cut.returncode, cut.stdout), (0, 1, ""))

    def test_failed_build_503_then_recovery(self):
        blocks("no-media")
        small = len(self.page().splitlines())
        blocks("fresh")
        d = self.start("-M", str(small + 5))           # the full page no longer fits; one without media does
        self.assert_whole_refusal(raw(d.port, "GET /metrics HTTP/1.1\r\n\r\n"), 503)
        blocks("no-media")
        time.sleep(1.1)                                 # a failed build waits its second too
        status, headers, body = get(d.port)
        self.assertEqual(status, 200)
        self.assertEqual(promtext.check(body), [])
        self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="build"), 1)

    def test_scrape_bytes_counts_the_whole_answer(self):
        d = self.start()
        _, headers, _ = get(d.port)
        time.sleep(1.1)
        _, _, body = get(d.port)
        self.assertEqual(sample(body, "milan_exporter_scrape_bytes"), int(headers["Content-Length"]))

    # ---- pacing, deadlines and the CPU budget (design 3.1, 3.5) ---------------------

    def test_pacing_holds_across_answers(self):
        """Back-to-back answers together stay under 2 Mbit/s: a new connection earns no burst of its own."""
        d = self.start()
        get(d.port)
        t0, sent = time.monotonic(), 0
        for _ in range(20):
            sent += len(raw(d.port, "GET /metrics HTTP/1.1\r\n\r\n"))
        elapsed = time.monotonic() - t0
        self.assertGreater(sent, 200000)
        self.assertGreaterEqual(elapsed, sent / 250000)

    def test_refusals_paced_too(self):
        d = self.start()
        t0, sent = time.monotonic(), 0
        for _ in range(60):
            data = raw(d.port, "GET /other HTTP/1.1\r\n\r\n")
            self.assert_whole_refusal(data, 404)
            sent += len(data)
        self.assertGreaterEqual(time.monotonic() - t0, (sent - 1000) / 25000)

    def test_a_late_wakeup_serves_what_is_whole_and_closes_the_rest(self):
        """A wake-up late past two clients' 2 s, the daemon stopped across them: the request completed in the
        meantime is answered, as at any look; the one still in part is closed and counted."""
        d = self.start()
        whole, part = (socket.create_connection(("127.0.0.1", d.port), timeout=5) for _ in range(2))
        for s in (whole, part):
            s.sendall(b"GET /metrics HTTP/1.1\r\n")
        wait_until(lambda: unread(d, whole) == 0 and unread(d, part) == 0, "both read in part: their 2 s running")
        d.proc.send_signal(signal.SIGSTOP)
        time.sleep(2.2)
        whole.sendall(b"\r\n")
        d.proc.send_signal(signal.SIGCONT)
        self.assertEqual(read_to_end(part), b"", "a request in part, answered")
        whole_answer(self, read_to_end(whole))
        whole.close()
        part.close()
        self.assertEqual(sample(get(d.port)[2], "milan_exporter_rejected_total", reason="timeout"), 1)

    def test_a_turn_reads_a_reading_client_at_its_look_only_not_again_at_its_poll_event(self):
        """A turn takes a reading client's bytes once, at its look. Held up past A's 2 s in B's read, the turn
        leaves A's late CR queued through C's build, though A's earlier LF gave it a poll event; A's next look
        decides on what it finds."""
        d = self.start("-D", "350", binary=SHORT, env={"TM_SHORT_READ_STOP": "GET /nope"})    # C's 350 ms build
        a, b, c = (socket.create_connection(("127.0.0.1", d.port), timeout=10) for _ in range(3))
        opened = time.monotonic()
        a.sendall(REQUEST[:-3])
        wait_until(lambda: all(taken(d, s) and unread(d, s) == 0 for s in (a, b, c)), "A read in part: its 2 s run")
        time.sleep(max(0.0, 1.7 - (time.monotonic() - opened)))
        d.proc.send_signal(signal.SIGSTOP)
        wait_until(lambda: stopped(d.proc.pid), "stopped between two turns")
        a.sendall(b"\n")                               # a poll event for A, and its byte for the next look
        b.sendall(b"GET /nope HTTP/1.1\r\n\r\n")
        c.sendall(REQUEST)
        wait_until(lambda: unread(d, a) == 1 and unread(d, b) > 0 and unread(d, c) > 0, "the three queued")
        d.proc.send_signal(signal.SIGCONT)
        wait_until(lambda: unread(d, a) == 0 and unread(d, b) == 0 and stopped(d.proc.pid),
                   "the look took A's LF, then stopped in B's read")
        time.sleep(max(0.0, 2.2 - (time.monotonic() - opened)))
        a.sendall(b"\r")                               # past A's 2 s, before the turn goes on
        wait_until(lambda: unread(d, a) == 1, "A's CR queued")
        d.proc.send_signal(signal.SIGCONT)
        self.assert_whole_refusal(read_to_end(b), 404)
        time.sleep(max(0.0, 2.29 - (time.monotonic() - opened)))
        self.assertEqual(select.select([c], [], [], 0)[0], [], "C answered: its build over, this check too late")
        self.assertEqual(unread(d, a), 1, "A's CR read in C's turn, past A's 2 s and after its look")
        a.sendall(b"\n")
        whole_answer(self, read_to_end(a))             # whole at its next look: served, as at any look
        whole_answer(self, read_to_end(c))
        for s in (a, b, c):
            s.close()
        self.assertEqual(sample(get(d.port)[2], "milan_exporter_rejected_total", reason="timeout"), 0)

    def test_slow_build_keeps_its_time(self):
        """An answer's time starts when its page is ready, and the page states the build's time as its age."""
        d = self.start("-D", "1500")
        status, headers, body = get(d.port)
        self.assertEqual(status, 200)
        self.assertEqual(int(headers["Content-Length"]), len(body.encode()))
        self.assertGreaterEqual(sample(body, LAST_LINE), 1.4)

    def test_abandoned_request_frees_the_slot(self):
        d = self.start()
        get(d.port)
        abandon(d.port)
        t0 = time.monotonic()
        self.assertEqual(get(d.port)[0], 200)
        self.assertLess(time.monotonic() - t0, 0.8)     # a slot held to its deadline: 1 s at least
        time.sleep(1.1)
        self.assertGreaterEqual(sample(get(d.port)[2], "milan_exporter_rejected_total", reason="gone"), 1)

    def test_abandoned_behind_a_slow_reader(self):
        d = self.start()
        get(d.port)
        slow = socket.socket()
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        slow.connect(("127.0.0.1", d.port))
        slow.sendall(b"GET /metrics HTTP/1.1\r\n\r\n")
        time.sleep(0.1)
        for _ in range(3):
            abandon(d.port)
        t0 = time.monotonic()
        self.assertEqual(get(d.port)[0], 200)
        self.assertLess(time.monotonic() - t0, 3.0)
        slow.close()
        # the three left while they waited: dropped then, never answered
        _, _, body = get(d.port)
        self.assertEqual(sample(body, "milan_exporter_scrapes_total"), 4)       # warm-up, slow, next, this
        self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="gone"), 3)

    def test_abandoned_after_the_last_byte(self):
        """A client gone once its whole answer is with the kernel: its reset ends the drain at once."""
        blocks("no-media")                              # a page the socket's buffer takes whole
        d = self.start()
        get(d.port)
        slow = socket.socket()
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        slow.connect(("127.0.0.1", d.port))
        slow.sendall(b"GET /metrics HTTP/1.1\r\n\r\n")
        # draining: the daemon has shut its side
        wait_until(lambda: getattr(side(d, slow), "state", None) in (TCP_FIN_WAIT1, TCP_FIN_WAIT2),
                   "the answer draining")
        slow.close()                                    # unread data: an RST
        t0 = time.monotonic()
        self.assertEqual(get(d.port)[0], 200)
        self.assertLess(time.monotonic() - t0, 0.8)     # a drain to its deadline: 1 s at least
        _, _, body = get(d.port)
        self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="gone"), 1)
        self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="reset"), 0)

    def test_a_clean_close_that_lands_between_the_drain_reads_is_not_gone(self):
        """A client that takes its whole answer and closes while the daemon reads its socket: done, not gone.
        The queue once was read before the socket: the client's last ACK and FIN landed between the two, a full
        queue next to CLOSE, and a clean close counted as gone (each time on some kernels, once in a while on
        others). Here the first read finds the socket open with bytes queued, the next closed and empty. A client
        reset with bytes queued is the control: gone, so the drain did read the timeline."""
        for timeline, gone in (("open/4096,closed/0", 0), ("closed/4096,closed/4096", 1)):
            with self.subTest(timeline=timeline):
                d = self.start(binary=SHORT, env={"TM_SOCKET_TIMELINE": timeline})
                self.assertEqual(get(d.port)[0], 200)
                _, _, body = get(d.port)                # answered once the first drain has ended
                self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="gone"), gone)
                self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="reset"), 0)

    def test_a_drain_is_looked_at_once_more_at_its_deadline(self):
        """An answer whose next look would come after its deadline: the deadline looks once more and resets it only
        if it is still owed. It once reset at once: a client that had taken it all since the last look, its write
        side still open, was reset. Owed still, or reset by its client with bytes queued, are the controls."""
        owed = "open/1000000000,open/1000000000"       # a queue that takes far past the deadline at the paced rate
        for timeline, gone, reset in ((owed, 0, 0), (f"{owed},{owed}", 0, 1), (f"{owed},closed/4096,closed/4096", 1, 0)):
            with self.subTest(timeline=timeline):
                d = self.start(binary=SHORT, env={"TM_SOCKET_TIMELINE": timeline})
                with socket.create_connection(("127.0.0.1", d.port), timeout=5) as s:
                    s.sendall(b"GET /metrics HTTP/1.1\r\n\r\n")
                    self.assertEqual(read_to_end(s).split()[1], b"200")
                    _, _, body = get(d.port)            # answered once the first drain has ended
                self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="gone"), gone)
                self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="reset"), reset)

    def test_a_soft_error_does_not_end_a_drain(self):
        """SO_ERROR holds a soft error too, an ICMP one that a connection retries past. A drain that finds one with
        bytes queued and the socket open is still owed; its client then takes the rest: done. It was once gone."""
        unreachable = f"open/4096/{errno.EHOSTUNREACH}"
        d = self.start(binary=SHORT, env={"TM_SOCKET_TIMELINE": f"{unreachable},{unreachable}"})
        self.assertEqual(get(d.port)[0], 200)
        _, _, body = get(d.port)                        # answered once the first drain has ended
        self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="gone"), 0)
        self.assertEqual(sample(body, "milan_exporter_rejected_total", reason="reset"), 0)

    def test_short_sends_still_whole(self):
        """Short writes and EAGAIN, at any byte and at each part's boundary: every answer arrives whole."""
        for cut, again in (("1", "0"), ("23", "0"), ("iov", "3"), ("251", "4")):
            env = {"TM_SHORT_SEND": cut, "TM_SHORT_EAGAIN": again}
            d = self.start(binary=SHORT, env=env)
            for text, code in (("GET /other HTTP/1.1\r\n\r\n", 404), ("POST /metrics HTTP/1.1\r\n\r\n", 405),
                               ("nonsense\r\n\r\n", 400)):
                self.assert_whole_refusal(raw(d.port, text), code)
            if cut != "1":                              # a byte a call: refusals only, a page would take minutes
                status, headers, body = get(d.port)
                self.assertEqual((status, int(headers["Content-Length"])), (200, len(body.encode())), env)
                self.assertEqual(promtext.check(body), [], env)
            time.sleep(0.2)
            silent = [socket.create_connection(("127.0.0.1", d.port)) for _ in range(8)]
            time.sleep(0.2)
            self.assert_whole_refusal(raw(d.port, "GET /metrics HTTP/1.1\r\n\r\n"), 503)
            for s in silent:
                s.close()
            rc, err = d.stop()
            self.assertEqual(rc, 0, err)

    def test_a_failed_send_does_not_hold_up_the_next_answer(self):
        """An answer whose client goes in the middle of its paced sending frees the slot for the next request at
        once: no other connection, and no 5 s look at usb0, is needed to wake the daemon."""
        d = self.start(binary=SHORT, env={"TM_SHORT_EPIPE": "3"})  # the first answer's second paced piece fails
        first, second = self.both_queued_in_one_turn(d)
        t0 = time.monotonic()
        whole, cut = read_to_end(second), read_to_end(first)
        elapsed = time.monotonic() - t0
        first.close()
        second.close()
        whole_answer(self, whole)
        head, _, body = cut.partition(b"\r\n\r\n")
        self.assertEqual(head.split()[1:2], [b"200"], "the first answer begins before its send fails")
        self.assertLess(len(body), int(re.search(rb"Content-Length: (\d+)", head).group(1)),
                        "the first answer is cut where its send failed")
        # without its wake-up, the queued request waits for the 5 s look at usb0
        self.assertLess(elapsed, 3.0, "the queued request waited for something else to wake the daemon")
        _, _, page = get(d.port)
        self.assertEqual(sample(page, "milan_exporter_rejected_total", reason="gone"), 1)

    @staticmethod
    def both_queued_in_one_turn(d):
        """Two connections, both taken, then their requests queued for one turn, by the setup's deadline from the
        first connect: the second waits before the first fails."""
        deadline = setup_deadline()
        first = socket.create_connection(("127.0.0.1", d.port), timeout=5)
        second = socket.create_connection(("127.0.0.1", d.port), timeout=5)
        wait_until(lambda: taken(d, first) and taken(d, second), "both taken", deadline=deadline)
        send_in_one_turn(d, (first, second), deadline=deadline)
        return first, second

    def test_requests_read_in_one_turn_are_answered_in_arrival_order(self):
        """Two requests that one turn reads together: the earlier connection's is answered first, whatever slots the
        two took. A slot freed between their arrivals once went to the later one, and the tie to the lower slot.
        Each step waits until the daemon's sockets show it; each answer's tail numbers it among the answers."""
        d = self.start()
        early, late = self.queued_in_reversed_slots(d)
        bodies = [whole_answer(self, read_to_end(s)) for s in (early, late)]   # the late one starts after
        early.close()
        late.close()
        numbers = [sample(body, "milan_exporter_scrapes_total") for body in bodies]
        self.assertLess(numbers[0], numbers[1], "the later connection was answered first")

    @staticmethod
    def queued_in_reversed_slots(d):
        """Two connections, the early one in slot 1 and the late one in slot 0, their requests queued for one turn,
        each step seen on the daemon's sides, by the setup's deadline from the first connect."""
        def connect():
            return socket.create_connection(("127.0.0.1", d.port), timeout=5)

        deadline = setup_deadline()
        probe = connect()
        wait_until(lambda: taken(d, probe), "the probe taken, in slot 0", deadline=deadline)
        early = connect()
        wait_until(lambda: taken(d, early), "the early one taken, in slot 1", deadline=deadline)
        probe_port = port_of(probe)
        probe.close()
        wait_until(lambda: released(d, probe_port), "the probe closed: slot 0 free again", deadline=deadline)
        late = connect()
        wait_until(lambda: taken(d, late), "the late one taken, in slot 0", deadline=deadline)
        send_in_one_turn(d, (early, late), deadline=deadline)
        return early, late

    # ---- the supervisor's beats --------------------------------------------------------

    def beats_within(self, d, seconds):
        """How many beats (-b) come on the daemon's stdout in that time; each is one empty line."""
        out = d.proc.stdout.fileno()
        end = time.monotonic() + seconds
        got = b""
        while (left := end - time.monotonic()) > 0:
            if select.select([out], [], [], left)[0]:
                got += os.read(out, 100)
        self.assertEqual(got.strip(b"\n"), b"")
        return len(got)

    def test_beats_come_every_5_s_idle_and_none_in_a_cpu_pause(self):
        """A beat says that requests are served. In a CPU pause none is, so a pause past the supervisor's 30 s ends
        the run: only the kernel's work on a full group makes one that long."""
        d = self.start("-b", "-C", "500")               # a 404 begins a pause of about 22 s
        self.assertEqual(self.beats_within(d, 1.0), 1, "one at the start")
        self.assertEqual(self.beats_within(d, 5.5), 1, "one 5 s later, idle")
        self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)
        with socket.create_connection(("127.0.0.1", d.port), timeout=5) as late:
            late.sendall(REQUEST)
            self.assertEqual(self.beats_within(d, 10.5), 0, "none in the pause")
            self.assertEqual(select.select([late], [], [], 0)[0], [], "paused all along: nothing served")
            self.assertGreaterEqual(self.beats_within(d, 16.0), 1, "again after it")

    def test_a_deadline_inside_a_cpu_pause_brings_no_beat(self):
        """The pause is a long sleep, but a client taken before it can wake the loop inside it: its request, cut
        short, has 2 s to arrive. The next beat is due by then; the loop still serves nobody, and must not beat."""
        d = self.start("-b", "-C", "500")               # a 404 begins a pause of about 22 s
        self.assertEqual(self.beats_within(d, 1.0), 1, "one at the start")
        self.assertEqual(self.beats_within(d, 5.5), 1, "one 5 s later, idle")
        time.sleep(3.0)                                 # the next is due about 1.5 s from here
        with socket.create_connection(("127.0.0.1", d.port), timeout=5) as cut_short:
            cut_short.sendall(b"GET /met")
            time.sleep(0.3)                             # taken: its 2 s end inside the pause
            self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)
            self.assertEqual(self.beats_within(d, 10.0), 0, "none in the pause, whatever wakes the loop")

    def test_a_loop_held_in_a_turn_does_not_beat(self):
        """A turn that does not end answers nobody: its beats stop, and come again once it ends."""
        d = self.start("-b", "-D", "8000")              # a build of 8 s, all in one turn
        self.assertEqual(self.beats_within(d, 1.0), 1, "one at the start")
        with socket.create_connection(("127.0.0.1", d.port), timeout=20) as client:
            client.sendall(REQUEST)
            self.assertEqual(self.beats_within(d, 7.0), 0, "none while the build holds the turn")
            self.assertGreaterEqual(self.beats_within(d, 3.0), 1, "again after it")

    def test_no_beats_unless_asked(self):
        d = self.start()
        self.assertEqual(self.beats_within(d, 5.5), 0)

    def test_a_beat_with_no_reader_does_not_end_the_exporter(self):
        d = self.start("-b")
        d.proc.stdout.close()
        d.proc.stdout = None
        time.sleep(6.0)                                 # one more beat, into a pipe nobody holds
        self.assertEqual(get(d.port)[0], 200)

    @staticmethod
    def paid_back(cpu_seconds, share=0.02):
        """The seconds the CPU budget's 2 % takes to pay back what the daemon used, its two readings each a clock
        tick out (/proc counts in ticks)."""
        return (cpu_seconds + 2 / os.sysconf("SC_CLK_TCK")) / share

    def test_the_cpu_budget_pauses_the_loop_then_lets_it_go(self):
        """In debt to its CPU budget (-C: a 404 counts 90 ms), the loop takes nothing until 2 % of the time has paid
        the debt back, then serves again. The pause is counted in the tail."""
        d = self.start("-C", "90")
        time.sleep(3.0)                                 # the budget's 50 ms burst full again after the start
        cpu0 = d.cpu_seconds()
        self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)
        t0 = time.monotonic()
        self.assertEqual(get(d.port)[0], 200)
        waited = time.monotonic() - t0
        cpu1 = d.cpu_seconds()
        t1 = time.monotonic()
        status, _, page = get(d.port)
        again = time.monotonic() - t1
        cpu2 = d.cpu_seconds()
        # 40 ms over the 50 ms burst, paid back at 20 ms a second: 2 s (1 s at 4 %, nothing without a pause).
        # The daemon's own CPU is charged too, 1 s for each 20 ms: microseconds on a desktop, tens of ms in a
        # slow virtual machine. The bounds add what it used, and a clock tick each side of the reading.
        self.assertGreater(waited, 1.6)
        self.assertLess(waited, 4.0 + self.paid_back(cpu1 - cpu0), f"own CPU {cpu1 - cpu0:.2f} s")
        self.assertEqual(status, 200)
        self.assertLess(again, 1.2 + self.paid_back(cpu2 - cpu0), "served again once the debt is paid")
        self.assertGreaterEqual(sample(page, "milan_exporter_cpu_pauses_total"), 1)
        self.assertGreater(sample(page, "milan_exporter_cpu_paused_seconds_total"), 1.5)

    def test_a_silent_client_is_closed_on_time_during_a_cpu_pause(self):
        """A CPU pause stops reading and sending, not the deadlines: a silent client taken before it is closed 2 s
        after its connect, while a request that comes during the pause waits in the backlog."""
        d = self.start("-C", "500")                     # 450 ms over the burst: a pause of about 22 s
        silent = socket.create_connection(("127.0.0.1", d.port), timeout=5)
        opened = time.monotonic()
        self.assertEqual(get(d.port)[0], 200)           # taken after the silent one, so the silent one is taken
        self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)
        late = socket.create_connection(("127.0.0.1", d.port), timeout=5)
        late.sendall(b"GET /metrics HTTP/1.1\r\n\r\n")
        self.assertEqual(silent.recv(100), b"", "closed with nothing said")
        closed = time.monotonic() - opened
        cpu0 = d.cpu_seconds()
        late.settimeout(3.0)
        with self.assertRaises(socket.timeout):
            late.recv(100)                              # not taken during the pause
        cpu = d.cpu_seconds() - cpu0
        late.close()
        silent.close()
        self.assertGreater(closed, 1.8)
        self.assertLess(closed, 5.0)                    # its 2 s, not the pause's 22
        # a pause costs nothing: one that looked at the budget on each wake-up spent what each sleep earned
        self.assertLess(cpu, 0.03, f"{cpu:.3f} s of CPU in 3 s of a pause")
        rc, err = d.stop()                              # SIGTERM ends a pause at once
        self.assertEqual(rc, 0, err)

    def test_a_half_sent_request_keeps_its_own_deadline_during_a_cpu_pause(self):
        """Only a whole request waits on the exporter during a CPU pause. A client that sent part of one, as
        a silent one, is closed 2 s after it was taken, not at the pause's end; one that sent all of it is served
        whole once the pause ends."""
        d = self.start("-C", "150")                     # 100 ms over the burst: a pause of about 5 s
        half = socket.create_connection(("127.0.0.1", d.port), timeout=15)
        whole = socket.create_connection(("127.0.0.1", d.port), timeout=15)
        opened = time.monotonic()
        wait_until(lambda: taken(d, half) and taken(d, whole), "both taken, their 2 s running")
        self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)
        half.sendall(b"GET /met")
        whole.sendall(REQUEST)
        wait_until(lambda: unread(d, half) == 8 and unread(d, whole) == len(REQUEST), "both sent, unread: paused")
        self.assertEqual(read_to_end(half), b"", "closed with nothing said")
        half_closed = time.monotonic() - opened
        answer = read_to_end(whole)
        served = time.monotonic() - opened
        half.close()
        whole.close()
        self.assertGreater(half_closed, 1.8)
        self.assertLess(half_closed, 3.5, "its own 2 s, not the pause's 5")
        head, _, body = answer.partition(b"\r\n\r\n")
        self.assertEqual(head.split()[1:2], [b"200"], answer[:80])
        self.assertEqual(len(body), int(re.search(rb"Content-Length: (\d+)", head).group(1)))
        self.assertGreater(served, 3.5, "served after the pause")
        _, _, page = get(d.port)
        self.assertGreaterEqual(sample(page, "milan_exporter_rejected_total", reason="timeout"), 1)

    def test_a_late_look_in_a_cpu_pause_serves_what_is_whole_and_closes_the_rest(self):
        """A look that comes late, the daemon stopped across the reading clients' 2 s: a request whole by then is
        served once the pause ends, even one whose last bytes came after its 2 s, or that has more after it. A
        request still in part at that look is closed and counted, at the look, not at the pause's end."""
        d = self.start("-C", "150")                     # 100 ms over the burst: a pause of about 5 s
        clients = {name: socket.create_connection(("127.0.0.1", d.port), timeout=15)
                   for name in ("early", "late", "trailing", "part")}
        opened = time.monotonic()
        for c in clients.values():
            c.sendall(b"GET /metrics HTTP/1.1\r\n")
        wait_until(lambda: all(unread(d, c) == 0 for c in clients.values()), "all read in part: their 2 s running")
        timeouts0 = sample(get(d.port)[2], "milan_exporter_rejected_total", reason="timeout")
        self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)    # the pause
        clients["early"].sendall(b"\r\n")              # whole well before its 2 s
        clients["trailing"].sendall(b"\r\n")
        time.sleep(max(0.0, 1.75 - (time.monotonic() - opened)))
        d.proc.send_signal(signal.SIGSTOP)
        wait_until(lambda: stopped(d.proc.pid), "stopped before the 2 s")
        time.sleep(max(0.0, 2.25 - (time.monotonic() - opened)))
        clients["late"].sendall(b"\r\n")               # whole only after its 2 s
        clients["trailing"].sendall(b"G")               # a byte after its whole request
        d.proc.send_signal(signal.SIGCONT)
        self.assertEqual(read_to_end(clients["part"]), b"", "a request in part, answered")
        part_closed = time.monotonic() - opened
        answers = {name: read_to_end(clients[name]) for name in ("early", "late", "trailing")}
        served = time.monotonic() - opened
        for c in clients.values():
            c.close()
        for name, answer in answers.items():
            with self.subTest(client=name):
                whole_answer(self, answer)
        self.assertLess(part_closed, 3.5, "closed at the late look, not at the pause's end")
        self.assertGreater(served, 3.5, "served after the pause")
        timeouts = sample(get(d.port)[2], "milan_exporter_rejected_total", reason="timeout") - timeouts0
        self.assertEqual(timeouts, 1, "the one in part counted")

    def test_a_request_whole_in_the_last_ms_of_its_2_s_waits_for_the_pause_end(self):
        """During a CPU pause a request whose last bytes come just before its 2 s is whole at the deadline's look:
        served once the pause ends, as outside a pause."""
        d = self.start("-C", "150")                     # a pause of about 5 s
        c = socket.create_connection(("127.0.0.1", d.port), timeout=15)
        opened = time.monotonic()
        c.sendall(b"GET /metrics HTTP/1.1\r\n")
        wait_until(lambda: unread(d, c) == 0, "read in part: its 2 s running")
        self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)    # the pause
        while time.monotonic() - opened < 1.985:        # its 2 s run from its take, after the connect
            time.sleep(0.0005)
        c.sendall(b"\r\n")
        sent = time.monotonic() - opened
        answer = read_to_end(c)
        served = time.monotonic() - opened
        c.close()
        self.assertLess(sent, 1.998, "the test itself sent late")
        whole_answer(self, answer)
        self.assertGreater(served, 3.5, "served after the pause")

    def test_bytes_after_a_whole_request_never_undo_it_in_a_cpu_pause(self):
        """A request whole early in a CPU pause, looked at whole at its 2 s, stays whole when more bytes come after
        it before the pause ends: served once it ends, not closed as late."""
        d = self.start("-C", "150")                     # a pause of about 5 s
        c = socket.create_connection(("127.0.0.1", d.port), timeout=15)
        opened = time.monotonic()
        wait_until(lambda: taken(d, c), "taken, its 2 s running")
        self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)    # the pause
        c.sendall(REQUEST)
        wait_until(lambda: unread(d, c) == len(REQUEST), "sent, unread: paused")
        time.sleep(max(0.0, 2.25 - (time.monotonic() - opened)))
        c.sendall(b"G")                                 # after its 2 s, before the pause's end
        answer = read_to_end(c)
        served = time.monotonic() - opened
        c.close()
        whole_answer(self, answer)
        self.assertGreater(served, 3.5, "served after the pause")

    def test_a_request_whole_at_the_resume_is_taken_before_any_build(self):
        """At the end of a pause the reading clients are looked at first: a request whole by then is taken before
        the next build, which can outlast what was left of its 2 s, and is served after it."""
        # a pause of about 1 s; each build 350 ms longer, more than the 200 ms of A's 2 s left when it begins
        d = self.start("-C", "70", "-D", "350")
        a, b, c = (socket.create_connection(("127.0.0.1", d.port), timeout=10) for _ in range(3))
        opened = time.monotonic()
        a.sendall(REQUEST[:-1])
        wait_until(lambda: all(taken(d, s) for s in (a, b, c)) and unread(d, a) == 0, "all taken, A read in part")
        time.sleep(max(0.0, 1.8 - (time.monotonic() - opened)))
        d.proc.send_signal(signal.SIGSTOP)
        try:
            wait_until(lambda: stopped(d.proc.pid), "stopped")
            b.sendall(REQUEST)                          # read in the turn the refusal begins the pause in
            c.sendall(b"GET /nope HTTP/1.1\r\n\r\n")
            wait_until(lambda: unread(d, b) == len(REQUEST) and unread(d, c) > 0, "both queued")
        finally:
            d.proc.send_signal(signal.SIGCONT)
        self.assert_whole_refusal(read_to_end(c), 404)
        a.sendall(REQUEST[-1:])                         # whole in the pause, 0.2 s before its 2 s
        wait_until(lambda: unread(d, a) == 1, "queued, unread: paused")
        answers = {"A": read_to_end(a), "B": read_to_end(b)}
        for s in (a, b, c):
            s.close()
        for name, answer in answers.items():
            with self.subTest(client=name):
                whole_answer(self, answer)
        self.assertEqual(sample(get(d.port)[2], "milan_exporter_rejected_total", reason="timeout"), 0)

    def test_a_request_in_part_at_a_look_past_its_2_s_is_closed_at_that_look(self):
        """A look in a pause decides by the time it is made at: held up before it, past the 2 s, it finds the
        request in part and closes it, and bytes sent after it make no request of it."""
        d = self.start("-C", "80", binary=SHORT, env={"TM_SHORT_PEEK_STOP": "1"})     # a pause of about 1.5 s
        c = socket.create_connection(("127.0.0.1", d.port), timeout=10)
        opened = time.monotonic()
        c.sendall(REQUEST[:-2])
        wait_until(lambda: taken(d, c) and unread(d, c) == 0, "read in part: its 2 s running")
        time.sleep(max(0.0, 1.0 - (time.monotonic() - opened)))    # a second's room for a slow runner
        self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)    # the turn at its 2 s pauses
        wait_until(lambda: stopped(d.proc.pid), "stopped just before the pause's first look")
        c.sendall(b"\r")
        time.sleep(max(0.0, 2.2 - (time.monotonic() - opened)))
        d.proc.send_signal(signal.SIGCONT)              # the look, past the 2 s: still in part
        time.sleep(max(0.0, 2.3 - (time.monotonic() - opened)))
        try:
            c.sendall(b"\n")                           # whole only after that look
        except OSError:
            pass                                        # closed at it already
        self.assertEqual(read_to_end(c), b"", "a request in part at its look, answered")
        c.close()
        self.assertEqual(sample(get(d.port)[2], "milan_exporter_rejected_total", reason="timeout"), 1)

    def test_a_pause_begun_after_the_2_s_serves_a_request_whole_at_its_first_look(self):
        """A turn held up past a client's 2 s, then a pause begun by its own refusal: the request came whole in
        the meantime, so the pause's first look keeps it and it is served, not closed at the resume."""
        d = self.start("-C", "150", binary=SHORT, env={"TM_SHORT_READ_STOP": "GET /nope"})    # a pause of 5 s
        a = socket.create_connection(("127.0.0.1", d.port), timeout=15)
        opened = time.monotonic()
        a.sendall(REQUEST[:-2])
        wait_until(lambda: taken(d, a) and unread(d, a) == 0, "read in part: its 2 s running")
        time.sleep(max(0.0, 1.0 - (time.monotonic() - opened)))    # a second's room for a slow runner
        c = socket.create_connection(("127.0.0.1", d.port), timeout=15)
        c.sendall(b"GET /nope HTTP/1.1\r\n\r\n")
        wait_until(lambda: stopped(d.proc.pid), "stopped with the refusal's request read, before its charge")
        self.assertLess(time.monotonic() - opened, 2.0, "the held turn looked only after the 2 s: nothing to show")
        time.sleep(max(0.0, 2.05 - (time.monotonic() - opened)))
        a.sendall(b"\r\n")                             # whole after its 2 s, before the turn that pauses
        d.proc.send_signal(signal.SIGCONT)
        self.assert_whole_refusal(read_to_end(c), 404)
        answer = read_to_end(a)
        a.close()
        c.close()
        whole_answer(self, answer)
        self.assertEqual(sample(get(d.port)[2], "milan_exporter_rejected_total", reason="timeout"), 0)

    def test_what_was_read_before_a_cpu_pause_counts_with_what_came_in_it(self):
        """A request whose start the daemon read before a pause and whose last LF came in it is whole: served once
        the pause ends. So are 1,024 bytes with no end, the request's whole room: refused with 400 then. Neither
        is closed as silent at its 2 s."""
        d = self.start("-C", "150")                     # a pause of about 5 s
        start = b"GET /metrics HTTP/1.1\r\nX-Pad: "
        full = start + b"a" * (TM_REQUEST_MAX - len(start) - 4) + b"\r\n\r\n"
        split = socket.create_connection(("127.0.0.1", d.port), timeout=15)
        room = socket.create_connection(("127.0.0.1", d.port), timeout=15)
        opened = time.monotonic()
        split.sendall(full[:-1])
        wait_until(lambda: unread(d, split) == 0 and taken(d, room), "all but the last LF read, one byte of room left")
        self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)    # the pause
        split.sendall(full[-1:])
        room.sendall(start + b"a" * (TM_REQUEST_MAX - len(start)))
        wait_until(lambda: unread(d, split) == 1 and unread(d, room) == TM_REQUEST_MAX, "both sent, unread: paused")
        answers = [read_to_end(split), read_to_end(room)]
        elapsed = time.monotonic() - opened
        split.close()
        room.close()
        self.assertEqual(len(full), TM_REQUEST_MAX)
        whole_answer(self, answers[0])
        self.assertEqual(answers[1].split()[1:2], [b"400"], answers[1][:80])
        self.assertGreater(elapsed, 3.5, "answered after the pause, not closed at 2 s")

    def test_a_cpu_pause_costs_the_waiting_clients_no_time(self):
        """Deadlines that wait on the exporter move by its pause: an answer in the middle of its paced sending, and a
        request sent during the pause, are both served whole once it ends."""
        # 100 ms over the burst: a pause of about 5 s. Small send buffers keep an answer in the middle of its sending
        # while its client reads nothing: never all queued, so never shut before the pause.
        d = self.start("-C", "150", binary=SHORT, env={"TM_SHORT_SNDBUF": "1024"})
        reading = socket.create_connection(("127.0.0.1", d.port), timeout=10)
        wait_until(lambda: taken(d, reading), "taken, its 2 s running")
        sending = socket.socket()
        sending.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        sending.settimeout(10)
        sending.connect(("127.0.0.1", d.port))
        sending.sendall(REQUEST)
        # its answer begun: bytes in the client's receive queue, and more held back at the daemon
        wait_until(lambda: getattr(tcp_side(port_of(sending), d.port), "unread", 0) > 0 and
                   getattr(side(d, sending), "queued", 0) > 0, "its answer begun, the rest held back")
        t0 = time.monotonic()
        self.assert_whole_refusal(raw(d.port, "GET /nope HTTP/1.1\r\n\r\n"), 404)
        # still sending: the daemon has not shut its side
        self.assertEqual(side(d, sending).state, TCP_ESTABLISHED, "the answer ended before the pause")
        reading.sendall(b"GET /metrics HTTP/1.1\r\n\r\n")
        answers = [read_to_end(sending), read_to_end(reading)]
        elapsed = time.monotonic() - t0
        sending.close()
        reading.close()
        for data in answers:
            head, _, body = data.partition(b"\r\n\r\n")
            self.assertEqual(head.split()[1:2], [b"200"], data[:80])
            self.assertEqual(len(body), int(re.search(rb"Content-Length: (\d+)", head).group(1)))
        self.assertGreater(elapsed, 3.0, "the pause happened")

    def test_cpu_budget_under_continuous_polling(self):
        """Clients that never stop: cached pages, 429s, a full table's 503s, connections closed at once. The process
        stays in its budget, every page it answers goes out whole, and each silent client ends, closed at its
        deadline or refused. Its 2 s start when it is taken: before that it may wait in the backlog while the loop
        is paused. Each silent client is watched from its own connect, apart from the others, so one closed early
        shows however long another waits. A close is a deadline's only if the timeout counter counts it, and one
        before any deadline is a full table's, spare slots and all, only if the full counter does."""
        d = self.start("-F", "50")                      # the board's limiter: its builds are in the budget too
        stop = threading.Event()
        statuses = collections.Counter()

        def scrape_forever():
            while not stop.is_set():
                statuses[scrape(d.port)] += 1

        def watch(s, opened):
            ends.append((silent_end(s), time.monotonic() - opened))
            s.close()

        def connect_forever():
            while not stop.is_set():
                try:
                    socket.create_connection(("127.0.0.1", d.port), timeout=2).close()
                except OSError:
                    pass

        threads = [threading.Thread(target=f, daemon=True) for f in [scrape_forever] * 4 + [connect_forever] * 4]
        _, _, page = get(d.port)
        paused0 = sample(page, "milan_exporter_cpu_paused_seconds_total")
        timeouts0 = sample(page, "milan_exporter_rejected_total", reason="timeout")
        full0 = sample(page, "milan_exporter_rejected_total", reason="full")
        cpu0, t0 = d.cpu_seconds(), time.monotonic()
        ends = []                                       # (how it ended, seconds from its own connect)
        try:
            for t in threads:
                t.start()
            time.sleep(2.0)
            watchers = []
            for _ in range(8):
                s = socket.create_connection(("127.0.0.1", d.port), timeout=10)
                watchers.append(threading.Thread(target=watch, args=(s, time.monotonic()), daemon=True))
                watchers[-1].start()                    # watched at once, while the next ones connect
            for w in watchers:
                w.join(timeout=15)
            time.sleep(max(0.0, 4.0 - (time.monotonic() - t0)))
        finally:
            stop.set()
            for t in threads:
                t.join(timeout=10)
        cpu, wall = d.cpu_seconds() - cpu0, time.monotonic() - t0
        _, _, page = get(d.port)
        paused = sample(page, "milan_exporter_cpu_paused_seconds_total") - paused0
        timeouts = sample(page, "milan_exporter_rejected_total", reason="timeout") - timeouts0
        full = sample(page, "milan_exporter_rejected_total", reason="full") - full0
        self.assertGreater(statuses["whole"], 0, statuses)
        # a 200 not whole is the daemon's cut: the client's own timeout is counted apart
        self.assertEqual(statuses["cut 200"] + statuses["garbled"], 0, f"pages cut short: {statuses}")
        self.assertEqual(len(ends), 8, "a silent client neither closed nor refused")
        # 2 % of the time, the 50 ms burst, and a clock tick each side
        self.assertLess(cpu, 0.02 * wall + 0.05 + 0.03, f"{cpu:.3f} s of CPU in {wall:.1f} s")
        for end, after in ends:
            self.assertIn(end, ("closed", "503"))
            # its 2 s, the time the loop was paused (the backlog's wait), and a second of slack
            self.assertLess(after, 2.0 + paused + 1.0, f"{end} after {after:.2f} s, {paused:.2f} s paused")
        refused = sum(end == "503" or after < BEFORE_ANY_DEADLINE for end, after in ends)
        self.assertGreaterEqual(full, refused + statuses[503],
                                f"{refused} silent clients and {statuses[503]} scrapes refused, {full} counted: {ends}")
        closed = len(ends) - refused
        self.assertGreaterEqual(timeouts, closed, f"{closed} silent clients closed, {timeouts} counted timeouts")

    def test_out_of_files_pauses_the_listener(self):
        """accept() out of files: the listener rests 100 ms at a time instead of spinning on CPU 0."""
        d = Daemon(self.root, files=10)
        self.daemons.append(d)
        d.wait_listening()
        taken = [socket.create_connection(("127.0.0.1", d.port)) for _ in range(10)]
        time.sleep(0.1)
        cpu0 = d.cpu_seconds()
        time.sleep(2.0)
        self.assertLess(d.cpu_seconds() - cpu0, 0.03)  # a spin would take its whole 2 % budget
        for s in taken:
            s.close()
        time.sleep(2.5)                                 # the taken ones time out
        _, _, body = get(d.port)
        self.assertGreaterEqual(sample(body, "milan_exporter_accept_pauses_total"), 1)

    # ---- token and exposure (design 3.5) -----------------------------------------------

    def test_bearer_token(self):
        token = self.tmp / "telemetry.token"
        token.write_text("Zm9v-YmFy.token\n")
        d = self.start("-t", str(token))
        status, headers, body = get(d.port)
        self.assertEqual((status, body, headers.get("WWW-Authenticate")), (401, "", "Bearer"))
        self.assertEqual(get(d.port, extra="Authorization: Bearer Zm9v-YmFy.token\r\n")[0], 200)

    def token_file_starts(self, content):
        """Whether the daemon starts with a token file of these bytes: it listens, or exits 1 at once."""
        token = self.tmp / "case.token"
        token.write_bytes(content)
        d = Daemon(self.root, "-t", str(token))
        self.daemons.append(d)
        end = time.monotonic() + 5
        while time.monotonic() < end and d.proc.poll() is None:
            try:
                socket.create_connection(("127.0.0.1", d.port), timeout=0.2).close()
                return True
            except OSError:
                time.sleep(0.05)
        self.assertEqual(d.proc.returncode, 1, content)
        return False

    def test_token_file_contract(self):
        """One token68 word and at most one newline; the file at most 255 bytes, its newline included."""
        accepted = [b"a" * 254 + b"\n", b"a" * 255, b"Zm9v+/~._-", b"Zm9v==\n", b"Zm9v="]
        refused = [b"", b"\n", b"a" * 255 + b"\n", b"a" * 256, b"a" * 4000,      # empty, then over 255 bytes
                   b"first\nsecond\n", b"tok\n\n", b"tok\r\n", b"tok en\n",     # more than one word or line
                   b"tok\0", b"to\0ken\n",                                          # a NUL
                   b"=", b"ab=c", b"ab=\n=", b"tok*"]                                # padding inside, or not token68
        for content in accepted:
            self.assertTrue(self.token_file_starts(content), content)
        for content in refused:
            self.assertFalse(self.token_file_starts(content), content)

    def test_refuses_root(self):
        """As root (uid 0 in a user namespace) the daemon does not start unless the test's -r is given."""
        if shutil.which("unshare") is None or subprocess.run(["unshare", "-r", "true"]).returncode != 0:
            self.skipTest("no user namespaces here")
        with reserved_port() as port:
            run = subprocess.run(["unshare", "-r", str(DAEMON), "-i", "lo", "-L", "-a", "127.0.0.1",
                                  "-p", str(port_of(port))], capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("refusing to run as root", run.stderr)

    def test_bad_numbers_refused(self):
        for option in (["-p", "70000"], ["-p", "0"], ["-p", "9101x"], ["-p", "-1"], ["-n", "x"],
                       ["-F", "x"], ["-F", "0"]):
            run = subprocess.run([str(DAEMON), "-P", "-r", str(self.root), "-s", PREFIX, *option],
                                 capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 2, option)

    def test_a_daemons_port_is_its_own_before_it_binds(self):
        """Between the test's choice of a port and the daemon's bind, no other process takes it: a port once chosen
        and let go could be, by a run alongside, and its probe could reach that run's daemon."""
        held = reserved_port()                          # before any daemon: the reservation alone holds it
        with held, socket.socket() as other, self.assertRaises(OSError):
            other.bind(("127.0.0.1", port_of(held)))
        d = Daemon(self.root)
        self.daemons.append(d)
        with socket.socket() as other, self.assertRaises(OSError):     # at once: the daemon still starting
            other.bind(("127.0.0.1", d.port))
        d.wait_listening()

    def test_a_daemon_stopped_as_it_starts_exits_cleanly(self):
        """SIGTERM at once after the start: the test waits for the handler, so the exit is the daemon's own, 0."""
        d = Daemon(self.root)
        self.daemons.append(d)
        rc, err = d.stop()
        self.assertEqual(rc, 0, err)

    def test_only_the_given_address(self):
        d = self.start()
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.2", d.port), timeout=1).close()

    def test_address_the_device_lacks_is_never_bound(self):
        d = Daemon(self.root, address="192.0.2.1")      # TEST-NET-1: not on lo
        self.daemons.append(d)
        time.sleep(0.5)
        self.assertIsNone(d.proc.poll(), "the daemon keeps running, without a listener")
        with self.assertRaises(ConnectionRefusedError):
            socket.create_connection(("127.0.0.1", d.port), timeout=1).close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
