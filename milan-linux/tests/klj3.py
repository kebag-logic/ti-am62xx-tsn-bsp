#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""klj3.py - a KLJ3 journal file as run-netns-nvm.sh's update step reads it.

The file is two slots of half its size; a slot holds one container: a 40-octet
header (magic, format, sequence, record count, length, entity ID, model ID,
layout; milan-fpga nvm_klj2.c nvm_klj2_header), its records, and a CRC-32 of
all of it before the 4-octet trailer that holds it.

  newest FILE TEXT     exit 0 when the sealed container of the highest sequence
                       holds TEXT; print its model ID and sequence

usage: klj3.py newest FILE TEXT
"""

from __future__ import annotations

from pathlib import Path
import struct
import sys
import zlib

MAGIC = 0x334A4C4B
TRAILER = 4


def containers(image: bytes):
    """(offset, length) of each slot's sealed container."""
    half = len(image) // 2
    for at in (0, half):
        magic, _, _, _, length = struct.unpack_from("<5I", image, at)
        if magic != MAGIC or length > half:
            continue
        body = image[at:at + length - TRAILER]
        if zlib.crc32(body) == struct.unpack_from("<I", image, at + length - TRAILER)[0]:
            yield at, length


def newest(path: str, text: str) -> int:
    image = open(path, "rb").read()
    best = max(containers(image), key=lambda c: struct.unpack_from("<I", image, c[0] + 8)[0], default=None)
    if best is None:
        print(f"newest: no sealed container in {path}")
        return 1
    at, length = best
    seq = struct.unpack_from("<I", image, at + 8)[0]
    lo, hi = struct.unpack_from("<II", image, at + 28)
    held = text.encode() in image[at:at + length]
    print(f"newest: sequence {seq}, model {hi << 32 | lo:016x}, {'holds' if held else 'does not hold'} {text!r}")
    return 0 if held else 1


def main() -> int:
    a = sys.argv[1:]
    if len(a) == 3 and a[0] == "newest":
        return newest(a[1], a[2])
    print(__doc__.strip().splitlines()[-1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
