"""A BSP's lists for the shared host tools: tools/bsp-lists.toml under its root (docs/developer/shared-tools.md).

The tools name no product. Each reads its own table here, from the root it is given, so two BSPs run the same
tool with their own names, limits and inputs.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
from pathlib import Path
import tomllib

FILE = 'tools/bsp-lists.toml'


def lists(root, table):
    """The table TABLE of ROOT's list file. A missing file or table stops the tool: no list means no check."""
    path = Path(root) / FILE
    try:
        with path.open('rb') as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise SystemExit(f'{path}: missing: the BSP declares its lists for the shared tools there') from None
    except tomllib.TOMLDecodeError as e:
        raise SystemExit(f'{path}: {e}') from None
    if not isinstance(data.get(table), dict):
        raise SystemExit(f'{path}: no [{table}] table')
    return data[table]
