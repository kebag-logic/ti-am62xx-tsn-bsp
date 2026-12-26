#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The device tree check compares the Ethernet nodes of a compiled tree with its table.

Usage: python3 validation/pb2-tsn/test-phy-dt.py WORKDIR
Runs res/tdm8-pb2/check-ethcap-dtb.sh on the shipped Ethernet Cap blob, and on that blob
with one thing changed at a time: mistakes that once passed a check, then every property
of every node the table lists. Last, a change made on purpose, in the tree and in the table.
Then check-ethcap-trees.sh on the shipped trees of every cap, and with one missing or bad.
Uses fdtput; retains fixtures. No kernel build, no hardware.
"""
from pathlib import Path
import importlib.util
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True  # no __pycache__ beside the checker

root = Path(__file__).resolve().parents[2]
work = Path(sys.argv[1]).resolve()
work.mkdir(parents=True, exist_ok=True)
check = root / 'res/tdm8-pb2/check-ethcap-dtb.sh'
cap_blob = root / 'res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dtb'
revc_blob = root / 'res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap-revc.dtb'
revd_blob = root / 'res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap-revd.dtb'
# every cap's tree, by the list the build uses
caps = [root / f'res/tdm8-pb2/{tree}.dtb' for tree in subprocess.run(
    ['sh', str(root / 'tools/board-conf.sh'), 'pb2', 'ETHCAP_TREES'],
    check=True, text=True, capture_output=True).stdout.split()]
cap_table = root / 'res/dt-tables/k3-am62-pocketbeagle2-ethcap.table'

spec = importlib.util.spec_from_file_location('checker', check.with_suffix('.py'))
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

CPSW = '/bus@f0000/ethernet@8000000'
MDIO = f'{CPSW}/mdio@f00'
PHY = f'{MDIO}/ethernet-phy@0'
SECOND_PHY = f'{MDIO}/ethernet-phy@5'
REVD_PHY = f'{MDIO}/ethernet-phy@1'
PORT1, PORT2 = f'{CPSW}/ethernet-ports/port@1', f'{CPSW}/ethernet-ports/port@2'
MDIO_PINS = '/bus@f0000/pinctrl@f4000/main-mdio0-ethcap-default-pins'
GPIO0, GPIO1 = '/bus@f0000/gpio@600000', '/bus@f0000/gpio@601000'
TI_ID, C22, C45 = 'ethernet-phy-id2000.a231', 'ethernet-phy-ieee802.3-c22', 'ethernet-phy-ieee802.3-c45'
RTL8211F_ID, RTL8211F_VD_ID = 'ethernet-phy-id001c.c916', 'ethernet-phy-id001c.c878'


def put(node, prop, kind, *values):
    """An edit that writes a property; kind is fdtput's -t letter."""
    return ['-t', kind, node, prop, *values]


def flag(node, prop):
    """An edit that adds a boolean property: no value at all, as dtc writes it."""
    return [node, prop]


def drop(node, prop):
    """An edit that deletes a property."""
    return ['-d', node, prop]


def add_node(path):
    return ['-c', path]


def remove_node(path):
    return ['-r', path]


def phandle(node):
    return subprocess.run(['fdtget', '-t', 'u', str(cap_blob), node, 'phandle'], text=True, capture_output=True,
                          check=True).stdout.strip()


def apply(dtb, *edits):
    for edit in edits:
        # fdtput takes its options before the file and the rest after it
        options = edit[:{'-t': 2, '-d': 1, '-c': 1, '-r': 1}.get(edit[0], 0)]
        subprocess.run(['fdtput', *options, str(dtb), *edit[len(options):]], check=True)


GPIO1_PHANDLE, PHY_PHANDLE = phandle(GPIO1), phandle(PHY)

