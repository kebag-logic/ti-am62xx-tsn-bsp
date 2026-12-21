#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A polled DP83867 reports a link drop only when a second read agrees.

Usage: test-dp83867-link-confirm.py <patched linux tree> WORKDIR

The PocketBeagle 2 Ethernet Cap's and the SK's DP83867 are polled, over an MDIO
bus the AM62x drives by software (davinci_mdio's manual mode). A read the PHY does
not answer returns 0xffff, which phylib takes, in a BMCR, for an autonegotiation
restart: one such read took the link down for the second until the next poll, and
every stream on the port with it (ethcap-patches/0048). A link that really fails
stays down longer than that (break_link_timer, IEEE 802.3 clause 28), so the
driver confirms a drop with a second read before it reports it.

The driver's read_status, its confirmation and its statistics are read from the
tree, with phylib's genphy_update_link and genphy_read_status unchanged, and run
against a model of the PHY with missed and corrupt reads injected
(dp83867-link-confirm-harness.c). Fixtures are retained in WORKDIR.
"""
from pathlib import Path
import os
import re
import subprocess
import sys

sys.stdout.reconfigure(line_buffering=True)

kernel = Path(sys.argv[1]).resolve()
work = Path(sys.argv[2]).resolve()
work.mkdir(parents=True, exist_ok=True)


def body(text, head):
    i = text.index(head)
    return text[i:text.index('\n}\n', i) + 3]


drv = (kernel / 'drivers/net/phy/dp83867.c').read_text()
phylib = (kernel / 'drivers/net/phy/phy_device.c').read_text()

# the driver's hooks: read_status confirms through dp83867_confirm_link_down; the statistics are offered
i = drv.index('static struct phy_driver dp83867_driver[] = {')
table = drv[i:drv.index('\n};\n', i)]
for op in ('read_status', 'get_sset_count', 'get_strings', 'get_stats'):
    assert re.search(rf'\.{op}\s*=\s*dp83867_{op},', table), f'dp83867_driver has no .{op} = dp83867_{op}'
status = body(drv, 'static int dp83867_read_status(struct phy_device *phydev)\n{')
assert 'dp83867_confirm_link_down(phydev, was_up)' in status, 'read_status does not confirm a drop'
assert 'ethtool_puts(&data, "link_down_unconfirmed");' in body(drv, 'static void dp83867_get_strings('), \
    'the statistic is not named link_down_unconfirmed'
print('PASS dp83867: read_status confirms a drop; link_down_unconfirmed in the PHY statistics')

# each #define with its continuation lines (DP83867_PHYSTS_MDIX_MASK spans two)
parts = re.findall(r'^#define (?:.*\\\n)*.*$', drv[:drv.index('\nstruct dp83867_private {')], re.M)
i = drv.index('struct dp83867_private {')
parts.append(drv[i:drv.index('\n};\n', i) + 4])
for head in ('int genphy_update_link(struct phy_device *phydev)\n{',
             'int genphy_read_status(struct phy_device *phydev)\n{'):
    parts.append(body(phylib, head))
for head in ('static int dp83867_confirm_link_down(', 'static int dp83867_read_status(struct phy_device *phydev)\n{',
             'static void dp83867_get_stats('):
    parts.append(body(drv, head))
(work / 'dp83867-link-extracted.inc').write_text('\n'.join(parts) + '\n')
exe = work / 'dp83867-link-confirm'
subprocess.run([os.environ.get('CC', 'cc'), '-std=gnu11', '-Wall', '-Werror', '-Wno-unused-function',
                '-Wno-unused-macros', '-I', str(work), '-o', str(exe),
                str(Path(__file__).with_name('dp83867-link-confirm-harness.c'))], check=True)
subprocess.run([str(exe)], check=True)
print('PASS dp83867: a drop read once on a polled PHY is confirmed before it is reported; a real failure is '
      'reported at the same poll')
