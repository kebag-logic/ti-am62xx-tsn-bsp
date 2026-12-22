#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A polled DP83867 behaves as without 0048 to 0050, except that one missed BMCR read, or a BMSR reading of the link
down that a second read or the MAC's received frames contradict, no longer drops a link that is up.

Usage: test-dp83867-mdio-check.py <patched linux tree> WORKDIR

The PocketBeagle 2 Ethernet Cap's and the SK's DP83867 are polled, over an MDIO bus the AM62x drives by software
(davinci_mdio's manual mode). A read the PHY does not answer returns 0xffff. In BMCR that value has the
autonegotiation restart bit set, and phylib takes the link down until the next poll (ethcap-patches/0048).

0048 reads BMCR once more in one case only: polled, autonegotiation on, the link up before the poll, and a first
value with a reserved bit (5:0) and the restart bit set. The second value is used only if it is valid with no
restart, the one BMSR read that follows shows the link up with no fixed-zero bit, and the poll's PHYSTS does not
show the link at a speed or duplex other than the one the MAC was last given. In every other case the first value is
used, as phylib uses it.

0049 reads BMSR once more in one case only: polled, autonegotiation on, the link up before the poll, BMCR read once
(0048 did not read it again), and a BMSR reading that would take the link down (link or autonegotiation complete
clear). The first read took BMSR's latch, so the second shows the link as it is now. The link stays up only if the
second value is up, autonegotiation complete, no fixed-zero bit, and the poll's PHYSTS does not show a new speed or
duplex.

0050 comes before that second read: unless this poll's PHYSTS already shows a new speed or duplex, the MAC's count of
good frames received (ethtool get_eth_mac_stats) is read, and again 250 ms later, then PHYSTS. If the count rose and
that PHYSTS shows the link up and resolved at the MAC's speed and duplex, the reading is not used. Otherwise BMSR is
read again, checked against that PHYSTS. Checks:

- Neither board's device tree gives its DP83867 an interrupt: both run the polled path.
- dp83867_update_link and dp83867_genphy_read_status are the tree's genphy_update_link and genphy_read_status but
  for the BMCR and BMSR lines and the PHYSTS value they pass on, and read_status is the one without the patches but
  for the call it makes and the speed and duplex it keeps at a link up.
- The driver's read_status, with phylib's genphy functions and state machine taken from the tree, runs against a
  model of the PHY with missed reads, errors and link changes (dp83867-mdio-check-harness.c), with and without the
  patches. At every poll of every scenario the link, the MAC's notifications and speed, the PHY state, polling and
  the error are the same with and without the patches, except in the scenarios tagged "repaired" (0048),
  "debounced" (0049) and "vetoed" (0050): there, with the patches, they are those of the scenario without the missed
  BMCR read or the link-down BMSR reading. The patches add no read but the second BMCR read and, after it, the BMSR
  read the poll makes when the link is up (that read takes the latch, so the next poll may read BMSR once less), the
  second BMSR read, and the PHYSTS read after the wait. In the scenarios tagged "new mode", where the link comes back
  at another speed or duplex between two polls, both drivers end with the MAC at the new speed and duplex.
- A real loss (a cable pull, a link that fails and stays down) goes down at the poll that first reads it, as without
  the patches, at most 250 ms later; a link back at another speed by the poll goes down there, with no wait, and up
  at the new speed at the next. A poll waits only on a link-down reading.
- 0052 reads PHYIDR2 once per polled poll and counts a wrong value once, by its kind (one bit late or early, no
  answer, other); it changes no link outcome, and is the only read the patches add at a clean poll.
- 0053 resets a PHY that answers neither PHYSTS nor PHYIDR2 for 3 polls with the link down, through its reset
  line, at most once per 30 s, doubling while it stays silent; never without a reset line; it holds the link down
  until the set-up reads back. The set-up (phy_init_hw, phy_config_aneg, the restart) is a stub: the test shows
  when it is called and what it reads back, not what it writes. A silent PHY logs a bounded number of lines.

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
patches = [sorted((bsp / 'res/tdm8-pb2/ethcap-patches').glob(f'{n}-*.patch')) for n in ('0048', '0049', '0050', '0052', '0053')]
assert all(len(p) == 1 for p in patches), f'one 0048, 0049, 0050, 0052 and 0053 patch expected, found {patches}'
patches = [p[0] for p in patches]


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

# ---- the driver without 0050, without 0049 and 0050, and without 0048 to 0050
phy_device = (kernel / 'drivers/net/phy/phy_device.c').read_text()
phy_c = (kernel / 'drivers/net/phy/phy.c').read_text()
phy_h = (kernel / 'include/linux/phy.h').read_text()
drv = (kernel / 'drivers/net/phy/dp83867.c').read_text()
before_dir = work / 'without-0048-0050'
shutil.rmtree(before_dir, ignore_errors=True)
(before_dir / 'drivers/net/phy').mkdir(parents=True)
shutil.copy(kernel / 'drivers/net/phy/dp83867.c', before_dir / 'drivers/net/phy/dp83867.c')
partial = []
for patch in reversed(patches):
    subprocess.run(['patch', '-s', '-R', '-p1', '-d', str(before_dir), '-i', str(patch)], check=True)
    partial.append((before_dir / 'drivers/net/phy/dp83867.c').read_text())
drv_0052, drv_0050, drv_0049, drv_0048, drv_before = partial
assert 'dp83867_mdio_wedge' in drv and 'dp83867_mdio_wedge' not in drv_0052, 'the tree has no 0053'
assert 'dp83867_mdio_check' in drv_0052 and 'dp83867_mdio_check' not in drv_0050, 'the tree has no 0052'
assert 'dp83867_rx_veto' in drv_0050 and 'dp83867_rx_veto' not in drv_0049, 'the tree has no 0050'
assert 'dp83867_bmsr_confirm' in drv_0049 and 'dp83867_bmsr_confirm' not in drv_0048, 'the tree has no 0049'
assert 'dp83867_bmcr_reread' in drv_0048 and 'dp83867_bmcr_reread' not in drv_before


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
                 '\t\tstatus = dp83867_bmcr_repaired(phydev, bad, bmcr, physts, status);', '\telse',
                 '\t\tstatus = dp83867_bmsr_confirm(phydev, physts, status);'], added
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
assert removed == ['\tint ret;', '\tret = genphy_read_status(phydev);'], removed
assert added == ['\tstruct dp83867_private *dp83867 = phydev->priv;', '\tint ret, id;',
                 '\tret = phy_polling_mode(phydev) ?',
                 '\t      dp83867_genphy_read_status(phydev, status) :', '\t      genphy_read_status(phydev);',
                 '\t/* phy_check_link_status gives the MAC this mode with the link up */',
                 '\tif (phydev->link && phydev->state != PHY_RUNNING) {',
                 '\t\tdp83867->link_up_speed = phydev->speed;', '\t\tdp83867->link_up_duplex = phydev->duplex;',
                 '\t}', '', '\tif (phy_polling_mode(phydev)) {', '\t\tid = dp83867_mdio_check(phydev);',
                 '\t\tdp83867_mdio_wedge(phydev, status, id);', '\t}', ''], added
