#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The RTL8211F's driver sets up its own chip only, with the chip's EEE mode and ALDPS off and read back.

Usage: test-rtl8211f.py <patched linux tree> WORKDIR

No RTL8211F board has run this: the test is a model. The driver's functions and phylib's phy_init_hw, phy_suspend and
genphy_soft_reset are taken from the tree and run against a model of the chip's paged registers (rtl8211f-harness.c).
The model starts with everything the set-up must turn round: EEE mode and ALDPS on, the transmit delay on, a wake-up
event and an interrupt source enabled.

- An RTL8211F: after the attach EEE mode and ALDPS are off, the receive delay is on, the transmit delay off, no
  wake-up event or interrupt source is left, and the other bits of PHYCR1 and PHYCR2 are as they were.
- The same if a soft reset restores the EEE bit: no public source says whether it does.
- A bit that does not clear fails the attach.
- realtek,aldps-enable keeps ALDPS on; the build's device tree check refuses it for our boards.
- One right read of the ID, at probe or at any attach, is enough. Without one: no write, and the attach is refused.
- Another chip: its ID in phy_id, one error line naming both IDs.
- Each mutant fails its case.

Fixtures are retained in WORKDIR.
"""
from itertools import product
from pathlib import Path
import os
import re
import subprocess
import sys

kernel = Path(sys.argv[1]).resolve()
work = Path(sys.argv[2]).resolve()
work.mkdir(parents=True, exist_ok=True)
here = Path(__file__).resolve().parent
RTL8211F, DP83867 = '001cc916', '2000a231'
EEE, ALDPS = 0x0020, 0x1006
ENODEV, EIO = -19, -5
WARNING = 'log warn PHY ID 0x001cc916 not read at probe: '

driver = (kernel / 'drivers/net/phy/realtek/realtek_main.c').read_text()
phy_device = (kernel / 'drivers/net/phy/phy_device.c').read_text()


def functions(text):
    """name: text, for each function defined at the left margin"""
    found = re.finditer(r'^(?:static )?(?:int|void|bool|u32)\s+(\w+)\([^;{]*\)\n\{\n.*?^\}\n', text, re.M | re.S)
    return {m[1]: m[0] for m in found}


DRIVER = ('rtl821x_probe', 'rtl8211f_read_id', 'rtl8211f_check_id', 'rtl8211f_refuse', 'rtl8211f_disable_pme', 'rtl8211f_probe',
          'rtl8211f_ack_interrupt', 'rtl8211f_config_intr', 'rtl8211f_config_rgmii_delay', 'rtl8211f_config_clk_out',
          'rtl8211f_disable_autonomous_eee', 'rtl8211f_config_aldps', 'rtl8211f_config_rxc_ssc',
          'rtl8211f_config_sysclk_ssc', 'rtl8211f_config_clkout_ssc', 'rtl8211f_config_init', 'rtl821x_suspend',
          'rtl8211f_power_saving_off', 'rtl8211f_checked_config_init', 'rtl8211f_suspend')


def entry(text):
    """The driver table's entry of the RTL8211F."""
    return re.search(r'PHY_ID_MATCH_EXACT\(0x001cc916\),\n(.*?)\n\t\}', text, re.S)[1]


def extracted(text):
    f, phylib = functions(text), functions(phy_device)
    defines = re.findall(r'^#define (?:RTL8211F_|RTL821x_|RTL_8211FVD_|RTL8211FVD_)\w+[ \t]+(?:.*\\\n)*.*\n', text, re.M)
    struct = re.search(r'^struct rtl821x_priv \{\n.*?^\};\n', text, re.M | re.S)[0]
    soft_reset = phylib['genphy_soft_reset']
    return '\n'.join([*defines, struct, 'static ' + soft_reset, *[f[n] for n in DRIVER],
                      *['static ' + phylib[n] for n in ('phy_init_hw', 'phy_suspend')]])


def build(name, text):
    d = work / name
    d.mkdir(exist_ok=True)
    (d / 'extracted.inc').write_text(extracted(text))
    config_init = re.search(r'\.config_init\t= &(\w+),', entry(text))[1]
    exe = d / 'harness'
    subprocess.run([os.environ.get('HOSTCC', 'cc'), '-std=gnu11', '-Wall', '-Wno-unused', '-Wno-format',
                    '-Wno-format-extra-args', '-Wno-int-conversion', '-Werror', f'-DCONFIG_INIT={config_init}',
                    '-DRTL8211F_PHYCR1_REG=0x18', '-DRTL8211F_PHYCR2_REG=0x19', f'-DPHY_EEE_BIT={EEE}',
                    f'-DALDPS_BIT={ALDPS & 4}', '-I', str(d), '-o', str(exe), str(here / 'rtl8211f-harness.c')],
                   check=True)
    return exe


