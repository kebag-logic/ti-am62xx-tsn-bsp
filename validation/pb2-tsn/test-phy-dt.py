#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The device tree check picks its rules by the PHY ID: DP83867, RTL8211F, and no other.

Usage: python3 validation/pb2-tsn/test-phy-dt.py WORKDIR
Runs res/tdm8-pb2/check-ethcap-dtb.sh on the shipped Ethernet Cap blob, on that blob
turned into an RTL8211F board's, with the PHY at address 1 as on the cap's rev D, and on
these two with one thing changed at a time: the form both must have, then the RTL8211F's rules.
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
PHY0, PHY1 = f'{MDIO}/ethernet-phy@0', f'{MDIO}/ethernet-phy@1'
PORT1, PORT = f'{CPSW}/ethernet-ports/port@1', f'{CPSW}/ethernet-ports/port@2'
GPIO1 = '/bus@f0000/gpio@601000'
MDIO_PINS = '/bus@f0000/pinctrl@f4000/main-mdio0-ethcap-default-pins'
C22 = 'ethernet-phy-ieee802.3-c22'


def put(node, prop, kind, *values):
    """An edit that writes a property; kind is fdtput's -t letter."""
    return ['-t', kind, node, prop, *values]


def flag(node, prop):
    """An edit that adds a boolean property: no value at all, as dtc writes it."""
    return [node, prop]


def drop(node, prop):
    """An edit that deletes a property."""
    return ['-d', node, prop]


def node(path):
    """An edit that creates a node."""
    return ['-c', path]


def cell(node, prop):
    """A one-cell property of the cap's blob."""
    return subprocess.run(['fdtget', '-t', 'u', str(cap_blob), node, prop], text=True, capture_output=True,
                          check=True).stdout.strip()


def apply(dtb, *edits):
    for edit in edits:
        # fdtput takes its options before the file and the rest after it
        options = edit[:{'-t': 2, '-d': 1, '-c': 1, '-r': 1}.get(edit[0], 0)]
        subprocess.run(['fdtput', *options, str(dtb), *edit[len(options):]], check=True)


GPIO1_PHANDLE = cell(GPIO1, 'phandle')
PHY_PHANDLE = cell(PHY0, 'phandle')
MDIO_GROUP = cell(MDIO, 'pinctrl-0')
RTL8211F_ID, DP83867_ID = 'ethernet-phy-id001c.c916', 'ethernet-phy-id2000.a231'

# What rev D's tree changes in the cap's: another PHY node, at address 1, with the RTL8211F's properties.
RTL8211F = [
    ['-r', PHY0],
    node(PHY1),
    put(PHY1, 'compatible', 's', RTL8211F_ID, C22),
    put(PHY1, 'reg', 'u', '1'),
    put(PHY1, 'reset-gpios', 'u', GPIO1_PHANDLE, '14', '1'),
    put(PHY1, 'reset-assert-us', 'u', '20000'),
    put(PHY1, 'reset-deassert-us', 'u', '100000'),
    flag(PHY1, 'eee-broken-100tx'),
    flag(PHY1, 'eee-broken-1000t'),
    put(PHY1, 'phandle', 'u', PHY_PHANDLE),
]


def good(phy, own_id):
    """(name, edits): trees the check accepts with either PHY."""
    return [
        ('as-is', []),
        ('id-alone', [put(phy, 'compatible', 's', own_id)]),
        ('status-okay', [put(phy, 'status', 's', 'okay')]),
        ('no-reset-line', [drop(phy, 'reset-gpios'), drop(phy, 'reset-assert-us'), drop(phy, 'reset-deassert-us')]),
        ('other-phy-disabled', [node(f'{MDIO}/ethernet-phy@5'), put(f'{MDIO}/ethernet-phy@5', 'status', 's', 'disabled')]),
    ]


