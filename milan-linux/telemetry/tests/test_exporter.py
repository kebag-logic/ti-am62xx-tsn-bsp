# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""The exporter as a client meets it: the daemon on the loopback device, reading fixture blocks and a fixture tree.

Usage: python3 tests/test_exporter.py BUILD_DIR      (make check runs it)

BUILD_DIR holds milan-telemetryd-test (the daemon under the address and UB sanitizers) and fixture-blocks. Each test
starts its own daemon on 127.0.0.1 of "lo", bound as on the board (one address, SO_BINDTODEVICE), and checks what
design 3.1 promises a client: a whole page or a clean refusal, the connection table and its deadlines, the limiter,
the token, stale sources left out, and no identity on the page by default.
"""

import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import promtext  # noqa: E402

BUILD = Path(sys.argv.pop(1) if len(sys.argv) > 1 else "build").resolve()
DAEMON = BUILD / "milan-telemetryd-test"
BLOCKS = BUILD / "fixture-blocks"
PREFIX = f"/tmtest{os.getpid()}-"
LAST_LINE = "milan_exporter_snapshot_age_seconds"
SANITIZER = re.compile(r"AddressSanitizer|LeakSanitizer|runtime error:")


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


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def blocks(mode):
    subprocess.run([str(BLOCKS), PREFIX, mode], check=True)


class Daemon:
    """One milan-telemetryd on 127.0.0.1 of lo, on a port of its own."""

    def __init__(self, root, *extra, address="127.0.0.1"):
        self.port = free_port()
        args = [str(DAEMON), "-i", "lo", "-L", "-a", address, "-p", str(self.port), "-r", str(root),
                "-s", PREFIX, *extra]
        self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def wait_listening(self, seconds=5.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise AssertionError("the daemon never listened")

    def stop(self):
        """SIGTERM; the exit status and the sanitizers' verdict."""
        self.proc.send_signal(signal.SIGTERM)
        out, err = self.proc.communicate(timeout=10)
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


def get(port, path="/metrics", extra=""):
    return request(port, f"GET {path} HTTP/1.1\r\nHost: board\r\n{extra}\r\n")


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
                self.assertIsNone(SANITIZER.search(err), err)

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
        for source in ("gptp", "media", "datapath", "system", "net"):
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
        self.assertEqual(sample(p, "milan_usb_rate_ratio", path="playout", index="0"), 1.00002)
        self.assertEqual(sample(p, "milan_gptp_offset_seconds"), -12e-9)
        self.assertEqual(sample(p, "milan_gptp_phc_steps_total"), 2)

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
        for family in ("milan_talker_", "milan_listener_", "milan_stream_input_counter_total", "milan_gptp_phc_rate"):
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

    # ---- token and exposure (design 3.5) -----------------------------------------------

    def test_bearer_token(self):
        token = self.tmp / "telemetry.token"
        token.write_text("Zm9v-YmFy.token\n")
        d = self.start("-t", str(token))
        status, headers, body = get(d.port)
        self.assertEqual((status, body, headers.get("WWW-Authenticate")), (401, "", "Bearer"))
        self.assertEqual(get(d.port, extra="Authorization: Bearer Zm9v-YmFy.token\r\n")[0], 200)

    def test_bad_token_file_stops_the_daemon(self):
        token = self.tmp / "empty.token"
        token.write_text("\n")
        run = subprocess.run([str(DAEMON), "-i", "lo", "-L", "-a", "127.0.0.1", "-p", str(free_port()),
                              "-r", str(self.root), "-t", str(token)], capture_output=True, text=True, timeout=10)
        self.assertEqual(run.returncode, 1)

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