# (name, edits, text the refusal must contain)
MISTAKES = [
    # the PHY
    ('phy-other-reg', [put(PHY, 'reg', 'u', '1')], f'{PHY}: reg is <1>, wanted <0>'),
    ('phy-reg-32', [put(PHY, 'reg', 'u', '32')], f'{PHY}: reg is <0x20>, wanted <0>'),
    ('phy-reg-one-byte', [put(PHY, 'reg', 'bu', '0')], f'{PHY}: reg is [00], wanted <0>'),
    ('phy-off', [put(PHY, 'status', 's', 'disabled')], f'{PHY} has status'),
    ('phy-second', [add_node(SECOND_PHY)], f'{SECOND_PHY} is not in the table'),
    ('phy-missing', [remove_node(PHY)], f'{PHY} is missing'),
    ('phy-max-speed', [put(PHY, 'max-speed', 'u', '100')], 'has max-speed'),
    ('phy-fifo-depth', [put(PHY, 'ti,fifo-depth', 'u', '7')], 'ti,fifo-depth is <7>, wanted <1>'),
    ('eee-100', [drop(PHY, 'eee-broken-100tx')], f'{PHY} lacks eee-broken-100tx'),
    ('eee-1000', [drop(PHY, 'eee-broken-1000t')], f'{PHY} lacks eee-broken-1000t'),
    ('interrupts', [put(PHY, 'interrupts', 'u', '0')], f'{PHY} has interrupts'),
    ('spread-spectrum', [flag(PHY, 'realtek,rxc-ssc-enable')], f'{PHY} has realtek,rxc-ssc-enable'),
    # its ID: the kernel reads the first string only, and does not use it with a Clause 45 string
    ('id-missing', [drop(PHY, 'compatible')], f'{PHY} lacks compatible, wanted "{TI_ID}", "{C22}"'),
    ('id-rtl8211f', [put(PHY, 'compatible', 's', RTL8211F_ID, C22)], 'compatible is "ethernet-phy-id001c.c916"'),
    ('id-second', [put(PHY, 'compatible', 's', C22, TI_ID)], 'compatible is'),
    ('id-two', [put(PHY, 'compatible', 's', RTL8211F_VD_ID, TI_ID)], 'compatible is'),
    ('id-c45', [put(PHY, 'compatible', 's', TI_ID, C45)], 'compatible is'),
    ('id-in-one-string', [put(PHY, 'compatible', 's', f'{TI_ID} {C22}')], 'compatible is'),
    # its reset line
    ('reset-active-high', [put(PHY, 'reset-gpios', 'u', GPIO1_PHANDLE, '14', '0')], 'reset-gpios is'),
    ('reset-other-line', [put(PHY, 'reset-gpios', 'u', GPIO1_PHANDLE, '15', '1')], 'reset-gpios is'),
    ('reset-other-gpio', [put(PHY, 'reset-gpios', 'u', phandle(GPIO0), '14', '1')], f'reset-gpios is <&{GPIO0} 0xe 1>'),
    ('reset-in-bytes', [put(PHY, 'reset-gpios', 'bu', GPIO1_PHANDLE, '14', '1')], 'reset-gpios is ['),
    ('reset-gpio-off', [put(GPIO1, 'status', 's', 'disabled')], f'{GPIO1}: status is "disabled", wanted none'),
    ('reset-other-spelling', [drop(PHY, 'reset-gpios'), put(PHY, 'reset-gpio', 'u', GPIO1_PHANDLE, '14', '1')],
     f'{PHY} has reset-gpio,'),
    ('reset-controller', [put(PHY, 'resets', 'u', '1', '1')], f'{PHY} has resets'),
    ('reset-on-bus', [drop(PHY, 'reset-gpios'), put(MDIO, 'reset-gpios', 'u', GPIO1_PHANDLE, '14', '1')],
     f'{MDIO} has reset-gpios'),
    # the ports: the driver counts both and reads each one's reg, also the disabled one's
    ('port1-missing', [remove_node(PORT1)], f'{PORT1} is missing'),
    ('port1-no-reg', [drop(PORT1, 'reg')], f'{PORT1} lacks reg'),
    ('port1-on', [drop(PORT1, 'status')], f'{PORT1} lacks status'),
    ('port2-off', [put(PORT2, 'status', 's', 'disabled')], f'{PORT2} has status'),
    ('port2-other-reg', [put(PORT2, 'reg', 'u', '1')], f'{PORT2}: reg is <1>'),
    ('port2-no-selector', [drop(PORT2, 'phys')], f'{PORT2} lacks phys'),
    ('port2-selector-of-port1', [put(PORT2, 'phys', 'u', phandle('/bus@f0000/bus@100000/phy@4044'), '1')],
     f'{PORT2}: phys is'),
    ('port2-no-handle', [drop(PORT2, 'phy-handle')], f'{PORT2} lacks phy-handle'),
    ('port2-handle-of-no-node', [put(PORT2, 'phy-handle', 'u', '9999')], 'phy-handle is <0x270f (no node)>'),
    ('port2-handle-one-byte', [put(PORT2, 'phy-handle', 'bu', PHY_PHANDLE)], f'{PORT2}: phy-handle is ['),
    ('port2-fixed-link', [add_node(f'{PORT2}/fixed-link')], f'{PORT2}/fixed-link is not in the table'),
    ('port2-managed', [put(PORT2, 'managed', 's', 'auto')], f'{PORT2} has managed'),
    ('mode-rxid', [put(PORT2, 'phy-mode', 's', 'rgmii-rxid')], 'phy-mode is "rgmii-rxid", wanted "rgmii-id"'),
    ('mode-txid', [put(PORT2, 'phy-mode', 's', 'rgmii-txid')], 'phy-mode is "rgmii-txid", wanted "rgmii-id"'),
    ('mode-txid-behind-port1', [put(PORT1, 'phy-handle', 'u', PHY_PHANDLE), put(PORT1, 'phy-mode', 's', 'rgmii-id'),
                                put(PORT2, 'phy-mode', 's', 'rgmii-txid')], 'phy-mode is "rgmii-txid"'),
    ('mode-other-spelling', [drop(PORT2, 'phy-mode'), put(PORT2, 'phy-connection-type', 's', 'rgmii-id')],
     f'{PORT2} lacks phy-mode'),
    # the CPSW and the MDIO bus
    ('cpsw-off', [put(CPSW, 'status', 's', 'disabled')], f'{CPSW}: status is "disabled"'),
    ('cpsw-no-pins', [drop(CPSW, 'pinctrl-0')], f'{CPSW} lacks pinctrl-0'),
    ('cpsw-channels', [put(CPSW, 'ti,tx-dma-channels', 'u', '8')], 'ti,tx-dma-channels is <8>, wanted <4>'),
    ('mdio-off', [put(MDIO, 'status', 's', 'disabled')], f'{MDIO}: status is "disabled"'),
    ('mdio-no-frequency', [drop(MDIO, 'bus_freq')], f'{MDIO} lacks bus_freq'),
    ('mdio-no-reg', [drop(MDIO, 'reg')], f'{MDIO} lacks reg'),
    ('mdio-no-driver', [drop(MDIO, 'compatible')], f'{MDIO} lacks compatible'),
    ('mdio-no-pins', [drop(MDIO, 'pinctrl-0')], f'{MDIO} lacks pinctrl-0'),
    ('mdio-pins-one-byte', [put(MDIO, 'pinctrl-0', 'bu', phandle(MDIO_PINS))], f'{MDIO}: pinctrl-0 is ['),
    ('mdio-pins-asleep', [put(MDIO, 'pinctrl-names', 's', 'sleep')], 'pinctrl-names is "sleep"'),
    ('mdio-pins-second-state', [put(MDIO, 'pinctrl-names', 's', 'sleep', 'default')], 'pinctrl-names is "sleep"'),
    # the pads: MDC's drive, MDIO's data and the reset line on their GPIO or audio function
    ('pad-mdc-nominal', [put(MDIO_PINS, 'pinctrl-single,pins', 'x', '160', '10000', '15c', '54000', '1b0', '10007')],
     'pinctrl-single,pins is <0x160 0x10000'),
    ('pad-mdc-twice', [put(MDIO_PINS, 'pinctrl-single,pins', 'x', '160', '90000', '15c', '54000', '1b0', '10007',
                           '160', '10000')], 'pinctrl-single,pins is'),
    ('pad-mdio-gpio', [put(MDIO_PINS, 'pinctrl-single,pins', 'x', '160', '90000', '15c', '54007', '1b0', '10007')],
     'pinctrl-single,pins is'),
    ('pad-reset-audio', [put(MDIO_PINS, 'pinctrl-single,pins', 'x', '160', '90000', '15c', '54000', '1b0', '10000')],
     'pinctrl-single,pins is'),
    ('pad-none', [drop(MDIO_PINS, 'pinctrl-single,pins')], f'{MDIO_PINS} lacks pinctrl-single,pins'),
    ('phandle-twice', [put('/bus@f0000/serial@2810000', 'phandle', 'u', PHY_PHANDLE)], 'the same phandle'),
]


