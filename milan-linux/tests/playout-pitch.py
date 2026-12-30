#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Measure feedback over the media window, not at one USB microframe phase.

Usage: playout-pitch.py <playout-pitch-reader> <media block> <seconds>. Prints the mean pitch.
"""
import subprocess
import sys

LONGEST_GAP = .25
LONGEST_STILL = 1.0  # the servo sets the pitch every 50 ms: seen unchanged for 0.21 s at most, on a busy machine


def longest_still(samples):
    """The longest time for which the pitch did not change."""
    longest, since = 0.0, samples[0]
    for sample in samples[1:]:
        longest = max(longest, sample[0] - since[0])
        if sample[1] != since[1]:
            since = sample
    return longest


reader, media, seconds = sys.argv[1:]
window, *readings = [line.split() for line in
                     subprocess.check_output([reader, media, seconds], text=True).splitlines()]
start, end = map(float, window[1:])
# A reading in the middle of a write has no pitch. The window stays as it is, and the omission is told.
samples = [(float(t), int(pitch)) for t, pitch in readings if pitch != "busy"]
missing = len(readings) - len(samples)
assert len(samples) >= 2, "no feedback measurement window"
span = samples[-1][0] - samples[0][0]
gap = max(b[0]-a[0] for a, b in zip(samples, samples[1:]))
assert span > 0 and max(samples[0][0]-start, end-samples[-1][0], gap) <= LONGEST_GAP, \
    f"feedback measurement has a gap exceeding 250 ms: {gap:.3f} s, {missing} readings missing"
still = longest_still(samples)
assert still <= LONGEST_STILL, f"the feedback stands still: the same pitch for {still:.3f} s"
# Trapezoidal time weighting prevents a delayed sampler from over-weighting
# the closely spaced reads when it next runs. The +/-50 ppm bound is unchanged.
mean = sum((b[0]-a[0]) * (a[1]+b[1])/2 for a, b in zip(samples, samples[1:])) / span
print(f"[INFO] playback feedback: {len(samples)} samples over {span:.6f} s, "
      f"missing {missing}, max gap {gap:.6f} s, unchanged {still:.3f} s at most, min {min(p for _, p in samples)}, max {max(p for _, p in samples)}, mean {mean:.3f}", file=sys.stderr)
print(round(mean))
