#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""test_jack_counts.py - a codec that ran dry fails the jack's tests, however little it lost (#389; tests/jack.py).

The rate alone does not show it: a few missing frames stay within its limit, and the recording has no step there. So
the tests compare all that milan-mediad reports of the jack's playout, up to a report after the graded part. Here:
made-up recordings and reports, and a stand-in daemon to stop."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from array import array
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import jack  # noqa: E402
import peer  # noqa: E402


class Codec(unittest.TestCase):
    """A wrong rate and a codec that ran dry are a failure each."""

    PPM = 150.0

    @staticmethod
    def report(frames: int, underruns: int, jumps: int = 0, state: str = "active, locked") -> str:
        return (f"jack {state} | frames {frames} placements 1 jumps {jumps} underruns {underruns} | pitch 999850 "
                "queue 384 | presentation error avg 5 ns")

    def failed_rows(self, reports: list[str], rate_ppm: float = PPM) -> list[str]:
        """The rows that jack.graded fails, on 12 s of a codec that takes the frames at rate_ppm off gPTP."""
        n = 12 * jack.RATE
        left = array("i", (int(32 * i / (1 + rate_ppm * 1e-6)) for i in range(n)))
        right = array("i", (x + jack.R_USB - jack.L_USB for x in left))
        with tempfile.NamedTemporaryFile("w+") as log, contextlib.redirect_stdout(io.StringIO()) as said:
            log.write("\n".join(["jack latency 1200 us measured after placement", *reports]) + "\n")
            log.flush()
            jack.graded(peer.Grader(), left, right, 0, n, self.PPM, jack.jack_lines(log.name), log.name, "1100")
        return [x for x in said.getvalue().splitlines() if x.startswith("[FAIL]")]

    def test_a_good_run(self):
        # what the codec missed before the first report belongs to the start
        self.assertEqual(self.failed_rows([self.report(100, 3), self.report(600_000, 3)]), [])
        # the last report as it stops can repeat the counts of the one before
        self.assertEqual(self.failed_rows([self.report(n, 3) for n in (100, 600_000, 600_000)]), [])

    def test_a_wrong_rate(self):
        for underruns, rows in (3, 1), (11, 2):
            with self.subTest(underruns=underruns):
                reports = [self.report(100, 3), self.report(600_000, underruns)]
                self.assertEqual(len(self.failed_rows(reports, rate_ppm=156)), rows)

    def test_one_underrun_with_the_right_rate(self):
        r = self.report
        for name, reports in {
            "in the last report": [r(100, 3), r(600_000, 3), r(610_000, 4)],
            "in the middle, the count back after it": [r(100, 3), r(300_000, 4), r(600_000, 3)],
            "in the report of a player that went idle": [r(100, 3), r(600_000, 3), r(610_000, 4, state="idle")],
        }.items():
            with self.subTest(name):
                failed = self.failed_rows(reports)
                self.assertEqual(len(failed), 1, failed)
                self.assertIn("never ran dry", failed[0])

    def test_reports_that_do_not_cover_one_run(self):
        r = self.report
        for name, reports in {
            "one report": [r(100, 3)],
            "none of the graded end": [r(100, 3), r(12 * jack.RATE - 1, 3)],
            "one report twice": [r(100, 3), r(100, 3)],
            "a second run": [r(600_000, 3), r(100, 3), r(700_000, 3)],
            "one not understood": [r(100, 3), "jack active, locked | frames 5", r(600_000, 3)],
        }.items():
            with self.subTest(name):
                self.assertEqual(len(self.failed_rows(reports)), 2)


class End(unittest.TestCase):
    """milan-mediad plays on until one more report has come, and its log is read when it has stopped."""

    # reports, then again after a second or not at all; and says one thing more as it stops
    DAEMON = """
trap 'echo "$LAST" >> "$LOG"; exit 0' TERM
echo "$FIRST" >> "$LOG"
sleep 1
[ -z "$SECOND" ] || echo "$SECOND" >> "$LOG"
while :; do sleep 0.01; done
"""

    def read_at_end(self, second: str, last: str) -> tuple[int, list[str]]:
        first = Codec.report(100, 3)
        with tempfile.NamedTemporaryFile("r") as log, contextlib.redirect_stdout(io.StringIO()), \
             patch.object(jack, "REPORT_S", 3):
            daemon = subprocess.Popen(["sh", "-c", self.DAEMON], env={**os.environ, "LOG": log.name, "FIRST": first,
                                                                      "SECOND": second, "LAST": last})
            jack.wait_for(lambda: first in Path(log.name).read_text(), 10)
            g = peer.Grader()
            lines = jack.stop_and_read(g, daemon.pid, log.name)
            daemon.wait()
        self.assertEqual(lines[0], first)
        return g.failed, lines[1:]

    def test_one_more_report_and_what_comes_as_it_stops(self):
        second, last = Codec.report(600_000, 3), Codec.report(610_000, 4)
        self.assertEqual(self.read_at_end(second, last), (0, [second, last]))

    def test_no_more_report_is_a_failure(self):
        self.assertEqual(self.read_at_end("", "stopped"), (1, []))


if __name__ == "__main__":
    unittest.main()