class Run:
    def __init__(self, exe, chip, faults, steps, *options):
        out = subprocess.run([str(exe), chip, faults, steps, *options], text=True, capture_output=True, check=True)
        self.lines = out.stdout.splitlines()

    def seen(self, *kinds):
        return [line for line in self.lines if line.split()[0] in kinds]

    def results(self):
        return [(int(line.split()[1]), line.split()[3]) for line in self.seen('result')]

    def registers(self, at=-1):
        words = self.seen('registers')[at].split()[1:]
        return {name: int(value, 16) for name, value in zip(words[::2], words[1::2])}

    def set_up(self):
        before, after = self.registers(0), self.registers()
        assert after['phycr2'] == before['phycr2'] & ~EEE, after
        assert after['phycr1'] == before['phycr1'] & ~ALDPS, after
        assert after['txcr'] & 0x100 == 0 and after['rxcr'] & 8, after
        assert after['wol'] == after['iner'] == after['page'] == 0, after

    def untouched(self):
        assert not self.seen('write', 'page'), self.seen('write', 'page')
        assert self.registers(0) == self.registers()


def own_chip(exe):
    t = Run(exe, RTL8211F, '', 'paa')
    assert t.results() == [(0, RTL8211F)] * 3, t.results()
    t.set_up()
    assert len(t.seen('id-read')) == 2 and not t.seen('log'), 'the ID is read once'


def reset_restores_eee(exe):
    t = Run(exe, RTL8211F, '', 'pa', 'reset-restores-eee')
    assert t.results()[1] == (0, RTL8211F)
    t.set_up()


def soft_reset_after_eee(exe):
    writes = Run(exe, RTL8211F, '', 'pa').seen('write')
    cleared = next(i for i, line in enumerate(writes) if line.startswith('write 0.25 '))
    assert any(line.startswith('write 0.0 9') for line in writes[cleared:]), 'BMCR reset and restart after the change'


def stuck_bits(exe):
    for option in ('eee-stuck', 'aldps-stuck'):
        t = Run(exe, RTL8211F, '', 'pa', option)
        assert t.results()[1][0] == EIO, option
        assert [line for line in t.seen('log') if 'EEE mode or ALDPS not off' in line], option


def aldps_asked_for(exe):
    t = Run(exe, RTL8211F, '', 'pa', 'realtek,aldps-enable')
    assert t.results()[1][0] == 0 and t.registers()['phycr1'] & ALDPS == ALDPS and not t.registers()['phycr2'] & EEE


def bad_reads_then_right(exe):
    for faults in ('x', 'l', 'h', 'E', 'xl', 'xx'):
        t = Run(exe, RTL8211F, faults, 'pa')
        assert t.results() == [(0, RTL8211F)] * 2 and not t.seen('log'), faults
        t.set_up()


def other_chip(exe):
    # the second one differs from an RTL8211F in the high word only
    for chip in (DP83867, '2000c916'):
        t = Run(exe, chip, '', 'paa')
        t.untouched()
        assert t.results() == [(0, RTL8211F)] + [(ENODEV, chip)] * 2, t.results()
        assert len(t.seen('id-read')) == 18, 'three reads each time'
        warning, error = t.seen('log')
        assert warning.startswith(WARNING), warning
        assert error.startswith('log err wrong device tree: ') and '0x001cc916' in error and f'0x{chip}' in error, error


def not_right_at_probe(exe):
    for reads in product('rxlhE', repeat=3):
        faults = ''.join(reads)
        if 'r' in faults:
            continue
        t = Run(exe, RTL8211F, faults, 'p')
        t.untouched()
        assert t.results() == [(0, RTL8211F)] and t.seen('log')[0].startswith(WARNING), faults
        t = Run(exe, RTL8211F, faults, 'pa')
        assert t.results()[1] == (0, RTL8211F), faults
        t.set_up()
        # no right read at the attach either: refused, and set up at the next one
        t = Run(exe, RTL8211F, faults + faults, 'paa')
        assert [r[0] for r in t.results()] == [0, ENODEV, 0] and t.results()[2][1] == RTL8211F, faults
        named = any('wrong device tree' in line for line in t.seen('log'))
        assert named == ('ll' in faults), 'an ID is named only if two reads running gave it'
        t.set_up()