print('PASS dp83867: dp83867_update_link and dp83867_genphy_read_status are phylib\'s but for the BMCR and BMSR '
      'lines and PHYSTS; read_status is the one without the patches but for the call, the speed kept at a link up '
      'and the MDIO check with the wedge reset')

i = drv.index('static struct phy_driver dp83867_driver[] = {')
table = drv[i:drv.index('\n};\n', i)]
for op in ('read_status', 'get_sset_count', 'get_strings', 'get_stats'):
    assert re.search(rf'\.{op}\s*=\s*dp83867_{op},', table), f'dp83867_driver has no .{op} = dp83867_{op}'
names = block(drv, 'static const char * const dp83867_stat_names[] = {')
stats = ['mdio_invalid_bmcr_seen', 'mdio_invalid_bmcr_repaired', 'link_down_debounced', 'link_down_vetoed_rx',
         'mdio_check_reads', 'mdio_check_bit_late', 'mdio_check_bit_early', 'mdio_check_no_answer', 'mdio_check_other',
         'mdio_read_ns_min', 'mdio_read_ns_max', 'mdio_wedge_resets']
assert re.findall(r'"(\w+)"', names) == stats, names
print(f'PASS dp83867: {", ".join(stats)} in the PHY statistics')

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
             'static int dp83867_bmcr_repaired(', 'static bool dp83867_mac_rx_frames(', 'static bool dp83867_rx_veto(',
             'static int dp83867_bmsr_confirm(', 'static int dp83867_update_link(',
             'static int dp83867_genphy_read_status(', 'static bool dp83867_id_answers(', 'static bool dp83867_bit_slip(',
             'static void dp83867_mdio_check(', 'static int dp83867_mdio_check(',
             'static void dp83867_wedge_setup(', 'static void dp83867_mdio_wedge(', 'static int dp83867_read_status(struct phy_device *phydev)\n{',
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
    parts += re.findall(r'^#define DP83867_(?:RX_VETO_MS|WEDGE_\w+)\b.*$', text, re.M)
    parts.append(block(text, 'struct dp83867_private {'))
    parts += common
    parts += [body(text, head) for head in own_heads if head in text]
    if 'static void dp83867_get_stats(' in text:
        parts.append('#define HAVE_STATS 1')
    if 'static void dp83867_mdio_wedge(' in text:
        parts.append('#define HAVE_WEDGE 1')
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


