#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The RTL8211F's driver sets up its own chip only, with the chip's EEE mode and ALDPS off and read back.

Usage: test-rtl8211f.py <patched linux tree> WORKDIR

No RTL8211F board has run this: the test is a model. The driver's functions and phylib's phy_init_hw, phy_suspend and
genphy_soft_reset are taken from the tree and run against a model of the chip's paged registers (rtl8211f-harness.c).
The model starts with everything the set-up must turn round: EEE mode, ALDPS and the clock output on, the transmit
delay on, a wake-up event and an interrupt source enabled. Each opening of the port finds the power-on values again.

- An RTL8211F: after each attach EEE mode and ALDPS are off, the receive delay is on, the transmit delay off, no
  wake-up event or interrupt source is left, and the other bits of PHYCR1 and PHYCR2 are as they were.
- The clock output is off with realtek,clkout-disable, as in rev D's tree, and as it was without.
- The same if a soft reset restores the EEE bit: no public source says whether it does.
- A bit that does not clear fails the attach.
- One bad read of the page register, at any point, does no harm. One of PHYCR2 does none, or this opening is refused
  and the next one, after a reset, sets the chip up. Never an open port with a wrong set-up.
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
EEE, ALDPS, CLKOUT, HOME_PAGE = 0x0020, 0x1006, 0x0001, 0xa43
# rev D's property, and without it: with it mainline makes a soft reset of its own before the EEE bit is cleared
CLKOUT_OFF = 'realtek,clkout-disable'
BOARDS = ((CLKOUT_OFF,), ())
RESETS = ((), ('reset-restores-eee',))
ENODEV, EIO = -19, -5
WARNING = 'log warn PHY ID 0x001cc916 not read at probe: '

driver = (kernel / 'drivers/net/phy/realtek/realtek_main.c').read_text()
phy_device = (kernel / 'drivers/net/phy/phy_device.c').read_text()


def functions(text):
    """name: text, for each function defined at the left margin"""
    found = re.finditer(r'^(?:static )?(?:int|void|bool|u32)\s+(\w+)\([^;{]*\)\n\{\n.*?^\}\n', text, re.M | re.S)
    return {m[1]: m[0] for m in found}


DRIVER = ('rtl821x_read_page', 'rtl821x_write_page', 'rtl821x_probe', 'rtl8211f_read_id', 'rtl8211f_note_page',
          'rtl8211f_read_page', 'rtl8211f_check_id', 'rtl8211f_refuse', 'rtl8211f_disable_pme', 'rtl8211f_probe',
          'rtl8211f_ack_interrupt', 'rtl8211f_config_intr', 'rtl8211f_config_rgmii_delay', 'rtl8211f_config_clk_out',
          'rtl8211f_disable_autonomous_eee', 'rtl8211f_config_aldps', 'rtl8211f_config_rxc_ssc',
          'rtl8211f_config_sysclk_ssc', 'rtl8211f_config_clkout_ssc', 'rtl8211f_config_init', 'rtl821x_suspend',
          'rtl8211f_power_saving_off', 'rtl8211f_check_set_up', 'rtl8211f_checked_config_init',
          'rtl8211f_checked_config_intr', 'rtl8211f_suspend')
CALLBACKS = ('probe', 'config_init', 'config_intr', 'suspend', 'read_page', 'write_page', 'disable_autonomous_eee')


