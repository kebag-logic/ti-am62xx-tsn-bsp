# SPDX-License-Identifier: Apache-2.0
"""A driver's own genphy_read_lpa, checked for every STAT1000 value (stat1000-table-harness.c).

For test-dp83867-mdio-check.py and test-rtl8211f-poll.py. check() compiles the parts a driver gives, with phylib's
genphy_read_lpa, and returns the harness's result: '' if every case is right, else the first case that is not.
"""
import os
import subprocess
from pathlib import Path


def check(work, name, parts, own, priv, held):
    """parts: C text with the driver's function. own: that function's name. priv: the C type phydev->priv points to.
    held: the member of it that counts the held polls."""
    d = Path(work) / f'stat1000-table-{name}'
    d.mkdir(parents=True, exist_ok=True)
    (d / 'table.inc').write_text(parts)
    harness = Path(__file__).resolve().parent / 'stat1000-table-harness.c'
    subprocess.run([os.environ.get('HOSTCC', 'cc'), '-std=gnu11', '-O2', '-Wall', '-Wno-unused', '-Werror', f'-DOWN={own}',
                    f'-DPRIV={priv}', f'-DHELD={held}', '-I', str(d), '-o', str(d / 'harness'), str(harness)], check=True)
    out = subprocess.run([str(d / 'harness')], text=True, capture_output=True)
    (d / 'result.txt').write_text(out.stdout)
    assert out.returncode in (0, 1), (name, out)
    return out.stdout if out.returncode else ''