OUTCOME = ('link', 'downs', 'ups', 'carrier', 'mac', 'mac_duplex', 'speed', 'duplex', 'state', 'polling', 'err')
READS = ('r_physts', 'r_bmcr', 'r_bmsr', 'r_ctrl1000', 'r_stat1000', 'r_lpa', 'r_physid2')


def outcome(poll):
    return {k: poll[k] for k in OUTCOME}


FIXED = {'repaired': 'repaired', 'debounced': 'debounced', 'vetoed': 'vetoed'}    # tag: its counter


def compare(before, fixed):
    """The scenarios where the patched driver is not as required; and one summary line per scenario."""
    bad, rows = [], []
    for (mode, scenario), (tag, polls) in fixed.items():
        if mode != 'faults' or tag == 'reset':
            continue
        ref = before[('clean' if tag in FIXED else 'faults', scenario)][1]
        rc2 = before[('faults', scenario)][1]
        if len(ref) != len(polls):
            bad.append(f'{scenario}: {len(polls)} polls, {len(ref)} without the patches')
            continue
        latch_read = False
        for (step, got), (_, want) in zip(polls, ref):
            if outcome(got) != outcome(want):
                bad.append(f'{scenario} / {step}: {outcome(got)}, want {outcome(want)}')
            # a BMSR read after a second BMCR read reads the latch, so the next poll may read it once, not twice
            extra = {k: int(got[k]) - int(want[k]) for k in READS if got[k] != want[k]}
            low = -1 if latch_read else 0
            if any(k not in ('r_bmcr', 'r_bmsr', 'r_physts', 'r_physid2') or not (low if k == 'r_bmsr' else 0) <= v <= 1
                   for k, v in extra.items()):
                bad.append(f'{scenario} / {step}: reads {extra} beyond a second BMCR, BMSR or PHYSTS read')
            latch_read = extra.get('r_bmsr') == 1
            for t, counter in FIXED.items():
                if tag != t and got[counter] != '0':
                    bad.append(f'{scenario} / {step}: counted as {counter}')
        if tag in FIXED:
            if polls[-1][1][FIXED[tag]] == '0':
                bad.append(f'{scenario}: not counted as {FIXED[tag]}')
            if all(outcome(a) == outcome(b) for (_, a), (_, b) in zip(rc2, ref)):
                bad.append(f'{scenario}: no different without the patches: not a {tag} case')
        last = polls[-1][1]
        for name, run_polls in (('the patches', polls), ('without the patches', rc2)):
            end = run_polls[-1][1]
            if tag == 'new mode' and (end['carrier'] != '1' or end['mac'] != end['speed'] or
                                      end['mac_duplex'] != end['duplex']):
                bad.append(f'{scenario}: {name} ends with the MAC at {end["mac"]} duplex {end["mac_duplex"]}, '
                           f'the link at {end["speed"]} duplex {end["duplex"]}')
        rows.append(f'{tag:9} | {scenario:55} | before: downs {rc2[-1][1]["downs"]} ups {rc2[-1][1]["ups"]} '
                    f'| patched: downs {last["downs"]} ups {last["ups"]} carrier {last["carrier"]} '
                    f'mac {last["mac"]:>4} polling {last["polling"]} err {last["err"]:>3} | seen {last["seen"]} '
                    f'repaired {last["repaired"]} debounced {last["debounced"]} vetoed {last["vetoed"]} '
                    f'| wait {max(int(p["wait"]) for _, p in polls)} ms')
    return bad, rows


def polls_of(runs, scenario):
    return [(step, {k: int(v) for k, v in poll.items()}) for step, poll in runs[('faults', scenario)][1]]


before, before_log = run('before', drv_before, True)
fixed, fixed_log = run('patched', drv, False)
bad, rows = compare(before, fixed)
for row in rows:
    print(row)
if bad:
    sys.exit('\n'.join(bad) + '\nFAIL dp83867: the patched driver, as above')
n = sum(len(p) for (m, _), (t, p) in fixed.items() if m == 'faults' and t != 'reset')
print(f'PASS dp83867: {len(rows)} scenarios, {n} polls: as without the patches at every poll, except the '
      + ', '.join(f'{sum(r.startswith(t) for r in rows)} {t}' for t in FIXED)
      + ' ones, which are as without the missed BMCR read or the link-down BMSR reading')

def waits(runs, keep=lambda mode, scenario: True):
    return {int(p['wait']) for (m, sc), (_, ps) in runs.items() if keep(m, sc) for _, p in ps}


assert waits(before) == {0} and waits(fixed) == {0, 250}, (waits(before), waits(fixed))
assert waits(fixed, lambda m, sc: sc in ('steady link', 'streams, interrupt-driven, drop over by the poll')) == {0}
print('PASS dp83867: a poll waits 250 ms or not at all, and never on a steady link, an interrupt-driven PHY or '
      'without the patches')

