#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

"""Recordings and captures that hold too little to pass, or something else beside it (selftest.sh).

A checker that looks for the ramp, and grades what it finds, can end in PASS on
any of these recordings after a handful of frames. A checker that takes the time
from the first packet to the last for audio can do so on two packets.

    make-coverage.py NEWDIR                     each recording as NAME.wav and NAME.raw, each WAV of WAVS as
                                                NAME.wav, each capture as NAME.pcap
    make-coverage.py --usb-ramp RAW SECONDS     usb-ramp.py's verdict on a recording asked to last SECONDS,
                                                without a device: exit 0 = pass, 1 = not
"""

import importlib.util
import os
import struct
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
FIRST = 18  # the counter a board's USB loop comes back from: the frames before it are lost at the start


def silence(seconds):
    return bytes(round(seconds * RATE) * BLOCK)


def ramp(seconds, first=FIRST):
    """What comes back of a ramp of `seconds`: its frames from `first` on."""
    return RAMP.chunk_le_bytes(first, round(seconds * RATE) - first)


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
    "headless": silence(0.5) + ramp(2.5, first=RATE) + silence(0.5),
    "endless": silence(0.5) + ramp(1.6) + silence(0.5),
    "tailless": silence(0.5) + ramp(1.4) + silence(0.5),
    "stopped": silence(0.5) + ramp(1.4),
    "edge": silence(1.16) + ramp(1.5),
    "partial": silence(0.5) + ramp(1.5) + b"\xff" * (BLOCK - 1),
}


def chunk(name, body):
    return name + struct.pack("<I", len(body)) + body


def wav(body, size=None, tag=1):
    """A WAV of `body` whose header says `size` bytes (its real size without one) in the format `tag`."""
    size = len(body) if size is None else size
    fmt = struct.pack("<HHIIHH", tag, CHANNELS, RATE, RATE * BLOCK, BLOCK, 32)
    return b"RIFF" + struct.pack("<I", 0) + b"WAVE" + chunk(b"fmt ", fmt) + b"data" + struct.pack("<I", size) + body


WAVS = {
    "streamed": wav(ramp(1.5), size=0x80000000),                    # as arecord leaves it when it is killed
    "torn": wav(ramp(1.5) + b"\xff" * (BLOCK - 1), size=0x80000000),
    "tagged": wav(ramp(1.5)) + chunk(b"LIST", b"INFO" + bytes(range(64))),
    "outside": wav(ramp(0.5)) + chunk(b"junk", ramp(1.5, first=RATE // 2)),
    "promised": wav(ramp(1.5), size=2 * RATE * BLOCK),
    "float": wav(ramp(1.5), tag=3),
}


def packet(i, stream=1, rx=0, tv=1):
    """The i-th packet of an 8 kHz stream, 6 frames of the ramp in it, received rx ns off its time."""
    sent = 10_000_000_000 + i * 125_000
    audio = b"".join(struct.pack(">I", RAMP.value(6 * i + n, c)) for n in range(6) for c in range(CHANNELS))
    data = A.build_aaf_frame(bytes(6), bytes(6), stream, i, sent + 2_000_000, audio, CHANNELS, tv=tv)
    return sent + 100_000 + rx, data


def second(stream=1, **kw):
    return [packet(i, stream, **kw) for i in range(8000)]


CAPTURES = {
    "second": second()[:-1] + [packet(7999, rx=-1000)],
    "under": second()[:7998] + [packet(7998, rx=126_000)],
    "few": [packet(0), packet(4097)],                                # 16 x 256 lost: no gap in the 8-bit sequence
    "untimed": [packet(0), packet(8193, tv=0)],
    "headers": [(at, data[:42]) for at, data in second()],           # all but the audio
    "two": second() + second(2, tv=0),
}


def write(newdir):
    os.mkdir(newdir)
    files = {name + ".raw": data for name, data in RECORDINGS.items()}
    files.update({name + ".wav": wav(data) for name, data in RECORDINGS.items()})
    files.update({name + ".wav": data for name, data in WAVS.items()})
    for name, data in files.items():
        with open(os.path.join(newdir, name), "wb") as f:
            f.write(data)
    for name, packets in CAPTURES.items():
        A.write_pcap(os.path.join(newdir, name + ".pcap"), packets)
    with open(os.path.join(newdir, "second.pcap"), "rb") as f:
        whole = f.read()
    with open(os.path.join(newdir, "torn.pcap"), "wb") as f:
        f.write(whole[:-1])


def usb_ramp(path, seconds):
    import numpy as np
    spec = importlib.util.spec_from_file_location("usb_ramp", os.path.join(KIT, "usb-ramp.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    checker = module.Checker(CHANNELS, RATE)
    checker.partial_bytes = os.path.getsize(path) % BLOCK
    frames = np.fromfile(path, dtype="<u4", count=os.path.getsize(path) // BLOCK * CHANNELS).reshape(-1, CHANNELS)
    for at in range(0, len(frames), RATE // 10):
        checker.feed(frames[at:at + RATE // 10], at / RATE)
    summary = checker.summary()
    print({k: v for k, v in summary.items() if k != "defects"})
    failures = module.failures_of(summary, {"host_underruns": 0, "host_overruns": 0}, seconds)
    print("\n".join(failures))
    return 1 if failures else 0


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