def gate(dtb, *table):
    """The check's exit code and messages."""
    result = subprocess.run(['sh', str(check), str(dtb), *map(str, table)], text=True, capture_output=True)
    return result.returncode, result.stderr.strip()


def edited(name, *edits):
    """A copy of the cap's blob, under its own name, with these edits."""
    dtb = work / name / cap_blob.name
    dtb.parent.mkdir()
    shutil.copyfile(cap_blob, dtb)
    apply(dtb, *edits)
    return dtb


code, said = gate(cap_blob)
assert code == 0 and said.endswith(f'PASS {cap_blob} ({cap_table.name})'), f'exit {code}: {said}'
print('PASS accepted: the shipped cap tree')

for name, edits, reason in MISTAKES:
    code, said = gate(edited(name, *edits))
    assert code == 1 and reason in said and 'correct the tree' in said, f'{name}: exit {code}, wanted "{reason}": {said}'
    print('PASS refused:', name)

# Every property of every node that is listed in full: missing, a byte short, a byte long, one bit changed.
tree, table = checker.read_tree(cap_blob), checker.read_table(cap_table)
changed = 0
for node, rows in table.items():
    if '...' in rows:
        continue
    for prop, value in tree[node].items():
        if prop == 'phandle':
            continue
        others = [None, value + b'\0'] + ([value[:-1], value[:-1] + bytes([value[-1] ^ 1])] if value else [])
        for other in others:
            props = {name: old for name, old in tree[node].items() if name != prop}
            if other is not None:
                props[prop] = other
            assert list(checker.differences(tree | {node: props}, table)), f'{node}: {prop} as {other} passes'
            changed += 1
    assert list(checker.differences(tree | {node: tree[node] | {'new': b''}}, table)), f'{node}: a new property passes'
    assert list(checker.differences(tree | {f'{node}/new': {}}, table)), f'{node}: a new child node passes'
    assert list(checker.differences({n: p for n, p in tree.items() if n != node}, table)), f'{node}: may be missing'
