#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The device tree check picks its rules by the PHY ID: DP83867, RTL8211F, and no other.

Usage: python3 validation/pb2-tsn/test-phy-dt.py WORKDIR
Runs res/tdm8-pb2/check-ethcap-dtb.sh on the shipped Ethernet Cap blob, on that blob
turned into an RTL8211F board's, and on that one with a single rule broken at a time.
Uses fdtput; retains fixtures. No kernel build, no hardware.
"""
from pathlib import Path
import shutil
import subprocess
import sys

root = Path(__file__).resolve().parents[2]
work = Path(sys.argv[1]).resolve()
work.mkdir(parents=True, exist_ok=True)
check = root / 'res/tdm8-pb2/check-ethcap-dtb.sh'
cap_blob = root / 'res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dtb'

CPSW = '/bus@f0000/ethernet@8000000'
MDIO = f'{CPSW}/mdio@f00'
PHY = f'{MDIO}/ethernet-phy@0'
PORT = f'{CPSW}/ethernet-ports/port@2'
MDIO_PINS = '/bus@f0000/pinctrl@f4000/main-mdio0-ethcap-default-pins'
C22 = 'ethernet-phy-ieee802.3-c22'


def put(node, prop, kind, *values):
    """An edit that writes a property; kind is fdtput's -t letter."""
    return ['-t', kind, node, prop, *values]


def flag(node, prop):
    """An edit that adds a boolean property."""
    return put(node, prop, 's', '')


def drop(node, prop):
    """An edit that deletes a property."""
    return ['-d', node, prop]


def apply(dtb, *edits):
    for edit in edits:
        # fdtput takes its options before the file and the rest after it
        options = edit[:2] if edit[0] == '-t' else edit[:1]
        subprocess.run(['fdtput', *options, str(dtb), *edit[len(options):]], check=True)


# What an RTL8211F board's tree changes in the cap's: the ID, the reset times, none of the DP83867's properties.
RTL8211F = [
    put(PHY, 'compatible', 's', 'ethernet-phy-id001c.c916', C22),
    put(PHY, 'reset-assert-us', 'u', '20000'),
    put(PHY, 'reset-deassert-us', 'u', '100000'),
    drop(PHY, 'ti,rx-internal-delay'),
    drop(PHY, 'ti,fifo-depth'),
    drop(PHY, 'enet-phy-lane-swap'),
    drop(PHY, 'kebag-logic,boot-training'),
    drop(PHY, 'kebag-logic,int-poll-gpios'),
]

# (name, edits after RTL8211F, chip reported)
GOOD = [
    ('rtl8211f', [], 'rtl8211f'),
    ('rtl8211f-shortest-reset', [put(PHY, 'reset-assert-us', 'u', '10000')], 'rtl8211f'),
    ('rtl8211f-no-reset-line', [drop(PHY, 'reset-gpios'), drop(PHY, 'reset-assert-us'),
                                drop(PHY, 'reset-deassert-us')], 'rtl8211f'),
]

# (name, edits after RTL8211F, text the refusal must contain): one rule broken in each
BAD = [
    ('rxc-ssc', [flag(PHY, 'realtek,rxc-ssc-enable')], 'has realtek,rxc-ssc-enable'),
    ('sysclk-ssc', [flag(PHY, 'realtek,sysclk-ssc-enable')], 'has realtek,sysclk-ssc-enable'),
    ('clkout-ssc', [flag(PHY, 'realtek,clkout-ssc-enable')], 'has realtek,clkout-ssc-enable'),
    ('aldps', [flag(PHY, 'realtek,aldps-enable')], 'has realtek,aldps-enable'),
    ('lane-swap', [flag(PHY, 'enet-phy-lane-swap')], 'has enet-phy-lane-swap'),
    ('interrupts', [put(PHY, 'interrupts', 'u', '0')], 'has interrupts: it must stay polled'),
    ('interrupts-extended', [put(PHY, 'interrupts-extended', 'u', '1', '0')],
     'has interrupts-extended: it must stay polled'),
    ('assert-short', [put(PHY, 'reset-assert-us', 'u', '9999')], 'reset-assert-us is 9999'),
    ('assert-missing', [drop(PHY, 'reset-assert-us')], 'reset-assert-us is missing'),
    ('deassert-short', [put(PHY, 'reset-deassert-us', 'u', '99999')], 'reset-deassert-us is 99999'),
    ('deassert-missing', [drop(PHY, 'reset-deassert-us')], 'reset-deassert-us is missing'),
    ('mode-rxid', [put(PORT, 'phy-mode', 's', 'rgmii-rxid')], 'phy-mode is rgmii-rxid'),
    ('mode-missing', [drop(PORT, 'phy-mode')], 'phy-mode is missing'),
    ('no-port', [drop(PORT, 'phy-handle')], 'no port of'),
    ('eee-100', [drop(PHY, 'eee-broken-100tx')], 'lacks eee-broken-100tx'),
    ('eee-1000', [drop(PHY, 'eee-broken-1000t')], 'lacks eee-broken-1000t'),
    ('mdc-nominal', [put(MDIO_PINS, 'pinctrl-single,pins', 'x', '160', '10000')], 'MDC pad 0x160 given as: 10000'),
    ('mdc-twice', [put(MDIO_PINS, 'pinctrl-single,pins', 'x', '160', '90000', '160', '10000')],
     'MDC pad 0x160 given as: 90000 10000'),
    ('mdc-no-pins', [drop(MDIO, 'pinctrl-0')], 'MDC pad 0x160 given as: nothing'),
    ('tx-channels', [put(CPSW, 'ti,tx-dma-channels', 'u', '8')], 'ti,tx-dma-channels is not 4'),
    # never guessed: another Realtek chip, another TI chip, no ID, the ID where the kernel does not read it
    ('rtl8211f-vd', [put(PHY, 'compatible', 's', 'ethernet-phy-id001c.c878', C22)], 'names no known PHY'),
    ('dp83869', [put(PHY, 'compatible', 's', 'ethernet-phy-id2000.a0f1', C22)], 'names no known PHY'),
    ('no-id', [put(PHY, 'compatible', 's', C22)], 'names no known PHY'),
    ('id-second', [put(PHY, 'compatible', 's', C22, 'ethernet-phy-id001c.c916')], 'names no known PHY'),
    ('no-compatible', [drop(PHY, 'compatible')], 'missing or unreadable'),
]


def gate(name, edits):
    """The check's exit code and messages for the cap's blob with these edits."""
    dtb = work / f'{name}.dtb'
    shutil.copyfile(cap_blob, dtb)
    apply(dtb, *edits)
    result = subprocess.run(['sh', str(check), str(dtb)], text=True, capture_output=True)
    return result.returncode, result.stderr.strip()


for name, edits, chip in [('dp83867', [], 'dp83867')] + [(n, RTL8211F + e, c) for n, e, c in GOOD]:
    code, said = gate(name, edits)
    assert code == 0 and said.endswith(f'({chip})'), f'{name}: exit {code}: {said}'
    print('PASS accepted:', name)

for name, edits, reason in BAD:
    code, said = gate(name, RTL8211F + edits)
    assert code == 1 and reason in said, f'{name}: exit {code}, expected "{reason}": {said}'
    print('PASS refused:', name)