# the five cases of the link-down policy, spelt out
single = polls_of(fixed, 'BMSR 0x7969 (link low, AN complete)')
assert all(p['link'] == 1 and p['downs'] == 0 and p['carrier'] == 1 for _, p in single), single
assert single[0][1]['debounced'] == 1 and single[0][1]['r_bmsr'] == 2, single
assert single[0][1]['vetoed'] == 0 and single[0][1]['wait'] == 250, single
print('PASS dp83867: one BMSR reading of the link down is ignored and counted (link_down_debounced 1, BMSR read twice; '
      'no frames on the link, so 250 ms waited, no veto)')
for name in ('streams, BMSR 0x7969 once', 'streams, BMSR 0x7969, read again 0x7969'):
    vetoed = polls_of(fixed, name)
    assert all(p['link'] == 1 and p['downs'] == 0 and p['carrier'] == 1 for _, p in vetoed), vetoed
    first = vetoed[0][1]
    assert (first['vetoed'], first['debounced'], first['r_bmsr'], first['r_physts'], first['wait']) == \
        (1, 0, 1, 2, 250), vetoed
print('PASS dp83867: with frames received, one or two BMSR readings of the link down are ignored, counted '
      '(link_down_vetoed_rx 1), BMSR not read again, PHYSTS read again after 250 ms')
pull = polls_of(fixed, 'streams, cable pulled for 3 polls, then back')
assert [(p['link'], p['downs'], p['ups'], p['wait']) for _, p in pull] == \
    [(0, 1, 0, 250), (0, 1, 0, 0), (0, 1, 0, 0), (1, 1, 1, 0), (1, 1, 1, 0)], pull
assert all(p['vetoed'] == 0 and p['debounced'] == 0 for _, p in pull), pull
print('PASS dp83867: with streams, a cable pull is reported at the first poll after it, 250 ms later than without 0050')
speed = polls_of(fixed, 'streams, drop over by the poll, back at 100 Mb/s')
assert [(p['downs'], p['ups'], p['mac'], p['wait']) for _, p in speed] == [(1, 0, 1000, 0), (1, 1, 100, 0)], speed
print('PASS dp83867: with streams, a link back at 100 Mb/s by the poll goes down at once (no wait), up at 100 next')
pull = polls_of(fixed, 'cable pulled for 3 polls, then back')
assert [(p['link'], p['downs'], p['ups'], p['carrier']) for _, p in pull] == \
    [(0, 1, 0, 0), (0, 1, 0, 0), (0, 1, 0, 0), (1, 1, 1, 1), (1, 1, 1, 1)], pull
assert all(p['debounced'] == 0 for _, p in pull), pull
print('PASS dp83867: a cable pull is reported at the first poll after it (within 2 polls), and the link back at the '
      'poll after the cable is back')
blip = polls_of(fixed, 'drop over by the poll, same speed')
assert all(p['link'] == 1 and p['downs'] == 0 for _, p in blip) and blip[-1][1]['debounced'] == 1, blip
print('PASS dp83867: a link down and back between two polls at the same speed is not reported, and counted')
speed = polls_of(fixed, 'drop over by the poll, back at 100 Mb/s')
assert [(p['downs'], p['ups'], p['carrier'], p['mac']) for _, p in speed] == [(1, 0, 0, 1000), (1, 1, 1, 100)], speed
print('PASS dp83867: a link back at 100 Mb/s by the poll goes down at that poll and up at 100 Mb/s at the next')

assert before_log == [], before_log
for want in ('BMCR read 0xffff, read again 0x1140, BMSR 0x796d: link kept up',
             'BMCR read 0xffff, read again 0x1140, BMSR 0xffff: link down',
             'BMCR read 0xffff, read again 0x1140, BMSR: error -5; link down',
             'BMCR read 0xffff, read again: error -5; link down',
             'BMCR read 0xffff, read again 0xffff: link down',
             'BMCR read 0xffff, read again 0x1140, BMSR 0x796d, PHYSTS 0x6f02: new speed or duplex; link down',
             'BMSR read 0x7969, read again 0x796d: link kept up',
             'BMSR read 0x794d, read again 0x796d: link kept up',
             'BMSR read 0x7949, read again 0x7949: link down',
             'BMSR read 0x7969, read again 0x7969: link down',
             'BMSR read 0x7969, read again 0xffff: link down',
             'BMSR read 0x7969, read again: error -5; link down',
             'BMSR read 0x7969, read again 0x796d, PHYSTS 0x6f02: new speed or duplex; link down',
             'BMSR read 0x7969, 2000 frames received in 250 ms, PHYSTS 0xaf02: link kept up',
             'BMSR read 0x794d, 2000 frames received in 250 ms, PHYSTS 0xaf02: link kept up',
             'BMSR read 0x7969, 2000 frames received in 250 ms, PHYSTS 0x6f02: link kept up',
             'BMSR read 0x7969, read again 0x796d, PHYSTS: error -5; link down'):
    assert want in fixed_log, f'no log line {want!r} in {fixed_log}'
