#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""playout-pitch.py on made-up readings, and with the real reader on a block of its own.

A reading in the middle of a write is left out. A gap and a feedback that stands still are not forgiven.
Usage: test_playout_pitch.py <playout-pitch-reader>
"""
import contextlib
import io
import os
from pathlib import Path
import re
import runpy
import signal
import struct
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from pace import wait_stopped

READER = sys.argv.pop(1)
START = 1000.0


def readings(seconds=1, busy=lambda n: False, late=lambda n: 0.0, pitch=lambda n: 999919 + n % 2 * 2):
    """What the reader prints: 20 readings a second and one at the end, some busy, some late."""
    lines = [f"{START + n * .05 + late(n):.6f} {'busy' if busy(n) else pitch(n)}" for n in range(20 * seconds + 1)]
    return "\n".join([f"window {START:.6f} {START + seconds:.6f}", *lines]) + "\n"


def measure(text):
    """playout-pitch.py on what a reader printed: the mean it prints, and its line of context."""
    output, diagnostic = io.StringIO(), io.StringIO()
    with patch("sys.argv", ["playout-pitch.py", "reader", "media", "1"]), \
         patch("subprocess.check_output", return_value=text), \
         contextlib.redirect_stdout(output), contextlib.redirect_stderr(diagnostic):
        runpy.run_path(str(Path(__file__).with_name("playout-pitch.py")), run_name="__main__")
    return output.getvalue().strip(), diagnostic.getvalue()


class Measuring(unittest.TestCase):
    def context(self, text):
        mean, context = measure(text)
        self.assertEqual(mean, "999920")
        return context

    def test_all_readings(self):
        self.assertIn("21 samples over 1.000000 s, missing 0", self.context(readings()))

    def test_one_busy(self):
        self.assertIn("missing 1", self.context(readings(busy=lambda n: n == 4)))

    def test_first_busy(self):
        self.assertIn("missing 1", self.context(readings(busy=lambda n: n == 0)))

    def test_no_media(self):
        with self.assertRaisesRegex(AssertionError, "no feedback"):
            measure(readings(busy=lambda n: True))

    def test_a_gap_is_not_forgiven(self):
        for name, busy in (("start", lambda n: n < 6), ("middle", lambda n: 4 <= n <= 10), ("end", lambda n: n > 14)):
            with self.subTest(name), self.assertRaisesRegex(AssertionError, "gap exceeding"):
                measure(readings(busy=busy))

    def test_a_late_reading_is_a_gap(self):
        with self.assertRaisesRegex(AssertionError, "gap exceeding"):
            measure(readings(late=lambda n: .3 if n > 9 else 0.0))

    def test_a_feedback_that_stops_is_not_forgiven(self):
        with self.assertRaisesRegex(AssertionError, "stands still"):
            measure(readings(seconds=3, pitch=lambda n: 999919 + min(n, 30) % 2 * 2))


def constant(name):
    """A number that src/media.h defines."""
    header = (Path(__file__).parent.parent / "src/media.h").read_text(encoding="utf-8")
    return int(re.search(rf"#define {name} (0x[0-9A-Fa-f]+|[0-9]+)u", header)[1], 0)


class Reader(unittest.TestCase):
    """The real reader, on a media block that nobody writes: its pitch stands still."""

    def setUp(self):
        self.name = f"/milan-pitch-test-{os.getpid()}"
        block = Path("/dev/shm" + self.name)
        header = struct.pack("=4I", constant("MILAN_MEDIA_MAGIC"), constant("MILAN_MEDIA_VERSION"), 2, os.getpid())
        block.write_bytes(header.ljust(1 << 16, b"\0"))
        self.addCleanup(block.unlink)

    def start(self, seconds):
        return subprocess.Popen([READER, self.name, seconds], stdout=subprocess.PIPE, text=True)

    def test_still(self):
        with self.start("1.5") as reader:
            _window, *lines = reader.stdout.read().splitlines()
        (value,) = {line.split()[1] for line in lines}
        # judged with times of a quiet host: on a busy one, a late reading would be a gap
        with self.assertRaisesRegex(AssertionError, "stands still"):
            measure(readings(seconds=2, pitch=lambda n: value))

    def test_stopped_for_300_ms(self):
        with self.start("1") as reader:
            window = reader.stdout.readline()
            reader.send_signal(signal.SIGSTOP)
            wait_stopped(reader.pid, reader.pid)
            time.sleep(.3)
            reader.send_signal(signal.SIGCONT)
            text = window + reader.stdout.read()
        with self.assertRaisesRegex(AssertionError, "gap exceeding"):
            measure(text)

    def test_no_block(self):
        run = subprocess.run([READER, "/no-such-media-block", "1"], capture_output=True, text=True, check=False)
        self.assertEqual((run.returncode, run.stdout), (1, ""))
        self.assertIn("no media block", run.stderr)


if __name__ == "__main__":
    unittest.main()
