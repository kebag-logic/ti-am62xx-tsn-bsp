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
- 0055, with kebag-logic,int-poll-gpios (the cap) and dp83867.int_poll 1 at boot: the PHY's INT/PWDN pin, armed
  and tested in config_init. With the link up, polls are 250 ms apart and read the pin first; a poll reads the PHY
  only with the pin asserted, or when the next full poll is due: 10 s after one that confirmed the link at the
  MAC's mode, at once after any other. With the link down, or the pin not armed, every poll is full and a second
  apart. Without the pin (modes "faults" and "clean") and with int_poll 0 at boot (mode "pin off"), every poll is
  the one of the driver without 0055. With the pin (mode "pin": the scenarios above and the M ones; mode "no pin":
  the M ones for comparison), each case of the rescope note (M2 to M38) is checked against its pass line: at every
  poll that reads nothing over MDIO the link, speed and duplex are the wire's, and a poll reads nothing exactly when
  the skip condition holds (I1); 0055 writes only its five MICR and CFG3 constants and never BMCR (M33); a real loss
  is reported within a tick and 0050's wait; a MAC mode the PHY left is found by two PHYSTS samples that agree (M30,
  M36, M37); a failed arm's clean-up is read back, and what it could not confirm is named (M12, M13, M38); the
  driver's probe takes the pin in one combination only (P1). Each of the mutants X1 to X25 fails its named case.
- 0056, at a poll that brings a polled link up: a PHYSTS value counts if it shows the link up and resolved at
  phylib's mode or at the mode of the value read just before it; this poll's, else up to two more reads. If none
  counts, the link is held down for the poll; after two such polls running, two of a poll's values showing the
  link at one valid mode, bit 11 clear allowed, take it up at that mode. In the scenarios tagged "link-up", where
  4.0.4 leaves the MAC off the wire's link or mode (a link up between the PHYSTS and BMCR reads, a missed BMSR
  read with the link down, PHYSTS 0xffff), the patched driver differs from 4.0.4 only to reach the wire's; M1
  holds for every other scenario. M37 shows the race, misread and stale PHYSTS values, a downshift, parallel
  detection, a PHYSTS never resolved and a forced link, with and without the pin, and fails on the driver without
  0056, as do the mutants X26, X27, X33 to X37, X49 to X52 and X61 to X63.
- 0057: dp83867.int_poll writable at run time. The first poll after a write sets the pin up as the switch is: 0
  masks and releases it (MICR 0, INT_OE kept: never the power-down input), every poll full and a second apart; 1
  arms it again (M39, with the line held low too); a write of the same value sets it up again (a retry); a write
  landing at any load of the switch by a poll arms the pin once (M39). Each loss is counted once at the poll that
  found it, by the line read before any MDIO access: asserted (flagged), deasserted (unflagged), or not read or
  failed (unsampled), checked at every poll (M40). A failed line read is no level: that poll is full, in the run.
  The driver without 0057 fails M39 and M40, as do X28 to X30, X38 to X41 and X53 to X60.
- 0058: the pin with a forced link too. Polls are skipped as with autonegotiation, a loss is read within a tick
  and without 0050's wait, and each full poll checks the MAC's mode while the link stays up (M41). At phylib's
  PHY_UP (ethtool -s) the line is read before the set-up: a loss it signalled is flagged at the set-up's poll, one
  the set-up causes is unsampled, as is one whose line read failed (M42). The driver without 0058 fails M41 and
  M42, as do X31, X32, X42 to X48 and X64 to X66.
- 0061: where genphy_read_lpa reads STAT1000 of a polled PHY, the first readable value decides (scenarios tagged
  "fault"). With the master/slave fault bit it stops the PHY, as phylib does, also if the next read is clear. An unread
  value is read once more, and the link is held down for the poll, with no speed, duplex or role shown; the next poll
  reads everything again. Normal successful polls are unchanged. A valid fault skips the diagnostic CTRL1000 read. An
  unreadable word adds one retry. A fault or error on retry propagates, otherwise the driver holds the link down.
  stat1000_table.py gives the driver's function every value at both reads, and compares it with genphy_read_lpa.
- 0063: a fault bit without the partner's offer of 1000 Mb/s, bits 11 and 10, is no fault but a word read one bit late.
  Late words that have an offer bit still stop the PHY, the known limits: 0xf801, and register 5 of a partner that
  offers PAUSE and no 100 Mb/s, as 0x8803 or 0x9803.
- 0064, the training at probe, has its own test: test-boot-training.py.

Fixtures are retained in WORKDIR.
"""
from pathlib import Path
import difflib
import os
import re
import shutil
import subprocess
import sys

import stat1000_table

sys.stdout.reconfigure(line_buffering=True)

kernel = Path(sys.argv[1]).resolve()
work = Path(sys.argv[2]).resolve()
work.mkdir(parents=True, exist_ok=True)
here = Path(__file__).resolve().parent
bsp = here.parents[1]
patches = [sorted((bsp / 'res/tdm8-pb2/ethcap-patches').glob(f'{n}-*.patch'))
           for n in ('0048', '0049', '0050', '0052', '0053', '0055', '0056', '0057', '0058', '0059', '0061', '0063', '0064')]
assert all(len(p) == 1 for p in patches), \
    f'one 0048, 0049, 0050, 0052, 0053, 0055, 0056, 0057, 0058, 0059, 0061, 0063 and 0064 patch expected, found {patches}'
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
assert 'dp83867_int_poll_read_status' in drv, 'the tree has no 0055'
before_dir = work / 'without-0048-0050'
shutil.rmtree(before_dir, ignore_errors=True)
(before_dir / 'drivers/net/phy').mkdir(parents=True)
shutil.copy(kernel / 'drivers/net/phy/dp83867.c', before_dir / 'drivers/net/phy/dp83867.c')
partial = []
for patch in reversed(patches):
    subprocess.run(['patch', '-s', '-R', '-p1', '-d', str(before_dir), '-i', str(patch)], check=True)
    partial.append((before_dir / 'drivers/net/phy/dp83867.c').read_text())
# 0059, the ID check before all this, has its own test: test-dp83867-id-check.py
drv_0063, drv_0061, drv_0059, _, drv_0057, drv_0056, drv_0055, drv_0053, drv_0052, drv_0050, drv_0049, drv_0048, drv_before = partial
GATE_AUTONEG = 'phydev->autoneg == AUTONEG_ENABLE'
assert 'dp83867_read_ctrl1000' in drv and 'dp83867_read_ctrl1000' not in drv_0063, 'the tree has no 0064'
OFFER = '!(stat & (LPA_1000FULL | LPA_1000HALF))'
assert OFFER in drv and OFFER not in drv_0061, 'the tree has no 0063'
assert 'dp83867_read_lpa' in drv and 'dp83867_read_lpa' not in drv_0059, 'the tree has no 0061'
assert GATE_AUTONEG not in body(drv, 'static bool dp83867_int_poll_gated(') and \
    GATE_AUTONEG in body(drv_0057, 'static bool dp83867_int_poll_gated('), 'the tree has no 0058'
assert 'dp83867_int_poll_setup' in drv_0057 and 'dp83867_int_poll_setup' not in drv_0056, 'the tree has no 0057'
assert 'dp83867_link_up_mode' in drv_0056 and 'dp83867_link_up_mode' not in drv_0055, 'the tree has no 0056'
assert 'dp83867_int_poll_read_status' in drv_0055 and 'dp83867_int_poll_read_status' not in drv_0053
assert 'dp83867_mdio_wedge' in drv_0053 and 'dp83867_mdio_wedge' not in drv_0052, 'the tree has no 0053'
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
    body(drv_0059, 'static int dp83867_genphy_read_status(struct phy_device *phydev, int physts)\n{'))
assert removed == ['int genphy_read_status(struct phy_device *phydev)', '\terr = genphy_update_link(phydev);'], removed
assert added == ['static int dp83867_genphy_read_status(struct phy_device *phydev, int physts)',
                 '\terr = dp83867_update_link(phydev, physts);'], added
(work / 'read_status.diff').write_text('\n'.join(diff) + '\n')
head = 'static int dp83867_read_status(struct phy_device *phydev)\n{'
removed, added, diff = changes(body(drv_before, head), body(drv_0055, head))
assert removed == ['\tint ret;', '\tret = genphy_read_status(phydev);'], removed
assert added == ['\tstruct dp83867_private *dp83867 = phydev->priv;', '\tint ret, id;',
                 '\tdp83867->physts = status;', '\tret = phy_polling_mode(phydev) ?',
                 '\t      dp83867_genphy_read_status(phydev, status) :', '\t      genphy_read_status(phydev);',
                 '\t/* phy_check_link_status gives the MAC this mode with the link up */',
                 '\tif (phydev->link && phydev->state != PHY_RUNNING) {',
                 '\t\tdp83867->link_up_speed = phydev->speed;', '\t\tdp83867->link_up_duplex = phydev->duplex;',
                 '\t}', '', '\tif (phy_polling_mode(phydev)) {', '\t\tid = dp83867_mdio_check(phydev);',
                 '\t\tdp83867_mdio_wedge(phydev, status, id);', '\t}', ''], added
print('PASS dp83867: dp83867_update_link and dp83867_genphy_read_status are phylib\'s but for the BMCR and BMSR '
      'lines and PHYSTS; read_status is the one without the patches but for the call, the speed kept at a link up, '
      'the MDIO check with the wedge reset, and the PHYSTS value kept for 0055')

# 0056: read_status checks a link coming up; 0048's and 0050's PHYSTS checks take 0055's decoder
removed, added, diff = changes(body(drv_0055, head), body(drv_0056, head))
assert removed == ['\tint ret, id;'], removed
assert added == ['\tint ret, id, old_link = phydev->link;', '',
                 '\t/* phylib also gives the MAC the mode at PHY_UP with the link kept up',
                 '\t * (phy_check_link_status): not checked here, only by the INT pin\'s mode',
                 '\t * check (0055)', '\t */',
                 '\tif (!phydev->link) {', '\t\tdp83867->link_up_holds = 0;',
                 '\t} else if (phy_polling_mode(phydev) && !old_link) {',
                 '\t\tstatus = dp83867_link_up_mode(phydev, status);', '\t\tdp83867->physts = status;', '\t}'], added
(work / 'read_status-0056.diff').write_text('\n'.join(diff) + '\n')
removed, added, _ = changes(body(drv_0055, 'static bool dp83867_mode_changed('),
                            body(drv_0056, 'static bool dp83867_mode_changed('))
assert added == ['\treturn dp83867_physts_up(physts, &speed, &duplex) &&',
                 '\t       (speed != dp83867->link_up_speed ||', '\t\tduplex != dp83867->link_up_duplex);'], added
removed, added, _ = changes(body(drv_0055, 'static bool dp83867_rx_veto('),
                            body(drv_0056, 'static bool dp83867_rx_veto('))
assert added == ['\tint now, speed, duplex;', '\tif (!frames || !dp83867_physts_up(now, &speed, &duplex) ||',
                 '\t    speed != dp83867->link_up_speed ||', '\t    duplex != dp83867->link_up_duplex)'], added
assert body(drv_0056, 'static bool dp83867_physts_up(') == body(drv_0055, 'static bool dp83867_physts_up(')
print('PASS dp83867: 0056 adds to read_status only the check of a polled link coming up (dp83867_link_up_mode); '
      '0048\'s and 0050\'s PHYSTS checks use 0055\'s decoder, moved before them unchanged')

# 0061: genphy_read_lpa's place alone is taken, polled only; read_status shows no mode at a poll it held
head_genphy = 'static int dp83867_genphy_read_status('
removed, added, _ = changes(body(drv_0059, head_genphy), body(drv, head_genphy))
assert (removed, added) == (['\terr = genphy_read_lpa(phydev);', '\tif (err < 0)'],
                            ['\terr = dp83867_read_lpa(phydev);', '\tif (err)']), (removed, added)
removed, added, _ = changes(body(drv_0059, head), body(drv, head))
assert removed == ['\tif (ret)'] and [a for a in added if a] == [
    '\tif (ret < 0)', '\t/* held by dp83867_read_lpa: PHYSTS may show the link before this one */', '\tif (ret) {',
    '\t\tphydev->speed = SPEED_UNKNOWN;', '\t\tphydev->duplex = DUPLEX_UNKNOWN;', '\t}'], (removed, added)
print('PASS dp83867: 0061 takes the place of genphy_read_lpa for a polled PHY only, and read_status shows no mode at a held poll')

i = drv.index('static struct phy_driver dp83867_driver[] = {')
table = drv[i:drv.index('\n};\n', i)]
for op, fn in (('read_status', 'int_poll_read_status'), ('get_next_update_time', 'get_next_update_time'),
               ('get_sset_count', 'get_sset_count'), ('get_strings', 'get_strings'), ('get_stats', 'get_stats')):
    assert re.search(rf'\.{op}\s*=\s*dp83867_{fn},', table), f'dp83867_driver has no .{op} = dp83867_{fn}'
names = block(drv, 'static const char * const dp83867_stat_names[] = {')
stats = ['mdio_invalid_bmcr_seen', 'mdio_invalid_bmcr_repaired', 'link_down_debounced', 'link_down_vetoed_rx',
         'mdio_check_reads', 'mdio_check_bit_late', 'mdio_check_bit_early', 'mdio_check_no_answer', 'mdio_check_other',
         'mdio_read_ns_min', 'mdio_read_ns_max', 'mdio_wedge_resets', 'int_poll_state', 'int_polls_skipped',
         'int_polls_event', 'int_polls_safety', 'int_polls_unconfirmed', 'int_missed_changes', 'int_full_runs',
         'int_arm_failures', 'int_isr_invalid', 'int_mode_mismatch', 'link_up_physts_again', 'link_up_held',
         'link_up_unresolved',
         'int_link_down_flagged', 'int_link_down_unflagged', 'int_link_down_unsampled',
         'link_up_fault_unread']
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
own_heads = ('static bool dp83867_int_output_polled(', 'static int dp83867_int_output_set(',
             'static int dp83867_int_output_powerup(',
             'static int dp83867_ack_interrupt(', 'static int dp83867_config_intr(',
             'static int dp83867_bmcr_reread(', 'static bool dp83867_physts_up(', 'static bool dp83867_mode_changed(',
             'static int dp83867_bmcr_repaired(', 'static bool dp83867_mac_rx_frames(', 'static bool dp83867_rx_veto(',
             'static int dp83867_bmsr_confirm(', 'static int dp83867_update_link(',
             'static bool dp83867_stat1000_unread(', 'static int dp83867_read_lpa(',
             'static int dp83867_genphy_read_status(', 'static bool dp83867_id_answers(', 'static bool dp83867_bit_slip(',
             'static void dp83867_mdio_check(', 'static int dp83867_mdio_check(',
             'static void dp83867_wedge_setup(', 'static void dp83867_mdio_wedge(',
             'static bool dp83867_physts_linked(', 'static int dp83867_physts_agree(',
             'static int dp83867_link_up_mode(',
             'static int dp83867_config_aneg(',
             'static int dp83867_read_status(struct phy_device *phydev)\n{',
             'static bool dp83867_int_poll_gated(', 'static u64 dp83867_int_poll_state(',
             'static const char *dp83867_int_poll_release(', 'static int dp83867_int_poll_probe(',
             'static const char *dp83867_int_line_wrong(', 'static void dp83867_int_poll_arm(',
             'static int dp83867_int_poll_set(', 'static void dp83867_int_poll_setup(',
             'static enum dp83867_int_poll dp83867_int_poll_kind(',
             'static u64 dp83867_int_poll_faults(',
             'static bool dp83867_physts_again(', 'static int dp83867_int_poll_read_status(',
             'static unsigned int dp83867_get_next_update_time(', 'static void dp83867_get_stats(',
             'static int dp83867_resume(')
machine = [body(phy_c, 'static int phy_check_link_status(struct phy_device *phydev)\n{'),
           body(phy_c, 'static void phy_process_error(struct phy_device *phydev)\n{'),
           body(phy_c, 'static void phy_error_precise('),
           block(phy_c, 'enum phy_state_work {'),
           body(phy_c, 'static enum phy_state_work _phy_state_machine(struct phy_device *phydev)\n{')]
cc = os.environ.get('CC', 'cc')


def soft_reset_lines(text):
    """0055's lines in dp83867_phy_reset, after the soft reset, as a function the harness's phy_init_hw calls."""
    reset = body(text, 'static int dp83867_phy_reset(struct phy_device *phydev)\n{')
    i = reset.index('\tdp->int_armed = false;\n')
    lines = reset[i:reset.index('\n\n', i) + 1]
    return ('static void dp83867_soft_reset_int_poll(struct phy_device *phydev)\n{\n'
            '\tstruct dp83867_private *dp = phydev->priv;\n\n' + lines + '}\n')


def run(name, text, before):
    """The harness on a driver's source; its lines and its log."""
    vdir = work / name
    vdir.mkdir(exist_ok=True)
    shutil.copy(work / 'dp83867-mdio-states.inc', vdir)
    # each #define with its continuation lines (DP83867_PHYSTS_MDIX_MASK spans two)
    parts = re.findall(r'^#define (?:.*\\\n)*.*$', text[:text.index('\nstruct dp83867_private {')], re.M)
    parts += re.findall(r'^#define DP83867_(?:RX_VETO_MS|WEDGE_\w+|LINK_UP_HOLDS|STAT1000_RESERVED)\b.*$', text, re.M)
    parts += re.findall(r'^#define DP83867_INT_\w+(?:.*\\\n)*.*$', text, re.M)
    if 'enum dp83867_int_poll {' in text:
        parts.append(block(text, 'enum dp83867_int_poll {'))
        parts.append('#define HAVE_INT_POLL 1')
    if 'static void dp83867_int_poll_setup(' in text:
        parts.append('#define HAVE_INT_POLL_SETUP 1')
    if 'static bool dp83867_int_poll_gated(' in text and \
            GATE_AUTONEG not in body(text, 'static bool dp83867_int_poll_gated('):
        parts.append('#define HAVE_INT_POLL_FORCED 1')
    if 'static int dp83867_int_poll_set(' in text:
        parts.append('#define HAVE_INT_POLL_SET 1')
    if 'int_link_down_unsampled' in text:
        parts.append('#define HAVE_LOSS_UNSAMPLED 1')
    parts.append(block(text, 'struct dp83867_private {'))
    parts += common
    parts += [body(text, head) for head in own_heads if head in text]
    if 'enum dp83867_int_poll {' in text:
        parts.append(soft_reset_lines(text))
    if 'static void dp83867_get_stats(' in text:
        parts.append('#define HAVE_STATS 1')
    if 'static void dp83867_mdio_wedge(' in text:
        parts.append('#define HAVE_WEDGE 1')
    # phylib calls the driver's .read_status
    op = 'dp83867_int_poll_read_status' if 'static int dp83867_int_poll_read_status(' in text else 'dp83867_read_status'
    parts.append(f'#define phy_read_status(p) (status_calls++, {op}(p))')
    parts += machine
    (vdir / 'dp83867-mdio-extracted.inc').write_text('\n'.join(parts) + '\n')
    exe = vdir / 'dp83867-mdio-check'
    subprocess.run([cc, '-std=gnu11', '-Wall', '-Werror', '-Wno-unused-function', '-Wno-unused-macros',
                    *(['-DVARIANT_BEFORE'] if before else []), '-I', str(vdir), '-o', str(exe),
                    str(here / 'dp83867-mdio-check-harness.c')], check=True)
    r = subprocess.run([str(exe)], capture_output=True, text=True, check=True)
    (vdir / 'trace.txt').write_text(r.stdout)
    (vdir / 'log.txt').write_text(r.stderr)
    runs = {}
    run.probes[name] = []
    for line in r.stdout.splitlines():
        if line.startswith('P|'):
            run.probes[name].append(dict(f.split('=') for f in line.split('|')[1:]))
            continue
        _, _, mode, scenario, tag, step, *fields = line.split('|')
        runs.setdefault((mode, scenario), (tag, []))[1].append(
            (step, dict(f.split('=') for f in fields)))
    # the log of modes "faults" and "clean"; those of the modes with the pin follow a line "MODE|<mode>"
    logs = {'': []}
    at = ''
    for line in r.stderr.splitlines():
        if line.startswith('MODE|'):
            at = line[5:]
            logs[at] = []
        else:
            logs[at].append(line)
    run.logs[name] = logs
    run.texts[name] = text
    return runs, logs['']