counted = [line for line in fixed_log if 'frames received' in line]
assert len(counted) == 8 and all(', 2000 frames received in 250 ms, ' in line for line in counted), counted
print('PASS dp83867: logged as, for one: ' + fixed_log[0])

# the driver without the patches, in the patched driver's place, fails at the repaired and debounced scenarios
neg, _ = run('negative', drv_before, False)
bad, _ = compare(before, neg)
assert any(b.startswith('BMCR 0xffff once / poll:') for b in bad), bad
assert any(b.startswith('BMSR 0x7969 (link low, AN complete) / poll:') for b in bad), bad
print('PASS dp83867: the driver without the patches fails these checks at "BMCR 0xffff once" and "BMSR 0x7969 '
      '(link low, AN complete)"')

# 0048 and 0049 without 0050 fail at two link-down BMSR readings with frames received
neg, _ = run('without-0050', drv_0049, False)  # and without 0052
bad, _ = compare(before, neg)
assert any(b.startswith('streams, BMSR 0x7969, read again 0x7969 / poll:') for b in bad), bad
assert not any(b.startswith('BMSR 0x7969 (link low, AN complete)') for b in bad), bad
print('PASS dp83867: the driver without 0050 fails these checks at "streams, BMSR 0x7969, read again 0x7969"')

# 0048 alone fails at a single link-down BMSR reading
neg, _ = run('without-0049', drv_0048, False)
bad, _ = compare(before, neg)
assert any(b.startswith('BMSR 0x7969 (link low, AN complete) / poll:') for b in bad), bad
assert not any(b.startswith('BMCR 0xffff once') for b in bad), bad
print('PASS dp83867: the driver without 0049 fails these checks at "BMSR 0x7969 (link low, AN complete)"')


def without_mode_check(text, warning):
    """The driver with the PHYSTS check before the given warning taken out."""
    check = '} else if (dp83867_mode_changed(phydev, physts)) {'
    at = [m.start() for m in re.finditer(re.escape(check), text)]
    at = [i for i in at if text[i:i + 200].split('"')[1].startswith(warning)]
    assert len(at) == 1, (warning, at)
    return text[:at[0]] + '} else if (false) {' + text[at[0] + len(check):]


# 0048 without its PHYSTS check fails at the link back at another speed
neg, _ = run('without-mode-check', without_mode_check(drv, 'BMCR read'), False)
bad, _ = compare(before, neg)
assert any(b.startswith('back at 100, BMSR read between polls, BMCR 0xffff:') for b in bad), bad
print('PASS dp83867: 0048 without the PHYSTS check fails these checks at "back at 100, BMSR read between polls, '
      'BMCR 0xffff"')

# each part of 0048's PHYSTS check is needed: the duplex, and the resolved bit
for name, old, new, scenario in (
        ('without-duplex-check', 'duplex != dp83867->link_up_duplex', '((void)duplex, 0)',
         'back at 100 half duplex, BMSR read between polls, BMCR 0xffff'),
        ('without-resolved-check', '\t    !(physts & DP83867_PHYSTS_RESOLVED) ||\n', '',
         'BMCR 0xffff, PHYSTS unresolved with 100 Mb/s speed bits')):
    assert drv.count(old) == 1, old
    neg, _ = run(name, drv.replace(old, new), False)
    bad, _ = compare(before, neg)
    assert any(b.startswith(scenario) for b in bad), (name, bad)
    print(f'PASS dp83867: 0048 {name.replace("-", " ")} fails these checks at "{scenario}"')

# 0049 without its PHYSTS check fails at the link back at another speed by the poll
neg, _ = run('without-confirm-mode-check', without_mode_check(drv, 'BMSR read'), False)
bad, _ = compare(before, neg)
assert any(b.startswith('drop over by the poll, back at 100 Mb/s') for b in bad), bad
print('PASS dp83867: 0049 without the PHYSTS check fails these checks at "drop over by the poll, back at 100 Mb/s"')


def without(text, line, instead):
    """The driver with one line of 0050 replaced."""
    assert text.count(line) == 1, line
    return text.replace(line, instead)