print(f'PASS refused: {changed} changes, up to four to each property of each node listed in full')

# A change on purpose: refused with the row to change, accepted with the row changed.
delay = edited('changed-on-purpose', put(PHY, 'ti,rx-internal-delay', 'u', '7'))
code, said = gate(delay)
line = 1 + cap_table.read_text().splitlines().index('\tti,rx-internal-delay = <6>;')
assert code == 1 and f'ti,rx-internal-delay is <7>, wanted <6> ({cap_table.name}:{line})' in said, said
tables = work / 'tables'
shutil.copytree(cap_table.parent, tables)
own = tables / cap_table.name
own.write_text(own.read_text().replace('ti,rx-internal-delay = <6>;', 'ti,rx-internal-delay = <7>;'))
code, said = gate(delay, own)
assert code == 0, said
code, said = gate(cap_blob, own)
assert code == 1 and 'ti,rx-internal-delay is <6>, wanted <7>' in said, said
print('PASS a change on purpose: the refusal names the row; with the row changed it passes, and the old tree does not')

# A new tree needs a table of its own.
new = work / 'another-board.dtb'
shutil.copyfile(cap_blob, new)
code, said = gate(new)
assert code == 1 and 'no table' in said and 'another-board.table' in said, said
print('PASS refused: a tree without a table')

