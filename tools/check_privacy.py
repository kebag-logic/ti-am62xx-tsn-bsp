#!/usr/bin/env python3
"""The privacy scanner, common/tools/check_privacy.py, run on this BSP (tools/shared_tool.py)."""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
import shared_tool

# the board's own folders are this BSP's: they stay beside its entry point
shared_tool.run('check_privacy.py', '--product-paths', str(shared_tool.BSP / 'tools' / 'privacy-product-paths'))
