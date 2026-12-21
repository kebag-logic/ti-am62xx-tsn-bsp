#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A polled DP83867 behaves as without 0048, except that a missed BMCR read no longer drops a link that is up.

Usage: test-dp83867-mdio-check.py <patched linux tree> WORKDIR

The PocketBeagle 2 Ethernet Cap's and the SK's DP83867 are polled, over an MDIO bus the AM62x drives by software
(davinci_mdio's manual mode). A read the PHY does not answer returns 0xffff. In BMCR that value has the
autonegotiation restart bit set, and phylib takes the link down until the next poll (ethcap-patches/0048).

0048 reads BMCR once more in one case only: polled, autonegotiation on, the link up before the poll, and a first
value with a reserved bit (5:0) and the restart bit set. The second value is used only if it is valid with no
restart, the one BMSR read that follows shows the link up with no fixed-zero bit, and the poll's PHYSTS does not
show the link at a speed or duplex other than the one the MAC was last given. In every other case the first value is
used, as phylib uses it. Checks:

- Neither board's device tree gives its DP83867 an interrupt: both run the polled path.
- dp83867_update_link and dp83867_genphy_read_status are the tree's genphy_update_link and genphy_read_status but
  for the BMCR lines and the PHYSTS value they pass on, and read_status is the one without 0048 but for the call it
  makes and the speed and duplex it keeps at a link up.
- The driver's read_status, with phylib's genphy functions and state machine taken from the tree, runs against a
  model of the PHY with missed reads, errors and link changes (dp83867-mdio-check-harness.c), with and without 0048.
  At every poll of every scenario the link, the MAC's notifications and speed, the PHY state, polling and the error
  are the same with and without 0048, except in the scenarios tagged "repaired": there, with 0048, they are those
  of the scenario without the missed BMCR read. 0048 adds no read but the second BMCR read and, after it, the BMSR
  read the poll makes when the link is up; that read takes the latch, so the next poll may read BMSR once less.
  In the scenarios tagged "new mode", where the link comes back at another speed between two polls, both drivers end
  with the MAC at the new speed.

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
bsp = here.parents[1]
patches = sorted((bsp / 'res/tdm8-pb2/ethcap-patches').glob('0048-*.patch'))
assert len(patches) == 1, f'one 0048 patch expected, found {patches}'


def body(text, head):
    i = text.index(head)
    return text[i:text.index('\n}\n', i) + 3]


def block(text, head):
    i = text.index(head)
    return text[i:text.index('\n};\n', i) + 4]


# ---- both boards poll their DP83867
mdio = '/bus@f0000/ethernet@8000000/mdio@f00'
pp = work / 'k3-am625-sk-usb.dts.pp'
subprocess.run(['cpp', '-nostdinc', '-I', str(kernel / 'scripts/dtc/include-prefixes'),
                '-I', str(kernel / 'arch/arm64/boot/dts/ti'), '-undef', '-D__DTS__',
                '-x', 'assembler-with-cpp', '-P', str(bsp / 'res/tdm8-sk/k3-am625-sk-usb.dts'),
                '-o', str(pp)], check=True)
sk = work / 'k3-am625-sk-usb.dtb'
subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dtb', '-o', str(sk), str(pp)], check=True)
cap = bsp / 'res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dtb'
for dtb, node in ((sk, f'{mdio}/ethernet-phy@1'), (cap, f'{mdio}/ethernet-phy@0')):
    props = subprocess.run(['fdtget', '-p', str(dtb), node], text=True, capture_output=True, check=True).stdout.split()
    assert 'compatible' in props, (dtb, node, props)
    assert not {'interrupts', 'interrupts-extended'} & set(props), f'{dtb.name} {node} has an interrupt: {props}'
print('PASS dp83867: neither the SK\'s nor the cap\'s device tree gives the PHY an interrupt: both are polled')

# ---- the driver without 0048
phy_device = (kernel / 'drivers/net/phy/phy_device.c').read_text()
phy_c = (kernel / 'drivers/net/phy/phy.c').read_text()
phy_h = (kernel / 'include/linux/phy.h').read_text()
drv = (kernel / 'drivers/net/phy/dp83867.c').read_text()
before_dir = work / 'without-0048'
shutil.rmtree(before_dir, ignore_errors=True)
(before_dir / 'drivers/net/phy').mkdir(parents=True)
shutil.copy(kernel / 'drivers/net/phy/dp83867.c', before_dir / 'drivers/net/phy/dp83867.c')
subprocess.run(['patch', '-s', '-R', '-p1', '-d', str(before_dir), '-i', str(patches[0])], check=True)
drv_before = (before_dir / 'drivers/net/phy/dp83867.c').read_text()
assert 'dp83867_bmcr_reread' in drv and 'dp83867_bmcr_reread' not in drv_before


# ---- the copies of phylib, line by line
def changes(old, new):
    diff = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm='', n=0))
    return ([d[1:] for d in diff if d.startswith('-') and not d.startswith('---')],
            [d[1:] for d in diff if d.startswith('+') and not d.startswith('+++')], diff)


