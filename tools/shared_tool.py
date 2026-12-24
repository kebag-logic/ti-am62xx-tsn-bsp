"""Run one of the shared host tools of common/tools on this BSP (docs/developer/shared-tools.md).

This BSP keeps an entry point in tools/ for each, under its old name, so every caller, test and document keeps
its command. The entry point gives the shared tool this checkout as --root, ahead of the caller's arguments.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
from pathlib import Path
import runpy
import sys

BSP = Path(__file__).resolve().parents[1]
COMMON = BSP / 'common' / 'tools'


def run(name, *options):
    """Run common/tools/NAME as a program, with --root and OPTIONS before the caller's arguments."""
    sys.path.insert(0, str(COMMON))
    sys.argv[1:1] = ['--root', str(BSP), *options]
    runpy.run_path(str(COMMON / name), run_name='__main__')
