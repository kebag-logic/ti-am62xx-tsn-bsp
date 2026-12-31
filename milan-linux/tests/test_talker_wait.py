#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""Scheduling evidence can refuse one explained loss, never hide another fault."""
import contextlib
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import talker_wait
from talker_wait import SLOT, interval


ORIGIN = 1_000_000_000
TAI_OFFSET = 1_000_000


def sample(index, before, accumulated_wait, after=None):
    if after is None:
        after = before
    return [index, before, before + TAI_OFFSET, after, accumulated_wait]


def packet_gap(first_deadline, missing=1):
    h_present = first_deadline + TAI_OFFSET
    k_present = h_present + (missing + 1) * SLOT
    return {
        "h": {"present": h_present},
        "k": {"present": k_present, "receive": k_present},
        "missing": missing,
    }


def proven_evidence():
    end = ORIGIN + 100_000
    rows = [
        sample(0, end, 1_000),
        sample(1, end + 100_000, 151_000),
    ]
    # waited = 150000, so the proven interval is [end-50000, end].
    # The first deadline is end-25000; the second is end+100000 (tail).
    return rows, packet_gap(end - 25_000, missing=2)


class IntervalTests(unittest.TestCase):
    def test_proven_hold_with_bounded_tail(self):
        rows, gap = proven_evidence()
        end = ORIGIN + 100_000
        self.assertEqual(
            interval(rows, 2, gap),
            {
                "waited_ns": 150_000,
                "proven_ns": 50_000,
                "tail": 1,
                "allowance": 1,
            },
        )

    def test_omitted_packet_with_zero_waiting(self):
        rows, gap = proven_evidence()
        rows[1][4] = rows[0][4]
        self.assertIsNone(interval(rows, 2, gap))

    def test_short_hold_does_not_reach_first_deadline(self):
        rows, _ = proven_evidence()
        gap = packet_gap(rows[0][1] + 25_000)
        self.assertIsNone(interval(rows, 2, gap))

    def test_missing_original_index_sample(self):
        rows, gap = proven_evidence()
        rows[1][0] = 2
        self.assertIsNone(interval(rows, 2, gap))

    def test_extra_non_loss_fault(self):
        rows, gap = proven_evidence()
        self.assertIsNone(interval(rows, 2, gap, other_fault=True))

    def test_incomplete_clock_offset_overlap(self):
        rows, gap = proven_evidence()
        rows[1][2] += 1
        self.assertIsNone(interval(rows, 2, gap))

    def test_interval_over_five_ms(self):
        rows = [
            sample(0, ORIGIN, 1_000),
            sample(1, ORIGIN + 5_000_001, 1_000),
        ]
        gap = packet_gap(ORIGIN + 2_500_000)
        self.assertIsNone(interval(rows, 2, gap))

    def test_interval_at_five_ms_is_allowed(self):
        end = ORIGIN + 100_000
        rows = [
            sample(0, end, 1_000),
            sample(1, end + 5_000_000, 5_051_000),
        ]
        gap = packet_gap(end - 25_000, missing=2)
        self.assertEqual(
            interval(rows, 2, gap),
            {
                "waited_ns": 5_050_000,
                "proven_ns": 50_000,
                "tail": 1,
                "allowance": 40,
            },
        )

    def test_first_deadline_boundary_with_read_uncertainty(self):
        end = ORIGIN + 100_000
        rows = [
            sample(0, end, 1_000, after=end + 10),
            sample(1, end + 10, 1_030, after=end + 20),
        ]
        # Both offset brackets are [TAI_OFFSET-10, TAI_OFFSET]. The deadline
        # bracket is [end-10, end], exactly the proven interval.
        gap = packet_gap(end - 10)
        self.assertEqual(
            interval(rows, 2, gap),
            {
                "waited_ns": 30,
                "proven_ns": 10,
                "tail": 0,
                "allowance": 1,
            },
        )


class GradeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR'))
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        rows, self.gap = proven_evidence()
        self.wait = dict(rows=rows, count=2, errors=[])
        self.aaf = dict(streams=[dict(stream_id='stream'), dict(other_avtp_subtypes={})],
                        failures=['stream stream: 1 sequence gaps (2 frames missing) > 0'])
        self.ramp = dict(dropped_frames=12, failures=['12 dropped frames'], events_total=1,
                         events=[dict(kind='drop', frame=24, frames=12)])

    def grade(self, gaps=None, counters=(0, 0, 0, 12)):
        for name in ('wait', 'aaf', 'ramp'):
            (self.directory/f'{name}.json').write_text(json.dumps(getattr(self, name)))
        with patch.object(talker_wait, 'packet_gaps', return_value=gaps or [(self.gap, 24)]):
            with contextlib.redirect_stdout(io.StringIO()):
                return talker_wait.grade(self.directory, counters)

    def test_proven_hold_is_nonzero_refusal(self):
        self.assertEqual(self.grade(), 3)

    def test_second_gap_elsewhere_stays_failure(self):
        with self.assertRaisesRegex(ValueError, 'exactly one packet gap'):
            self.grade(gaps=[(self.gap, 24), (self.gap, 48)])

    def test_other_packet_fault_stays_failure(self):
        self.aaf['failures'].append('wrong format')
        with self.assertRaisesRegex(ValueError, 'another packet failure'):
            self.grade()

    def test_other_audio_fault_stays_failure(self):
        self.ramp['failures'].append('1 repeated frames')
        with self.assertRaisesRegex(ValueError, 'another audio failure'):
            self.grade()

    def test_drop_elsewhere_stays_failure(self):
        self.ramp['events'][0]['frame'] += 6
        with self.assertRaisesRegex(ValueError, 'audio loss elsewhere'):
            self.grade()

    def test_send_omission_without_overrun_stays_failure(self):
        with self.assertRaisesRegex(ValueError, 'application counters'):
            self.grade(counters=(0, 0, 0, 0))

    def test_underrun_stays_failure(self):
        with self.assertRaisesRegex(ValueError, 'application counters'):
            self.grade(counters=(0, 0, 1, 12))

    def test_missing_sample_at_step_stays_failure(self):
        self.wait['rows'].pop()
        with self.assertRaisesRegex(ValueError, 'no proven scheduling interval'):
            self.grade()

    def test_unreadable_evidence_stays_failure(self):
        self.wait['errors'] = ['unreadable']
        with self.assertRaisesRegex(ValueError, 'evidence unavailable'):
            self.grade()

    def test_parser_keeps_preceding_packet_and_sequence_wrap(self):
        path = self.directory/'packets.pcap'
        data = bytearray(struct.pack('<IHHIIII', 0xA1B23C4D, 2, 4, 0, 0, 65535, 1))
        for seq, present in [(254, ORIGIN), (255, ORIGIN+SLOT), (2, ORIGIN+4*SLOT)]:
            payload = bytearray(24)
            payload[0:3] = bytes([2, 0x81, seq])
            struct.pack_into('>I', payload, 12, present)
            frame = bytes(12)+bytes.fromhex('22f0')+payload
            received = present-500_000
            data.extend(struct.pack('<IIII', received//1_000_000_000, received%1_000_000_000,
                                    len(frame), len(frame)))
            data.extend(frame)
        path.write_bytes(data)
        gaps = talker_wait.packet_gaps(path)
        self.assertEqual(len(gaps), 1)
        gap, frame = gaps[0]
        self.assertEqual((gap['missing'], frame), (2, 12))
        self.assertEqual(gap['h']['present'], ORIGIN+SLOT)
        self.assertEqual(gap['k']['present'], ORIGIN+4*SLOT)


if __name__ == '__main__':
    unittest.main()