def entry(text, chip='0x001cc916'):
    """The driver table's entry of the RTL8211F, or of another chip: {callback: function}."""
    fields = re.search(rf'PHY_ID_MATCH_EXACT\({chip}\),\n(.*?)\n\t\}}', text, re.S)[1]
    return dict(re.findall(r'\.(\w+)\s*= &?(\w+),', fields))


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
    table = entry(text)
    callbacks = ' '.join(f'.{name} = {table[name]},' for name in CALLBACKS)
    exe = d / 'harness'
    subprocess.run([os.environ.get('HOSTCC', 'cc'), '-std=gnu11', '-Wall', '-Wno-unused', '-Wno-format',
                    '-Wno-format-extra-args', '-Wno-int-conversion', '-Werror', f'-DTABLE_CALLBACKS={callbacks}',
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

    def set_up(self, *options):
        """The registers of an open port, for these device tree properties."""
        before, after = self.registers(0), self.registers()
        assert after['phycr2'] == before['phycr2'] & ~EEE & ~(CLKOUT if CLKOUT_OFF in options else 0), after
        assert after['phycr1'] == before['phycr1'] & ~ALDPS, after
        assert after['txcr'] & 0x100 == 0 and after['rxcr'] & 8, after
        assert after['wol'] == after['iner'] == 0 and after['page'] == HOME_PAGE, after
        assert not self.seen('access'), 'no access while the reset line holds the chip'

    def untouched(self):
        assert not self.seen('write', 'page'), self.seen('write', 'page')
        assert self.registers(0)['phycr2'] == self.registers()['phycr2']


def own_chip(exe):
    assert len(Run(exe, RTL8211F, '', 'p').seen('id-read')) == 2, 'the ID is read at the probe'
    for board, reset in product(BOARDS, RESETS):
        for steps in ('pa', 'paa', 'paaa'):
            t = Run(exe, RTL8211F, '', steps, *board, *reset)
            assert t.results() == [(0, RTL8211F)] * len(steps), (steps, board, reset, t.results())
            t.set_up(*board)
            assert len(t.seen('id-read')) == 2 and not t.seen('log'), 'the ID is read once'


def soft_reset_after_eee(exe):
    for board in BOARDS:
        writes = Run(exe, RTL8211F, '', 'pa', *board).seen('write')
        phycr2 = [(i, int(line.split()[2], 16)) for i, line in enumerate(writes) if line.startswith(f'write {HOME_PAGE:x}.25 ')]
        cleared = next(i for i, value in phycr2 if not value & EEE)
        assert any(re.match(r'write \w+\.0 9', line) for line in writes[cleared:]), 'BMCR reset and restart after the change'


def stuck_bits(exe):
    for option, board, reset in product(('eee-stuck', 'aldps-stuck'), BOARDS, RESETS):
        t = Run(exe, RTL8211F, '', 'pa', option, *board, *reset)
        assert t.results()[1][0] == EIO, option
        assert [line for line in t.seen('log') if 'not as the device tree asks' in line], option


def aldps_asked_for(exe):
    t = Run(exe, RTL8211F, '', 'pa', 'realtek,aldps-enable')
    assert t.results()[1][0] == 0 and t.registers()['phycr1'] & ALDPS == ALDPS and not t.registers()['phycr2'] & EEE


def one_bad_read(exe, register, refusals):
    """Each of the first 15 reads of a register in turn goes wrong; an opening makes three of them or more."""
    for nth, board in product(range(1, 16), BOARDS):
        for openings in range(1, 8):
            t = Run(exe, RTL8211F, '', 'p' + 'a' * openings, *board, f'{register}={nth}')
            codes = [r[0] for r in t.results()]
            assert codes.count(EIO) <= refusals and set(codes) <= {0, EIO}, (register, nth, codes)
            if codes[-1] == 0:
                t.set_up(*board)
        assert codes[-1] == 0, (register, nth, codes)


def bad_page_read(exe):
    one_bad_read(exe, 'bad-page', refusals=0)


def bad_phycr2_read(exe):
    one_bad_read(exe, 'bad-phycr2', refusals=1)


def late_right_read(exe):
    """The only right read is each one of the first attach and of the second, in turn."""
    for before, board, reset in product(range(3, 9), BOARDS, RESETS):
        t = Run(exe, RTL8211F, 'x' * before + 'r', 'paa', *board, *reset)
        refused = before >= 6
        assert [r[0] for r in t.results()] == [0, ENODEV if refused else 0, 0], (before, t.results())
        assert len(t.seen('id-read')) == 2 * (before + 1), 'no read of the ID after the right one'
        t.set_up(*board)


def bad_reads_then_right(exe):
    for faults, board in product(('x', 'l', 'h', 'E', 'xl', 'xx'), BOARDS):
        t = Run(exe, RTL8211F, faults, 'pa', *board)
        assert t.results() == [(0, RTL8211F)] * 2 and not t.seen('log'), faults
        t.set_up(*board)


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
    # without a reset line, what a loader left is still there at the late first set-up
    for line in ((), ('no-reset-line',)):
        t = Run(exe, RTL8211F, '', 'SpaAa', *line)
        assert [r[0] for r in t.results()] == [0, ENODEV, 0], 'silent: refused, then asked again'
        t.set_up()


CASES = {
    own_chip: 'EEE mode and ALDPS off, the receive delay only, no wake-up or interrupt source; the ID read once; the '
              'same at each opening, with and without the clock output, and if a soft reset restores the EEE bit',
    soft_reset_after_eee: 'a soft reset follows the change of the EEE bit',
    stuck_bits: 'an EEE or ALDPS bit that does not clear fails the attach, and says so',
    aldps_asked_for: 'realtek,aldps-enable keeps ALDPS',
    bad_page_read: 'one bad read of the page register, at any point, leaves the set-up right and the chip on its page',
    bad_phycr2_read: 'one bad read of PHYCR2 never leaves an open port with a wrong set-up; the next opening is right',
    late_right_read: 'the first right ID at any read of the first or second attach: set up as usual',
    bad_reads_then_right: 'one or two bad reads, then the right ID: set up as usual',
    other_chip: 'another chip: no write, its ID in phy_id, one error line, the attach refused',
    not_right_at_probe: 'no right ID at probe: no write; set up at the first attach that reads it right',
    silent: 'a silent chip: no write, the attach refused, set up once it answers',
}

# The RTL8211F-VD shares some of these functions. It has no ID check, so none of them may depend on one.
functions_now = functions(driver)
for callback, function in entry(driver, 'RTL_8211FVD_PHYID').items():
    assert 'id_right' not in functions_now.get(function, ''), f"the RTL8211F-VD's {callback}, {function}, waits for an ID check"
print("PASS the RTL8211F-VD's callbacks do not depend on the RTL8211F's ID check")

harness = build('driver', driver)
for case, what in CASES.items():
    case(harness)
    print('PASS RTL8211F model:', what)

MUTANTS = {
    'EEE left on': ('RTL8211F_PHYCR2_PHY_EEE_ENABLE, 0);\n\tif (ret > 0)\n\t\tret = genphy_soft_reset(phydev);',
                    '0, 0);', soft_reset_after_eee),
    'EEE not cleared again': ('\tret = rtl8211f_disable_autonomous_eee(phydev);\n', '\tret = 0;\n', own_chip),
    'EEE not read back': ('u16 known = RTL8211F_PHYCR2_PHY_EEE_ENABLE | ', 'u16 known = ', stuck_bits),
    'spread spectrum not read back': ('RTL8211F_PHYCR2_PHY_EEE_ENABLE | RTL8211F_SYSCLK_SSC_EN |\n\t\t    RTL8211F_CLKOUT_SSC_EN;',
                                      'RTL8211F_PHYCR2_PHY_EEE_ENABLE;', bad_phycr2_read),
    'no read-back at all': ('ret = rtl8211f_check_set_up(phydev);', 'ret = 0;', stuck_bits),
    'ALDPS left on': ('RTL8211F_PHYCR1, RTL8211F_ALDPS, 0);', 'RTL8211F_PHYCR1, 0, 0);', own_chip),
    'ALDPS not read back': ('(ret & RTL8211F_ALDPS) != want', 'false', stuck_bits),
    'ALDPS off when asked for': (' || priv->enable_aldps)\n\t\treturn ret;', ')\n\t\treturn ret;', aldps_asked_for),
    # the reviews of #237: with the clock output off mainline resets the chip itself, before the EEE bit is cleared
    'power saving left on with the clock output off': (
        'ret = rtl8211f_power_saving_off(phydev);', 'ret = priv->disable_clk_out ? 0 : rtl8211f_power_saving_off(phydev);',
        own_chip),
    'power saving off before mainline\'s set-up': (
        '\tret = rtl8211f_config_init(phydev);\n\tif (ret)\n\t\treturn ret;\n\n\tret = rtl8211f_power_saving_off(phydev);\n',
        '\tret = rtl8211f_power_saving_off(phydev);\n\tif (ret)\n\t\treturn ret;\n\n\tret = rtl8211f_config_init(phydev);\n',
        own_chip),
    'the clock output left on': ('\tif (!priv->disable_clk_out)\n\t\treturn 0;\n', '\treturn 0;\n', own_chip),
    'a late right ID counts at the first read only': (
        'if (id == phydev->drv->phy_id && ', 'if (id == phydev->drv->phy_id && (!phydev->attached_dev || !i) && ', late_right_read),
    'the page is read before each paged access': ('.read_page\t= rtl8211f_read_page', '.read_page\t= rtl821x_read_page',
                                                  bad_page_read),
    'the page is noted after one read': ('\t    page != phy_read(phydev, RTL821x_PAGE_SELECT))', '\t    false)', bad_page_read),
    'one bad read-back refuses': ('for (i = 0; i < RTL8211F_READS; i++) {\n\t\t\tret = rtl8211f_check', 'for (i = 0; i < 1; i++) {\n\t\t\tret = rtl8211f_check',
                                  bad_page_read),
    'mainline\'s probe': ('.probe\t\t= rtl8211f_probe', '.probe\t\t= rtl821x_probe', own_chip),
    'mainline\'s suspend': ('.suspend\t= rtl8211f_suspend', '.suspend\t= rtl821x_suspend', other_chip),
    'mainline\'s config_intr': ('.config_intr\t= &rtl8211f_checked_config_intr', '.config_intr\t= &rtl8211f_config_intr', other_chip),
    'one read': ('RTL8211F_READS\t3', 'RTL8211F_READS\t1', bad_reads_then_right),
    'one other ID is named': ('\t\tif (id == last && ', '\t\tif (id && ', not_right_at_probe),
    'the high word is not looked at': ('(u32)high << 16 | low', '0x001c0000 | low', other_chip),
    'half an answer counts': (' || high == 0xffff || low == 0xffff', '', not_right_at_probe),
    'phy_id not stored': ('\t\tphydev->phy_id = other;\n', '', other_chip),
    'phy_id left at the bad ID': ('\t\t\tphydev->phy_id = id;\n', '', not_right_at_probe),
    'the probe goes on': ('\t\t\t    phydev->phy_id);\n\t\treturn 0;\n', '\t\t\t    phydev->phy_id);\n', other_chip),
    'the attach goes on': ('\t\tif (!priv->id_right)\n\t\t\treturn rtl8211f_refuse(phydev, other);\n',
                           '\t\tif (!priv->id_right)\n\t\t\trtl8211f_refuse(phydev, other);\n', other_chip),
    'the suspend writes': ('\tif (!priv->id_right)\n\t\treturn 0;\n\n\tret = rtl821x_susp', '\tret = rtl821x_susp', other_chip),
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