run.logs = {}
run.probes = {}
run.texts = {}


def gates_forced(name):
    """The driver of a run gates polls with autonegotiation off too (0058)."""
    return GATE_AUTONEG not in body(run.texts[name], 'static bool dp83867_int_poll_gated(')


OUTCOME = ('link', 'downs', 'ups', 'carrier', 'mac', 'mac_duplex', 'speed', 'duplex', 'state', 'polling', 'err')
READS = ('r_physts', 'r_bmcr', 'r_bmsr', 'r_ctrl1000', 'r_stat1000', 'r_lpa', 'r_physid2')


def outcome(poll):
    return {k: poll[k] for k in OUTCOME}


def at_wire(poll):
    """After the poll the MAC has the wire's link, and with it up, the wire's speed and duplex."""
    return poll['carrier'] == poll['wire'] and (
        poll['carrier'] == '0' or (poll['mac'], poll['mac_duplex']) == (poll['wire_speed'], poll['wire_duplex']))


FIXED = {'repaired': 'repaired', 'debounced': 'debounced', 'vetoed': 'vetoed'}    # tag: its counter


def compare(before, fixed):
    """The scenarios where the patched driver is not as required; and one summary line per scenario."""
    bad, rows = [], []
    for (mode, scenario), (tag, polls) in fixed.items():
        if mode != 'faults' or tag in ('reset', 'fault'):       # each has its own check below
            continue
        ref = before[('clean' if tag in FIXED else 'faults', scenario)][1]
        rc2 = before[('faults', scenario)][1]
        if len(ref) != len(polls):
            bad.append(f'{scenario}: {len(polls)} polls, {len(ref)} without the patches')
            continue
        latch_read = False
        # "link-up" (0056): a poll may differ from 4.0.4's only once 4.0.4 has left the MAC off the wire's link or
        # mode, at that poll or before, and only to the wire's
        wrong_before = False
        for (step, got), (_, want) in zip(polls, ref):
            wrong_before = wrong_before or not at_wire(want)
            if outcome(got) != outcome(want) and not (tag == 'link-up' and wrong_before and at_wire(got)):
                bad.append(f'{scenario} / {step}: {outcome(got)}, want {outcome(want)}')
            # a BMSR read after a second BMCR read reads the latch, so the next poll may read it once, not twice; a
            # link-up poll reads PHYSTS up to three times (0056)
            extra = {k: int(got[k]) - int(want[k]) for k in READS if got[k] != want[k]}
            low = -1 if latch_read else 0
            high = {'r_physts': 2 if tag == 'link-up' else 1}
            if any(k not in ('r_bmcr', 'r_bmsr', 'r_physts', 'r_physid2') or
                   not (low if k == 'r_bmsr' else 0) <= v <= high.get(k, 1) for k, v in extra.items()):
                bad.append(f'{scenario} / {step}: reads {extra} beyond a second BMCR, BMSR or PHYSTS read, or a third '
                           'PHYSTS read at a link-up')
            latch_read = extra.get('r_bmsr') == 1
            for t, counter in FIXED.items():
                if tag != t and got[counter] != '0':
                    bad.append(f'{scenario} / {step}: counted as {counter}')
        if tag == 'link-up' and (not wrong_before or not at_wire(polls[-1][1]) or
                                 all(outcome(a) == outcome(b) for (_, a), (_, b) in zip(polls, ref))):
            bad.append(f'{scenario}: 4.0.4 at the wire\'s link and mode throughout, or the patches not at the end: '
                       'not a link-up case')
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
    return [(step, {k: v if k == 'log' else int(v) for k, v in poll.items()})
            for step, poll in runs[('faults', scenario)][1]]


before, before_log = run('before', drv_before, True)
fixed, fixed_log = run('patched', drv, False)
bad, rows = compare(before, fixed)
for row in rows:
    print(row)
if bad:
    sys.exit('\n'.join(bad) + '\nFAIL dp83867: the patched driver, as above')
n = sum(len(p) for (m, _), (t, p) in fixed.items() if m == 'faults' and t not in ('reset', 'fault'))
print(f'PASS dp83867: {len(rows)} scenarios, {n} polls: as without the patches at every poll, except the '
      + ', '.join(f'{sum(r.startswith(t) for r in rows)} {t}' for t in FIXED)
      + ' ones, which are as without the missed BMCR read or the link-down BMSR reading, and the '
      + f'{sum(r.startswith("link-up") for r in rows)} link-up ones (0056), where 4.0.4 leaves the MAC off the wire\'s '
      'link or mode and the patches differ only to reach it')
assert sorted(sc for (m, sc), (tag, _) in fixed.items() if m == 'faults' and tag == 'link-up') == [
    'back at 100, PHYSTS 0xffff', 'link down, first of the two BMSR reads missed',
    'link down, second of the two BMSR reads missed', 'link down, second of the two BMSR reads missed, PHYSTS 0xa802',
    'link trains at the BMCR read, BMCR valid']


# ---- STAT1000 with the fault bit (0061)
DROP = 'drop over by the poll, back at 100, STAT1000 #2 0xffff'
CABLE_OUT = 'cable out, BMSR #2 and STAT1000 #2 0xffff'
NOT_ANSWERED = {                                 # polls that the link is held down
    'link back, STAT1000 #2 0xffff': 1, 'link back at 1000, STAT1000 #2 0xffff': 1,
    'link back, STAT1000 #2 and #3 0xffff': 1, 'link back, STAT1000 #2 and #3 0xffff at 3 polls': 3,
    'link back, all three STAT1000 0xffff': 1, 'link back, STAT1000 #2 misread as 0xfffe': 1,
    'link back, STAT1000 #2 0xffff, #3 0xfffe': 1, DROP: 1, CABLE_OUT: 1,
    'link back, STAT1000 #2 0xf001 (0x7800 a bit late)': 1, 'link back, STAT1000 #2 0xffff, #3 0xf001': 1,
    'link back, STAT1000 #1 0xffff, #2 0xf001': 1,
    'link back, STAT1000 #2 0xf0ff (0x787f, 127 idle errors, a bit late)': 1,
    'link back, STAT1000 #2 0xf101 (0x7880, 128 idle errors, a bit late)': 1,
    'link back, STAT1000 #2 0x803f (register 13 a bit late)': 1, 'link back, STAT1000 #2 0x8003 (LPA a bit late)': 1,
    "link back, a fault without the partner's offer at 3 polls": 3}
STOPPED = {                                      # the error that stops the PHY
    'link back, STAT1000 #2 -EIO': -5, 'link back, STAT1000 #2 0xffff, #3 -EIO': -5,
    'link back, a real master/slave fault, cleared by its read': -67, 'link back, STAT1000 #1 0xffff, #2 a real fault': -67,
    'link back, a real fault with one idle error': -67, 'link back, a real fault, the partner offers 1000 half only': -67,
    'link back, STAT1000 #2 0xf801 (0x7c00 a bit late)': -67,       # the known limits
    'link back, STAT1000 #2 0x8803 (LPA with PAUSE a bit late)': -67,
    'link back, STAT1000 #2 0x9803 (LPA with both PAUSE bits a bit late)': -67,
    'link back, STAT1000 #2 0xffff, #3 a real fault': -67,
    'link back, STAT1000 #2 0xffff, with an interrupt': -67}
SPEED_UNKNOWN, DUPLEX_UNKNOWN, ROLE_UNKNOWN = '-1', '255', '1'


ANSWERED = 'link back, a real fault that the first STAT1000 read clears'      # and then comes up as any link


def held_reads(runs, name):
    """A held poll's reads beyond those of a poll where the link comes up and every read is answered."""
    held, plain = (runs[('faults', scenario)][1][1][1] for scenario in (name, ANSWERED))
    return {k: int(held[k]) - int(plain[k]) for k in (*READS, 'n_reads') if held[k] != plain[k]}


def fault_checks(runs):
    """0061's scenarios that are not as required."""
    bad = []
    for mode in ('faults', 'pin'):
        for name, held in NOT_ANSWERED.items():
            polls = [p for step, p in runs[(mode, name)][1] if step != 'link fails']
            for n, p in enumerate(polls):
                up = n >= held and name != CABLE_OUT
                want = {'carrier': str(int(up)), 'polling': '1', 'err': '0', 'fault_unread': str(min(n + 1, held))}
                if n < held:
                    want |= {'speed': SPEED_UNKNOWN, 'duplex': DUPLEX_UNKNOWN, 'role': ROLE_UNKNOWN, 'next_ms': '1000',
                             'r_stat1000': '3'}
                if {k: p[k] for k in want} != want or up and not at_wire(p):
                    bad.append(f'{mode}: {name}, poll {n + 1}')
        for name, err in STOPPED.items():
            if (mode, name) not in runs:
                continue                         # no pin with an interrupt
            polls = [p for step, p in runs[(mode, name)][1] if step != 'link fails']
            if any(p['carrier'] != '0' or p['fault_unread'] != '0' for p in polls) or polls[0]['err'] != str(err):
                bad.append(f'{mode}: {name}')
    # one STAT1000 read more, no LPA, and PHYSTS once
    for name in NOT_ANSWERED:
        if name.startswith('link back'):
            extra = held_reads(runs, name)
            if extra != {'r_stat1000': 1, 'r_lpa': -1}:
                bad.append(f'{name}: reads {extra}')
    return bad


assert {sc for (_, sc), (tag, _) in fixed.items() if tag == 'fault'} == {*NOT_ANSWERED, *STOPPED}
assert not fault_checks(fixed), fault_checks(fixed)
# without the patches each of them stops the PHY until the port is opened again, and one leaves the MAC its carrier
for name in (*NOT_ANSWERED, *STOPPED):
    last = polls_of(before, name)[-1][1]
    assert (last['carrier'], last['wire']) == (int(name == DROP), int(name != CABLE_OUT)), (name, last)
for name in NOT_ANSWERED:
    assert polls_of(before, name)[-1][1]['polling'] == 0, name
assert 'STAT1000 not read, then 0xffff: link held down for a poll' in fixed_log
stopped_log = polls_of(fixed, 'link back, a real master/slave fault, cleared by its read')[1][1]
assert stopped_log['errors'] == 1 and 'Master/Slave resolution failed, STAT1000 0xbc00' in stopped_log['log'], stopped_log
print(f'PASS dp83867: STAT1000 not answered or misread: held down for that poll, no mode or role shown, the next one reads '
      f'again, counted (link_up_fault_unread), {len(NOT_ANSWERED)} cases, with and without the pin; without 0061 the PHY '
      'stops. A real fault, also one that its read clears, a read error and an interrupt-driven PHY: as without it')
UNREAD = ('\treturn stat >= 0 && stat & LPA_1000MSFAIL &&\n\t       (stat & DP83867_STAT1000_RESERVED ||\n'
          '\t\t!(stat & (LPA_1000FULL | LPA_1000HALF)));\n')
AGAIN = '\t\theld = true;\n\t\tstat = phy_read(phydev, MII_STAT1000);\n'
UNREAD_FIRST = '\tif (dp83867_stat1000_unread(stat)) {\n'
FAILED = '\tif (stat & LPA_1000MSFAIL && !dp83867_stat1000_unread(stat)) {\n'
POLLED = '\t      dp83867_genphy_read_status(phydev, status) :\n\t      genphy_read_status(phydev);\n'
for number, (what, old, new, fails) in enumerate((
        ('no second read', AGAIN, '\t\theld = true;\n', '#3 a real fault'),
        ('0xffff taken for a fault', UNREAD, '\treturn false;\n', 'STAT1000 #2 0xffff'),
        ('the second value decides', UNREAD_FIRST, '\tif (stat >= 0 && stat & LPA_1000MSFAIL) {\n',
         'cleared by its read'),
        ('the reserved bits not looked at', UNREAD, '\treturn stat == 0xffff;\n', 'misread as 0xfffe'),
        ("the partner's offer not looked at", UNREAD, UNREAD.replace(OFFER, 'false'), '0xf001 (0x7800 a bit late)'),
        ('a fault, if the role read saw one too', UNREAD_FIRST,
         '\tif (stat >= 0 && phydev->master_slave_state == MASTER_SLAVE_STATE_ERR && stat & LPA_1000MSFAIL &&\n'
         '\t    !(stat & DP83867_STAT1000_RESERVED))\n\t\treturn -ENOLINK;\n' + UNREAD_FIRST, '#1 0xffff, #2 0xf001'),
        ('1000 half duplex not taken for an offer', UNREAD, UNREAD.replace(' | LPA_1000HALF', ''), '1000 half only'),
        ('a fault only as 0x8000', FAILED, '\tif (stat == LPA_1000MSFAIL) {\n', 'cleared by its read'),
        ('a fault only without idle errors', FAILED, FAILED.replace('stat & LPA_1000MSFAIL &&', '(stat & 0x80ff) == LPA_1000MSFAIL &&'),
         'one idle error'),
        ('a read error taken for a fault', '\tif (stat < 0)\n\t\treturn stat;\n\tif (stat & LPA', '\tif (stat & LPA', '-EIO'),
        ('the link not held down', '\t\tphydev->link = 0;\n\t\tphydev->autoneg_complete = 0;\n', '', 'STAT1000 #2 0xffff'),
        ('only as the link comes up', AGAIN, '\t\tif (!phydev->link)\n\t\t\treturn -ENOLINK;\n' + AGAIN, 'drop over by the poll'),
        ('not counted', 'link_up_fault_unread++;', 'link_up_fault_unread += 0;', 'STAT1000 #2 0xffff'),
        ('one read more', AGAIN, AGAIN + '\t\tphy_read(phydev, MII_BMSR);\n', 'reads'),
        ('the old mode shown', '\t\tphydev->speed = SPEED_UNKNOWN;\n\t\tphydev->duplex = DUPLEX_UNKNOWN;\n\t}\n\n\t/* phy_check', '\t}\n\n\t/* phy_check',
         'STAT1000 #2 0xffff'),
        ('the role shown', '\t\tphydev->master_slave_state = MASTER_SLAVE_STATE_UNKNOWN;\n', '', 'STAT1000 #2 0xffff'),
        ('with an interrupt too', POLLED, POLLED.replace(' genphy_read_status(phydev)', ' dp83867_genphy_read_status(phydev, status)'),
         'with an interrupt'))):
    assert drv.count(old) == 1, what
    neg, _ = run(f'0061-{number}', drv.replace(old, new), False)
    assert any(fails in b for b in fault_checks(neg)), (what, fault_checks(neg))
    print(f'PASS dp83867: 0061, {what}, fails "{fails}"')


# ---- every STAT1000 value at both reads (0061), and the partner's modes as genphy_read_lpa takes them
def table(name, text):
    """The first value for which the driver's dp83867_read_lpa is not right, or ''."""
    parts = ['struct dp83867_private { u64 link_up_fault_unread; };',
             re.search(r'^#define DP83867_STAT1000_RESERVED.*$', text, re.M)[0],
             'static ' + body(phy_device, 'int genphy_read_lpa(struct phy_device *phydev)\n{'),
             body(text, 'static bool dp83867_stat1000_unread('), body(text, 'static int dp83867_read_lpa(')]
    return stat1000_table.check(work, name, '\n'.join(parts), 'dp83867_read_lpa', 'struct dp83867_private',
                                'link_up_fault_unread')


assert not table('driver', drv), table('driver', drv)
print('PASS dp83867: 0061, each of the 65536 values at the first and at the second read, with each kind of value at the '
      'other: the verdict, the reads, the hold and the modes are right; where phylib is to decide, as genphy_read_lpa')