# 0050 without each of its checks
back = 'streams, BMSR 0x7969, back at 100 in the wait, BMSR read meanwhile'
for name, line, instead, fails in (
        ('without-fresh-physts', '\t*physts = now;\n', '', back),
        ('without-veto-mode-check', '\t    dp83867_mode_changed(phydev, now))\n', '\t    false)\n', back),
        ('without-frame-count-check', '\tif (!frames || !(now & DP83867_PHYSTS_LINK) ||\n',
         '\tif (!(now & DP83867_PHYSTS_LINK) ||\n',
         'streams, link fails, PHYSTS read again 0xaf02 (as before the loss)'),
        ('without-physts-link-check', '\tif (!frames || !(now & DP83867_PHYSTS_LINK) ||\n', '\tif (!frames ||\n',
         'streams, BMSR 0x7969, PHYSTS read again 0xa802 (resolved, link down)')):
    neg, _ = run(name, without(drv, line, instead), False)
    bad, _ = compare(before, neg)
    assert any(b.startswith(fails) for b in bad), (name, bad)
    print(f'PASS dp83867: 0050 {name.replace("-", " ")} fails these checks at "{fails}"')

# a real loss whose second BMSR read is one bit early (link and AN complete bits set): PHYSTS takes it down
early = (
    'link fails, BMSR read again one bit early 0x7964',
    'link fails, BMSR read again one bit early 0x7924',
    'streams, link fails, BMSR read again one bit early 0x7964',
    'streams, link fails, BMSR read again one bit early 0x7924',
)
for name in early:
    polls = polls_of(fixed, name)
    assert (
        [(p['link'], p['downs'], p['carrier'], p['debounced'], p['vetoed']) for _, p in polls]
        == [(0, 1, 0, 0, 0), (0, 1, 0, 0, 0)]
    ), (name, polls)
    assert (polls[0][1]['wait'], polls[0][1]['r_bmsr']) == (250, 2), (name, polls)
print(
    'PASS dp83867: a real loss whose second BMSR read is one bit early '
    '(0x7964, 0x7924: link up, AN complete) goes down at the poll that first reads it: '
    'the PHYSTS read after the wait shows no link'
)
guard = '\t} else if (!(physts & DP83867_PHYSTS_LINK)) {\n'
neg, _ = run('without-confirm-link-check', without(drv, guard, '\t} else if (false) {\n'), False)
bad, _ = compare(before, neg)
assert all(any(b.startswith(name) for b in bad) for name in early), bad
print(
    'PASS dp83867: 0050 without the PHYSTS link check fails these checks '
    'at the four one-bit-early scenarios'
)

# the MDIO check (0052): one PHYIDR2 read per polled poll, each wrong read counted once by its kind
for (mode, scenario), (tag, polls) in fixed.items():
    for step, p in polls:
        if p['polling'] == '1' and p['err'] == '0' and tag != 'reset':
            assert p['r_physid2'] == '1', (scenario, step, p)
kinds = {'MDIO check: PHYIDR2 one bit late from bit 15': 'late', 'MDIO check: PHYIDR2 one bit late from bit 7': 'late',
         'MDIO check: PHYIDR2 one bit early': 'early', 'MDIO check: PHYIDR2 no answer': 'no_answer',
         'MDIO check: PHYIDR2 other': 'other', 'MDIO check: PHYIDR2 -EIO': None}
for scenario, kind in kinds.items():
    last = polls_of(fixed, scenario)[-1][1]
    counts = {k: last[k] for k in ('late', 'early', 'no_answer', 'other')}
    assert counts == {k: int(k == kind) for k in counts}, (scenario, counts)
    # the poll that brings the link up, then two: one read each, but the one that fails
    assert last['checks'] == (2 if kind is None else 3) and last['read_ns_min'] == 25000, (scenario, last)
for (mode, scenario), (tag, polls) in fixed.items():
    if scenario not in kinds and tag != 'reset':
        last = polls[-1][1]
        assert all(last[k] == '0' for k in ('late', 'early', 'no_answer', 'other')), (scenario, last)
for want in ('MDIO check: PHYIDR2 read 0x4463 in 25000 ns, expected 0xa231: one bit late: one MDC edge more at the PHY',
             'MDIO check: PHYIDR2 read 0xa263 in 25000 ns, expected 0xa231: one bit late: one MDC edge more at the PHY',
             'MDIO check: PHYIDR2 read 0x5118 in 25000 ns, expected 0xa231: one bit early',
             'MDIO check: PHYIDR2 read 0xffff in 25000 ns, expected 0xa231: no answer',
             'MDIO check: PHYIDR2 read 0x1234 in 25000 ns, expected 0xa231: other'):
    assert want in fixed_log, want
print('PASS dp83867: the MDIO check reads PHYIDR2 once per polled poll, counts a wrong read once by its kind (one bit '
      'late or early, no answer, other), not an error, logs it, and changes no link outcome')

# the wedge reset (0053): 3 polls with no answer to PHYSTS and PHYIDR2 and the link down, 2 s at least, then the reset
# line; never on a single 0xffff read, never without a reset line; at least 30 s apart, doubling to 480 s while the
# PHY stays silent. The set-up (phy_init_hw, phy_config_aneg, the restart) is a stub here: the test shows when it is
# called and what it reads back, not what it writes.
def track(name, runs=fixed):
    return [(p['pulses'], p['inits'], p['resets'], p['link'], p['downs'], p['ups']) for _, p in polls_of(runs, name)]