removed, added, diff = changes(body(phy_device, 'int genphy_update_link(struct phy_device *phydev)\n{'),
                               body(drv, 'static int dp83867_update_link(struct phy_device *phydev, int physts)\n{'))
assert removed == ['int genphy_update_link(struct phy_device *phydev)', '\tint status = 0, bmcr;'], removed
assert added == ['static int dp83867_update_link(struct phy_device *phydev, int physts)',
                 '\tint status = 0, bmcr, bad;', '\tbad = bmcr;', '\tbmcr = dp83867_bmcr_reread(phydev, bmcr);',
                 '\tif (bmcr != bad)',
                 '\t\tstatus = dp83867_bmcr_repaired(phydev, bad, bmcr, physts, status);'], added
(work / 'update_link.diff').write_text('\n'.join(diff) + '\n')
removed, added, diff = changes(
    body(phy_device, 'int genphy_read_status(struct phy_device *phydev)\n{'),
    body(drv, 'static int dp83867_genphy_read_status(struct phy_device *phydev, int physts)\n{'))
assert removed == ['int genphy_read_status(struct phy_device *phydev)', '\terr = genphy_update_link(phydev);'], removed
assert added == ['static int dp83867_genphy_read_status(struct phy_device *phydev, int physts)',
                 '\terr = dp83867_update_link(phydev, physts);'], added
(work / 'read_status.diff').write_text('\n'.join(diff) + '\n')
head = 'static int dp83867_read_status(struct phy_device *phydev)\n{'
removed, added, diff = changes(body(drv_before, head), body(drv, head))
assert removed == ['\tret = genphy_read_status(phydev);'], removed
assert added == ['\tstruct dp83867_private *dp83867 = phydev->priv;', '\tret = phy_polling_mode(phydev) ?',
                 '\t      dp83867_genphy_read_status(phydev, status) :', '\t      genphy_read_status(phydev);', '',
                 '\t/* phy_check_link_status gives the MAC this mode with the link up */',
                 '\tif (phydev->link && phydev->state != PHY_RUNNING) {',
                 '\t\tdp83867->link_up_speed = phydev->speed;', '\t\tdp83867->link_up_duplex = phydev->duplex;',
                 '\t}'], added
print('PASS dp83867: dp83867_update_link and dp83867_genphy_read_status are phylib\'s but for the BMCR lines and '
      'PHYSTS; read_status is the one without 0048 but for the call and the speed kept at a link up')

i = drv.index('static struct phy_driver dp83867_driver[] = {')
table = drv[i:drv.index('\n};\n', i)]
for op in ('read_status', 'get_sset_count', 'get_strings', 'get_stats'):
    assert re.search(rf'\.{op}\s*=\s*dp83867_{op},', table), f'dp83867_driver has no .{op} = dp83867_{op}'
