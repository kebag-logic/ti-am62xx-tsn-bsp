#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""test_tm_cost.py - run-tm-cost.sh's figures (tm_cost.py) from made slots: what is added in any piece of a pass counts, also
after its work, up to the next wait.

usage: test_tm_cost.py
"""

import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PIECES = [100, 200, 300, 400, 500, 600]         # an ordinary slot's
FAULT, BURST = 32, 36                           # bench_tm_pass.c FAULT_AT, BURST_AT


def figures(loop: str, piece: int, where: range) -> list:
    """What compare says is added, when 10000 instructions are, in one piece of these slots."""
    with tempfile.TemporaryDirectory() as folder:
        paths = []
        for added in (0, 10000):
            slots = [list(PIECES) for _ in range(48)]
            for k in where:
                slots[k][piece] += added
            paths.append(Path(folder) / f"{added}.slots")
            paths[-1].write_text("".join(" ".join(map(str, s)) + "\n" for s in slots))
        out = subprocess.run([sys.executable, "-I", str(HERE / "tm_cost.py"), "compare", loop, *map(str, paths)],
                             capture_output=True, text=True, check=True).stdout
    return [int(line.rsplit(" ", 1)[1]) for line in out.splitlines()]


def main() -> int:
    failed = 0
    for loop in ("listener", "talker"):
        for what, where, want in (("an ordinary pass", range(16, 32), [10000, 0, 0]),
                                  ("one fault", range(FAULT, FAULT + 1), [0, 10000, 0]),
                                  ("a burst of them", range(BURST, BURST + 1), [0, 0, 10000])):
            for piece in range(len(PIECES)):
                got = figures(loop, piece, where)
                if got != want:
                    failed += 1
                    print(f"[FAIL] {loop}, {what}, 10000 more in piece {piece}: {got}, wanted {want}")
    print(f"test_tm_cost: {'FAIL' if failed else 'PASS'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