def at(name, key, runs=fixed):
    """The polls (1, 2, ...) at which the given count rises."""
    polls = polls_of(runs, name)
    return [n + 1 for n, (_, p) in enumerate(polls) if p[key] > (polls[n - 1][1][key] if n else 0)]


def logs_in(name):
    polls = polls_of(fixed, name)
    return polls[-1][1]['logs']


resets = [sc for (m, sc), (tag, _) in fixed.items() if m == 'faults' and tag == 'reset']
for name in resets:
    for n, (_, p) in enumerate(polls_of(fixed, name)):
        assert not (p['carrier'] == 1 and p['configured'] == 0), (name, n + 1, p)
print(f'PASS dp83867: in all {len(resets)} wedge scenarios the MAC never has the link up while the PHY is not set up')

t = track('wedge, over at the reset')
assert t == [(0, 0, 0, 0, 1, 0), (0, 0, 0, 0, 1, 0), (1, 1, 1, 0, 1, 0), (1, 1, 1, 0, 1, 0), (1, 1, 1, 0, 1, 0),
             (1, 1, 1, 1, 1, 1), (1, 1, 1, 1, 1, 1), (1, 1, 1, 1, 1, 1)], t
last = polls_of(fixed, 'wedge, over at the reset')[-1][1]
assert last['restarts'] == 1 and last['carrier'] == 1 and last['no_answer'] == 3 and last['logs'] == 3, last
print('PASS dp83867: a PHY silent on MDIO goes down at the first poll, is reset at the third and set up again '
      '(phy_init_hw, the advertisement, autonegotiation restarted, read back), and the link is up 3 polls later; '
      '3 log lines: the link down, the first silent read, the reset')
assert at('wedge, over 2 polls after the reset', 'pulses') == [3]
assert at('wedge, over 2 polls after the reset', 'inits') == [5]
assert at('wedge, over 2 polls after the reset', 'ups') == [8]
print('PASS dp83867: a PHY still silent right after the pulse is set up at the first poll it answers (poll 5)')
name = 'wedge, the PHY back 5 polls after the pulse, linked on its reset values, PHYIDR2 misread once'
assert at(name, 'pulses') == [3] and at(name, 'inits') == [9] and at(name, 'ups') == [12], \
    (at(name, 'inits'), at(name, 'ups'))
assert all(p['link'] == 0 for _, p in polls_of(fixed, name)[:11]), polls_of(fixed, name)
print('PASS dp83867: a PHY that links on its reset values before it is set up is held down, also at a poll whose '
      'PHYIDR2 is misread; set up at the next, up 3 polls later')
name = 'wedge, a PHY revision with PHYIDR2 0xa232'
assert at(name, 'inits') == [3] and at(name, 'ups') == [6], (at(name, 'inits'), at(name, 'ups'))
assert logs_in(name) == 3, logs_in(name)
print('PASS dp83867: PHYIDR2 is matched as the driver matches the PHY (revision bits left out), by the reset '
      'and by the MDIO check')
name = 'wedge, the PHY answers one read after the pulse, then is silent 2 polls'
assert at(name, 'setups') == [3, 5] and at(name, 'pulses') == [3], (at(name, 'setups'), at(name, 'pulses'))
assert polls_of(fixed, name)[-1][1]['configured'] == 1 and at(name, 'ups') == [8], at(name, 'ups')
assert 'MDIO: PHY set up after its reset: error -5, again at a later poll' in fixed_log
print('PASS dp83867: a set-up made while the PHY fell silent again does not read back, is logged, and is made again '
      'at the first poll it answers')
assert at('wedge, the set-up after the reset fails once', 'pulses') == [3]
assert at('wedge, the set-up after the reset fails once', 'inits') == [4]
name = 'wedge, the set-up after the reset never takes'
assert at(name, 'setups') == [3, 4, 5, 35, 65, 95, 125, 155, 185], at(name, 'setups')
assert all(p['link'] == 0 for _, p in polls_of(fixed, name)) and logs_in(name) == 13, logs_in(name)
print('PASS dp83867: a set-up that fails is made again at the next 2 polls, then every 30 s, the link held down, '
      'one line each')
assert at('wedge that a reset does not end', 'pulses') == [3, 33, 93, 213, 453, 933], \
    at('wedge that a reset does not end', 'pulses')
assert polls_of(fixed, 'wedge that a reset does not end')[-1][1]['inits'] == 0
assert all(p['link'] == 0 for _, p in polls_of(fixed, 'wedge that a reset does not end'))
assert logs_in('wedge that a reset does not end') == 8
print('PASS dp83867: a PHY a reset does not bring back is reset 30, 60, 120, 240, 480 s apart (6 times in 1000 '
      'polls), never set up while silent, its link down; 8 log lines (the link down, the first silent read, one per '
      'reset)')