names = block(drv, 'static const char * const dp83867_stat_names[] = {')
assert re.findall(r'"(\w+)"', names) == ['mdio_invalid_bmcr_seen', 'mdio_invalid_bmcr_repaired'], names
print('PASS dp83867: mdio_invalid_bmcr_seen and mdio_invalid_bmcr_repaired in the PHY statistics')

# ---- what the harness compiles, from the tree
(work / 'dp83867-mdio-states.inc').write_text(block(phy_h, 'enum phy_state {'))
common = [body(phy_h, 'static inline bool phy_is_started(struct phy_device *phydev)\n{')]
for head in ('int genphy_read_master_slave(struct phy_device *phydev)\n{',
             'int genphy_read_lpa(struct phy_device *phydev)\n{',
             'int genphy_read_status_fixed(struct phy_device *phydev)\n{',
             'int genphy_update_link(struct phy_device *phydev)\n{',
             'int genphy_read_status(struct phy_device *phydev)\n{'):
    common.append(body(phy_device, head))
own_heads = ('static int dp83867_bmcr_reread(', 'static bool dp83867_mode_changed(',
             'static int dp83867_bmcr_repaired(', 'static int dp83867_update_link(',
             'static int dp83867_genphy_read_status(', 'static int dp83867_read_status(struct phy_device *phydev)\n{',
             'static void dp83867_get_stats(')
machine = [body(phy_c, 'static int phy_check_link_status(struct phy_device *phydev)\n{'),
           body(phy_c, 'static void phy_process_error(struct phy_device *phydev)\n{'),
           body(phy_c, 'static void phy_error_precise('),
           block(phy_c, 'enum phy_state_work {'),
           body(phy_c, 'static enum phy_state_work _phy_state_machine(struct phy_device *phydev)\n{')]
cc = os.environ.get('CC', 'cc')


def run(name, text, before):
    """The harness on a driver's source; its lines and its log."""
    vdir = work / name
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
    subprocess.run([cc, '-std=gnu11', '-Wall', '-Werror', '-Wno-unused-function', '-Wno-unused-macros',
                    *(['-DVARIANT_BEFORE'] if before else []), '-I', str(vdir), '-o', str(exe),
                    str(here / 'dp83867-mdio-check-harness.c')], check=True)
    r = subprocess.run([str(exe)], capture_output=True, text=True, check=True)
    (vdir / 'trace.txt').write_text(r.stdout)
    runs = {}
    for line in r.stdout.splitlines():
        _, _, mode, scenario, tag, step, *fields = line.split('|')
        runs.setdefault((mode, scenario), (tag, []))[1].append(
            (step, dict(f.split('=') for f in fields)))
    return runs, r.stderr.splitlines()


OUTCOME = ('link', 'downs', 'ups', 'carrier', 'mac', 'speed', 'duplex', 'state', 'polling', 'err')
READS = ('r_physts', 'r_bmcr', 'r_bmsr', 'r_ctrl1000', 'r_stat1000', 'r_lpa')


def outcome(poll):
    return {k: poll[k] for k in OUTCOME}


