#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""A delayed reader consumes current events; missing or faulty writers still stop."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest

HERE = Path(__file__).resolve().parent
DEFAULT_SOURCE = HERE.parent / "run-ab.py"


def load_source(path):
    path = Path(path).resolve()
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location("run_ab_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(run_ab.FRESH, 3.0)
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ["TMPDIR"])
        self.addCleanup(self.tmp.cleanup)

    def make_run(self, *, second=1001, sampled=0, events=None, ramp=False, now=1004.1):
        run = run_ab.Run.__new__(run_ab.Run)
        run.o = Path(self.tmp.name)
        run.bench = types.SimpleNamespace(now=lambda: now)
        run.unit_states = lambda names: [(name, "active") for name in names]
        run.units = {"cap": "cap.service"}
        run.ending = False
        run.t0 = 1000
        run.second = second
        run.sampled = sampled
        run.looked = 1000
        run.read = {}
        run.ramp = ramp
        run.stopped = None
        run.signal = None
        run.over = False
        run.samples = []
        run.record = None
        run.was = {"bridge": {}, "partner": {}}
        if events is not None:
            (run.o / "events.jsonl").write_text(events, encoding="utf-8")
        return run

    def test_observer_resumes_with_second_on_disk(self):
        run = self.make_run(second=1001, events='{"ev":"second","t":1004}\n')
        try:
            run.latch()
        except run_ab.Stop as error:
            self.fail(f"fresh on-disk event was not consumed: {error}")
        self.assertEqual(run.second, 1004)

    def test_stopped_writer_is_refused(self):
        run = self.make_run(second=1001, events='{"ev":"second","t":1001}\n')
        with self.assertRaises(run_ab.Stop) as caught:
            run.latch()
        self.assertIn("newest second is 1001", str(caught.exception))

    def test_stopped_sampler_is_refused(self):
        run = self.make_run(second=1004, sampled=1001)
        with self.assertRaises(run_ab.Stop) as caught:
            run.latch()
        self.assertIn("no sample for 3.1 s", str(caught.exception))

    def test_pause_between_reading_and_judging(self):
        run = self.make_run(second=1001, events='{"ev":"second","t":1003}\n')
        clock = [1004.1]
        run.bench.now = lambda: clock[0]
        read_last = run.new_records

        def pause():
            clock[0] += 2.5
            return read_last()

        run.new_records = pause
        try:
            run.latch()
        except run_ab.Stop as error:
            self.fail(f"a pause of the tool made a fresh event old: {error}")
        with self.assertRaises(run_ab.Stop) as caught:      # the writer has stopped since: the next look says so
            run.latch()
        self.assertIn("newest second is 1003, now 1006.6", str(caught.exception))

    def test_malformed_event_while_ramp_active_is_refused(self):
        run = self.make_run(second=1004, events="{not json}\n", ramp=True)
        with self.assertRaises(run_ab.Stop) as caught:
            run.latch()
        self.assertIn("events.jsonl", str(caught.exception))

    def test_missing_event_file_after_start_is_refused(self):
        run = self.make_run(second=0)
        with self.assertRaises(run_ab.Stop) as caught:
            run.latch()
        self.assertIn("newest second is 0", str(caught.exception))



run_ab = load_source(DEFAULT_SOURCE)

if __name__ == "__main__":
    unittest.main()
