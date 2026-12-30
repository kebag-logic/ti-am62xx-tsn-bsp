#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""test_jack_counts.py - a codec that ran dry fails the jack's tests, however little it lost (#389; tests/jack.py).

The rate alone does not show it: a few missing frames stay within its limit, and the recording has no step there. So
the tests compare all that milan-mediad reports of the jack's playout, until a report has counted the graded part. That
takes a while after the recording's end, which must not change any other result. Here: made-up recordings and reports,
and a stand-in daemon to stop."""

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
    N = 12 * jack.RATE                              # the recording's frames
    ENOUGH = jack.frames_to_count(N)                # the count of a report that has seen them all

    @staticmethod
    def latency(us: int, skipped: int) -> str:
        return f"jack latency {us} us measured after placement 1 (1 since the last line), {skipped} frames skipped"

    LATENCY = latency(1500, 72)

    @staticmethod
    def report(frames: int, underruns: int, jumps: int = 0, state: str = "active, locked", pitch: int = 999850) -> str:
        return (f"jack {state} | frames {frames} placements 1 jumps {jumps} underruns {underruns} | pitch {pitch} "
                "queue 384 | presentation error avg 5 ns")

    def failed_rows(self, reports: list[str], rate_ppm: float = PPM, early: tuple = (LATENCY,)) -> list[str]:
        """The rows that jack.graded fails, on a codec that takes the frames at rate_ppm off gPTP. The log has the
        first report and `early` when the recording ends, and the other reports when milan-mediad has stopped."""
        left = array("i", (int(32 * i / (1 + rate_ppm * 1e-6)) for i in range(self.N)))
        right = array("i", (x + jack.R_USB - jack.L_USB for x in left))
        log = [*early, *reports]
        with contextlib.redirect_stdout(io.StringIO()) as said:
            jack.graded(peer.Grader(), left, right, 0, self.N, self.PPM, "\n".join(log[:len(early) + 1]),
                        "\n".join(log), "1100")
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
            "none of the graded end": [r(100, 3), r(self.ENOUGH - 1, 3)],
            "one report twice": [r(100, 3), r(100, 3)],
            "a second run": [r(600_000, 3), r(100, 3), r(700_000, 3)],
            "one not understood": [r(100, 3), "jack active, locked | frames 5", r(600_000, 3)],
        }.items():
            with self.subTest(name):
                self.assertEqual(len(self.failed_rows(reports)), 2)

    def test_the_latency_measured(self):
        # a path of 1100 us and the converter's 16 frames: 1375 us at least, and at most half of the 8 ms queue.
        # 1666 us can have been 1666667 ns, frame 80; 1749 us at most 1749999 ns, still frame 83
        reports = [self.report(100, 3), self.report(600_000, 3)]
        for us, skipped in (1375, 66), (1666, 79), (1666, 80), (1737, 83), (1749, 83), (4000, 192):
            with self.subTest(us=us, skipped=skipped):
                self.assertEqual(self.failed_rows(reports, early=(self.latency(us, skipped),)), [])
        for name, us, skipped in (("without the converter's frames", 1062, 51), ("one frame too few", 1354, 64),
                                  ("more than is made up", 4021, 192), ("nothing skipped", 1500, 0),
                                  ("the frame of the next us", 1749, 84),
                                  ("one frame skipped too many", 1500, 73)):
            with self.subTest(name):
                failed = self.failed_rows(reports, early=(self.latency(us, skipped),))
                self.assertEqual(len(failed), 1, failed)
                self.assertIn("logged the latency", failed[0])

    def test_a_latency_line_that_is_not_whole(self):
        for name, line in (("cut short", "jack latency 9000 us measured after placement 2"),
                           ("a count below 0", self.latency(1651, -79)),
                           ("no measurement", self.latency(1500, 72).replace("1500 ", ""))):
            with self.subTest(name):
                failed = self.failed_rows([self.report(100, 3), line, self.report(600_000, 3)])
                self.assertEqual(len(failed), 1, failed)
                self.assertIn("not understood", failed[0])

    def test_what_comes_after_the_end_cures_nothing(self):
        r = self.report
        good = r(self.ENOUGH, 3)
        for row, failed in {
            "servo locked": self.failed_rows([r(100, 3, pitch=1_000_000), good]),
            "logged the latency": self.failed_rows([r(100, 3), self.LATENCY, good], early=()),
        }.items():
            with self.subTest(row):
                self.assertEqual(len(failed), 1, failed)
                self.assertIn(row, failed[0])


class End(unittest.TestCase):
    """milan-mediad plays on until a report has counted what is graded, and its log is read when it has stopped."""

    END = 700_000
    ENOUGH = jack.frames_to_count(END)
    # one report, after a second one more; and says one thing more as it is asked to stop, if it does not end before
    DAEMON = """
trap 'echo "$LAST" >> "$LOG"; exit 0' TERM
echo "$FIRST" >> "$LOG"
sleep 1
echo "$SECOND" >> "$LOG"
[ -z "$ENDS" ] || exit 17
while :; do sleep 0.01; done
"""

    def read_at_end(self, first: str, second: str, last: str = "stopped", ends: str = "") -> tuple[int, list[str]]:
        """The rows that failed, and what the finished log has more than the early one."""
        with tempfile.NamedTemporaryFile("r") as log, contextlib.redirect_stdout(io.StringIO()), \
             patch.object(jack, "REPORT_S", 3):
            daemon = subprocess.Popen(["sh", "-c", self.DAEMON], env={**os.environ, "LOG": log.name, "FIRST": first,
                                                                      "SECOND": second, "LAST": last, "ENDS": ends})
            jack.wait_for(lambda: first in Path(log.name).read_text(), 10)
            g = peer.Grader()
            with patch.object(jack, "wait_for", lambda *_: daemon.wait()) if ends else contextlib.nullcontext():
                early, text = jack.stop_and_read(g, daemon.pid, log.name, self.END)
            daemon.wait()
        self.assertEqual(early.splitlines(), [first])
        return g.failed, text.splitlines()[1:]

    def test_a_report_that_counts_the_end_and_what_comes_after_it(self):
        second, last = Codec.report(self.ENOUGH, 3), Codec.report(self.ENOUGH + 5000, 4)
        self.assertEqual(self.read_at_end(Codec.report(100, 3), second, last), (0, [second, last]))

    def test_a_new_report_with_old_counts_is_a_failure(self):
        for name, first, second in (("under the end", 100, self.END - 1000),
                                    ("the end, without what was queued", 100, self.END),
                                    ("the same twice", self.ENOUGH, self.ENOUGH)):
            with self.subTest(name):
                self.assertEqual(self.read_at_end(Codec.report(first, 3), Codec.report(second, 3))[0], 1)

    def test_a_daemon_that_ended_by_itself_is_a_failure(self):
        second = Codec.report(self.ENOUGH, 3)
        self.assertEqual(self.read_at_end(Codec.report(100, 3), second, ends="yes"), (1, [second]))


if __name__ == "__main__":
    unittest.main()