def compare(before, fixed):
    """The scenarios where the patched driver is not as required; and one summary line per scenario."""
    bad, rows = [], []
    for (mode, scenario), (tag, polls) in fixed.items():
        if mode != 'faults':
            continue
        ref = before[('clean' if tag == 'repaired' else 'faults', scenario)][1]
        rc2 = before[('faults', scenario)][1]
        if len(ref) != len(polls):
            bad.append(f'{scenario}: {len(polls)} polls, {len(ref)} without 0048')
            continue
        latch_read = False
        for (step, got), (_, want) in zip(polls, ref):
            if outcome(got) != outcome(want):
                bad.append(f'{scenario} / {step}: {outcome(got)}, want {outcome(want)}')
            # the BMSR read after a second BMCR read reads the latch, so the next poll may read it once, not twice
            extra = {k: int(got[k]) - int(want[k]) for k in READS if got[k] != want[k]}
            low = -1 if latch_read else 0
            if any(k not in ('r_bmcr', 'r_bmsr') or not (0 if k == 'r_bmcr' else low) <= v <= 1
                   for k, v in extra.items()):
                bad.append(f'{scenario} / {step}: reads {extra} beyond the second BMCR read and its BMSR read')
            latch_read = extra.get('r_bmsr') == 1
            if tag != 'repaired' and got['repaired'] != '0':
                bad.append(f'{scenario} / {step}: counted as repaired')
        if tag == 'repaired':
            if polls[-1][1]['repaired'] == '0':
                bad.append(f'{scenario}: not counted as repaired')
            if all(outcome(a) == outcome(b) for (_, a), (_, b) in zip(rc2, ref)):
                bad.append(f'{scenario}: no different without 0048: not a repaired case')
        last = polls[-1][1]
        for name, run_polls in (('0048', polls), ('without 0048', rc2)):
            end = run_polls[-1][1]
            if tag == 'new mode' and (end['carrier'] != '1' or end['mac'] != end['speed']):
                bad.append(f'{scenario}: {name} ends with the MAC at {end["mac"]}, the link at {end["speed"]}')
        rows.append(f'{tag:8} | {scenario:55} | without 0048: downs {rc2[-1][1]["downs"]} ups {rc2[-1][1]["ups"]} '
                    f'| 0048: downs {last["downs"]} ups {last["ups"]} carrier {last["carrier"]} mac {last["mac"]:>4} '
                    f'polling {last["polling"]} err {last["err"]:>3} | seen {last["seen"]} repaired {last["repaired"]}')
    return bad, rows


before, before_log = run('before', drv_before, True)
fixed, fixed_log = run('0048', drv, False)
bad, rows = compare(before, fixed)
for row in rows:
    print(row)
if bad:
    sys.exit('\n'.join(bad) + '\nFAIL dp83867: the patched driver, as above')
n = sum(len(p) for (m, _), (_, p) in fixed.items() if m == 'faults')
print(f'PASS dp83867: {len(rows)} scenarios, {n} polls: as without 0048 at every poll, except the '
      f'{sum(r.startswith("repaired") for r in rows)} repaired ones, which are as without the missed BMCR read')

assert before_log == [], before_log
for want in ('BMCR read 0xffff, read again 0x1140, BMSR 0x796d: link kept up',
             'BMCR read 0xffff, read again 0x1140, BMSR 0xffff: link down',
             'BMCR read 0xffff, read again 0x1140, BMSR: error -5; link down',
             'BMCR read 0xffff, read again: error -5; link down',
             'BMCR read 0xffff, read again 0xffff: link down',
             'BMCR read 0xffff, read again 0x1140, BMSR 0x796d, PHYSTS 0x6f02: new speed or duplex; link down'):
    assert want in fixed_log, f'no log line {want!r} in {fixed_log}'
print('PASS dp83867: logged as, for one: ' + fixed_log[0])

# the driver without 0048, in the patched driver's place, fails at the repaired scenarios
neg, _ = run('negative', drv_before, False)
bad, _ = compare(before, neg)
assert any(b.startswith('BMCR 0xffff once / poll:') for b in bad), bad
print('PASS dp83867: the driver without 0048 fails these checks at "BMCR 0xffff once"')

# 0048 without the PHYSTS check fails at the link back at another speed
check = '} else if (dp83867_mode_changed(phydev, physts)) {'
assert drv.count(check) == 1, check
neg, _ = run('without-mode-check', drv.replace(check, '} else if (false) {'), False)
bad, _ = compare(before, neg)
assert any(b.startswith('back at 100, BMSR read between polls, BMCR 0xffff:') for b in bad), bad
print('PASS dp83867: 0048 without the PHYSTS check fails these checks at "back at 100, BMSR read between polls, '
      'BMCR 0xffff"')