# What cannot be read is refused, with the place.
for name, source, reason in (
        ('no-semicolon', '/a {\n\tb = <1>\n}\n', 'no-semicolon.table:2: not understood'),
        ('twice', '/a {\n\tb = <1>;\n\tb = <2>;\n}\n', 'twice.table:3: not understood, or given twice'),
        ('no-end', '/a {\n\tb;\n', 'the last node does not end'),
        ('bad-value', '/ {\n\tmodel = 1;\n}\n', 'value not understood: 1')):
    bad = tables / f'{name}.table'
    bad.write_text(source)
    code, said = gate(cap_blob, bad)
    assert code == 1 and reason in said, f'{name}: exit {code}: {said}'
    print('PASS refused: table', name)
short = work / 'short.dtb'
short.write_bytes(cap_blob.read_bytes()[:4000])
for dtb in (short, cap_table, work / 'none.dtb'):
    code, said = gate(dtb, cap_table)
    assert code == 1 and 'cannot check' in said and 'Traceback' not in said, said
print('PASS refused: a cut tree, a file that is no tree, no file')


def caps_gate(name, change=None):
    """check-ethcap-trees.sh on a folder with the shipped trees, after a change to rev D's."""
    folder = work / name
    folder.mkdir()
    for blob in caps:
        shutil.copyfile(blob, folder / blob.name)
    if change:
        change(folder / revd_blob.name)
    result = subprocess.run(['sh', str(root / 'res/tdm8-pb2/check-ethcap-trees.sh'), str(folder)],
                            text=True, capture_output=True)
    return result.returncode, result.stderr.strip()


code, said = caps_gate('caps')
assert code == 0 and said.count('PASS') == len(caps), f'caps: exit {code}: {said}'
print('PASS accepted: the shipped tree of every cap')

for name, change, reason in [
    ('caps-revd-missing', Path.unlink, 'cannot check'),
    # two strings: the RTL8211F's binding has the ID alone
    ('caps-revd-c22', lambda dtb: apply(dtb, put(REVD_PHY, 'compatible', 's', RTL8211F_ID, C22)),
     f'compatible is "{RTL8211F_ID}", "{C22}", wanted "{RTL8211F_ID}"'),
    ('caps-revd-eee', lambda dtb: apply(dtb, drop(REVD_PHY, 'eee-broken-1000t')), 'lacks eee-broken-1000t'),
    # rev B's tree under rev D's name: the PHY is not where rev D has it
    ('caps-revd-is-revb', lambda dtb: shutil.copyfile(cap_blob, dtb), f'{REVD_PHY} is missing'),
]:
    code, said = caps_gate(name, change)
    assert code == 1 and reason in said, f'{name}: exit {code}, expected "{reason}": {said}'
    print('PASS refused:', name)


def lines(blob):
    """The tree as text, without the two caps' own lines: model, PHY node, its label and handle."""
    text = subprocess.run(['dtc', '-I', 'dtb', '-O', 'dts', str(blob)], text=True, check=True,
                          capture_output=True).stdout
    head, rest = text.split('ethernet-phy@', 1)
    rest = rest.split('};', 1)[1]
    return [line for line in (head + rest).splitlines()
            if not any(own in line for own in ('model = "Beagle', 'ethcap_phy', 'phandle', 'phy-handle'))]


for cap, blob in ('C', revc_blob), ('D', revd_blob):
    assert lines(cap_blob) == lines(blob), f"rev {cap}'s tree differs from rev B's outside the PHY"
    print(f"PASS rev {cap}'s tree is rev B's but for the PHY")


def has(blob, prop):
    return subprocess.run(['fdtget', str(blob), PHY, prop], capture_output=True).returncode == 0


# rev B's cable pairs are swapped, rev C's are straight: with the other's tree there is no link
swaps = [(has(blob, 'enet-phy-lane-swap'), has(blob, 'enet-phy-lane-no-swap')) for blob in (cap_blob, revc_blob)]
assert swaps == [(True, False), (False, True)], f'swap and no swap, in rev B and rev C: {swaps}'
print("PASS rev B's tree swaps the cable pairs, rev C's does not")
