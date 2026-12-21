#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A polled DP83867 reads BMCR and PHYSTS again when the value is one the PHY never returns.

Usage: test-dp83867-mdio-check.py <patched linux tree> WORKDIR

The PocketBeagle 2 Ethernet Cap's and the SK's DP83867 are polled, over an MDIO bus the AM62x drives by software
(davinci_mdio's manual mode). A read the PHY does not answer returns 0xffff. In BMCR that value has the
autonegotiation restart bit set, and phylib takes the link down until the next poll (ethcap-patches/0048).

The driver reads BMCR again when a reserved bit is set (bits 5:0), and PHYSTS again when its speed field is the
reserved 11. BMSR is never read again: its link bit latches low. Two checks run here:

- dp83867_update_link and dp83867_genphy_read_status are the tree's genphy_update_link and genphy_read_status,
  except for the BMCR read.
- The driver's read_status, with phylib's genphy functions and its state machine as the tree has them, runs
  against a model of the PHY with missed reads and errors injected (dp83867-mdio-check-harness.c). Every case runs
  on the patched driver and on the driver with 0048 reverted, and prints what the MAC was told on each.

Fixtures are retained in WORKDIR.
"""
from pathlib import Path
import difflib
import os
import re
import shutil
import subprocess
import sys

sys.stdout.reconfigure(line_buffering=True)

kernel = Path(sys.argv[1]).resolve()
work = Path(sys.argv[2]).resolve()
work.mkdir(parents=True, exist_ok=True)
here = Path(__file__).resolve().parent
patches = sorted((here.parents[1] / 'res/tdm8-pb2/ethcap-patches').glob('0048-*.patch'))
assert len(patches) == 1, f'one 0048 patch expected, found {patches}'


def body(text, head):
    i = text.index(head)
    return text[i:text.index('\n}\n', i) + 3]


def block(text, head):
    i = text.index(head)
    return text[i:text.index('\n};\n', i) + 4]


phy_device = (kernel / 'drivers/net/phy/phy_device.c').read_text()
phy_c = (kernel / 'drivers/net/phy/phy.c').read_text()
phy_h = (kernel / 'include/linux/phy.h').read_text()
drv = (kernel / 'drivers/net/phy/dp83867.c').read_text()

# the driver without 0048
before_dir = work / 'without-0048'
shutil.rmtree(before_dir, ignore_errors=True)
(before_dir / 'drivers/net/phy').mkdir(parents=True)
shutil.copy(kernel / 'drivers/net/phy/dp83867.c', before_dir / 'drivers/net/phy/dp83867.c')
subprocess.run(['patch', '-s', '-R', '-p1', '-d', str(before_dir), '-i', str(patches[0])], check=True)
drv_before = (before_dir / 'drivers/net/phy/dp83867.c').read_text()
assert 'dp83867_read_checked' in drv and 'dp83867_read_checked' not in drv_before

# the driver's copies of genphy_update_link and genphy_read_status differ from phylib's only in the BMCR read
def lines(text):
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def changes(lib_head, drv_head):
    lib = lines(body(phy_device, lib_head))
    own = lines(body(drv, drv_head))
    diff = list(difflib.ndiff(lib, own))
    return ([d[2:] for d in diff if d.startswith('- ')], [d[2:] for d in diff if d.startswith('+ ')])


removed, added = changes('int genphy_update_link(struct phy_device *phydev)\n{',
                         'static int dp83867_update_link(struct phy_device *phydev)\n{')
assert removed == ['int genphy_update_link(struct phy_device *phydev)',
                   'bmcr = phy_read(phydev, MII_BMCR);',
                   'if (bmcr & BMCR_ANRESTART)'], removed
assert added == ['static int dp83867_update_link(struct phy_device *phydev)',
                 'struct dp83867_private *dp83867 = phydev->priv;',
                 'bool invalid;',
                 'bmcr = dp83867_read_checked(phydev, MII_BMCR, dp83867_bmcr_valid,',
                 '&dp83867->mdio_invalid_bmcr, &invalid);',
                 'if (invalid || (bmcr & BMCR_ANRESTART))'], added
removed, added = changes('int genphy_read_status(struct phy_device *phydev)\n{',
                         'static int dp83867_genphy_read_status(struct phy_device *phydev)\n{')
assert removed == ['int genphy_read_status(struct phy_device *phydev)', 'err = genphy_update_link(phydev);'], removed
assert added == ['static int dp83867_genphy_read_status(struct phy_device *phydev)',
                 'err = dp83867_update_link(phydev);'], added
print('PASS dp83867: dp83867_update_link and dp83867_genphy_read_status are phylib\'s but for the BMCR read')

i = drv.index('static struct phy_driver dp83867_driver[] = {')
table = drv[i:drv.index('\n};\n', i)]
for op in ('read_status', 'get_sset_count', 'get_strings', 'get_stats'):
    assert re.search(rf'\.{op}\s*=\s*dp83867_{op},', table), f'dp83867_driver has no .{op} = dp83867_{op}'
names = block(drv, 'static const char * const dp83867_stat_names[] = {')
assert re.findall(r'"(\w+)"', names) == ['mdio_invalid_bmcr', 'mdio_invalid_physts'], names
print('PASS dp83867: mdio_invalid_bmcr and mdio_invalid_physts in the PHY statistics')

# what the harness compiles, from the tree
(work / 'dp83867-mdio-states.inc').write_text(block(phy_h, 'enum phy_state {'))
common = [body(phy_h, 'static inline bool phy_is_started(struct phy_device *phydev)\n{')]
for head in ('int genphy_read_master_slave(struct phy_device *phydev)\n{',
             'int genphy_read_lpa(struct phy_device *phydev)\n{',
             'int genphy_update_link(struct phy_device *phydev)\n{',
             'int genphy_read_status(struct phy_device *phydev)\n{'):
    common.append(body(phy_device, head))
own_heads = ('static bool dp83867_bmcr_valid(', 'static bool dp83867_physts_valid(', 'static int dp83867_read_checked(',
             'static int dp83867_update_link(', 'static int dp83867_genphy_read_status(',
             'static int dp83867_read_status(struct phy_device *phydev)\n{', 'static void dp83867_get_stats(')
machine = [body(phy_c, 'static int phy_check_link_status(struct phy_device *phydev)\n{'),
           body(phy_c, 'static void phy_process_error(struct phy_device *phydev)\n{'),
           body(phy_c, 'static void phy_error_precise('),
           block(phy_c, 'enum phy_state_work {'),
           body(phy_c, 'static enum phy_state_work _phy_state_machine(struct phy_device *phydev)\n{')]

cc = os.environ.get('CC', 'cc')


def build(variant, text, expect):
    """The harness on a driver's source, checked against the expectations without 0048 or for 0048."""
    vdir = work / variant
    vdir.mkdir(exist_ok=True)
    shutil.copy(work / 'dp83867-mdio-states.inc', vdir)
    # each #define with its continuation lines (DP83867_PHYSTS_MDIX_MASK spans two)
    parts = re.findall(r'^#define (?:.*\\\n)*.*$', text[:text.index('\nstruct dp83867_private {')], re.M)
    parts.append(block(text, 'struct dp83867_private {'))
    parts += common
    parts += [body(text, head) for head in own_heads if head in text]
    if 'static void dp83867_get_stats(' in text:
        parts.append('#define HAVE_STATS 1')
    parts += machine
    (vdir / 'dp83867-mdio-extracted.inc').write_text('\n'.join(parts) + '\n')
    exe = vdir / 'dp83867-mdio-check'
    defs = ['-DVARIANT_BEFORE'] if expect == 'before' else []
    subprocess.run([cc, '-std=gnu11', '-Wall', '-Werror', '-Wno-unused-function', '-Wno-unused-macros', *defs,
                    '-I', str(vdir), '-o', str(exe), str(here / 'dp83867-mdio-check-harness.c')], check=True)
    return subprocess.run([str(exe)], capture_output=True, text=True)


runs = {}
for variant, text in (('before', drv_before), ('0048', drv)):
    runs[variant] = build(variant, text, variant)
    if runs[variant].returncode:
        sys.exit(runs[variant].stdout + runs[variant].stderr + f'FAIL dp83867: the {variant} driver, as above')

# the driver without 0048 fails the patched driver's expectations at the first missed BMCR read
neg = build('negative', drv_before, '0048')
assert neg.returncode == 1 and 'FAIL 0048 BMCR 0xffff once:' in neg.stderr, neg.stdout + neg.stderr
print('PASS dp83867: the driver without 0048 fails these checks at "BMCR 0xffff once"')

rows = {v: [ln for ln in r.stdout.splitlines() if ' | ' in ln] for v, r in runs.items()}
assert len(rows['before']) == len(rows['0048']) > 0
for a, b in zip(rows['before'], rows['0048']):
    print(a)
    print(b)
assert runs['before'].stderr == '', runs['before'].stderr
logs = runs['0048'].stderr.splitlines()
for want in ('register 0x00 read 0xffff, not valid; read again: 0x1140',
             'register 0x00 read 0xffff, not valid; read again: 0xffff, not valid',
             'register 0x11 read 0xffff, not valid; read again: 0x6f02'):
    assert want in logs, f'no log line {want!r} in {logs}'
print('PASS dp83867: logged as, for one: ' + logs[0])
print('PASS dp83867: a BMCR or PHYSTS read the PHY never returns is read again; a drop BMSR shows, an error, '
      'and an interrupt-driven PHY are handled as before')
