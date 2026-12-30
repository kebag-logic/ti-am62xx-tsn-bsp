#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The SK's DP83867 INT/PWDN_N pin is an interrupt output, never a power-down input.

Usage: test-sk-phy-int-output.py <patched linux tree> WORKDIR

On the SK-AM62B-P1 both PHYs' INT/PWDN_N pins share the SoC's EXTINTn with the
PMIC's nINT. After a reset the pin is the PHY's power-down input, so a PMIC holding
nINT low kept the AVB PHY powered down (BMCR 0x1940) on every boot. The SK's tree
sets ti,int-pwdn-output on that PHY (ethcap-patches/0041, 0042); the PocketBeagle 2
Ethernet Cap wires the pin to a GPIO of its own and must not set it.

The SK tree is compiled here with the patched tree's includes and given to the
build's own gate, check-ethcap-dtb.sh, as is and with the property removed. The
cap's shipped blob goes through it as is and with the property added. The cap's
blob must name its INT pin's line, GPIO1_13 (kebag-logic,int-poll-gpios, 0054 and
0055); the SK's must not, its line being shared. The driver is
read from the tree: the reset makes the pin an output and clears the latched power
down before anything else, and Wake-on-LAN cannot drive the line. Fixtures are
retained in WORKDIR.
"""
from pathlib import Path
import re
import os
import shutil
import subprocess
import sys

sys.stdout.reconfigure(line_buffering=True)

bsp = Path(__file__).resolve().parents[2]
kernel = Path(sys.argv[1]).resolve()
work = Path(sys.argv[2]).resolve()
work.mkdir(parents=True, exist_ok=True)
check = bsp / 'res/tdm8-pb2/check-ethcap-dtb.sh'
CAP_TABLE = bsp / 'res/dt-tables/k3-am62-pocketbeagle2-ethcap.table'
SK_TABLE = bsp / 'res/dt-tables/k3-am625-sk-usb.table'
mdio = '/bus@f0000/ethernet@8000000/mdio@f00'
prop = 'ti,int-pwdn-output'


def gate(dtb, table):
    r = subprocess.run(['sh', str(check), str(dtb), str(table)], text=True, capture_output=True)
    lines = r.stderr.splitlines()
    return r.returncode, '; '.join(lines[:-1] or lines)  # the last one says how to go on


# The SK tree as the kernel build compiles it (scripts/Makefile.dtbs: cpp, then dtc).
pp = work / 'k3-am625-sk-usb.dts.pp'
subprocess.run(['cpp', '-nostdinc', '-I', str(kernel / 'scripts/dtc/include-prefixes'),
                '-I', str(kernel / 'arch/arm64/boot/dts/ti'), '-undef', '-D__DTS__',
                '-x', 'assembler-with-cpp', '-P', str(bsp / 'res/tdm8-sk/k3-am625-sk-usb.dts'),
                '-o', str(pp)], check=True)
sk = work / 'k3-am625-sk-usb.dtb'
subprocess.run(['dtc', '-q', '-I', 'dts', '-O', 'dtb', '-o', str(sk), str(pp)], check=True)

rc, err = gate(sk, SK_TABLE)
assert rc == 0, f'the SK tree fails the build gate: {err}'
# the AVB PHY carries it; the PHY at address 0 stays disabled, so it is never probed
assert subprocess.run(['fdtget', str(sk), f'{mdio}/ethernet-phy@1', prop]).returncode == 0
assert subprocess.run(['fdtget', '-t', 's', str(sk), f'{mdio}/ethernet-phy@0', 'status'],
                      text=True, capture_output=True, check=True).stdout.strip() == 'disabled'
print('PASS SK tree: the AVB PHY at address 1 has', prop, '- the PHY at address 0 is disabled')

bare = work / 'sk-without.dtb'
shutil.copyfile(sk, bare)
subprocess.run(['fdtput', '-d', str(bare), f'{mdio}/ethernet-phy@1', prop], check=True)
rc, err = gate(bare, SK_TABLE)
assert rc != 0 and f'lacks {prop}' in err, (rc, err)
print('PASS SK tree without', prop, 'fails the build gate:', err)

# The SK's PHY stays polled: with an interrupt it would unmask PHY sources on that line.
for p, v in (('interrupts', ['-t', 'u', '0']), ('interrupts-extended', ['-t', 'u', '1', '0'])):
    irq = work / f'sk-{p}.dtb'
    shutil.copyfile(sk, irq)
    subprocess.run(['fdtput', *v[:2], str(irq), f'{mdio}/ethernet-phy@1', p, *v[2:]], check=True)
    rc, err = gate(irq, SK_TABLE)
    assert rc != 0 and f'has {p}, which has no row' in err, (rc, err)
print('PASS SK tree with interrupts or interrupts-extended on the PHY fails the build gate')
nopb = work / 'sk-no-power-button.dtb'
shutil.copyfile(sk, nopb)
subprocess.run(['fdtput', '-d', str(nopb), '/bus@f0000/i2c@20000000/pmic@30', 'ti,power-button'], check=True)
rc, err = gate(nopb, SK_TABLE)
assert rc != 0 and 'lacks ti,power-button' in err, (rc, err)
print('PASS SK tree without the PMIC\'s ti,power-button fails the build gate')

# The cap: unchanged, and refused if it ever carries the SK's property.
cap = bsp / 'res/tdm8-pb2/k3-am62-pocketbeagle2-ethcap.dtb'
rc, err = gate(cap, CAP_TABLE)
assert rc == 0, f'the cap tree fails the build gate: {err}'
wrong = work / 'cap-with.dtb'
shutil.copyfile(cap, wrong)
subprocess.run(['fdtput', str(wrong), f'{mdio}/ethernet-phy@0', prop], check=True)
rc, err = gate(wrong, CAP_TABLE)
assert rc != 0 and f'has {prop}, which has no row' in err, (rc, err)
print('PASS cap tree: no', prop, '- with it, the build gate fails:', err)

# The cap's INT pin on its own line, read by the driver: GPIO1_13, active low. Not on the SK's shared line.
poll = 'kebag-logic,int-poll-gpios'
cells = subprocess.run(['fdtget', '-t', 'u', str(cap), f'{mdio}/ethernet-phy@0', poll],
                       text=True, capture_output=True, check=True).stdout.split()
assert len(cells) == 3 and cells[1:] == ['13', '1'], cells
for name, edit in (('without', ['-d', '{dtb}', f'{mdio}/ethernet-phy@0', poll]),
                   ('with GPIO 14', ['-t', 'u', '{dtb}', f'{mdio}/ethernet-phy@0', poll, cells[0], '14', '1']),
                   ('active high', ['-t', 'u', '{dtb}', f'{mdio}/ethernet-phy@0', poll, cells[0], '13', '0'])):
    dtb = work / f'cap-{name.replace(" ", "-")}.dtb'
    shutil.copyfile(cap, dtb)
    subprocess.run(['fdtput', *[a.format(dtb=dtb) for a in edit]], check=True)
    rc, err = gate(dtb, CAP_TABLE)
    assert rc != 0 and poll in err, (name, rc, err)
    print(f'PASS cap tree {name} {poll} fails the build gate:', err)
# The cap's PHY polled, E19 GPIO1_13 an input in the group the CPSW selects, main_uart1 (E19's other mux) off
park = '/bus@f0000/pinctrl@f4000/main-rgmii2-ethcap-partner-park-pins'
words = subprocess.run(['fdtget', '-t', 'x', str(cap), park, 'pinctrl-single,pins'], text=True, capture_output=True,
                       check=True).stdout.split()
assert words[words[::2].index('1ac') * 2 + 1] == '54007', words
e19_mux2 = [w if k % 2 == 0 or words[k - 1] != '1ac' else '54002' for k, w in enumerate(words)]
cpsw_pins = subprocess.run(['fdtget', '-t', 'u', str(cap), '/bus@f0000/ethernet@8000000', 'pinctrl-0'], text=True,
                           capture_output=True, check=True).stdout.split()
for name, edit, why in (
        ('with interrupts-extended <&main_gpio1 13 IRQ_TYPE_EDGE_FALLING>',
         ['-t', 'u', '{dtb}', f'{mdio}/ethernet-phy@0', 'interrupts-extended', cells[0], '13', '2'],
         'has interrupts-extended, which has no row'),
        ('with interrupts', ['-t', 'u', '{dtb}', f'{mdio}/ethernet-phy@0', 'interrupts', '13'],
         'has interrupts, which has no row'),
        ('with phandle 0', ['-t', 'u', '{dtb}', f'{mdio}/ethernet-phy@0', poll, '0', '13', '1'], poll),
        ('with E19 at mux 2', ['-t', 'x', '{dtb}', park, 'pinctrl-single,pins', *e19_mux2],
         park + ': pinctrl-single,pins is <'),
        ('without the park group selected', ['-t', 'u', '{dtb}', '/bus@f0000/ethernet@8000000', 'pinctrl-0',
                                             cpsw_pins[0]], '/ethernet@8000000: pinctrl-0 is <'),
        ('with main_uart1 enabled', ['-t', 's', '{dtb}', '/bus@f0000/serial@2810000', 'status', 'okay'],
         '/bus@f0000/serial@2810000: status is "okay", wanted "disabled"')):
    dtb = work / f'cap-{name.split(" <")[0].replace(" ", "-")}.dtb'
    shutil.copyfile(cap, dtb)
    subprocess.run(['fdtput', *[a.format(dtb=dtb) for a in edit]], check=True)
    rc, err = gate(dtb, CAP_TABLE)
    assert rc != 0 and why in err, (name, rc, err)
    print(f'PASS cap tree {name} fails the build gate:', err)
skpoll = work / 'sk-with-int-poll.dtb'
shutil.copyfile(sk, skpoll)
subprocess.run(['fdtput', '-t', 'u', str(skpoll), f'{mdio}/ethernet-phy@1', poll, '1', '13', '1'], check=True)
rc, err = gate(skpoll, SK_TABLE)
assert rc != 0 and f'has {poll}, which has no row' in err, (rc, err)
print(f'PASS SK tree with {poll} fails the build gate:', err)
skreset = work / 'sk-with-reset-line.dtb'
shutil.copyfile(sk, skreset)
subprocess.run(['fdtput', '-t', 'u', str(skreset), f'{mdio}/ethernet-phy@1', 'reset-gpios', '1', '14', '1'], check=True)
rc, err = gate(skreset, SK_TABLE)
assert rc != 0 and 'has reset-gpios, which has no row' in err, (rc, err)
print('PASS SK tree with the cap\'s reset line fails the build gate:', err)


def body(text, head):
    i = text.index(head)
    return text[i:text.index('\n}\n', i) + 3]


drv = (kernel / 'drivers/net/phy/dp83867.c').read_text()
assert re.search(r'->int_output = of_property_read_bool\(of_node, "ti,int-pwdn-output"\);', drv), \
    'the driver does not read ti,int-pwdn-output'
reset = body(drv, 'static int dp83867_phy_reset(struct phy_device *phydev)\n{')
sw = reset.index('DP83867_SW_RESET')
cond = reset.index('if (dp->int_output)')
oe = reset.index('dp83867_int_output_set(phydev, DP83867_CFG3_INT_OE)', cond)
pdown = reset.index('dp83867_int_output_powerup(phydev)')
assert sw < cond < oe < pdown < reset.index('DP83867_PHYCTRL') < reset.index('DP83867_SW_RESTART'), \
    'INT_OE and the power-down clear must follow the reset, before the rest of it'
# with 0055, the cap's pin (kebag-logic,int-poll-gpios) is made an output first: INT_OE only, no BMCR access
if '\tstruct gpio_desc *int_gpio;' in drv:
    pin = reset.index('\tif (dp->int_gpio)\n\t\tdp83867_int_output_set(phydev, DP83867_CFG3_INT_OE);\n')
    assert sw < pin < cond, 'the INT pin of 0055 must be made an output right after the reset'
print('PASS dp83867: after SW_RESET, INT_OE is set and BMCR power-down cleared, first')

# dp83867_boot_train (ethcap 0038) starts training at probe through this reset;
# config_init writes CFG3 from known bits, never from a read; MICR stays 0 when polled.
assert 'ret = dp83867_phy_reset(phydev);' in body(drv, 'static int dp83867_boot_train(')
init = body(drv, 'static int dp83867_config_init(')
# (0055 puts the INT pin's arm between the two, when the cap's line is named)
branch = re.search(r'\tif \(dp83867->int_output\) \{\n(.*?)\n\t\} else (?:if \(dp83867->int_gpio\) \{\n'
                   r'\t\tdp83867_int_poll_arm\(phydev\);\n\t\} else )?\{\n\t\tval = phy_read\(phydev, DP83867_CFG3\);',
                   init, re.S)
assert branch and 'dp83867_int_output_set(phydev, DP83867_CFG3_INT_OE |' in branch[1] \
    and 'DP83867_CFG3_ROBUST_AUTO_MDIX' in branch[1] and 'phy_read' not in branch[1], \
    'config_init must write CFG3 for ti,int-pwdn-output from known bits'
intr = body(drv, 'static int dp83867_config_intr(')
assert re.search(r'else \{\s*micr_status = 0x0;\s*err = phy_write\(phydev, MII_DP83867_MICR, micr_status\);', intr)
print('PASS dp83867: probe training resets through it, config_init writes CFG3 from known bits, '
      'config_intr keeps MICR 0 when polled')

# The reset, Wake-on-LAN and their helpers as the tree has them, against a register
# model with missed MDIO reads injected (dp83867-int-output-harness.c).
parts = re.findall(r'^#define .*(?:\\\n.*)*$', drv[:drv.index('\nstruct dp83867_private {')], re.M)
parts += re.findall(r'^#define DP83867_(?:ID_READS|CTRL1000_\w+)\b.*$', drv, re.M)
for head in ('enum {\n\tDP83867_PORT_MIRROING_KEEP,', 'struct dp83867_private {'):
    i = drv.index(head)
    parts.append(drv[i:drv.index('\n};\n', i) + 4])
helpers = ['dp83867_int_output_polled', 'dp83867_int_output_set', 'dp83867_int_output_powerup']
for name in helpers:
    head = re.search(rf'^static \w+ {name}\(.*?\)\n\{{', drv, re.M | re.S)
    if head:
        parts.append(body(drv, head[0]))
        if name == 'dp83867_int_output_set':
            parts.insert(0, '#define HAVE_INT_OUTPUT_SET 1')
if '\tstruct gpio_desc *int_gpio;' in drv:
    parts.insert(0, '#define HAVE_INT_POLL 1')
for head in ('static int dp83867_set_wol(', 'static void dp83867_get_wol(',
             'static int dp83867_phy_reset(struct phy_device *phydev)\n{',
             'static int dp83867_read_ctrl1000(', 'static int dp83867_boot_train(', 'static u32 dp83867_read_id(',
             'static bool dp83867_bit_slip(',
             'static bool dp83867_id_word_slipped(', 'static bool dp83867_id_slipped(',
             'static void dp83867_note_stray_id(', 'static void dp83867_check_id(',
             'static int dp83867_probe('):
    parts.append(body(drv, head))
(work / 'dp83867-extracted.inc').write_text('\n'.join(parts) + '\n')
exe = work / 'dp83867-int-output'
subprocess.run([os.environ.get('CC', 'cc'), '-std=gnu11', '-Wall', '-Werror', '-Wno-unused-function',
                '-Wno-unused-macros', '-I', str(work), '-o', str(exe),
                str(Path(__file__).with_name('dp83867-int-output-harness.c'))], check=True)
subprocess.run([str(exe)], check=True)
print('PASS dp83867: INT/PWDN an output and the PHY powered up despite missed reads; '
      'the line never driven; Wake-on-LAN neither offered nor accepted, nor with kebag-logic,int-poll-gpios')

binding = (kernel / 'Documentation/devicetree/bindings/net/ti,dp83867.yaml').read_text()
assert re.search(r'^  ti,int-pwdn-output:\n    type: boolean$', binding, re.M), 'no binding for ti,int-pwdn-output'
print('PASS binding: ti,dp83867.yaml describes', prop)
assert re.search(r'^  kebag-logic,int-poll-gpios:\n    maxItems: 1$', binding, re.M), f'no binding for {poll}'
assert ('  - if:\n      required:\n        - kebag-logic,int-poll-gpios\n    then:\n      properties:\n'
        '        interrupts: false\n        ti,int-pwdn-output: false\n') in binding, f'{poll} not exclusive'
print('PASS binding: ti,dp83867.yaml describes', poll, 'and refuses it with interrupts or', prop)
