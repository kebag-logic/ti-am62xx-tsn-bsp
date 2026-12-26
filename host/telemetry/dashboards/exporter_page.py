#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Write pages that the merged exporter serves, for check_dashboards.py --page: its families, not a copy of them.

It builds the exporter's host-test daemon from milan-linux/telemetry, gives it the fixture tree and blocks of the
exporter's own tests, and asks its /metrics on the loopback device, as Prometheus would. Every source is up on the
fixtures, so a page holds every family the exporter can serve, its own server families included. There is a page for
each state of MODES, one after the other in OUT, so that each label value a board can show is on one of them.

usage: exporter_page.py OUT        (host/telemetry/check.sh runs it; it needs a C compiler, HOSTCC or cc)
Exit 0 = OUT written, 1 = the build, the daemon or the page failed (the daemon's own errors follow), 2 = usage.
"""

import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

EXPORTER = Path(__file__).resolve().parents[3] / "milan-linux" / "telemetry"
PREFIX = f"/tmdash{os.getpid()}-"           # the fixture blocks' names, this run's own
MODES = ("fresh", "loops")                  # the streams run in the threads mode, then in the loops mode
# The board's switch driver counters, which no build host has: the test daemon with a scripted kernel serves these
# (milan-linux/telemetry/tests/short_send.c, TM_SHORT_ETHTOOL).
SWITCH_COUNTERS = ",".join(f"{port}{name}=1" for port in ("", "p0_") for name in (
    "rx_good_frames", "tx_good_frames", "rx_crc_errors", "tx_pri7", "tx_pri7_drop"))


def build(out):
    """The host-test daemon (it takes a fixture tree, -r, and block prefix, -s) and the fixture-block writer."""
    targets = [str(out / "milan-telemetryd-short"), str(out / "fixture-blocks")]
    subprocess.run(["make", "-s", "-C", str(EXPORTER), f"O={out}", f"HOSTCC={os.environ.get('HOSTCC', 'cc')}",
                    *targets], check=True)


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def fetch(port, seconds=10.0):
    """GET /metrics once the daemon listens: the body of a 200, or an error."""
    end = time.monotonic() + seconds
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
                s.sendall(b"GET /metrics HTTP/1.1\r\nHost: board\r\n\r\n")
                answer = b""
                while chunk := s.recv(65536):
                    answer += chunk
            break
        except ConnectionRefusedError:
            if time.monotonic() > end:
                raise
            time.sleep(0.05)
    head, _, body = answer.partition(b"\r\n\r\n")
    if head[:9] not in (b"HTTP/1.0 ", b"HTTP/1.1 ") or head[9:13] != b"200 ":
        raise RuntimeError(f"the exporter answered {head.splitlines()[0] if head else b'nothing'!r}")
    return body.decode()


def serve_page(work, root, mode):
    """The daemon on lo with the fixtures, one page, then SIGTERM; the fixture blocks are removed either way."""
    blocks = str(work / "fixture-blocks")
    subprocess.run([blocks, PREFIX, mode], check=True)
    port = free_port()
    daemon = subprocess.Popen([str(work / "milan-telemetryd-short"), "-i", "lo", "-L", "-a", "127.0.0.1",
                               "-p", str(port), "-r", str(root), "-s", PREFIX], stderr=subprocess.PIPE,
                              env={**os.environ, "TM_SHORT_ETHTOOL": SWITCH_COUNTERS})
    try:
        return fetch(port)
    except (OSError, RuntimeError):
        # a daemon that exited early (a bad option, a sanitizer report) says why on its error output only
        daemon.send_signal(signal.SIGTERM)
        sys.stderr.write(daemon.communicate(timeout=10)[1].decode(errors="replace"))
        raise
    finally:
        if daemon.returncode is None:
            daemon.send_signal(signal.SIGTERM)
            daemon.communicate(timeout=10)
        subprocess.run([blocks, PREFIX, "clean"], check=True)


def main(argv):
    if len(argv) != 1:
        print(__doc__.split("usage: ", 1)[1].split("\n", 1)[0], file=sys.stderr)
        return 2
    work = Path(tempfile.mkdtemp(prefix="exporter-page-"))
    try:
        build(work)
        root = work / "root"
        subprocess.run(["sh", str(EXPORTER / "tests/make-fixture-root.sh"), str(root)], check=True)
        pages = "".join(serve_page(work, root, mode) for mode in MODES)
    except (OSError, subprocess.SubprocessError, RuntimeError) as error:
        print(f"exporter_page: {error}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(work, ignore_errors=True)
    Path(argv[0]).write_text(pages)
    families = len({line for line in pages.splitlines() if line.startswith("# TYPE ")})
    print(f"exporter_page: {argv[0]}: {families} families from the merged exporter")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