def bad_form(phy, own_id):
    """(name, edits, text the refusal must contain): one departure from the form in each, with either PHY."""
    other = '1' if phy == PHY0 else '0'
    return [
        # the PHY the kernel would use is not the one checked, or there is none
        ('wrong-reg', [put(phy, 'reg', 'u', other)], f'reg is {other}, expected'),
        ('no-reg', [drop(phy, 'reg')], 'reg is missing, expected'),
        ('phy-off', [put(phy, 'status', 's', 'disabled')], f'{phy} is not enabled'),
        ('second-phy', [node(f'{MDIO}/ethernet-phy@5')], 'ethernet-phy@5 is not disabled'),
        ('mdio-off', [put(MDIO, 'status', 's', 'disabled')], f'{MDIO} is not enabled'),
        ('cpsw-off', [put(CPSW, 'status', 's', 'disabled')], f'{CPSW} is not enabled'),
        # never guessed: other chips, no ID, the ID where the kernel does not read it or does not use it
        ('rtl8211f-vd', [put(phy, 'compatible', 's', 'ethernet-phy-id001c.c878', C22)], 'names no known PHY'),
        ('dp83869', [put(phy, 'compatible', 's', 'ethernet-phy-id2000.a0f1', C22)], 'names no known PHY'),
        ('no-id', [put(phy, 'compatible', 's', C22)], 'names no known PHY'),
        ('id-second', [put(phy, 'compatible', 's', C22, own_id)], 'names no known PHY'),
        ('two-ids', [put(phy, 'compatible', 's', 'ethernet-phy-id001c.c878', own_id)], 'names no known PHY'),
        ('c45', [put(phy, 'compatible', 's', own_id, 'ethernet-phy-ieee802.3-c45')], 'names no known PHY'),
        ('no-compatible', [drop(phy, 'compatible')], 'missing or unreadable'),
        # the port
        ('port-off', [put(PORT, 'status', 's', 'disabled')], f'{PORT} is not enabled'),
        ('second-port', [drop(PORT1, 'status')], f'{PORT1} is not disabled'),
        ('port-reg', [put(PORT, 'reg', 'u', '1')], 'reg is 1, expected 2'),
        ('no-handle', [drop(PORT, 'phy-handle')], f'{PORT} does not name {phy}'),
        ('mode-rxid', [put(PORT, 'phy-mode', 's', 'rgmii-rxid')], 'phy-mode is rgmii-rxid'),
        ('mode-txid', [put(PORT, 'phy-mode', 's', 'rgmii-txid')], 'phy-mode is rgmii-txid'),
        ('mode-txid-port-1-off', [put(PORT1, 'phy-handle', 'u', PHY_PHANDLE), put(PORT1, 'phy-mode', 's', 'rgmii-id'),
                                  put(PORT, 'phy-mode', 's', 'rgmii-txid')], 'phy-mode is rgmii-txid'),
        ('mode-missing', [drop(PORT, 'phy-mode')], 'phy-mode is missing'),
        ('mode-other-spelling', [drop(PORT, 'phy-mode'), put(PORT, 'phy-connection-type', 's', 'rgmii-id')],
         'phy-mode is missing'),
        ('fixed-link', [node(f'{PORT}/fixed-link')], 'has a child node'),
        ('fixed-link-old', [put(PORT, 'fixed-link', 'u', '1', '1', '1000', '0', '0')], 'has fixed-link'),
        ('in-band', [put(PORT, 'managed', 's', 'in-band-status')], 'has managed'),
        # the reset line
        ('reset-active-high', [put(phy, 'reset-gpios', 'u', GPIO1_PHANDLE, '14', '0')], 'reset-gpios is'),
        ('reset-other-line', [put(phy, 'reset-gpios', 'u', GPIO1_PHANDLE, '15', '1')], 'reset-gpios is'),
        ('reset-other-gpio', [put(phy, 'reset-gpios', 'u', cell('/bus@f0000/gpio@600000', 'phandle'), '14', '1')],
         'reset-gpios is'),
        ('reset-gpio-off', [put(GPIO1, 'status', 's', 'disabled')], 'reset-gpios is'),
        ('reset-other-spelling', [drop(phy, 'reset-gpios'), put(phy, 'reset-gpio', 'u', GPIO1_PHANDLE, '14', '1')],
         'has reset-gpio,'),
        ('reset-controller', [drop(phy, 'reset-gpios'), put(phy, 'resets', 'u', '1', '1')], 'has resets,'),
        ('reset-on-bus', [drop(phy, 'reset-gpios'), put(MDIO, 'reset-gpios', 'u', GPIO1_PHANDLE, '14', '1')],
         f'{MDIO} has reset-gpios'),
        # the link policy
        ('eee-100', [drop(phy, 'eee-broken-100tx')], 'lacks eee-broken-100tx'),
        ('eee-1000', [drop(phy, 'eee-broken-1000t')], 'lacks eee-broken-1000t'),
        ('interrupts', [put(phy, 'interrupts', 'u', '0')], 'has interrupts: it must stay polled'),
        ('interrupts-extended', [put(phy, 'interrupts-extended', 'u', '1', '0')],
         'has interrupts-extended: it must stay polled'),
        ('tx-channels', [put(CPSW, 'ti,tx-dma-channels', 'u', '8')], 'ti,tx-dma-channels is not 4'),
        # the MDC pad
        ('mdc-nominal', [put(MDIO_PINS, 'pinctrl-single,pins', 'x', '160', '10000')],
         'MDC pad 0x160 given as: 10000'),
        ('mdc-twice', [put(MDIO_PINS, 'pinctrl-single,pins', 'x', '160', '90000', '160', '10000')],
         'MDC pad 0x160 given as: 90000 10000'),
        ('mdc-no-entries', [drop(MDIO_PINS, 'pinctrl-single,pins')], 'MDC pad 0x160 given as: nothing'),
        ('mdc-no-group', [drop(MDIO, 'pinctrl-0')], f'{MDIO}'),
        ('mdc-two-groups', [put(MDIO, 'pinctrl-0', 'u', MDIO_GROUP, cell(CPSW, 'phandle'))], f'{MDIO}'),
        ('cpsw-pins-asleep', [put(CPSW, 'pinctrl-names', 's', 'sleep')], f"{CPSW}: pinctrl-names is 'sleep'"),
        ('mdc-asleep', [put(MDIO, 'pinctrl-names', 's', 'sleep')], "pinctrl-names is 'sleep'"),
        ('mdc-second-state', [put(MDIO, 'pinctrl-names', 's', 'sleep', 'default')], "pinctrl-names is 'sleep default'"),
    ]