SECOND = '\t\theld = true;\n\t\tstat = phy_read(phydev, MII_STAT1000);\n'
CONVERTED = 'mod_linkmode_lpa_t(phydev->lp_advertising, '
for number, (what, old, new) in enumerate((
        ('only reserved bit 8 looked at', 'GENMASK(9, 8)', 'GENMASK(8, 8)'),
        ('only reserved bit 9 looked at', 'GENMASK(9, 8)', 'GENMASK(9, 9)'),
        ('only the offer of 1000 full looked at', OFFER, '!(stat & LPA_1000FULL)'),
        ('only the offer of 1000 half looked at', OFFER, '!(stat & LPA_1000HALF)'),
        ('a fault with idle errors on the second read missed', SECOND,
         SECOND + '\t\tif (stat >= 0 && stat & 0xff)\n\t\t\tstat = 0xffff;\n'),
        ("the partner's LPA lost", f'mii_lpa_{CONVERTED}lpa)', f'mii_lpa_{CONVERTED}0)'),
        ("the partner's STAT1000 lost", f'mii_stat1000_{CONVERTED}stat)', f'mii_stat1000_{CONVERTED}0)'),
        ("the partner's old modes kept in a hold", '\t\tgenphy_read_lpa(phydev);\t/*', '\t\t/*'),
        ('STAT1000 read of a PHY without gigabit', ' ||\n\t    !phydev->is_gigabit_capable', ''))):
    assert drv.count(old) == 1, what
    wrong = table(f'wrong-{number}', drv.replace(old, new))
    assert wrong, what
    print(f'PASS dp83867: 0061, {what}, fails the table: {wrong.splitlines()[0]}')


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
        ('without-resolved-check', '\t    !(physts & DP83867_PHYSTS_LINK) ||\n\t    !(physts & DP83867_PHYSTS_RESOLVED))\n',
         '\t    !(physts & DP83867_PHYSTS_LINK))\n', 'BMCR 0xffff, PHYSTS unresolved with 100 Mb/s speed bits')):
    # the duplex in 0048's function, the resolved bit in the decoder it shares with 0050, 0055 and 0056
    fn = body(drv, 'static bool dp83867_mode_changed(' if name == 'without-duplex-check' else
              'static bool dp83867_physts_up(')
    assert fn.count(old) == 1 and drv.count(fn) == 1, old
    neg, _ = run(name, drv.replace(fn, fn.replace(old, new)), False)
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
        ('without-veto-mode-check', '\t    speed != dp83867->link_up_speed ||\n\t    duplex != dp83867->link_up_duplex)\n',
         '\t    false)\n', back),
        ('without-frame-count-check', '\tif (!frames || !dp83867_physts_up(now, &speed, &duplex) ||\n',
         '\tif (!dp83867_physts_up(now, &speed, &duplex) ||\n',
         'streams, link fails, PHYSTS read again 0xaf02 (as before the loss)'),
        ('without-physts-link-check', '\tif (!frames || !dp83867_physts_up(now, &speed, &duplex) ||\n',
         '\tif (!frames || !dp83867_physts_up(now | DP83867_PHYSTS_LINK, &speed, &duplex) ||\n',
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
    if mode not in ('faults', 'clean'):
        continue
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
    if mode in ('faults', 'clean') and scenario not in kinds and tag != 'reset':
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


# ---- 0055: the INT/PWDN pin (kebag-logic,int-poll-gpios) --------------------------------------------------------
def trace(name, modes):
    """The raw lines of a harness run, in the given modes."""
    return [line for line in (work / name / 'trace.txt').read_text().splitlines() if line.split('|')[2] in modes]


# the harness's phy_init_hw stands for config_init's CFG3 lines; it takes the soft reset's lines from the driver
assert ('\t} else if (dp83867->int_gpio) {\n\t\tdp83867_int_poll_setup(phydev, atomic_read(&dp83867_int_poll));\n'
        '\t} else {\n'
        '\t\tval = phy_read(phydev, DP83867_CFG3);\n') in body(drv, 'static int dp83867_config_init('), \
    'config_init does not set the pin up as the harness does'
assert soft_reset_lines(drv).count('\n') == 9, soft_reset_lines(drv)
print('PASS dp83867: the harness sets the pin up where config_init does; the soft reset\'s lines of 0055 are the '
      'driver\'s: ' + ' '.join(soft_reset_lines(drv).split('\n')[4:8]).replace('\t', ''))

# RS-ID3, RS-A1, RS-A2 by inspection: the pin taken and armed in one place each; 0048 to 0053's functions
# unchanged; 0055 writes only constants, and has no BMCR access. 0057: the switch writable (0644), a bool as
# before (a bare dp83867.int_poll sets it), read where the pin is set up (config_init, and the first poll after a
# write); its off state is 0055's release, nothing else
assert re.search(r'^module_param_cb\(int_poll, &dp83867_int_poll_ops, NULL, 0644\);\n'
                 r'__MODULE_PARM_TYPE\(int_poll, "bool"\);$', drv, re.M), \
    'int_poll is not a 0644 bool through dp83867_int_poll_ops'
assert '\t.flags = KERNEL_PARAM_OPS_FL_NOARG,\n' in drv[drv.index('dp83867_int_poll_ops = {'):], \
    'a bare dp83867.int_poll does not set it'
assert drv.count('dp83867->int_gpio = ') == 1 and drv.count('dp83867_int_poll_arm(phydev);') == 1
assert drv.count('dp83867_int_poll_setup(phydev, ') == 2
# the value and its count of writes one word: the setter changes both at once; probe, config_init and each poll
# read it once (M39's landing rows test a write at each load)
assert drv.count('atomic_try_cmpxchg(&dp83867_int_poll, ') == 1 and \
    'atomic_try_cmpxchg(&dp83867_int_poll, ' in body(drv, 'static int dp83867_int_poll_set(')
assert body(drv, 'static int dp83867_int_poll_read_status(').count('atomic_read(&dp83867_int_poll)') == 1
assert 'dp83867_int_poll' not in body(drv, 'static void dp83867_int_poll_setup(').replace(
    'dp83867_int_poll_setup(', '').replace('dp83867_int_poll_arm(', '').replace('dp83867_int_poll_release(', '')
added_0057 = [line[1:] for line in patches[7].read_text().splitlines() if line.startswith('+') and not
              line.startswith('+++')]
code_0057 = [line for line in added_0057 if not line.lstrip().startswith(('/*', '*', '//'))]
for name in ('phy_write(', 'phy_modify', 'phy_set_bits', 'phy_clear_bits', 'dp83867_int_output_set(', 'MII_BMCR'):
    assert not any(name in line for line in code_0057), f'0057 uses {name}'
setup = body(drv, 'static void dp83867_int_poll_setup(')
assert 'dp83867_int_poll_arm(phydev);' in setup and 'held = dp83867_int_poll_release(phydev);' in setup
for head in ('static int dp83867_update_link(', 'static int dp83867_genphy_read_status(', 'static int dp83867_bmcr_reread(',
             'static bool dp83867_mode_changed(', 'static int dp83867_bmcr_repaired(', 'static bool dp83867_rx_veto(',
             'static int dp83867_bmsr_confirm(', 'static int dp83867_mdio_check(', 'static void dp83867_wedge_setup(',
             'static void dp83867_mdio_wedge(', 'static int dp83867_int_output_set(',
             'static int dp83867_int_output_powerup('):
    assert body(drv_0055, head) == body(drv_0053, head), f'0055 changes {head}'
added = [line[1:] for line in patches[5].read_text().splitlines() if line.startswith('+') and not line.startswith('+++')]
code = [line for line in added if not line.lstrip().startswith(('/*', '*', '//'))]
for name in ('phy_modify', 'phy_set_bits', 'phy_clear_bits', 'dp83867_int_output_powerup', 'MII_BMCR'):
    assert not any(name in line for line in code), f'0055 uses {name}'
writes = [line.strip() for line in code if 'phy_write(' in line or 'dp83867_int_output_set(' in line]
assert all(re.search(r'(MII_DP83867_MICR, (0|DP83867_INT_POLL_MICR)\)|DP83867_INT_POLL_CFG3( \|)?|'
                     r'DP83867_CFG3_FORCE_INTERRUPT\)\)|DP83867_CFG3_INT_OE\);)', w) for w in writes), writes
arm = body(drv, 'static void dp83867_int_poll_arm(')
assert arm.index('phy_write(phydev, MII_DP83867_MICR, 0)') < arm.index('dp83867_int_output_set(') < \
    arm.index('dp83867_int_line_wrong('), 'A1 (MICR 0) is not the arm\'s first write'
print('PASS dp83867: int_poll is 0644 (0057), read at probe and where the pin is set up; the pin taken in one '
      'place and armed in one (dp83867_int_poll_setup, from config_init and the first poll after a write); 0057 '
      'writes nothing itself, its off state is 0055\'s release; '
      '0048 to 0053\'s functions as without 0055; the arm writes MICR 0 first (A1: the model cannot tell, a '
      'reset has cleared MICR already); 0055 writes MICR and CFG3 constants only, and has no BMCR access '
      f'({len(writes)} write lines)')

# M1: no pin (the SK, or the cap without the property): every line of every scenario as with 4.0.4's driver, but
# those of the link-up scenarios, 0056's, checked against the wire above, and of the fault scenarios, 0061's
LINK_UP = {sc for (m, sc), (tag, _) in fixed.items() if tag in ('link-up', 'fault')}


def m1_lines(name):
    return [line for line in trace(name, {'faults', 'clean'}) if line.split('|')[3] not in LINK_UP]


run('without-0055', drv_0053, False)
assert m1_lines('without-0055') == m1_lines('patched')
n, n_up = len(m1_lines('patched')), len(trace('patched', {'faults', 'clean'})) - len(m1_lines('patched'))
print(f'PASS dp83867: M1 without the pin, all {n} polls of modes faults and clean are those of the driver without '
      f'0055, 0056 and 0061, reads, writes, statistics and the time of each poll included, but the {n_up} of the '
      f'{len(LINK_UP)} link-up and fault scenarios (0056, 0061)')

STATES = re.findall(r'^\s*(PHY_\w+)', block(phy_h, 'enum phy_state {'), re.M)
RUNNING = STATES.index('PHY_RUNNING')
CASES = []


def case(fn):
    """A check of pin_checks, named by its docstring's first word (M2, M3, ...)."""
    CASES.append(fn)
    return fn


def first(polls, key, value):
    """The first poll whose key reaches value (an AssertionError if none does)."""
    found = [p for _, p in polls if p[key] >= value]
    assert found, f'no poll with {key} {value} or more'
    return found[0]


class Pin:
    """The runs of a driver with the pin: the polls of a scenario, as integers."""
    def __init__(self, runs, run_name):
        self.runs, self.run_name = runs, run_name

    def polls(self, scenario, mode='pin'):
        return [(step, {k: v if k == 'log' else int(v) for k, v in poll.items()})
                for step, poll in self.runs[(mode, scenario)][1]]

    def names(self, prefix, mode='pin'):
        names = [sc for (m, sc) in self.runs if m == mode and sc.startswith(prefix)]
        assert names, prefix
        return names

    def clean(self, scenario):
        """The write and reset logs every scenario with the pin keeps (M33, RS-R1)."""
        end = self.polls(scenario)[-1][1]
        assert (end['odd_writes'], end['bmcr_writes'], end['reset_bad'], end['init_bmcr']) == (0, 0, 0, 0), \
            (scenario, end)


def runs_250(polls):
    """The longest run of event and safety polls 250 ms apart with no skipped poll between them, over polls
    printed one after the other (a gap in the printed polls ends a run)."""
    longest = run = 0
    # the poll before b was itself full: a gap from a skipped poll is not in a run (the first printed poll: by its
    # own reads)
    was_full = bool(polls) and polls[0][1]['n_reads'] > 0 and polls[0][1]['event'] + polls[0][1]['safety'] > 0
    for (_, a), (_, b) in zip(polls, polls[1:]):
        full = b['event'] + b['safety'] > a['event'] + a['safety']
        if b['t_ms'] - a['t_ms'] != a['next_ms'] or not full or not was_full:
            run = 0
        else:
            run = run + 1 if b['t_ms'] - a['t_ms'] == 250 else 0
        was_full = full
        longest = max(longest, run)
    return longest


@case
def m2(pin):
    """M2 the pin in the device tree, int_poll 0 at boot: the lines of mode faults; the GPIO not taken"""
    off = [line.replace('|pin off|', '|faults|', 1) for line in trace(pin.run_name, {'pin off'})]
    assert off == trace(pin.run_name, {'faults'}), 'int_poll 0 is not 4.0.4'
    assert all(p['gpio_reads'] == '0' and p['micr_set'] == '0' and p['int_state'] == '0'
               for (m, _), (_, ps) in pin.runs.items() if m == 'pin off' for _, p in ps)
    return (f'M2 with the pin and int_poll 0 at boot, the {len(off)} polls are those without the pin: the GPIO not '
            'read, MICR never set, int_poll_state 0')


@case
def i1(pin):
    """I1 at every poll with no MDIO access, the link, speed and duplex the wire's"""
    checked = sum(int(ps[-1][1]['i1_checked']) for (m, _), (_, ps) in pin.runs.items() if m == 'pin')
    bad = [sc for (m, sc), (_, ps) in pin.runs.items() if m == 'pin' and ps[-1][1]['i1_bad'] != '0']
    assert checked > 3000 and not bad, (checked, bad)
    # RS-G1: a poll reads nothing over MDIO exactly when, as it begins, the pin is armed (with 0055 to 0057 also
    # autonegotiation on; with 0058 on or off), the state running with the link up, the line deasserted and the
    # next full poll not due
    skips = [sc for (m, sc), (_, ps) in pin.runs.items() if m == 'pin' and ps[-1][1]['skip_bad'] != '0']
    assert not skips, skips
    late = [sc for (m, sc), (_, ps) in pin.runs.items() if m == 'pin' and (ps[-1][1]['unfired'] != '0' or (
        sc[0] == 'M' and sc[1].isdigit() and (ps[-1][1]['unread'] != '0' or ps[-1][1]['pending'] != '0')))]
    assert not late, late
    # a poll that gives the MAC a link while the wire is down: none in any mode, pin or not (4.0.4 has two, a
    # missed BMSR read with the link down; 0056 holds them down)
    def false_ups(runs, mode):
        return {sc for (m, sc), (_, ps) in runs.items() if m == mode
                for (_, a), (_, p) in zip(ps, ps[1:]) if int(p['ups']) > int(a['ups']) and p['wire'] == '0'}
    old = false_ups(before, 'faults')
    assert old == {'link down, first of the two BMSR reads missed', 'link down, second of the two BMSR reads missed',
                   'link down, second of the two BMSR reads missed, PHYSTS 0xa802'}, old
    assert not any(false_ups(pin.runs, m) for m in ('faults', 'clean', 'no pin', 'pin', 'pin off')), \
        {m: false_ups(pin.runs, m) for m in ('faults', 'clean', 'no pin', 'pin', 'pin off')}
    return (f'I1 held at {checked} polls with no MDIO access (link, speed and duplex the wire\'s); a poll reads '
            'nothing exactly when its skip condition holds as it begins (all polls with the pin); every planned '
            'link change, and every replaced read of the M scenarios, read by its poll; no poll gives the MAC a '
            f'link while the wire is down, in any mode (4.0.4 does in {len(old)} scenarios, a missed BMSR read)')


@case
def m33(pin):
    """M33 the write log: MICR 0x0000, 0x6c00 and CFG3 0x0080, 0x0280, 0x02c0 only; no BMCR access"""
    scenarios = [sc for (m, sc) in pin.runs if m == 'pin']
    for sc in scenarios:
        pin.clean(sc)
    for sc in pin.names('M33 '):
        polls = pin.polls(sc)
        armed = [p for _, p in polls if 3000 < p['t_ms'] < 15000]
        assert armed and all(p['int_state'] == 1 for p in armed), (sc, armed[:2])
        if '0x1940' in sc:
            # RS-R4: a power-down 0055 does not clear; phylib's resume at the port's start does
            assert all(p['pdown'] == 1 for p in armed) and polls[-1][1]['pdown'] == 0, sc
        else:
            assert all(p['downs'] == 0 for p in armed), (sc, armed)
        assert polls[-1][1]['carrier'] == 1 and polls[-1][1]['int_state'] == 1, (sc, polls[-1][1])
    return (f'M33 in all {len(scenarios)} scenarios with the pin, 0055 wrote MICR 0x0000 or 0x6c00 and CFG3 0x0080, '
            '0x0280 or 0x02c0 only, never BMCR, and read no BMCR in the set-up; a BMCR read as 0x08a0, 0x796d or 0xffff '
            'in the set-up changes nothing; a real power-down is left to phylib\'s resume (RS-R4)')


@case
def c4(pin):
    """C4 0055 adds no loop: at most 9 reads in a poll that keeps the link up"""
    # ISR, PHYSTS (and once more for the mode check, and after 0050's wait), BMCR twice, BMSR twice, PHYIDR2
    most = 0
    for (m, sc), (_, ps) in pin.runs.items():
        if m != 'pin':
            continue
        for (_, a), (step, p) in zip(ps, ps[1:]):
            # a set-up is not a poll's reads: the reset line's, phylib's (phy_init_hw), or 0057's at a write of
            # int_poll, the only poll that writes MICR
            if a['link'] == '1' and p['link'] == '1' and p['pulses'] == a['pulses'] and p['inits'] == a['inits'] \
                    and p['w_micr'] == '0':
                assert int(p['n_reads']) <= 9, (sc, step, p['t_ms'], p['n_reads'])
                most = max(most, int(p['n_reads']))
    return f'C4 a poll with the pin that keeps the link up makes {most} MDIO reads at most (RS-C4: 9)'


@case
def m3(pin):
    """M3 an idle hour"""
    p = pin.polls('M3 idle link, one hour')[-1][1]
    nopin = pin.polls('M3 idle link, one hour', 'no pin')[-1][1]
    assert p['t_ms'] == nopin['t_ms'] == 3600000 and p['downs'] == nopin['downs'] == 0, (p, nopin)
    assert (p['skipped'], p['safety'], p['event'], p['int_state']) == (14040, 360, 0, 1), p
    assert p['all_reads'] == 5 * p['safety'] and nopin['all_reads'] == 14400, (p['all_reads'], nopin['all_reads'])
    assert all(p[k] == 0 for k in ('unconfirmed', 'missed', 'full_runs', 'arm_failures', 'isr_invalid', 'mismatch'))
    return (f'M3 an idle hour: {p["all_reads"]} MDIO reads with the pin ({p["safety"]} safety polls of 5 reads), '
            f'{nopin["all_reads"]} without; {p["skipped"]} polls skipped; the other six pin counters still')


@case
def m4(pin):
    """M4 a real loss at each 10 ms of a tick"""
    worst = {}
    for streams in ('', ', streams'):
        for ms in range(0, 250, 10):
            name = f'M4 real loss {ms} ms into a tick{streams}'
            late = {}
            for m in ('pin', 'no pin'):
                p = first(pin.polls(name, m), 'downs', 1)
                late[m] = p['t_ms'] + p['wait'] - (5000 + ms)
            assert 0 < late['pin'] <= 500 and late['pin'] <= late['no pin'], (name, late)
            worst[streams] = max(worst.get(streams, 0), late['pin'])
    return (f'M4 a real loss at any 10 ms of a tick is reported {worst[""]} ms after it at most, with frames '
            f'received {worst[", streams"]} ms (one tick and the 250 ms wait), never later than without the pin')


@case
def m5(pin):
    """M5 from no link, the link up at the next 1 s poll; every poll with the link down full and 1 s apart"""
    for ms in range(0, 250, 10):
        name = f'M5 link up {ms} ms into a tick'
        for m in ('pin', 'no pin'):
            polls = pin.polls(name, m)
            back = [i for i, (_, p) in enumerate(polls) if p['wire']][0]
            assert polls[back][1]['ups'] == 1 and polls[back - 1][1]['next_ms'] == 1000, (name, m, polls[back])
    down = [(sc, p) for sc in pin.names('') for (_, a), (_, p) in zip(pin.polls(sc), pin.polls(sc)[1:])
            if not a['link'] and p['polling'] and (p['n_reads'] == 0 or a['next_ms'] != 1000)]
    assert not down, down[:3]
    return ('M5 a link back at any 10 ms of a tick is reported at the first poll after it, a second at most, as '
            'without the pin; with the link down every poll reads the PHY and the next is a second later (RS-G5)')


@case
def m6(pin):
    """M6 a "new mode" scenario ends with the MAC at the new mode"""
    for (m, scenario), (tag, polls) in pin.runs.items():
        end = polls[-1][1]
        if m == 'pin' and (tag == 'new mode' or scenario.startswith('M6 ')):
            assert end['carrier'] == '1' and end['mac'] == end['speed'] and end['mac_duplex'] == end['duplex'], \
                (scenario, end)
    end = pin.polls('M6 back at 100 half duplex between two polls')[-1][1]
    assert (end['mac'], end['mac_duplex'], end['downs'], end['ups']) == (100, 0, 1, 1), end
    return 'M6 with the pin, every "new mode" scenario ends with the MAC at the new speed and duplex'


@case
def m7(pin):
    """M7 a link change at any read of a full poll, or in its wait"""
    names = pin.names('M7 ')
    for scenario in names:
        polls = pin.polls(scenario)
        end = polls[-1][1]
        assert end['i1_bad'] == 0 and end['unfired'] == 0, (scenario, end)
        assert end['link'] == end['carrier'] == end['wire'], (scenario, end)
        assert end['link'] == 0 or (end['mac'], end['mac_duplex']) == (end['speed'], end['duplex']), (scenario, end)
        changed = [i for i in range(1, len(polls)) if polls[i][1]['wire'] != polls[i - 1][1]['wire']]
        for i in changed:
            assert i + 1 < len(polls) and polls[i + 1][1]['link'] == polls[i + 1][1]['wire'], (scenario, i)
    return (f'M7 a link change at any read of a full poll, or in its wait ({len(names)} cases), is reported by the '
            'next poll, the MAC at the new mode; no poll skipped with the link misreported (ISR read first)')


@case
def m8(pin):
    """M8 an unanswered ISR read: read again at the next tick; 8 full polls, then 1 s"""
    once = pin.polls('M8 ISR unanswered 1 time')[-1][1]
    six = pin.polls('M8 ISR unanswered 6 times')[-1][1]
    seven = pin.polls('M8 ISR unanswered 7 times')
    assert (once['event'], once['unconfirmed'], once['isr_invalid'], once['full_runs']) == (2, 1, 1, 0), once
    assert (six['event'], six['full_runs'], six['downs']) == (7, 0, 0), six
    assert (seven[-1][1]['event'], seven[-1][1]['full_runs'], seven[-1][1]['downs']) == (8, 1, 0), seven[-1]
    gaps = [b['t_ms'] - a['t_ms'] for (_, a), (_, b) in zip(seven, seven[1:])]
    assert gaps[:8] == [250] * 7 + [1000] and set(gaps[9:]) == {250}, gaps
    assert all(runs_250(pin.polls(sc)) <= 7 for sc in pin.names('M8 ')), 'more than 8 polls at 250 ms'
    return ('M8 an unanswered ISR read keeps the pin asserted and is read again at the next tick, the poll not '
            'confirming; at the 8th full poll running the next is a second later (int_full_runs 1), then 250 ms '
            'again from the first skipped poll')


@case
def m9(pin):
    """M9 a misread ISR value changes no outcome"""
    ref = [outcome(p) for _, p in pin.runs[('pin', 'M9 ISR clean')][1]]
    for value, invalid in ((0x0000, 0), (0x0400, 0), (0x2c80, 1), (0xffff, 1)):
        polls = pin.runs[('pin', f'M9 ISR consumed, read as 0x{value:04x}')][1]
        assert [outcome(p) for _, p in polls] == ref, value
        assert int(polls[-1][1]['isr_invalid']) == invalid, (value, polls[-1][1])
    return 'M9 a misread ISR value changes no outcome; one with a reserved bit counts in int_isr_invalid'


@case
def m10(pin):
    """M10 the pin stuck asserted: 8 polls at 250 ms, then 1 s; at the attach, the arm fails"""
    stuck = pin.polls('M10 pin stuck asserted')
    end = stuck[-1][1]
    assert (end['full_runs'], end['downs'], end['int_state'], end['arm_failures']) == (1, 0, 1, 0), end
    assert end['event'] == 8 + (120000 - 2000) // 1000, end
    assert runs_250(stuck) == 7 and all(p['next_ms'] == 1000 for _, p in stuck[8:]), stuck[:10]
    attach = pin.polls('M10 pin stuck asserted at the attach')
    a = attach[-1][1]
    assert (a['arm_failures'], a['skipped'], a['int_state'], a['downs']) == (1, 0, 2, 0), a
    assert all(p['next_ms'] == 1000 and p['n_reads'] for _, p in attach), attach[:3]
    assert 'INT/PWDN pin not armed: asserted with no source enabled; masked and released: polled every second' \
        in pin.logs['pin']
    return ('M10 a pin stuck asserted: 8 full polls at 250 ms, then one a second for 2 minutes, the link kept, '
            'int_full_runs 1; stuck at the attach, the arm fails (int_arm_failures 1, one line), every poll full '
            'and a second apart')


@case
def m11(pin):
    """M11 the pin stuck deasserted: each loss found by the safety poll and counted"""
    dead = pin.polls('M11 pin stuck deasserted, then a real loss')
    down, back, again = first(dead, 'downs', 1), first(dead, 'ups', 1), first(dead, 'downs', 2)
    assert down['t_ms'] + down['wait'] - 3000 <= 10500 and down['missed'] == 1, down
    assert again['t_ms'] + again['wait'] - 20000 <= 10500 and again['missed'] == 2, again
    end = dead[-1][1]
    assert (end['arm_failures'], end['int_state'], end['downs'], end['ups']) == (0, 1, 2, 1), end
    return (f'M11 a pin stuck deasserted: each loss reported by the next safety poll, '
            f'{down["t_ms"] + down["wait"] - 3000} and {again["t_ms"] + again["wait"] - 20000} ms after it, counted '
            '(int_missed_changes 2); nothing else changes')


@case
def m12(pin):
    """M12 M13 a pin that cannot be armed: as without the pin until the next config_init"""
    # M12: the clean-up's writes reach the PHY: state 2, MICR 0 and CFG3 0x0280 at every poll, one warning
    # M13: none reaches it: state 3, the registers as the reset left them (INT/PWDN an input), an error naming CFG3
    # (MICR reads back 0, the reset's value), after 0042's line for each CFG3 write not read back (soft reset, A2,
    # clean-up)
    want = {'M12 pin inverted': (2, 0, 0x0280, 0, 'masked and released'),
            'M13 CFG3 and MICR writes dropped': (3, 0, 0x0000, 4, 'CFG3 not confirmed; CFG3 not read back')}
    for name, (state, micr, cfg3, errors, text) in want.items():
        assert [outcome(p) for _, p in pin.runs[('pin', name)][1]] == \
            [outcome(p) for _, p in pin.runs[('no pin', name)][1]], name
        polls = pin.polls(name)
        end = polls[-1][1]
        assert (end['arm_failures'], end['skipped'], end['int_state']) == (1, 0, state), (name, end)
        assert all(p['next_ms'] == 1000 for _, p in polls), name
        assert all((p['micr'], p['cfg3']) == (micr, cfg3) for _, p in polls), (name, polls[0])
        first_poll = polls[0][1]
        assert first_poll['errors'] == errors and text in first_poll['log'], (name, first_poll['log'])
    late = pin.polls('M13 writes dropped until 30 s, the port down and up at 40 s')
    states = [(p['t_ms'] // 1000, p['int_state'], p['arm_failures']) for _, p in late]
    assert all(s == 3 and f == 1 for t, s, f in states if t < 40), states
    end = late[-1][1]
    assert (end['int_state'], end['arm_failures'], end['micr'], end['cfg3'], end['pin_low']) == \
        (1, 1, 0x6c00, 0x0280, 0) and end['skipped'] > 0, end
    return ('M12, M13 a pin inverted: the arm fails once, MICR 0 and CFG3 0x0280 read back, int_poll_state 2, one '
            'warning; every write lost: int_poll_state 3, CFG3 left 0 (INT/PWDN an input), the arm\'s error naming '
            'CFG3; each poll as without the pin, a second apart; armed at the next config_init (the port down and '
            'up) once the fault is gone, not before')


@case
def m38(pin):
    """M38 a failed arm's clean-up: what it confirms, what it cannot, and the next set-up"""
    # case: (int_poll_state, MICR, CFG3, pin low, the arm's line, error lines) after the set-up; the arm's line is
    # the last, after 0042's line for each CFG3 write not read back
    want = {
        'every MICR and CFG3 write lost': (3, 0, 0x0000, 0, 'CFG3 not confirmed; CFG3 not read back', 4),
        'FORCE_INTERRUPT set, the next six CFG3 0x0280 writes lost (A5 and the clean-up)':
            (3, 0, 0x02c0, 1, 'CFG3 FORCE_INTERRUPT not cleared; CFG3 not read back', 3),
        'FORCE_INTERRUPT set, the next three CFG3 0x0280 writes lost (A5 only)':
            (2, 0, 0x0280, 0, 'CFG3 FORCE_INTERRUPT not cleared; masked and released', 1),
        'A6\'s MICR read back as 0xffff three times, the next four MICR 0 writes lost':
            (3, 0x6c00, 0x0280, None, 'MICR not confirmed; MICR not read back', 1),
        'A6\'s MICR read back as 0xffff three times, the next two MICR 0 writes lost':
            (2, 0, 0x0280, 0, 'MICR not confirmed; masked and released', 0),
        'A6\'s first MICR read back as 0xffff': (1, 0x6c00, 0x0280, None, 'armed', 0),
    }
    for what, (state, micr, cfg3, low, text, errors) in want.items():
        name = f'M38 set up at 1 s: {what}'
        polls, nopin = pin.polls(name), pin.polls(name, 'no pin')
        setup = [k for k, (t, _) in enumerate(polls) if t == 'set up'][0]
        again = [k for k, (t, _) in enumerate(polls) if t == 'set up again'][0]
        failed = polls[setup][1]
        assert (failed['int_state'], failed['micr'], failed['cfg3']) == (state, micr, cfg3), (what, failed)
        assert text in failed['log'] and failed['errors'] == errors, (what, failed['log'])
        held = [p for _, p in polls[setup:again]]
        assert all((p['int_state'], p['micr'], p['cfg3'], p['arm_failures']) == (state, micr, cfg3, int(state != 1))
                   for p in held), (what, held[-1])
        # the pin's level as each poll begins: masked and released, never low, the loss at 10 s included;
        # FORCE_INTERRUPT left set, always low; MICR left unmasked (or armed), pulled low by the loss's events
        if low is not None:
            assert all(p['pin_low'] == p['pin_was_low'] == low for p in held), what
        else:
            assert any(p['pin_was_low'] for p in held), what
        if state != 1:
            # the fallback: every poll full, a second apart, each as without the pin
            # the fallback: every poll full, a second apart; the loss at 10 s and the return at 12 s each reported
            # at the first poll after it, as without the pin
            assert all(p['next_ms'] == 1000 and p['skipped'] == held[0]['skipped'] for p in held), what
        else:
            assert held[-1]['skipped'] > held[0]['skipped'], what
        for mode_polls in (held, [p for _, p in nopin]):
            k = [k for k, p in enumerate(mode_polls) if p['t_ms'] >= 10000][0]
            lost, back = mode_polls[k], [p for p in mode_polls if p['t_ms'] >= 12000][0]
            assert mode_polls[k - 1]['carrier'] == 1 and lost['carrier'] == 0 and lost['t_ms'] < 11000, (what, lost)
            assert back['carrier'] == 1 and back['t_ms'] < 13000, (what, back)
        end = polls[-1][1]
        assert (end['int_state'], end['micr'], end['cfg3'], end['pin_low'], end['carrier']) == \
            (1, 0x6c00, 0x0280, 0, 1) and end['skipped'] > polls[again][1]['skipped'], (what, end)
        pin.clean(name)
    return ('M38 a failed arm\'s clean-up read back: MICR 0 and CFG3 0x0280 confirmed: int_poll_state 2, one warning; '
            'a register that did not read back (all writes lost; FORCE_INTERRUPT left set, the pin held asserted; '
            'MICR left 0x6c00, the pin pulled by events) named in one error, int_poll_state 3; either way every poll '
            'full a second apart as without the pin; A6 read back on its second try: armed; the next set-up arms')


@case
def p1(pin):
    """P1 the probe: the pin taken in one combination only; the GPIO not requested otherwise"""
    probes = run.probes[pin.run_name]
    assert len(probes) == 64, len(probes)
    for c in probes:
        eligible = c['int_poll'] == '1' and c['prop'] == '1'
        polled = c['irq'] == '-1' and c['shared'] == '0'
        requested = eligible and polled
        want_rc = '-517' if requested and c['gpio_err'] == '-517' else '0'
        taken = requested and c['gpio_err'] == '0'
        assert (c['rc'], c['taken'], c['requests']) == (want_rc, str(int(taken)), str(int(requested))), c
        logs = int(eligible and (not polled or c['gpio_err'] not in ('0', '-517')))
        assert c['logs'] == str(logs), c
    return ('P1 the driver\'s probe in 64 combinations (int_poll at boot, the property, polled, a shared line, the '
            'GPIO request ok, deferred, busy, absent): the GPIO requested only with int_poll 1, the property, a polled '
            'PHY and no ti,int-pwdn-output; taken only when the request succeeds; a deferral returned; one log line '
            'for the property ignored or the request failed, none otherwise')


@case
def m14(pin):
    """M14 M15 a PHY silent on MDIO with the link up: 0053 as without the pin"""
    for name in ('M14 wedge with the link up, over at the reset', 'M14 wedge with the link up, over 2 polls after the '
                 'reset', 'M14 wedge with the link up, the set-up after the reset fails once', 'M15 wedge with an '
                 'event pending'):
        polls = pin.polls(name)
        nopin = pin.polls(name, 'no pin')
        silent = first(polls, 'wedge_polls', 1)
        pulse = first(polls, 'pulses', 1)
        back = first(polls, 'ups', 1)
        limit = 2250 if name.startswith('M15') else 2000 + 10250
        assert silent['t_ms'] <= limit and silent['downs'] == 1, (name, silent)
        theirs = {k: first(nopin, k, 1)['t_ms'] for k in ('wedge_polls', 'pulses', 'ups')}
        assert pulse['t_ms'] - silent['t_ms'] == theirs['pulses'] - theirs['wedge_polls'] == 2000, (name, pulse)
        assert back['t_ms'] - pulse['t_ms'] == theirs['ups'] - theirs['pulses'], (name, back, theirs)
        handled = [p for _, p in polls if silent['t_ms'] <= p['t_ms'] < back['t_ms']]
        assert all(p['skipped'] == silent['skipped'] and p['next_ms'] == 1000 for p in handled), (name, handled)
        assert back['carrier'] == 1 and back['configured'] == 1 and back['int_state'] == 1, (name, back)
        before, pulled = [p for s, p in polls if s == '40 s'][0], [p for s, p in polls if s == 'cable pulled'][0]
        assert (pulled['downs'], pulled['event']) == (before['downs'] + 1, before['event'] + 1), (name, pulled)
        assert nopin[-1][1]['pulses'] == 1 and nopin[-1][1]['downs'] == pulled['downs'], (name, nopin[-1][1])
    ends = {m: pin.polls('M14 wedge with the link up that a reset does not end', m) for m in ('pin', 'no pin')}
    pulses = {}
    for m, polls in ends.items():
        pulses[m] = [p['t_ms'] for k, (_, p) in enumerate(polls) if k and p['pulses'] > polls[k - 1][1]['pulses']]
        gaps = [b - a for a, b in zip(pulses[m], pulses[m][1:])]
        assert len(pulses[m]) >= 4 and gaps == sorted(gaps) and gaps[0] >= 30000, (m, pulses[m])
    assert pulses['pin'][0] - pulses['no pin'][0] <= 10250 and len(pulses['pin']) == len(pulses['no pin']), pulses
    held = [p for _, p in ends['pin'] if p['t_ms'] >= pulses['pin'][0]]
    assert all(p['skipped'] == held[0]['skipped'] and p['next_ms'] == 1000 for p in held), held[:3]
    return (f'M14, M15 a PHY silent on MDIO with the link up: found at the next full poll (the safety poll, or the '
            f'next tick with an event pending), reset 2 s later and up again as long after the reset as without the '
            f'pin, a second between polls and none skipped meanwhile, '
            f'armed again at the set-up, the next cable pull read at an event poll; a wedge no reset ends: '
            f'{len(pulses["pin"])} resets in 10 min as without the pin')


@case
def m16(pin):
    """M16 MICR cleared behind the driver: the next loss found by the safety poll, a missed change"""
    polls = pin.polls('M16 MICR cleared behind the driver, then a real loss')
    down = first(polls, 'downs', 1)
    end = polls[-1][1]
    assert down['t_ms'] + down['wait'] - 15000 <= 10500 and down['missed'] == 1, down
    assert (end['int_state'], end['arm_failures']) == (1, 0), end
    return (f'M16 MICR cleared by another writer is not noticed as such: the next loss is reported by the safety '
            f'poll {down["t_ms"] + down["wait"] - 15000} ms after it, counted in int_missed_changes')


@case
def m17(pin):
    """M17 ethtool -r: as without the pin"""
    for m in ('pin', 'no pin'):
        for name in ('M17 ethtool -r', "M17 ethtool -r, polls at the timer's phase"):
            end = pin.polls(name, m)[-1][1]
            assert (end['downs'], end['ups'], end['pulses'], end['carrier']) == (1, 1, 0, 1), (name, m, end)
    return ('M17 ethtool -r, with polls right after it or at the timer\'s phase: the link down then up, no reset, '
            'as without the pin')


@case
def m18(pin):
    """M18 a partner flapping: no link change of 0055's own"""
    # the model applies the flaps due by each poll at that poll: the link at a poll is the wire's then, with and
    # without the pin (with the link down, the pin's polls are 250 ms into a second, so they see other flaps)
    for m in ('pin', 'no pin'):
        polls = pin.polls('M18 partner flapping for 30 s', m)
        assert all(p['link'] == p['wire'] and p['pulses'] == 0 for _, p in polls), (m, polls[:3])
    return (f'M18 a partner flapping every 250 ms for 30 s: at each of {len(polls)} polls the link is the wire\'s, '
            'as without the pin; no reset')


@case
def m19(pin):
    """M19 a link-down BMSR reading at a safety poll, the wire up: not a confirming poll"""
    for name, counter in (('M19 BMSR link low at a safety poll', 'debounced'),
                          ('M19 BMSR link low at a safety poll, streams', 'vetoed')):
        polls = pin.polls(name)
        at = [i for i, (_, p) in enumerate(polls) if p[counter]][0]
        nxt, after = polls[at + 1][1], polls[at + 2][1]
        assert polls[-1][1][counter] == 1 and polls[-1][1]['downs'] == 0 and polls[at][1]['unconfirmed'] == 1, name
        assert nxt['n_reads'] and nxt['t_ms'] - polls[at][1]['t_ms'] == 250 and after['n_reads'] == 0, name
    return ('M19 a link-down reading at a safety poll, the wire up: kept up by 0049 or 0050 as before; the poll does '
            'not confirm (int_polls_unconfirmed 1), the next tick is full, then polls are skipped again')


@case
def m20(pin):
    """M20 phylib's interval (RS-G3)"""
    n = 0
    forced = gates_forced(pin.run_name)
    for (m, scenario), (tag, polls) in pin.runs.items():
        for step, p in polls:
            if p['polling'] == '0':
                continue
            n += 1
            gated = (m == 'pin' and p['int_state'] == '1' and (p['aneg'] == '1' or forced) and
                     p['state'] == str(RUNNING) and p['link'] == '1' and int(p['run']) < 8)
            assert p['next_ms'] == ('250' if gated else '1000'), (m, scenario, step, p)
    assert [p['next_ms'] for _, p in pin.polls('M20 poll interval')][:2] == [250, 250]
    return (f'M20 at all {n} polls of every mode, the next is 250 ms away only with the pin armed, the link up and '
            'running, and fewer than 8 full polls running; autonegotiation on, or off with 0058; otherwise a second')


@case
def m22(pin):
    """M22 the pin stuck deasserted, the link back at 100 unseen: down at the safety poll, up at 100"""
    for name in ('M22 pin stuck deasserted, link back at 100, BMSR read by another reader',
                 'M22 pin stuck deasserted, link back at 100, BMSR misread at the safety poll'):
        polls = pin.polls(name)
        down = first(polls, 'downs', 1)
        end = polls[-1][1]
        assert down['t_ms'] <= 4000 + 10250 and (down['missed'], down['mismatch']) == (1, 1), (name, down)
        assert (end['carrier'], end['mac'], end['mac_duplex'], end['downs'], end['ups']) == (1, 100, 1, 1, 1), end
        assert first(polls, 'ups', 1)['t_ms'] - down['t_ms'] <= 1000 and end['int_state'] == 1, (name, end)
    return ('M22 the link back at 100 with the drop unseen (pin stuck deasserted; BMSR latch taken by another reader '
            'or misread): two PHYSTS samples at 100 at the safety poll take the link down (int_mode_mismatch 1), the '
            'next poll up at 100 a second later')


@case
def m25(pin):
    """M25 ethtool settings with the link up: the MAC's mode record kept across PHY_UP"""
    for name in pin.names('M25 '):
        for m in ('pin', 'no pin'):
            polls = pin.polls(name, m)
            end = polls[-1][1]
            assert end['t_ms'] >= 180000 and (end['carrier'], end['mac'], end['mac_duplex']) == (1, 100, 1), \
                (name, m, end)
            # phylib calls link_up at a PHY_UP poll that keeps the link (the carrier on, the MAC unchanged):
            # without the pin, or with it when that poll cannot decide
            ups = 2 if m == 'no pin' or name.endswith('at PHY_UP') else 1
            assert (end['downs'], end['ups']) == (1, ups), (name, m, end)
            right = [p for _, p in polls if p['mac'] == 100 and p['carrier'] == 1][0]
            assert right['t_ms'] <= 8000, (name, m, right)
    return ('M25 a mode the MAC was not given, found when ethtool settings are applied with the link up (PHY_UP), '
            'or at the next poll when that one cannot decide: down, then up at 100 by 8 s; the MAC at 100 at 180 s')


def contradicted(pin, name, lost):
    """A loss at lost ms, the next full poll's status contradictory: the carrier down within a tick and 0050's
    wait of that poll; the ms from the loss to the carrier down."""
    polls = pin.polls(name)
    met = [p for _, p in polls if p['t_ms'] > lost and p['n_reads']][0]
    down = first(polls, 'downs', 1)
    assert down['t_ms'] + down['wait'] <= met['t_ms'] + 250 + 250, (name, met['t_ms'], down)
    assert down['carrier'] == 0 and polls[-1][1]['carrier'] == 0, name
    return down['t_ms'] + down['wait'] - lost


@case
def m26(pin):
    """M26 a loss, its events taken by another reader, BMSR misread at the safety poll"""
    late = contradicted(pin, 'M26 a loss, ISR read by another reader, BMSR misread at the safety poll', 11000)
    return (f'M26 a loss whose events another reader took, BMSR misread at the safety poll: the carrier down one '
            f'tick and 0050\'s wait after that poll at most, {late} ms after the loss')


@case
def m31(pin):
    """M31 a loss at 15.3 s, PHYSTS on the dead wire 0x0002 (10 half) or 0xa802 (1000 full)"""
    late = [contradicted(pin, name, 15300) for name in pin.names('M31 ')]
    assert all(15300 + t <= 26000 for t in late), late
    return (f'M31 a 10 half link lost with PHYSTS 0x0002, a 1000 full one with PHYSTS 0xa802, ISR taken and BMSR '
            f'misread at the safety poll: the carrier down {max(late)} ms after the loss at most (one tick and '
            '0050\'s wait after the safety poll)')


@case
def m27(pin):
    """M27 one misread PHYSTS: the link kept, the cache at the MAC's mode"""
    for name, speed in (('M27 PHYSTS misread 0x8f02 at a safety poll, the link at 1000 full', 1000),
                        ('M27 PHYSTS misread 0xffff at a safety poll, the link at 100 full', 100)):
        polls = pin.polls(name)
        assert all((p['speed'], p['duplex'], p['mac'], p['carrier'], p['downs']) == (speed, 1, speed, 1, 0)
                   for _, p in polls), name
        assert polls[-1][1]['unconfirmed'] == 1, name
    return 'M27 one misread PHYSTS at a safety poll: the link kept, the speed and duplex the MAC\'s at every poll'


@case
def m29(pin):
    """M29 0048's own link change at a safety poll: outcomes as without the pin"""
    for m in ('pin', 'no pin'):
        end = pin.polls('M29 BMCR misread twice at three safety polls, the pin working', m)[-1][1]
        assert end['t_ms'] >= 80000 and end['seen'] == 6, end
        assert (end['downs'], end['ups'], end['carrier']) == (3, 3, 1), (m, end)
        # 0048's own change at a safety poll has no event behind it: counted, ISR's link bit or not
        assert end['missed'] == (3 if m == 'pin' else 0), (m, end)
    return ('M29 a link 0048 took down on a BMCR misread at a safety poll, three times: down and up again each time, '
            'as without the pin; int_missed_changes 3')


@case
def m30(pin):
    """M30 the link back at 100 unseen, PHYSTS samples replaced at 1 to 3 full polls"""
    names = pin.names('M30 ')
    assert len(names) == 45, len(names)
    for name in names:
        polls = pin.polls(name)
        k = int(re.search(r'at (\d) full poll', name).group(1))
        back = 2000 if 'not armed' in name else 5000
        full = [(i, p) for i, (_, p) in enumerate(polls) if p['t_ms'] > back and p['n_reads']]
        i_first, i_valid = full[0][0], full[k][0]
        down = first(polls, 'downs', 1)
        end = polls[-1][1]
        assert down is polls[i_valid][1] and down['mismatch'] == 1, (name, down['t_ms'], polls[i_valid][1]['t_ms'])
        assert all(p['skipped'] == polls[i_first][1]['skipped'] for _, p in polls[i_first:i_valid + 1]), name
        right = [p for _, p in polls if p['carrier'] and (p['mac'], p['mac_duplex']) == (100, 1)][0]
        assert right['t_ms'] <= polls[i_valid][1]['t_ms'] + 1000, (name, right['t_ms'])
        assert (end['t_ms'], end['carrier'], end['mac'], end['mac_duplex'], end['downs'], end['ups']) == \
            (180000, 1, 100, 1, 1, 1), (name, end)
        assert end['int_state'] == (3 if 'not armed' in name else 1), (name, end)
    return (f'M30 the link back at 100 unseen, the pin working, stuck deasserted or not armed, PHYSTS read 0xffff, '
            f'0xec02 or 0xa702 (not resolved) at 1, 2 or 3 full polls ({len(names)} cases): no poll skipped until the '
            'first full poll with two valid samples, which takes the link down; up at 100 a second later at most; '
            'one down and one up; the MAC at 100 full at 180 s')


@case
def m32(pin):
    """M32 the INT line held low, with resets: INT_OE set after each, never worse than without the pin"""
    names = pin.names('M32 ')
    for name in names:
        polls, nopin = pin.polls(name), pin.polls(name, 'no pin')
        end = polls[-1][1]
        assert end['reset_ok'] >= 2 and end['reset_bad'] == 0 and end['arm_failures'] >= 1, (name, end)
        assert all(p['cfg3'] & 0x80 for _, p in polls if p['configured']), name
        theirs = {p['t_ms']: p for _, p in nopin}
        common = [(p, theirs[p['t_ms']]) for _, p in polls if p['t_ms'] in theirs and p['t_ms'] % 1000 == 0]
        assert len(common) >= 30 and all(a['carrier'] >= b['carrier'] and a['pdown'] <= b['pdown']
                                         for a, b in common), (name, [(a['t_ms'], a['carrier'], b['carrier'])
                                                                     for a, b in common if a['carrier'] < b['carrier']])
        assert (end['int_state'], end['carrier'], end['mac'], end['pdown']) == (1, 1, 1000, 0), (name, end)
    return (f'M32 an INT line held low ({len(names)} cases: through 0053\'s reset, a set-up, from the attach): CFG3 '
            'INT_OE set as the first access after each soft reset and at every poll after it; the arm fails while '
            'the line is low; the carrier and power state at each second never worse than without the pin; armed '
            'and up after the release and the port down and up')


@case
def m34(pin):
    """M34 one read replaced at a safety poll of an idle link: the next tick full, skips after the next clean poll"""
    names = pin.names('M34 ')
    for name in names:
        polls = pin.polls(name)
        at = [i for i, (_, p) in enumerate(polls) if p['t_ms'] > 5000 and p['n_reads']][0]
        sub, nxt, after = polls[at][1], polls[at + 1][1], polls[at + 2][1]
        assert all(p['downs'] == 0 and (p['speed'], p['duplex']) == (p['mac'], p['mac_duplex']) for _, p in polls), name
        assert sub['unconfirmed'] == 1 and polls[-1][1]['unconfirmed'] == 1, (name, sub)
        assert nxt['t_ms'] - sub['t_ms'] == 250 and nxt['n_reads'] and after['n_reads'] == 0, (name, nxt, after)
    return (f'M34 one read replaced at a safety poll of an idle link ({len(names)} cases: ISR, PHYSTS, BMCR, BMSR, '
            'PHYIDR2): the link kept, the cache at the MAC\'s mode, the poll not confirming, the next tick full, '
            'polls skipped again after it')


@case
def m35(pin):
    """M35 the run limit: never more than 8 full polls at 250 ms running"""
    stuck = pin.polls('M35 line stuck asserted for 60 s')
    gaps = [(a['t_ms'], b['t_ms'] - a['t_ms']) for (_, a), (_, b) in zip(stuck, stuck[1:])]
    assert [g for _, g in gaps[:8]] == [250] * 7 + [1000] and stuck[-1][1]['full_runs'] == 1, gaps[:10]
    released = [i for i, (s, _) in enumerate(stuck) if s == 'released']
    skip = [i for i in released if stuck[i][1]['n_reads'] == 0][0]
    assert stuck[skip][1]['next_ms'] == 250 and stuck[skip][1]['t_ms'] <= 61000, stuck[skip]
    for name in ('M35 link down and back between every two ticks for 30 s', 'M18 partner flapping for 30 s'):
        assert runs_250(pin.polls(name)) <= 7, name
    flap = pin.polls('M35 link down and back between every two ticks for 30 s')
    assert flap[-1][1]['full_runs'] == 1 and flap[-1][1]['downs'] == 0, flap[-1]
    down = pin.polls('M35 link down for 60 s')[-1][1]
    assert down['full_runs'] == 0, down
    longest = max(runs_250(pin.polls(sc)) for (m, sc) in pin.runs if m == 'pin')
    assert longest <= 7, longest
    return ('M35 a line stuck asserted for 60 s, or a link down and back between every two ticks: 8 full polls at '
            '250 ms, then a second apart (int_full_runs 1), 250 ms again from the first skipped poll; a link down '
            f'for 60 s: int_full_runs 0; in every scenario at most {longest + 1} full polls running at 250 ms')


@case
def m36(pin):
    """M36 a PHYSTS sample at another valid mode: one is not a mismatch, two are"""
    once = pin.polls('M36 PHYSTS read 0x6c02 once at a safety poll')
    at = [i for i, (_, p) in enumerate(once) if p['t_ms'] > 5000 and p['n_reads']][0]
    assert once[-1][1]['downs'] == 0 and once[-1][1]['mismatch'] == 0 and once[at + 1][1]['n_reads'] and \
        once[at + 2][1]['n_reads'] == 0, once[at:at + 3]
    twice = pin.polls('M36 PHYSTS read 0x6c02 twice at a safety poll')
    at = [i for i, (_, p) in enumerate(twice) if p['t_ms'] > 5000 and p['n_reads']][0]
    end = twice[-1][1]
    assert (twice[at][1]['downs'], end['downs'], end['ups'], end['mismatch']) == (1, 1, 1, 1), end
    assert (twice[at + 1][1]['carrier'], twice[at + 1][1]['mac'], twice[at + 1][1]['mac_duplex']) == (1, 1000, 1)
    return ('M36 one PHYSTS sample at 100 full on a 1000 full link: no down, the next tick full, then skips; two '
            'samples: one down and up (int_mode_mismatch 1), the MAC back at 1000 full at the next poll')


# M37's rows: the MAC's speed and duplex from the link-up poll on; link_up_physts_again, link_up_held and
# link_up_unresolved there
RACE = 'M37 link up at %d after the PHYSTS read of a poll%s, from no link'
STALE = 'M37 1000 full link lost, PHYSTS 0xa802, %s after the PHYSTS read of a poll'
UNRESOLVED = 'M37 link up at 100, PHYSTS never resolved (0x6702), %s, from no link'
# the wire down while BMSR reads it up: at the hold limit, or a missed read at polls running; back at 20 s
M37_LOSSES = (
    "M37 link up at 100, PHYSTS never resolved (0x6702), lost before the third poll's second read, back at 20 s",
    'M37 link up at 100, PHYSTS never resolved (0x6702), lost after two held polls, a BMSR read missed, back at 20 s',
    'M37 link down, the second BMSR read 0xffff at three polls running, back at 20 s',
)
M37_ROWS = (
    (RACE % (100, ''), 100, 1, 1, 0, 0), (RACE % (1000, ''), 1000, 1, 1, 0, 0),
    ('M37 link up at 100, PHYSTS 0xffff at the link-up poll, from no link', 100, 1, 1, 0, 0),
    (RACE % (100, ', read again unresolved'), 100, 1, 1, 0, 0),
    ('M37 link up at 100, PHYSTS never resolved (0x6702), from no link', 100, 1, 3, 2, 1),
    (UNRESOLVED % "the third poll's last read 0x4e05", 100, 1, 3, 2, 1),
    (UNRESOLVED % "the third poll's last read 0xce05", 100, 1, 3, 2, 1),
    (UNRESOLVED % "the third poll's reads 0xffff", 100, 1, 4, 3, 1),
    (UNRESOLVED % "the third poll's reads 0x4e05, 0x6702, 0x6702", 100, 1, 3, 2, 1),
    (UNRESOLVED % "the third poll's reads 0x6702, 0x4e05, 0x6702", 100, 1, 3, 2, 1),
    (UNRESOLVED % "the third poll's reads 0x4702, 0x2702, 0x6702", 100, 1, 4, 3, 1),
    ('M37 link up at 100, PHYSTS 0xffff at every read of three polls, from no link', 100, 1, 3, 3, 0),
    (STALE % 'back at 100', 100, 1, 1, 0, 0),
    (STALE % "back downshifted to 100 (phylib's mode 1000 full)", 100, 1, 1, 0, 0),
    (STALE % 'back at 1000, PHYSTS read again as 0x5e05', 1000, 1, 1, 0, 0),
    ('M37 link up at 1000 between polls, PHYSTS read as 0x5e05 at the link-up poll, from no link', 1000, 1, 1, 0, 0),
    ("M37 link up between polls downshifted to 100 full (phylib's mode 1000 full), from no link", 100, 1, 1, 0, 0),
    ("M37 link up at 100 half after the PHYSTS read of a poll (phylib's mode 1000 full), from no link",
     100, 0, 1, 0, 0),
    ('M37 link up at 1000 between polls, PHYSTS read as 0x9e05 at the link-up poll, from no link', 1000, 1, 1, 0, 0),
    ("M37 link up between polls at 100 half by parallel detection (phylib's mode unknown), from no link",
     100, 0, 1, 0, 0),
    ('M37 forced 100 full, link up after the PHYSTS read of a poll, from no link', 100, 1, 1, 0, 0),
)


@case
def m37(pin):
    """M37 a link coming up: the MAC given the PHY's mode at the link-up poll, pin or no pin"""
    for name, speed, duplex, again, held, unres in M37_ROWS:
        for mode in ('pin', 'no pin'):
            polls = pin.polls(name, mode)
            up = [i for i, (_, p) in enumerate(polls) if p['ups'] == 1][0]
            at = polls[up][1]
            assert (at['mac'], at['mac_duplex'], at['up_again'], at['up_held'], at['up_unres']) == \
                (speed, duplex, again, held, unres), (name, mode, at)
            # each held poll a second apart, the link down at the PHY and the MAC
            for k in range(1, held + 1):
                hold = polls[up - k][1]
                assert (hold['link'], hold['carrier'], hold['up_held'], at['t_ms'] - hold['t_ms']) == \
                    (0, 0, held - k + 1, 1000 * k), (name, mode, k, hold)
            # the first poll after the one that read the link down: none more held
            assert polls[up - held - 1][1]['wire'] == 0, (name, mode, polls[up - held - 1][1])
            end = polls[-1][1]
            assert (end['t_ms'] // 1000, end['carrier'], end['mac'], end['mac_duplex'], end['downs'], end['ups'],
                    end['mismatch'], end['up_again'], end['up_held'], end['up_unres']) == \
                (180, 1, speed, duplex, 1, 1, 0, again, held, unres), (name, mode, end)
    # no link-up while the wire is down, however many polls BMSR misreads it; one at the return, at 100 full
    for name in M37_LOSSES:
        for mode in ('pin', 'no pin'):
            polls = pin.polls(name, mode)
            early = [p for _, p in polls if p['ups'] and p['t_ms'] < 20000]
            up, end = first(polls, 'ups', 1), polls[-1][1]
            assert not early and (up['mac'], up['mac_duplex']) == (100, 1), (name, mode, early[:1], up)
            assert (end['carrier'], end['mac'], end['mac_duplex'], end['downs'], end['ups']) == (1, 100, 1, 1, 1), \
                (name, mode, end)
    # forced: a missed BMSR read with the link down holds it down for that poll; back at 20 s, up at the next poll
    name = 'M37 forced 100 full, link down, the second BMSR read 0xffff, back at 20 s'
    for mode in ('pin', 'no pin'):
        polls = pin.polls(name, mode)
        held = [i for i, (_, p) in enumerate(polls) if p['up_held']][0]
        assert all(p['carrier'] == 0 for _, p in polls if p['t_ms'] < 20000), (mode, polls[held])
        # up at the first poll after the link is back (its time depends on the poll grid: 0058's ticks with the pin)
        up = [p for _, p in polls if p['ups'] == 1][0]
        assert up is [p for step, p in polls if step == 'back'][0], (mode, up)
        assert (up['mac'], up['mac_duplex'], up['up_again'], up['up_held']) == (100, 1, 1, 1), up
        end = polls[-1][1]
        assert (end['carrier'], end['mac'], end['downs'], end['ups'], end['up_unres']) == (1, 100, 1, 1, 0), end
    return ('M37 a link up between the PHYSTS and BMCR reads of a poll (PHYSTS with no link: 10 half, or the mode '
            'before, 0xa802), at a poll whose PHYSTS reads 0xffff or one bit late (0x5e05), first or second read, '
            'downshifted, by parallel detection, or forced: the MAC given the PHY\'s mode at the link-up poll, a '
            'value counting at phylib\'s mode or two in a row, with and without the pin; PHYSTS never resolved: '
            'held two polls, a second apart, then up at the mode two of the third poll\'s values agree on '
            '(link_up_unresolved 1), its last read 0x4e05 or 0xce05 not taken, all three 0xffff: held once more; '
            'phylib at 1000 full, the PHY at 100 half, or a slip to 1000 half: the PHY\'s mode; the wire down while '
            'BMSR misreads it up, at the limit or three polls running, or forced: no link-up; no down, held to 180 s')


def phase(polls, label):
    """The polls of a scenario printed with the given label."""
    return [p for step, p in polls if step == label]


@case
def m39(pin):
    """M39 int_poll written at run time: 0 masks and releases the pin, never an input; 1 arms it again"""
    for name, low in (('M39 int_poll 0 at 5 s, 1 at 20 s', False),
                      ('M39 int_poll 0 at 5 s with the line held low, 1 at 20 s', True)):
        polls = pin.polls(name)
        off, on = phase(polls, 'off'), phase(polls, 'on')
        armed = phase(polls, 'armed')[-1]
        assert armed['int_state'] == 1 and armed['skipped'] > 0, (name, armed)
        # the first poll after the write: full, the pin masked (MICR 0) and released, INT_OE still set
        assert (off[0]['int_state'], off[0]['micr'], off[0]['cfg3'] & 0x0080, off[0]['n_reads'] > 0) == \
            (2, 0, 0x0080, True), (name, off[0])
        assert all(p['skipped'] == armed['skipped'] and p['next_ms'] == 1000 and p['int_state'] == 2 for p in off), \
            (name, off)
        assert all(p['carrier'] == 1 and p['downs'] == 0 and p['pdown'] == 0 for _, p in polls), name
        if low:
            # the arm at the write of 1 fails (asserted with no source), and leaves the pin released again
            assert (on[0]['arm_failures'], on[0]['int_state']) == (1, 2), (name, on[0])
            assert all(p['next_ms'] == 1000 and p['skipped'] == armed['skipped'] for p in on), (name, on)
        else:
            assert (on[0]['arm_failures'], on[0]['int_state']) == (0, 1), (name, on[0])
            assert on[-1]['skipped'] > armed['skipped'] and on[-1]['int_state'] == 1, (name, on[-1])
    lost = pin.polls('M39 int_poll 0 at 5 s, the link lost at 8 s and back at 12 s, 1 at 20 s')
    down, back = first(lost, 'downs', 1), first(lost, 'ups', 1)
    assert down['t_ms'] + down['wait'] - 8000 <= 1250 and back['t_ms'] - 12000 <= 1000, (down, back)
    end = lost[-1][1]
    assert (end['flagged'], end['unflagged'], end['unsampled'], end['missed'], end['int_state'], end['carrier']) == \
        (0, 0, 1, 0, 1, 1), end
    # written again: a failed arm retried by a write of 1 once the line is free; a release whose MICR writes were
    # lost (state 3) retried by a write of 0
    again = pin.polls('M39 int_poll 0 at 5 s with the line held low, 1 at 20 s, freed at 25 s, 1 again at 30 s')
    held, freed, retried = phase(again, 'held'), phase(again, 'freed'), phase(again, 'again')
    assert all(p['int_state'] == 2 for p in held + freed) and freed[-1]['arm_failures'] == 1, (held[0], freed[-1])
    # the first poll after the write arms it
    assert (retried[0]['int_state'], retried[0]['arm_failures'], retried[0]['t_ms'] - freed[-1]['t_ms']) == \
        (1, 1, 1000), retried[0]
    assert retried[-1]['skipped'] > retried[0]['skipped'] and all(p['carrier'] == 1 for _, p in again), retried[-1]
    lost_micr = pin.polls('M39 int_poll 0 at 5 s, its three MICR 0 writes lost, 0 again at 10 s')
    off, retried = phase(lost_micr, 'off'), phase(lost_micr, 'again')
    assert all(p['int_state'] == 3 for p in off) and off[0]['micr'] == 0x6c00, off[0]
    assert (retried[0]['int_state'], retried[0]['micr']) == (2, 0) and retried[-1]['int_state'] == 2, retried[0]
    cycled = pin.polls('M39 int_poll 0 at 5 s, the port down and up at 8 s, 1 at 20 s')
    after, on = phase(cycled, 'cycled'), phase(cycled, 'on')
    assert all(p['int_state'] == 2 and p['micr'] == 0 for p in after) and after[-1]['carrier'] == 1, after
    assert on[0]['int_state'] == 1 and on[-1]['carrier'] == 1, on
    # off, 0 written again, then 1 landing at each load of the switch by the next poll: one arm (one FORCE_INTERRUPT
    # write) whichever word the poll read, then armed and skipping
    landing = pin.names('M39 off, 0 written again, 1 landing at ')
    assert len(landing) == 3, landing
    for name in landing:
        polls = pin.polls(name)
        off, on = phase(polls, 'off'), phase(polls, 'on')
        assert (on[-1]['force_writes'] - off[-1]['force_writes'], on[-1]['int_state'], on[-1]['arm_failures']) == \
            (1, 1, 0) and on[-1]['skipped'] > on[0]['skipped'], (name, off[-1], on[-1])
    return ('M39 int_poll 0 at run time: the next poll masks and releases the pin (MICR 0, INT_OE kept), every poll '
            'full and 1 s apart, no power-down with the line held low; a loss while off reported within 1.25 s, as '
            'without the pin (unsampled); a port cycle keeps it off; 1 arms it at the next poll, or, with the line '
            'held low, the arm fails and releases it again; a write of the same value retries a failed arm or '
            'release at the next poll; a write landing at any load of the switch by a poll: one arm')


@case
def m40(pin):
    """M40 each loss counted once at its poll: flagged, the line asserted; unflagged, deasserted; unsampled, not read"""
    # the harness's oracle at every poll, unprinted ones too (poll_once): each loss phylib reports of a link up
    # before the poll, error work left out, is in exactly one counter, the one the line's read before any MDIO
    # access gives
    bad = [sc for (m, sc), (_, ps) in pin.runs.items() if m == 'pin' and ps[-1][1]['count_bad'] != '0']
    assert not bad, bad
    events = pin.names('M4 real loss ')
    for name in events:
        end = pin.polls(name)[-1][1]
        assert (end['flagged'], end['unflagged'], end['unsampled']) == (end['downs'], 0, 0) and end['downs'] >= 1, \
            (name, end)
    dead = pin.polls('M11 pin stuck deasserted, then a real loss')[-1][1]
    assert (dead['flagged'], dead['unflagged'], dead['missed']) == (0, 2, 2), dead
    # the first poll after a write: armed, the line read first (asserted: flagged); not armed: unsampled
    for name, counts in (('M40 armed, lost at 5.1 s, int_poll 0 written before the next poll, back at 10 s', (1, 0, 0)),
                         ('M40 off from 5 s, lost at 10.3 s, int_poll 1 written before the next poll, back at 15 s',
                          (0, 0, 1))):
        polls = pin.polls(name)
        down = first(polls, 'downs', 1)
        end = polls[-1][1]
        assert (end['flagged'], end['unflagged'], end['unsampled'], end['downs'], end['ups'], end['carrier']) == \
            counts + (1, 1, 1), (name, end)
        assert down['t_ms'] - (5100 if counts[0] else 10300) <= 1250, (name, down)
    # one loss across the switch, the link back at the re-arming poll with PHYSTS 0xa802 then 0x5e05: up at 1000
    # full at once, one down, one up, one flagged (0056's check across 0057's)
    name = 'M40 lost while armed, int_poll 0 for a poll, then 1: back at that poll, PHYSTS 0xa802, read again 0x5e05'
    polls = pin.polls(name)
    up = first(polls, 'ups', 1)
    end = polls[-1][1]
    assert (up['mac'], up['mac_duplex'], up['int_state']) == (1000, 1, 1), up
    assert (end['downs'], end['ups'], end['flagged'], end['unflagged'], end['unsampled'], end['mismatch'],
            end['carrier'], end['mac']) == (1, 1, 1, 0, 0, 0, 1, 1000), end
    # lost at the release's MICR read back, after the line read deasserted: one unflagged loss, kept through the
    # re-arm at the next poll
    name = ('M40 armed, int_poll 0 written, lost at the release\'s MICR read back, 1 written before the next poll, '
            'back at 10 s')
    end = pin.polls(name)[-1][1]
    assert (end['downs'], end['flagged'], end['unflagged'], end['unsampled'], end['ups'], end['carrier']) == \
        (1, 0, 1, 0, 1, 1), end
    # a failed line read is no level: the loss at that poll unsampled, found there; the next poll reads the line
    for name in ('M40 armed, lost at 5.1 s, int_poll 0 written, the line read failing at the next poll, back at 10 s',
                 'M40 armed, lost at 5.1 s, the line read failing at the next poll, back at 10 s'):
        polls = pin.polls(name)
        down = first(polls, 'downs', 1)
        end = polls[-1][1]
        assert (end['flagged'], end['unflagged'], end['unsampled'], end['downs'], end['ups'], end['carrier']) == \
            (0, 0, 1, 1, 1, 1) and down['t_ms'] - 5100 <= 250, (name, down, end)
    # the line read failing for 15 s, the link up: every poll full, neither an event nor a safety poll; 8 at 250 ms,
    # then a second apart; skipping again once the line reads
    failing = pin.polls('M40 the line read failing from 5 s to 20 s, the link up')
    unread, read = phase(failing, 'failing'), phase(failing, 'read')
    gaps = [b['t_ms'] - a['t_ms'] for a, b in zip(unread, unread[1:])]
    assert gaps[:8] == [250] * 7 + [1000] and set(gaps[8:]) == {1000}, gaps
    assert all(p['n_reads'] > 0 and (p['event'], p['safety']) == (unread[0]['event'], unread[0]['safety'])
               for p in unread[1:]) and unread[-1]['full_runs'] == 1, unread[-1]
    assert read[-1]['skipped'] > unread[-1]['skipped'] and all(p['downs'] == 0 and p['carrier'] == 1
                                                              for _, p in failing), read[-1]
    # through a port cycle: the arm fails for the line not read, not for a level
    cycled = phase(pin.polls('M40 the line read failing at a port cycle at 5 s'), 'cycled')
    assert (cycled[0]['int_state'], cycled[0]['arm_failures']) == (2, 1) and \
        'line not read' in cycled[0]['log'], cycled[0]
    over = [sc for (m, sc), (_, ps) in pin.runs.items() if m == 'pin'
            and int(ps[-1][1]['flagged']) + int(ps[-1][1]['unflagged']) + int(ps[-1][1]['unsampled']) >
            int(ps[-1][1]['downs'])]
    assert not over, over
    nopin = [sc for (m, sc), (_, ps) in pin.runs.items() if m != 'pin' and ps
             and (ps[-1][1].get('flagged', '0'), ps[-1][1].get('unflagged', '0'), ps[-1][1].get('unsampled', '0'))
             != ('0', '0', '0')]
    assert not nopin, nopin
    return (f'M40 at every poll each reported loss in one counter, by the line read first; the {len(events)} M4 '
            'losses flagged, M11\'s two unflagged; at the poll after a write, armed: by the line (flagged), not '
            'armed: unsampled; one loss across the switch with 0xa802 and 0x5e05 at the re-arm: up at 1000 full, '
            'one down, one flagged; lost at the release\'s read back: unflagged; a failed line read: unsampled, '
            'the poll full, 8 at 250 ms then a second apart while it fails; never without the pin')


@case
def m41(pin):
    """M41 a forced link with the pin: polls skipped, a loss read within a tick, the MAC's mode checked"""
    skipped, lates = [], []
    for speed, duplex in ((10, 'full'), (100, 'full'), (10, 'half'), (100, 'half')):
        name = f'M41 forced {speed} {duplex}, a loss at 30.1 s, back at 40 s'
        polls, nopin = pin.polls(name), pin.polls(name, 'no pin')
        idle = [p for _, p in polls if p['t_ms'] < 30000]
        assert idle[-1]['skipped'] > 100 and idle[-1]['safety'] <= 4 and idle[-1]['int_state'] == 1, idle[-1]
        down, nodown = first(polls, 'downs', 1), first(nopin, 'downs', 1)
        late = down['t_ms'] + down['wait'] - 30100
        assert 0 < late <= 250 and late <= nodown['t_ms'] + nodown['wait'] - 30100, (late, nodown)
        back = first(polls, 'ups', 1)
        end = polls[-1][1]
        assert back['t_ms'] - 40000 <= 1000 and (end['carrier'], end['mac'], end['mac_duplex'], end['flagged'],
                                                 end['count_bad']) == (1, speed, duplex == 'full', 1, 0), end
        skipped.append(idle[-1]['skipped'])
        lates.append(late)
    # an idle hour: 8 reads a safety poll with the pin (genphy's shortcut for a link kept up is for
    # autonegotiation only: CTRL1000, STAT1000 and BMCR again too), 7 a poll without
    hour = pin.polls('M41 forced 100 full, idle an hour')[-1][1]
    nohour = pin.polls('M41 forced 100 full, idle an hour', 'no pin')[-1][1]
    assert (hour['all_reads'], hour['safety'], hour['event'], hour['unconfirmed']) == (8 * 360, 360, 0, 0), hour
    assert (nohour['all_reads'], nohour['n_reads'], nohour['r_bmcr'], nohour['r_ctrl1000'], nohour['r_stat1000']) == \
        (7 * 3600, 7, 2, 1, 1), nohour
    # the pin's event lost: the loss found at the next safety poll, unflagged
    polls = pin.polls('M41 forced 100 full, the pin stuck deasserted, a loss at 30.3 s, back at 50 s')
    down, end = first(polls, 'downs', 1), polls[-1][1]
    assert 9000 < down['t_ms'] - 30300 <= 10250 and (down['flagged'], down['unflagged'], down['unsampled'],
                                                     down['missed']) == (0, 1, 0, 1), down
    assert (end['carrier'], end['mac'], end['count_bad']) == (1, 100, 0), end
    unseen = down['t_ms'] - 30300
    # a safety poll's PHYSTS not resolved, or one sample at another mode: the link kept, not confirmed, the
    # next tick full and confirming
    for name, reads in (('M41 forced 100 full, PHYSTS 0x6702 (not resolved) at a safety poll', 1),
                        ('M41 forced 100 full, one PHYSTS sample at 100 half at a safety poll', 2),
                        ('M41 forced 100 full, one PHYSTS sample at 10 full (0x2f02) at a safety poll', 2),
                        ('M41 forced 100 full, PHYSTS 0x4f02 at a safety poll, read again 0x4702 (bit 11 clear)', 2)):
        polls = pin.polls(name)
        i = [k for k, (_, p) in enumerate(polls) if p['unconfirmed']][0]
        hit, after, end = polls[i][1], polls[i + 1][1], polls[-1][1]
        assert (hit['link'], hit['carrier'], hit['mac'], hit['mac_duplex'], hit['r_physts'], hit['next_ms']) == \
            (1, 1, 100, 1, reads, 250), (name, hit)
        assert after['t_ms'] - hit['t_ms'] == 250 and after['n_reads'] and after['unconfirmed'] == 1, (name, after)
        assert (end['downs'], end['mismatch'], end['unconfirmed'], end['carrier']) == (0, 0, 1, 1), (name, end)
    # the PHY at 100 half with its link kept: the pin's event, the mode check takes the link down (flagged:
    # the pin signalled it), up at 100 half; without the pin the MAC stays at full
    name = 'M41 forced 100 full, the PHY at 100 half from 30.1 s, the link kept'
    polls, nopin = pin.polls(name), pin.polls(name, 'no pin')[-1][1]
    down, back = first(polls, 'mismatch', 1), first(polls, 'ups', 1)
    assert down['t_ms'] - 30100 <= 250 and (down['carrier'], down['downs'], down['flagged'], down['event']) == \
        (0, 1, 1, 1), down
    assert back['t_ms'] - down['t_ms'] <= 1000 and (back['mac'], back['mac_duplex']) == (100, 0), back
    assert (nopin['carrier'], nopin['mac'], nopin['mac_duplex'], nopin['downs']) == (1, 100, 1, 0), nopin
    # ethtool -s 100 half, the link kept: the mode check at the set-up's poll takes the link down (unsampled: the
    # line deasserted before the set-up), up at 100 half a second later; without the pin the MAC stays at full
    name = 'M41 forced 100 full, ethtool -s 100 half at 30 s, the link kept'
    polls, nopin = pin.polls(name), pin.polls(name, 'no pin')[-1][1]
    at, back = [p for step, p in polls if step == 'ethtool -s'][0], first(polls, 'ups', 1)
    assert (at['mismatch'], at['carrier'], at['downs'], at['flagged'], at['unsampled']) == (1, 0, 1, 0, 1), at
    assert back['t_ms'] - at['t_ms'] == 1000 and (back['mac'], back['mac_duplex']) == (100, 0), back
    assert (nopin['carrier'], nopin['mac'], nopin['mac_duplex'], nopin['downs']) == (1, 100, 1, 0), nopin
    return (f'M41 a forced 10 or 100 link, full or half, with the pin: {min(skipped)} polls or more skipped in 30 s, '
            f'a loss read {max(lates)} ms after it at most (no 0050 wait with autonegotiation off), back within a '
            'second at its mode, counted as flagged; an idle hour 8 reads a safety poll (2880, 25200 without the '
            f'pin); a loss the pin missed found {unseen} ms later at a safety poll, unflagged; PHYSTS not resolved or '
            'one sample at 100 half: the link kept, the next tick full; the PHY at 100 half, or ethtool -s 100 half, '
            'with the link kept: down at once, up at 100 half within a second (the MAC kept at full without the pin)')


SWITCHES = (
    # name, flagged, unflagged, unsampled at the end
    ('M42 forced 100 full to autonegotiation, a loss, a poll first', 1, 0, 0),
    ('M42 forced 100 full to autonegotiation, a loss, the set-up first', 1, 0, 0),
    ('M42 autonegotiation to forced 100 full, a loss, a poll first', 1, 0, 0),
    ('M42 autonegotiation to forced 100 full, a loss, the set-up first', 1, 0, 0),
    ('M42 forced 100 full to autonegotiation, no loss', 0, 0, 1),
    ('M42 autonegotiation to forced 100 full, no loss', 0, 0, 1),
    ('M42 forced 100 full to autonegotiation, a loss, the set-up first, its line read failing', 0, 0, 1),
)


@case
def m42(pin):
    """M42 ethtool -s switching autonegotiation, a loss before or none: each loss counted once, by the line"""
    for name, flagged, unflagged, unsampled in SWITCHES:
        polls = pin.polls(name)
        at = [p for step, p in polls if step == 'ethtool -s'][0]
        end = polls[-1][1]
        last = [p for _, p in polls if p['t_ms'] >= 50000]
        assert (end['flagged'], end['unflagged'], end['unsampled'], end['count_bad'], end['ups']) == \
            (flagged, unflagged, unsampled, 0, 1), (name, end)
        # the set-up's poll counts the loss when no poll came first
        assert at['flagged'] + at['unsampled'] == 1 or 'a poll first' in name, (name, at)
        assert (end['carrier'], end['mac'], end['mac_duplex'], end['int_state'], end['aneg']) == \
            (1, 100, 1, 1, 'to autonegotiation' in name), (name, end)
        assert last[-1]['skipped'] - last[0]['skipped'] > 30, (name, last[0], last[-1])
    return ('M42 ethtool -s from a forced link to autonegotiation and back, with the pin: a loss the pin signalled '
            'counted once as flagged, found at a poll before the set-up or at the set-up\'s own poll (the line read '
            'before its writes; that read failing: unsampled); the set-up\'s own restart, with no loss, counted as '
            'unsampled; the link back at '
            '100 full, the pin armed, polls skipped again')


def pin_checks(runs, run_name):
    """Each case of a driver with the pin: its line if it passes, or the AssertionError's text."""
    pin = Pin(runs, run_name)
    pin.logs = run.logs[run_name]
    results = {}
    for fn in CASES:
        label = fn.__doc__.split()[0]
        try:
            results[label] = (True, fn(pin))
        except (AssertionError, KeyError, IndexError) as e:
            results[label] = (False, f'{type(e).__name__}: {str(e)[:300]}')
    return results


results = pin_checks(fixed, 'patched')
for label, (ok, line) in results.items():
    print(f'PASS dp83867: {line}' if ok else f'FAIL dp83867: {label}: {line}')
if not all(ok for ok, _ in results.values()):
    sys.exit('FAIL dp83867: 0055, as above')

# the driver without 0056 fails M37 (4.0.4's issue without the pin, 0055's down and up with it) and I1 (4.0.4's
# false link-ups), and no other case
runs_0055, _ = run('without-0056', drv_0055, False)
no_0056 = {label for label, (ok, _) in pin_checks(runs_0055, 'without-0056').items() if not ok}
assert no_0056 - {'M39', 'M40', 'M41', 'M42'} == {'M37', 'I1'}, no_0056     # M39, M40: 0057's; M41, M42: 0058's
nopin = runs_0055[('no pin', 'M37 link up at 100 after the PHYSTS read of a poll, from no link')][1][-1][1]
assert (nopin['carrier'], nopin['mac'], nopin['mac_duplex']) == ('1', '10', '0'), nopin
nopin = runs_0055[('no pin', STALE % 'back at 100')][1][-1][1]
assert (nopin['carrier'], nopin['mac'], nopin['mac_duplex'], nopin['wire_speed']) == ('1', '1000', '1', '100'), nopin
print('PASS dp83867: the driver without 0056 fails M37 and I1 only, M39 to M42 (0057, 0058) left out: without the pin the MAC keeps 10 half to 180 s, '
      'or 1000 full on a link back at 100 whose dead-wire PHYSTS was 0xa802, and a missed BMSR read brings a link '
      'that is down up')


# the driver without 0057 fails M39 (the switch read at probe only) and M40 (no loss counters), and no other case
# but I1 through one M40 row: the loss planned at the release's MICR read back, a read that driver never makes
runs_0056, _ = run('without-0057', drv_0056, False)
no_0057 = {label for label, (ok, _) in pin_checks(runs_0056, 'without-0057').items() if not ok}
# M41, M42: 0058's rows; I1 through one M40 row only: the loss planned at the release's MICR read back, a read
# that driver never makes
assert no_0057 - {'M41', 'M42'} == {'M39', 'M40', 'I1'}, no_0057
unfired_0056 = [sc for (m, sc), (_, ps) in runs_0056.items() if m == 'pin' and ps[-1][1]['unfired'] != '0'
                and not sc.startswith(('M41', 'M42'))]
assert unfired_0056 == ['M40 armed, int_poll 0 written, lost at the release\'s MICR read back, 1 written before the '
                        'next poll, back at 10 s'], unfired_0056
assert not [sc for (m, sc), (_, ps) in runs_0056.items() if m == 'pin' and not sc.startswith(('M41', 'M42')) and
            (ps[-1][1]['i1_bad'], ps[-1][1]['skip_bad']) != ('0', '0')]
print('PASS dp83867: the driver without 0057 fails M39 and M40 only (and I1 at the M40 row whose loss is planned at '
      'the release\'s read back, never made), M41 and M42 (0058) left out: int_poll 0 at run time leaves the pin '
      'armed, and no loss is counted by how it was found')
# the driver without 0058 fails M41 (a forced link read in full every second, its mode not checked) and M42 (a
# loss found at a set-up's poll not counted by the line), and no other but I1 through one M41 row: the second
# PHYSTS read planned for its mode check, which that driver never makes with autonegotiation off
runs_0057, _ = run('without-0058', drv_0057, False)
no_0058 = {label for label, (ok, _) in pin_checks(runs_0057, 'without-0058').items() if not ok}
assert no_0058 == {'M41', 'M42', 'I1'}, no_0058
late_0057 = [sc for (m, sc), (_, ps) in runs_0057.items() if m == 'pin' and sc[0] == 'M' and sc[1].isdigit() and
             (ps[-1][1]['unfired'], ps[-1][1]['unread'], ps[-1][1]['pending']) != ('0', '0', '0')]
assert late_0057 == ['M41 forced 100 full, PHYSTS 0x4f02 at a safety poll, read again 0x4702 (bit 11 clear)'], late_0057
assert not [sc for (m, sc), (_, ps) in runs_0057.items() if m == 'pin' and
            (ps[-1][1]['i1_bad'], ps[-1][1]['skip_bad']) != ('0', '0')]
print('PASS dp83867: the driver without 0058 fails M41 and M42 only (and I1 at the M41 row whose second PHYSTS read '
      'it never makes): a forced link is read in full every second, and a loss the pin signalled before an '
      'ethtool -s set-up is counted as unsampled')


# X1 to X25 (0055), X26, X27, X33 to X37, X49 to X52 and X61 to X63 (0056), X28 to X30, X38 to X41 and X53 to
# X60 (0057) and X31, X32, X42 to X48 and X64 to X66 (0058): a driver without one of the rules fails the named
# cases
# (config_init's call of dp83867_int_poll_setup is checked against the harness's above: the harness stands for it)
def failing(name, text):
    """The cases this driver fails: the harness, M1, or the labels of pin_checks."""
    try:
        runs, _ = run(name, text, False)
    except subprocess.CalledProcessError:
        return {'the harness'}
    failed = {label for label, (ok, _) in pin_checks(runs, name).items() if not ok}
    if m1_lines(name) != m1_lines('without-0055'):
        failed.add('M1')
    return failed


# 0058's read of the line before a set-up at PHY_UP (dp83867_config_aneg)
UP_SAMPLE = ('\tdp83867->int_up_asserted = dp83867->int_gpio && dp83867->int_armed &&\n'
             '\t\t\t\t   phydev->state == PHY_UP && phydev->link &&\n'
             '\t\t\t\t   gpiod_get_value_cansleep(dp83867->int_gpio) > 0;\n')
MUTANTS = (
    # 0xffff, and a read error, have the speed code 11 too: X1 takes out all three tests, X2 the speed code's
    ('X1', 'a sample confirms without the validity test', ('M30',),
     [('\tif (physts < 0 || physts == 0xffff ||\n\t    (physts & DP83867_PHYSTS_1000 && physts & DP83867_PHYSTS_100) ||\n',
       '\tif (\n')]),
    ('X2', 'the decoder accepts speed code 11', ('M30',),
     [('\t    (physts & DP83867_PHYSTS_1000 && physts & DP83867_PHYSTS_100) ||\n', '')]),
    ('X3', 'a sample confirms without the link and resolved bits', ('M31',),
     [('\t    (physts & DP83867_PHYSTS_1000 && physts & DP83867_PHYSTS_100) ||\n\t    !(physts & DP83867_PHYSTS_LINK) ||\n'
       '\t    !(physts & DP83867_PHYSTS_RESOLVED))\n',
       '\t    (physts & DP83867_PHYSTS_1000 && physts & DP83867_PHYSTS_100))\n')]),
    ('X4', 'a poll that is not confirming sets the 10 s deadline', ('M31', 'M34'),
     [('\tdp83867->int_next_full = jiffies;\n\tif (confirmed)\n\t\tdp83867->int_next_full += DP83867_INT_SAFETY_S * HZ;\n',
       '\tdp83867->int_next_full = jiffies + DP83867_INT_SAFETY_S * HZ;\n')]),
    ('X5', 'the mode check only when armed', ('M30',),
     [('\tif (!ret && old_link && phydev->link) {\n', '\tif (!ret && dp83867->int_armed && old_link && phydev->link) {\n')]),
    ('X6', 'a mismatch on one sample', ('M36',),
     [('\t\t} else if (shown &&\n\t\t\t   dp83867_physts_again(phydev, speed, duplex)) {\n', '\t\t} else if (shown) {\n')]),
    ('X7', 'the MAC\'s mode record not kept across PHY_UP', ('M25',),
     [('\tif (old_link) {\n\t\tdp83867->link_up_speed = up_speed;\n', '\tif (false) {\n\t\tdp83867->link_up_speed = up_speed;\n')]),
    ('X8', 'no CFG3 write after the soft reset', ('M32',),
     [('\tif (dp->int_gpio)\n\t\tdp83867_int_output_set(phydev, DP83867_CFG3_INT_OE);\n', '')]),
    ('X9', 'the failed arm clears INT_OE', ('M32', 'M33'),
     [('\tcfg3 = !dp83867_int_output_set(phydev, DP83867_INT_POLL_CFG3);\n',
       '\tcfg3 = !phy_write(phydev, DP83867_CFG3, DP83867_CFG3_ROBUST_AUTO_MDIX);\n')]),
    ('X10', 'the arm calls the power-up helper', ('M33',),
     [('\twhy = "ISR not read";\n', '\tif (dp83867_int_output_powerup(phydev))\n\t\tgoto fail;\n\twhy = "ISR not read";\n')]),
    ('X11', 'no run limit', ('M35',),
     [('\t       dp83867->int_full_run < DP83867_INT_RUN_MAX ?\n', '\t       dp83867->int_full_run < ~0U ?\n')]),
    ('X12', 'the gate open with the link down', ('M5', 'M14'),
     [('\treturn dp83867->int_armed && phydev->state == PHY_RUNNING &&\n\t       phydev->link;\n',
       '\treturn dp83867->int_armed &&\n\t       (phydev->state == PHY_RUNNING || phydev->state == PHY_NOLINK);\n')]),
    ('X13', 'the status read before ISR', ('M7',),
     [('\tisr = phy_read(phydev, MII_DP83867_ISR);\n\tif (isr >= 0 && (isr & MII_DP83867_MICR_RESERVED))\n'
       '\t\tdp83867->int_isr_invalid++;\n', ''),
      ('\tret = dp83867_read_status(phydev);\n\tif (old_link) {\n',
       '\tret = dp83867_read_status(phydev);\n\tisr = phy_read(phydev, MII_DP83867_ISR);\n'
       '\tif (isr >= 0 && (isr & MII_DP83867_MICR_RESERVED))\n\t\tdp83867->int_isr_invalid++;\n\tif (old_link) {\n')]),
    ('X14', 'a poll skipped without reading the line', ('M4',),
     [('\tif (line)\n\t\treturn DP83867_INT_POLL_EVENT;\n', '')]),
    ('X16', 'the clean-up\'s outcome ignored', ('M12', 'M38'),
     [('\tdp83867->int_released = !held;\n\tdp83867->int_arm_failures++;\n',
       '\tdp83867->int_released = true;\n\tdp83867->int_arm_failures++;\n')]),
    ('X17', 'the clean-up\'s MICR not read back', ('M38',),
     [('\t\tif (!phy_write(phydev, MII_DP83867_MICR, 0))\n\t\t\tmicr = phy_read(phydev, MII_DP83867_MICR);\n',
       '\t\tif (!phy_write(phydev, MII_DP83867_MICR, 0))\n\t\t\tmicr = 0;\n')]),
    ('X18', 'the clean-up\'s MICR written once', ('M38',),
     [('\tfor (tries = 0; tries < 3 && micr != 0; tries++) {\n', '\tfor (tries = 0; tries < 1 && micr != 0; tries++) {\n')]),
    ('X19', 'no CFG3 write in the clean-up', ('M38',),
     [('\tcfg3 = !dp83867_int_output_set(phydev, DP83867_INT_POLL_CFG3);\n', '\tcfg3 = true;\n')]),
    ('X20', 'A6 tried once', ('M38',),
     [('\tfor (tries = 0; tries < 3 && micr != DP83867_INT_POLL_MICR; tries++) {\n',
       '\tfor (tries = 0; tries < 1 && micr != DP83867_INT_POLL_MICR; tries++) {\n')]),
    ('X21', 'a sample confirms without the resolved bit', ('M30',),
     [('\t    !(physts & DP83867_PHYSTS_LINK) ||\n\t    !(physts & DP83867_PHYSTS_RESOLVED))\n',
       '\t    !(physts & DP83867_PHYSTS_LINK))\n')]),
    ('X22', 'a change at a safety poll counted only with ISR\'s link bit', ('M29',),
     [('\tif (kind == DP83867_INT_POLL_SAFETY && phydev->link != old_link)\n',
       '\tif (kind == DP83867_INT_POLL_SAFETY && phydev->link != old_link &&\n'
       '\t    isr >= 0 && isr & MII_DP83867_MICR_LINK_STS_CHNG_INT_EN)\n')]),
    ('X23', 'the probe takes the pin with int_poll 0', ('P1', 'M2'),
     [('\tif (!(atomic_read(&dp83867_int_poll) & DP83867_INT_POLL_ON) ||\n\t    !of_property_present(',
       '\tif (!of_property_present(')]),
    ('X24', 'a skip once the next full poll is due', ('I1',),
     [('\tif (time_before(jiffies, dp83867->int_next_full))\n\t\treturn DP83867_INT_POLL_SKIP;\n',
       '\tif (time_before(jiffies, dp83867->int_next_full + HZ))\n\t\treturn DP83867_INT_POLL_SKIP;\n')]),
    ('X25', 'the arm writes another register', ('M33',),
     [('\twhy = "ISR not read";\n', '\tphy_write(phydev, MII_CTRL1000, 0x1e00);\n\twhy = "ISR not read";\n')]),
    ('X26', 'a link coming up not read again', ('M37',),
     [('\t\tif (tries)\n\t\t\tphysts = phy_read(phydev, MII_DP83867_PHYSTS);\n\t\tvalues[tries] = physts;\n',
       '\t\tvalues[tries] = physts;\n')]),
    ('X27', 'a link coming up not held when no value counts', ('M37',),
     [('\tdp83867->link_up_held++;\n\tphydev->link = 0;\n', '\tdp83867->link_up_held++;\n')]),
    ('X33', 'no bound on the held polls', ('M37',),
     [('\tif (++dp83867->link_up_holds > DP83867_LINK_UP_HOLDS) {\n',
       '\tif (false && ++dp83867->link_up_holds > DP83867_LINK_UP_HOLDS) {\n')]),
    ('X34', 'the decoder without the link bit', ('M37',),
     [('\t    !(physts & DP83867_PHYSTS_LINK) ||\n', '')]),
    ('X35', 'one valid PHYSTS value trusted at a link-up', ('M37',),
     [('\t\t\tif ((speed == phydev->speed && duplex == phydev->duplex) ||\n', '\t\t\tif (true ||\n')]),
    ('X36', 'phylib\'s mode given to the MAC at a link-up', ('M37',),
     [('\t\tstatus = dp83867_link_up_mode(phydev, status);\n',
       '\t\tstatus = dp83867_link_up_mode(phydev, status);\n'
       '\t\tif (phydev->link && phydev->speed > 0)\n'
       '\t\t\tstatus = (status & 0x1fff) |\n'
       '\t\t\t\t (phydev->speed == SPEED_1000 ? DP83867_PHYSTS_1000 :\n'
       '\t\t\t\t  phydev->speed == SPEED_100 ? DP83867_PHYSTS_100 : 0) |\n'
       '\t\t\t\t (phydev->duplex == DUPLEX_FULL ? DP83867_PHYSTS_DUPLEX : 0);\n')]),
    ('X37', 'a value counted only at phylib\'s mode', ('M37',),
     [('\t\t\t    (speed == prev_speed && duplex == prev_duplex)) {\n',
       '\t\t\t    (false && speed == prev_speed && duplex == prev_duplex)) {\n')]),
    ('X28', 'the switch read at set-up only', ('M39',),
     [('\tif (word != dp83867->int_switch) {\n', '\tif (false && word != dp83867->int_switch) {\n')]),
    ('X29', 'the switch off clears INT_OE', ('M39',),
     [('\theld = dp83867_int_poll_release(phydev);\n\tdp83867->int_released = !held;\n\tif (held)\n'
       '\t\tphydev_err(phydev, "INT/PWDN pin switched off',
       '\theld = dp83867_int_poll_release(phydev);\n\tphy_write(phydev, DP83867_CFG3, DP83867_CFG3_ROBUST_AUTO_MDIX);\n'
       '\tdp83867->int_released = !held;\n\tif (held)\n\t\tphydev_err(phydev, "INT/PWDN pin switched off')]),
    ('X30', 'a loss at a safety poll counted as flagged', ('M40',),
     [('\t\tif (found == DP83867_INT_POLL_EVENT)\n\t\t\tdp83867->int_link_down_flagged++;\n',
       '\t\tif (found != DP83867_INT_POLL_FULL)\n\t\t\tdp83867->int_link_down_flagged++;\n')]),
    ('X38', 'the line not read at the poll after a write', ('M40',),
     [('\t\tdp83867_int_poll_setup(phydev, word);\n\t\tkind = DP83867_INT_POLL_FULL;\n',
       '\t\tfound = DP83867_INT_POLL_FULL;\n\t\tdp83867_int_poll_setup(phydev, word);\n\t\tkind = DP83867_INT_POLL_FULL;\n')]),
    ('X39', 'a write of the same value not seen', ('M39',),
     [('\tif (word != dp83867->int_switch) {\n',
       '\tif ((word ^ dp83867->int_switch) & DP83867_INT_POLL_ON) {\n')]),
    ('X40', 'a loss with the line not read not counted', ('M40',),
     [('\t\telse\n\t\t\tdp83867->int_link_down_unsampled++;\n', '')]),
    ('X41', 'a flagged loss counted only with ISR read', ('M40',),
     [('\t\t\tdp83867->int_link_down_flagged++;\n', '\t\t\tdp83867->int_link_down_flagged += isr != 0xffff;\n')]),
    ('X31', 'the gate with autonegotiation on only', ('M41',),
     [('\t       phydev->link;\n', '\t       phydev->link && phydev->autoneg == AUTONEG_ENABLE;\n')]),
    ('X32', 'the mode check with autonegotiation on only', ('M41',),
     [('\tif (!ret && old_link && phydev->link) {\n',
       '\tif (!ret && old_link && phydev->link && phydev->autoneg == AUTONEG_ENABLE) {\n')]),
    # forced-only defects (each passed round 1's cases): a loss at a safety poll counted, PHYSTS's resolved bit
    # read, the duplex compared, a second sample needed, the check made at PHY_UP
    ('X42', 'a forced link\'s loss at a safety poll not counted as unflagged', ('M41',),
     [('\t\telse if (found == DP83867_INT_POLL_SAFETY)\n',
       '\t\telse if (found == DP83867_INT_POLL_SAFETY && phydev->autoneg == AUTONEG_ENABLE)\n')]),
    ('X43', 'a forced link\'s PHYSTS taken as resolved', ('M41',),
     [('\t\tshown = dp83867_physts_up(dp83867->physts, &speed, &duplex);\n',
       '\t\tshown = dp83867_physts_up(dp83867->physts | (phydev->autoneg == AUTONEG_DISABLE ?\n'
       '\t\t\t\t\t DP83867_PHYSTS_RESOLVED : 0), &speed, &duplex);\n')]),
    ('X44', 'a forced link\'s duplex not compared', ('M41',),
     [('\t\tif (shown && speed == up_speed && duplex == up_duplex) {\n',
       '\t\tif (shown && speed == up_speed &&\n'
       '\t\t    (duplex == up_duplex || phydev->autoneg == AUTONEG_DISABLE)) {\n')]),
    ('X45', 'a forced link taken down on one sample', ('M41',),
     [('\t\t} else if (shown &&\n\t\t\t   dp83867_physts_again(phydev, speed, duplex)) {\n',
       '\t\t} else if (shown && (phydev->autoneg == AUTONEG_DISABLE ||\n'
       '\t\t\t   dp83867_physts_again(phydev, speed, duplex))) {\n')]),
    ('X46', 'a forced link\'s mode not checked at PHY_UP', ('M41',),
     [('\tif (!ret && old_link && phydev->link) {\n',
       '\tif (!ret && old_link && phydev->link &&\n'
       '\t    !(phydev->autoneg == AUTONEG_DISABLE && phydev->state == PHY_UP)) {\n')]),
    # the line before a set-up at PHY_UP: not used, or read after the set-up's writes
    ('X47', 'a loss at a set-up\'s poll not counted by the line read before it', ('M42',),
     [('\tif (found == DP83867_INT_POLL_FULL && dp83867->int_up_asserted)\n'
       '\t\tfound = DP83867_INT_POLL_EVENT;\n', '')]),
    ('X48', 'the line read after the set-up\'s writes', ('M42',),
     [(UP_SAMPLE, ''),
      ('\treturn genphy_config_aneg(phydev);\n', '\tret = genphy_config_aneg(phydev);\n' + UP_SAMPLE + '\treturn ret;\n')]),
    # round 3: a forced mode compared without its speed; bit 11 taken as set at a forced re-read; a failed line
    # read before a set-up taken as asserted
    ('X64', 'a forced mode compared without its speed', ('M41',),
     [('\t\tif (shown && speed == up_speed && duplex == up_duplex) {\n',
       '\t\tif (shown && (speed == up_speed || phydev->autoneg == AUTONEG_DISABLE) &&\n'
       '\t\t    duplex == up_duplex) {\n')]),
    ('X65', 'bit 11 taken as set at a forced re-read', ('M41',),
     [('\treturn dp83867_physts_up(phy_read(phydev, MII_DP83867_PHYSTS),\n',
       '\treturn dp83867_physts_up(phy_read(phydev, MII_DP83867_PHYSTS) |\n'
       '\t\t\t\t (phydev->autoneg == AUTONEG_DISABLE ? DP83867_PHYSTS_RESOLVED : 0),\n')]),
    ('X66', 'a failed line read before a set-up taken as asserted', ('M42',),
     [(UP_SAMPLE, UP_SAMPLE.replace(' > 0;', ';'))]),
    # 0057 round 3: an unflagged loss at the poll after a write (Astra's three), the switch's value read apart from
    # its count, a failed line read taken for a level or kept out of the run
    ('X53', 'an unflagged loss not counted at a full poll', ('M40',),
     [('\t\t\tdp83867->int_link_down_unflagged++;\n',
       '\t\t\tdp83867->int_link_down_unflagged += kind != DP83867_INT_POLL_FULL;\n')]),
    ('X54', 'the line deasserted at the poll after a write taken as not read', ('M40',),
     [('\t\t\t!line ? DP83867_INT_POLL_SAFETY : DP83867_INT_POLL_FULL;\n',
       '\t\t\t!line ? DP83867_INT_POLL_FULL : DP83867_INT_POLL_FULL;\n')]),
    ('X55', 'the line deasserted at the poll after a write taken as asserted', ('M40',),
     [('\t\t\t!line ? DP83867_INT_POLL_SAFETY : DP83867_INT_POLL_FULL;\n',
       '\t\t\t!line ? DP83867_INT_POLL_EVENT : DP83867_INT_POLL_FULL;\n')]),
    ('X56', 'the set-up reads the switch\'s value again', ('M39',),
     [('\tif (switch_word & DP83867_INT_POLL_ON) {\n',
       '\tif (atomic_read(&dp83867_int_poll) & DP83867_INT_POLL_ON) {\n')]),
    ('X57', 'a failed line read taken as asserted at a gated poll', ('M40',),
     [('\tif (line < 0)\n\t\treturn DP83867_INT_POLL_UNREAD;\n', '')]),
    ('X58', 'a failed line read taken as asserted at the poll after a write', ('M40',),
     [('\t\tfound = line > 0 ? DP83867_INT_POLL_EVENT :\n', '\t\tfound = line ? DP83867_INT_POLL_EVENT :\n')]),
    ('X59', 'a poll with a failed line read out of the run', ('M40',),
     [('\t\treturn DP83867_INT_POLL_UNREAD;\n', '\t\treturn DP83867_INT_POLL_FULL;\n')]),
    ('X60', 'a failed line read taken for a level at an arm step', ('M40',),
     [('\tif (line < 0)\n\t\treturn "line not read";\n', '')]),
    # the hold limit (0056 round 3): the duplex phylib's, phylib's duplex not compared, the last value taken, the
    # link bit not needed
    ('X49', 'a value counted with phylib\'s duplex', ('M37',),
     [('\t\t\t\tdp83867->link_up_holds = 0;\n\t\t\t\treturn physts;\n',
       '\t\t\t\tdp83867->link_up_holds = 0;\n\t\t\t\treturn phydev->speed > 0 ?\n'
       '\t\t\t\t       (physts & ~DP83867_PHYSTS_DUPLEX) |\n'
       '\t\t\t\t       (phydev->duplex == DUPLEX_FULL ? DP83867_PHYSTS_DUPLEX : 0) : physts;\n')]),
    ('X50', 'a value counted at phylib\'s speed alone', ('M37',),
     [('\t\t\tif ((speed == phydev->speed && duplex == phydev->duplex) ||\n',
       '\t\t\tif (speed == phydev->speed ||\n')]),
    ('X51', 'the last value read taken at the hold limit', ('M37',),
     [('\t\ti = dp83867_physts_agree(values);\n',
       '\t\ti = values[2] != 0xffff ? 2 : values[1] != 0xffff ? 1 : 0;\n')]),
    ('X52', 'a value with no link taken at the hold limit', ('M37',),
     [('\t       dp83867_physts_up(physts | DP83867_PHYSTS_RESOLVED, speed, duplex);\n',
       '\t       dp83867_physts_up(physts | DP83867_PHYSTS_RESOLVED | DP83867_PHYSTS_LINK,\n'
       '\t\t\t\t speed, duplex);\n')]),
    # the agreement at the hold limit: no comparison, the duplex not compared, adjacent values only
    ('X61', 'any two linked values taken as agreeing at the hold limit', ('M37',),
     [('\t\t\t\t\t\t  &again_duplex) &&\n\t\t\t    again_speed == speed && again_duplex == duplex)\n',
       '\t\t\t\t\t\t  &again_duplex))\n')]),
    ('X62', 'the duplex not compared at the hold limit', ('M37',),
     [('\t\t\t    again_speed == speed && again_duplex == duplex)\n', '\t\t\t    again_speed == speed)\n')]),
    ('X63', 'only adjacent values compared at the hold limit', ('M37',),
     [('\t\tfor (j = i + 1; j < 3; j++)\n', '\t\tfor (j = i + 1; j < i + 2; j++)\n')]),
    ('X15', '0053 off with the pin', ('M14',),
     [('\tunsigned int holdoff;\n\n\tif (physts != 0xffff || id != 0xffff || phydev->link) {\n',
       '\tunsigned int holdoff;\n\n\tif (dp83867->int_gpio)\n\t\treturn;\n'
       '\tif (physts != 0xffff || id != 0xffff || phydev->link) {\n')]),
)
OWNER = {**{x: '0056' for x in ('X26', 'X27', 'X33', 'X34', 'X35', 'X36', 'X37', 'X49', 'X50', 'X51', 'X52',
                                 'X61', 'X62', 'X63')},
         **{x: '0057' for x in ('X28', 'X29', 'X30', 'X38', 'X39', 'X40', 'X41', 'X53', 'X54', 'X55', 'X56', 'X57',
                                 'X58', 'X59', 'X60')},
         **{x: '0058' for x in ('X31', 'X32', 'X42', 'X43', 'X44', 'X45', 'X46', 'X47', 'X48', 'X64', 'X65', 'X66')}}
for x, what, named, edits in MUTANTS:
    owner = OWNER.get(x, '0055')
    text = drv
    for old, new in edits:
        assert text.count(old) == 1, (x, old)
        text = text.replace(old, new)
    failed = failing(x, text)
    assert set(named) <= failed, f'{owner} with {x} ({what}) fails {sorted(failed)}, not {named}'
    print(f'PASS dp83867: {owner} with {x}, {what}, fails {", ".join(named)}'
          + (f' (and {", ".join(sorted(failed - set(named)))})' if failed - set(named) else ''))