def silent(exe):
    t = Run(exe, RTL8211F, '', 'Spa')
    t.untouched()
    assert t.results()[1] == (ENODEV, RTL8211F) and t.seen('log')[1].startswith('log err no PHY ID in 3 reads: ')
    t = Run(exe, RTL8211F, '', 'SpaAa')
    assert [r[0] for r in t.results()] == [0, ENODEV, 0], 'silent: refused, then asked again'
    t.set_up()


CASES = {
    own_chip: 'EEE mode and ALDPS off, the receive delay only, no wake-up or interrupt source; the ID read once',
    reset_restores_eee: 'the same if a soft reset restores the EEE bit',
    soft_reset_after_eee: 'a soft reset follows the change of the EEE bit',
    stuck_bits: 'an EEE or ALDPS bit that does not clear fails the attach, and says so',
    aldps_asked_for: 'realtek,aldps-enable keeps ALDPS',
    bad_reads_then_right: 'one or two bad reads, then the right ID: set up as usual',
    other_chip: 'another chip: no write, its ID in phy_id, one error line, the attach refused',
    not_right_at_probe: 'no right ID at probe: no write; set up at the first attach that reads it right',
    silent: 'a silent chip: no write, the attach refused, set up once it answers',
}

harness = build('driver', driver)
for case, what in CASES.items():
    case(harness)
    print('PASS RTL8211F model:', what)

MUTANTS = {
    'EEE left on': ('RTL8211F_PHYCR2_PHY_EEE_ENABLE, 0);\n\tif (ret > 0)\n\t\tret = genphy_soft_reset(phydev);',
                    '0, 0);', soft_reset_after_eee),
    'EEE not cleared again': ('\tret = rtl8211f_disable_autonomous_eee(phydev);\n', '\tret = 0;\n', reset_restores_eee),
    'EEE not read back': ('\tif (ret & RTL8211F_PHYCR2_PHY_EEE_ENABLE)\n\t\treturn -EIO;\n', '', stuck_bits),
    'ALDPS left on': ('RTL8211F_PHYCR1, aldps, 0);', 'RTL8211F_PHYCR1, 0, 0);', own_chip),
    'ALDPS not read back': ('return ret & aldps ? -EIO : 0;', 'return 0;', stuck_bits),
    'ALDPS off when asked for': ('\tif (priv->enable_aldps)\n\t\treturn 0;\n', '', aldps_asked_for),
    'one read': ('RTL8211F_ID_READS\t3', 'RTL8211F_ID_READS\t1', bad_reads_then_right),
    'one other ID is named': ('\t\tif (id == last)\n', '\t\tif (id)\n', not_right_at_probe),
    'the high word is not looked at': ('(u32)high << 16 | low', '0x001c0000 | low', other_chip),
    'half an answer counts': (' || high == 0xffff || low == 0xffff', '', not_right_at_probe),
    'phy_id not stored': ('\t\tphydev->phy_id = other;\n', '', other_chip),
    'phy_id left at the bad ID': ('\t\t\tphydev->phy_id = id;\n', '', not_right_at_probe),
    'the probe goes on': ('\t\t\t    phydev->phy_id);\n\t\treturn 0;\n', '\t\t\t    phydev->phy_id);\n', other_chip),
    'the attach goes on': ('\t\tif (!priv->id_right)\n\t\t\treturn rtl8211f_refuse(phydev, other);\n',
                           '\t\tif (!priv->id_right)\n\t\t\trtl8211f_refuse(phydev, other);\n', other_chip),
    'the suspend writes': ('\tif (!priv->id_right)\n\t\treturn 0;\n\n\tret = rtl821x_susp', '\tret = rtl821x_susp', other_chip),
    'the interrupt set-up writes': ('\tif (!priv->id_right)\n\t\treturn 0;\n\n\tif (phydev->interrupts',
                                    '\tif (phydev->interrupts', other_chip),
    'the wake-up events left on after a late ID': ('\t\t/* what the probe left out */\n\t\tret = rtl8211f_disable_pme(phydev);\n',
                                                   '\t\tret = 0;\n', silent),
    'mainline\'s config_init': ('.config_init\t= &rtl8211f_checked_config_init', '.config_init\t= &rtl8211f_config_init',
                                own_chip),
}
for name, (text, instead, case) in MUTANTS.items():
    assert driver.count(text) == 1, (name, driver.count(text))
    exe = build('mutant-' + re.sub(r'\W+', '-', name), driver.replace(text, instead))
    try:
        case(exe)
    except AssertionError:
        continue
    sys.exit(f'FAIL mutant "{name}" passes: {CASES[case]}')
print(f'PASS each of the {len(MUTANTS)} mutants fails its case')
