#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

"""Recordings of the counting ramp that are wrong round the ramp, not in it (selftest.sh).

A checker that looks for the ramp, and grades what it finds, can end in PASS on
any of them after a handful of frames.

    make-coverage.py NEWDIR                     each recording as NAME.wav and NAME.raw
    make-coverage.py --usb-ramp RAW SECONDS     usb-ramp.py's verdict on a recording asked to last SECONDS,
                                                without a device: exit 0 = pass, 1 = not
"""

import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(HERE)
sys.path.insert(0, KIT)
import avtplib as A  # noqa: E402
from ramplib import Ramp  # noqa: E402

RATE = 48000
CHANNELS = 2
BLOCK = 4 * CHANNELS
RAMP = Ramp(CHANNELS)


def silence(seconds):
    return bytes(int(seconds * RATE) * BLOCK)


def ramp(seconds):
    return RAMP.chunk_le_bytes(1000, int(seconds * RATE))


def every_second_frame(seconds):
    """No frame follows the one before it, until the last: there two in a row look like the start of a ramp."""
    frames = int(seconds * RATE)
    whole = RAMP.chunk_le_bytes(1000, 2 * frames)
    kept = b"".join(whole[at:at + BLOCK] for at in range(0, len(whole), 2 * BLOCK))
    return kept + whole[-BLOCK:]


RECORDINGS = {
    "good": silence(0.5) + ramp(1.5) + silence(0.5),
    "wrong": every_second_frame(2),
    "silent": silence(2),
    "short": silence(0.5) + ramp(0.5),
    "sound": silence(0.5) + b"\x78\x56\x34\x12" * CHANNELS + ramp(1.5),
    "late": silence(1.5) + ramp(1.5),
    "lost": ramp(1.5) + silence(1.5),
}


def write(newdir):
    os.mkdir(newdir)
    for name, data in RECORDINGS.items():
        with open(os.path.join(newdir, name + ".raw"), "wb") as f:
            f.write(data)
        with open(os.path.join(newdir, name + ".wav"), "wb") as f:
            A.write_wav_header(f, RATE, CHANNELS, 32, len(data) // BLOCK)
            f.write(data)


def usb_ramp(path, seconds):
    import numpy as np
    spec = importlib.util.spec_from_file_location("usb_ramp", os.path.join(KIT, "usb-ramp.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    checker = module.Checker(CHANNELS, RATE)
    frames = np.fromfile(path, dtype="<u4").reshape(-1, CHANNELS)
    for at in range(0, len(frames), RATE // 10):
        checker.feed(frames[at:at + RATE // 10], at / RATE)
    summary = checker.summary()
    print({k: v for k, v in summary.items() if k != "defects"})
    return 0 if module.passed(summary, {"host_underruns": 0, "host_overruns": 0}, seconds) else 1


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "--usb-ramp":
        return usb_ramp(sys.argv[2], float(sys.argv[3]))
    if len(sys.argv) == 2:
        write(sys.argv[1])
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