day = polls_of(fixed, 'dead PHY, one day')[-1][1]
assert (day['resets'], day['no_answer'], day['logs'], day['inits'], day['link']) == (184, 86400, 186, 0, 0), day
sk = polls_of(fixed, 'dead PHY, no reset line (SK), one hour')[-1][1]
assert (sk['resets'], sk['pulses'], sk['no_answer'], sk['logs']) == (0, 0, 3600, 2), sk
again = polls_of(fixed, 'PHY silent again 5 polls after each set-up, one hour')[-1][1]
assert 115 <= again['resets'] <= 120 and again['logs'] <= 3 * again['resets'] + 2, again
print(f'PASS dp83867: a dead PHY logs 186 lines a day (the link down, the first silent read, 184 resets), 2 in an '
      f'hour without a reset line; a PHY silent again after each set-up is reset {again["resets"]} times an hour, '
      f'{again["logs"]} lines')
assert at('wedge, over at the reset, again 10 polls later', 'pulses') == [3, 33], \
    at('wedge, over at the reset, again 10 polls later', 'pulses')
assert at('wedge, over at the reset, again 100 polls later', 'pulses') == [3, 103], \
    at('wedge, over at the reset, again 100 polls later', 'pulses')
print('PASS dp83867: a second wedge is reset no sooner than 30 s after the first reset, and at its third poll '
      'when that is later')
assert at('wedge, three polls inside one second (ethtool -r)', 'pulses') == [5], \
    at('wedge, three polls inside one second (ethtool -r)', 'pulses')
print('PASS dp83867: three silent polls inside one second do not reset: the reset waits until 2 s after the first')
for name in ('wedge, no reset line (SK)', 'wedge over by itself after 2 polls',
             'PHYIDR2 0xffff at 5 polls running, PHYSTS answering', 'PHYSTS and PHYIDR2 0xffff at 2 polls running',
             'PHYSTS and PHYIDR2 0xffff at 3 polls running, BMCR and BMSR answering, link up'):
    assert all(p['pulses'] == 0 and p['resets'] == 0 and p['setups'] == 0 for _, p in polls_of(fixed, name)), name
assert all(p['link'] == 0 for _, p in polls_of(fixed, 'wedge, no reset line (SK)'))
assert polls_of(fixed, 'wedge over by itself after 2 polls')[-1][1]['link'] == 1
assert all(p['link'] == 1 for _, p in polls_of(fixed, 'PHYSTS and PHYIDR2 0xffff at 3 polls running, BMCR and BMSR '
                                                   'answering, link up'))
print('PASS dp83867: no reset without a reset line (the SK), for a wedge over by itself within 2 polls, for PHYIDR2 '
      'alone, for 2 silent polls, or with the link up')
for (mode, scenario), (tag, polls) in before.items():
    assert all(p['pulses'] == '0' for _, p in polls), scenario
for want in ('MDIO: no answer for 2000 ms (3 polls): PHY reset through its reset line (1 in all), the next no '
             'sooner than 30 s later',
             'MDIO: no answer for 32000 ms (33 polls): PHY reset through its reset line (2 in all), the next no '
             'sooner than 60 s later',
             'MDIO: answers again after 4000 ms of silence'):
    assert want in fixed_log, want
print('PASS dp83867: each reset logged once, with how long the PHY was silent, and the end of a silent run once')

# a reset after one silent poll would reset a wedge over by itself within 2 polls
neg, _ = run('wedge-after-1-poll', drv.replace('#define DP83867_WEDGE_POLLS\t\t3', '#define DP83867_WEDGE_POLLS\t\t1'),
             False)
assert any(p['pulses'] != '0' for _, p in neg[('faults', 'wedge over by itself after 2 polls')][1])
print('PASS dp83867: with a reset after one silent poll, "wedge over by itself after 2 polls" resets: the check '
      'above would catch it')
# without the hold, a PHY linked on its reset values reaches the MAC
hold = '\t\t/* this poll\'s link was read from a PHY not set up again */\n\t\tphydev->link = 0;\n'
assert drv.count(hold) == 1
neg, _ = run('wedge-no-hold', drv.replace(hold, ''), False)
bad = [p for _, p in neg[('faults', 'wedge, the PHY back 5 polls after the pulse, linked on its reset values, PHYIDR2 '
                         'misread once')][1] if p['carrier'] == '1' and p['configured'] == '0']
assert bad, 'the link held down while the set-up is pending is not tested'
print('PASS dp83867: without the link held down while the set-up is pending, the MAC gets the link from a PHY not '
      'set up: the check above would catch it')