# (name, edits after RTL8211F, text the refusal must contain): the RTL8211F's own rules
BAD_RTL8211F = [
    ('rxc-ssc', [flag(PHY1, 'realtek,rxc-ssc-enable')], 'has realtek,rxc-ssc-enable'),
    ('sysclk-ssc', [flag(PHY1, 'realtek,sysclk-ssc-enable')], 'has realtek,sysclk-ssc-enable'),
    ('clkout-ssc', [flag(PHY1, 'realtek,clkout-ssc-enable')], 'has realtek,clkout-ssc-enable'),
    ('aldps', [flag(PHY1, 'realtek,aldps-enable')], 'has realtek,aldps-enable'),
    ('lane-swap', [flag(PHY1, 'enet-phy-lane-swap')], 'has enet-phy-lane-swap'),
    ('assert-short', [put(PHY1, 'reset-assert-us', 'u', '9999')], 'reset-assert-us is 9999'),
    ('assert-missing', [drop(PHY1, 'reset-assert-us')], 'reset-assert-us is missing'),
    ('deassert-short', [put(PHY1, 'reset-deassert-us', 'u', '99999')], 'reset-deassert-us is 99999'),
    ('deassert-missing', [drop(PHY1, 'reset-deassert-us')], 'reset-deassert-us is missing'),
]
GOOD_RTL8211F = [
    ('shortest-reset', [put(PHY1, 'reset-assert-us', 'u', '10000')]),
    ('clkout-off', [flag(PHY1, 'realtek,clkout-disable')]),
]


def gate(name, address, edits):
    """The check's exit code and messages for the cap's blob with these edits."""
    dtb = work / f'{name}.dtb'
    shutil.copyfile(cap_blob, dtb)
    apply(dtb, *edits)
    result = subprocess.run(['sh', str(check), str(dtb), address], text=True, capture_output=True)
    return result.returncode, result.stderr.strip()


for chip, address, base, accepted, refused in (
        ('dp83867', '0', [], good(PHY0, DP83867_ID), bad_form(PHY0, DP83867_ID)),
        ('rtl8211f', '1', RTL8211F, good(PHY1, RTL8211F_ID) + GOOD_RTL8211F, bad_form(PHY1, RTL8211F_ID) + BAD_RTL8211F)):
    for name, edits in accepted:
        code, said = gate(f'{chip}-{name}', address, base + edits)
        assert code == 0 and said.endswith(f'({chip})'), f'{chip} {name}: exit {code}: {said}'
        print('PASS accepted:', chip, name)
    for name, edits, reason in refused:
        code, said = gate(f'{chip}-{name}', address, base + edits)
        assert code == 1 and reason in said, f'{chip} {name}: exit {code}, expected "{reason}": {said}'
        print('PASS refused:', chip, name)
