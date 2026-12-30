#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The RTL8211F's driver sets up its own chip only, with the chip's EEE mode and ALDPS off and read back.

Usage: test-rtl8211f.py <patched linux tree> WORKDIR

No RTL8211F board has run this: the test is a model. The driver's functions and phylib's phy_init_hw, phy_suspend and
genphy_soft_reset are taken from the tree and run against a model of the chip's paged registers (rtl8211f-harness.c).
The model starts with everything the set-up must turn round: EEE mode, ALDPS and the clock output on, the transmit
delay on, a wake-up event and an interrupt source enabled. Each opening of the port finds the power-on values again.

- An RTL8211F: after each attach EEE mode and ALDPS are off, the receive delay is on, the transmit delay off, no
  wake-up event or interrupt source is left, and the other bits of the four registers are as they were.
- The clock output is off with realtek,clkout-disable, as in rev D's tree, and as it was without.
- The same if a soft reset restores the EEE bit: no public source says whether it does.
- A setting that does not take fails the attach, each bit alone, in both directions.
- One bad read of the page register, at any point, does no harm. One of PHYCR1, PHYCR2 or a delay register does none, or
  this opening is refused and the next one, after a reset, sets the chip up. Never an open port with a wrong bit, and
  that includes the bits that the driver does not know. The word is all ones, or shifted by a bit.
- The last soft reset finds PHYCR2 right, whatever was misread before, and also if one of the two is lost. What they
  change by themselves is in the log.
- Such a bit that no write brings back is named in the log, and refuses nothing.
- A page select that is lost, wherever it is: the same. So is a lost write, together with one bad read, in every pair.
- Two equal bad reads as the page is noted: this opening may be wrong, never the next one.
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
SYSCLK_SSC, CLKOUT_SSC = 0x0008, 0x0080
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
    found = re.finditer(r'^(?:static )?(?:int|void|bool|u16|u32)\s+(\w+)\([^;{]*\)\n\{\n.*?^\}\n', text, re.M | re.S)
    return {m[1]: m[0] for m in found}


DRIVER = ('rtl821x_read_page', 'rtl821x_write_page', 'rtl821x_probe', 'rtl8211f_read_id', 'rtl8211f_read_at', 'rtl8211f_sure',
          'rtl8211f_check_page', 'rtl8211f_note_reset_values', 'rtl8211f_read_page', 'rtl8211f_check_id', 'rtl8211f_refuse', 'rtl8211f_disable_pme',
          'rtl8211f_probe', 'rtl8211f_ack_interrupt', 'rtl8211f_config_intr', 'rtl8211f_config_rgmii_delay',
          'rtl8211f_config_clk_out',
          'rtl8211f_disable_autonomous_eee', 'rtl8211f_config_aldps', 'rtl8211f_config_rxc_ssc',
          'rtl8211f_config_sysclk_ssc', 'rtl8211f_config_clkout_ssc', 'rtl8211f_config_init', 'rtl821x_suspend',
          'rtl8211f_settings', 'rtl8211f_settle', 'rtl8211f_settle_all', 'rtl8211f_soft_reset', 'rtl8211f_settle_set_up',
          'rtl8211f_checked_config_init',
          'rtl8211f_checked_config_intr', 'rtl8211f_suspend')
CALLBACKS = ('probe', 'config_init', 'config_intr', 'suspend', 'read_page', 'write_page', 'disable_autonomous_eee')


def entry(text, chip='0x001cc916'):
    """The driver table's entry of the RTL8211F, or of another chip: {callback: function}."""
    fields = re.search(rf'PHY_ID_MATCH_EXACT\({chip}\),\n(.*?)\n\t\}}', text, re.S)[1]
    return dict(re.findall(r'\.(\w+)\s*= &?(\w+),', fields))


def extracted(text):
    f, phylib = functions(text), functions(phy_device)
    defines = re.findall(r'^#define (?:RTL8211F_|RTL821x_|RTL_8211FVD_|RTL8211FVD_)\w+[ \t]+(?:.*\\\n)*.*\n', text, re.M)
    structs = re.findall(r'^struct (?:rtl8211f_link|rtl821x_priv) \{\n.*?^\};\n', text, re.M | re.S)
    kept = re.search(r'^static const struct \{\n[^}]*\} rtl8211f_kept\[\] = \{\n.*?^\};\n', text, re.M | re.S)[0]
    soft_reset = phylib['genphy_soft_reset']
    return '\n'.join([*defines, *structs, kept, 'static ' + soft_reset, *[f[n] for n in DRIVER],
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
                    '-DRTL8211F_PHYCR1_REG=0x18', '-DRTL8211F_PHYCR2_REG=0x19',
                    '-DRTL8211F_TXCR_REG=0x11', '-DRTL8211F_RXCR_REG=0x15', f'-DPHY_EEE_BIT={EEE}',
                    '-I', str(d), '-o', str(exe), str(here / 'rtl8211f-harness.c')],
                   check=True)
    return exe


class Run:
    def __init__(self, exe, chip, faults, steps, *options):
        out = subprocess.run([str(exe), chip, faults, steps, *options], text=True, capture_output=True, check=True)
        self.lines = out.stdout.splitlines()

    def seen(self, *kinds):
        return [line for line in self.lines if line.split()[0] in kinds]

    def seen_text(self, start):
        return [line for line in self.lines if line.startswith(start)]

    def results(self):
        return [(int(line.split()[1]), line.split()[3]) for line in self.seen('result')]

    def registers(self, at=-1):
        words = self.seen('registers')[at].split()[1:]
        return {name: int(value, 16) for name, value in zip(words[::2], words[1::2])}

    def set_up(self, *options, events=True):
        """The registers of an open port, for these device tree properties. The writes that switch the wake-up events and
        the interrupt sources off are not read back: a polled PHY needs neither."""
        before, after = self.registers(0), self.registers()
        assert after['phycr2'] == before['phycr2'] & ~EEE & ~(CLKOUT if CLKOUT_OFF in options else 0), after
        assert after['phycr1'] == before['phycr1'] & ~ALDPS, after
        assert after['txcr'] == before['txcr'] & ~0x100 and after['rxcr'] == before['rxcr'] | 8, after
        assert after['page'] == HOME_PAGE and (not events or after['wol'] == after['iner'] == 0), after
        assert not self.seen('access'), 'no access while the reset line holds the chip'

    def untouched(self):
        assert not self.seen('write', 'page'), self.seen('write', 'page')
        assert self.registers(0)['phycr2'] == self.registers()['phycr2']


def own_chip(exe):
    probe = Run(exe, RTL8211F, '', 'p')
    assert len(probe.seen('id-read')) == 2, 'the ID is read at the probe'
    probe.untouched()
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
    """One bit that does not take what the device tree asks: the port stays closed, and the log says so."""
    rxc, sysclk, clkout, aldps = ('realtek,rxc-ssc-enable', 'realtek,sysclk-ssc-enable', 'realtek,clkout-ssc-enable',
                                  'realtek,aldps-enable')
    wrong = [((), f'phycr2-high={bit:x}') for bit in (EEE, SYSCLK_SSC, CLKOUT_SSC)]
    wrong += [((), f'phycr1-high={bit:x}') for bit in (0x0002, 0x0004, 0x1000)]
    wrong += [((CLKOUT_OFF,), f'phycr2-high={CLKOUT:x}')]
    wrong += [((sysclk,), f'phycr2-low={SYSCLK_SSC:x}'), ((clkout,), f'phycr2-low={CLKOUT_SSC:x}')]
    wrong += [((clkout,), f'phycr2-low={bit:x}') for bit in (0x1000, 0x2000)]
    wrong += [((aldps,), f'phycr1-low={bit:x}') for bit in (0x0002, 0x0004, 0x1000)]
    wrong += [((), 'txcr-high=100'), ((), 'rxcr-low=8')]
    for (board, stuck), reset in product(wrong, RESETS):
        t = Run(exe, RTL8211F, '', 'pa', stuck, *board, *reset)
        assert t.results()[1][0] == EIO, (stuck, board)
        assert [line for line in t.seen('log') if 'set-up not confirmed' in line], stuck
    # as asked for, or as the reset left it: the clock output nobody switches off, and its spread spectrum's strength
    right = [((), f'phycr2-high={CLKOUT:x}'), ((), 'phycr2-high=3000'), ((CLKOUT_OFF,), 'phycr2-high=3000')]
    right += [((), f'phycr2-low={EEE:x}'), ((sysclk,), ''), ((clkout,), ''), ((rxc,), ''), ((aldps,), '')]
    for (board, stuck), reset in product(right, RESETS):
        t = Run(exe, RTL8211F, '', 'pa', stuck, *board, *reset)
        assert t.results()[1][0] == 0 and not t.seen('log'), (stuck, board, t.seen('log'))


def aldps_asked_for(exe):
    t = Run(exe, RTL8211F, '', 'pa', 'realtek,aldps-enable')
    assert t.results()[1][0] == 0 and t.registers()['phycr1'] & ALDPS == ALDPS and not t.registers()['phycr2'] & EEE


def one_bad_read(exe, register, refusals, *how):
    """Each of the first 30 reads of a register in turn goes wrong; an opening makes six of them or more."""
    for nth, board in product(range(1, 31), BOARDS):
        for openings in range(1, 6):
            t = Run(exe, RTL8211F, '', 'p' + 'a' * openings, *board, f'{register}={nth}', *how)
            codes = [r[0] for r in t.results()]
            assert codes.count(EIO) <= refusals and set(codes) <= {0, EIO}, (register, nth, codes)
            if codes[-1] == 0:
                t.set_up(*board)
        assert codes[-1] == 0, (register, nth, codes)


def bad_page_read(exe):
    one_bad_read(exe, 'bad-page', refusals=0)


def equal_bad_page_reads(exe):
    """Two equal bad reads of the page running, at any opening: the next opening is right."""
    for value, first, board in product(('8521', 'ffff'), range(1, 16), BOARDS):
        fault = (f'bad-page={first}', 'bad-page-reads=2', f'bad-page-value={value}')
        hit = False                              # the opening before had the two reads
        for openings in range(1, 8):
            t = Run(exe, RTL8211F, '', 'p' + 'a' * openings, *board, *fault)
            now = t.results()[-1][0] != 0 or t.registers()['page'] != HOME_PAGE
            assert not (hit and now), (fault, t.results())
            hit = now
            if not now:
                t.set_up(*board)
    # all ones is no page: nothing is written after it
    for board in BOARDS:
        t = Run(exe, RTL8211F, '', 'pa', *board, 'bad-page=1', 'bad-page-reads=3', 'bad-page-value=ffff')
        t.untouched()
        assert t.results()[1][0] == EIO, t.results()


def equal_reads_not_running(exe):
    """Bad, right, bad, right: no two running agree, so the opening is refused and the bad page is not taken."""
    for board, value in product(BOARDS, ('521', '8521')):
        t = Run(exe, RTL8211F, '', 'paa', *board, 'bad-page=1', 'bad-page-also=3', f'bad-page-value={value}')
        assert t.results() == [(0, RTL8211F), (EIO, RTL8211F), (0, RTL8211F)], t.results()
        assert t.seen('log')[0].startswith('log err page register not readable'), t.seen('log')
        t.set_up(*board)
        # right, bad, right, right: the last two count
        t = Run(exe, RTL8211F, '', 'pa', *board, 'bad-page=2', f'bad-page-value={value}')
        assert t.results()[1] == (0, RTL8211F) and not t.seen('log'), (t.results(), t.seen('log'))
        t.set_up(*board)


def page_not_readable(exe):
    """The ID read right at the last try, the page not: the log names the page, and no other ID."""
    for ids in ('xxxxxr', 'xxxllr'):
        t = Run(exe, RTL8211F, ids, 'paa', CLKOUT_OFF, 'bad-page=1', 'bad-page-reads=3', 'bad-page-value=ffff')
        assert t.results() == [(0, RTL8211F), (EIO, RTL8211F), (0, RTL8211F)], (ids, t.results())
        warning, error = t.seen('log')
        assert error.startswith('log err page register not readable'), error
        t.set_up(CLKOUT_OFF)
        # one bad read of the page costs nothing
        t = Run(exe, RTL8211F, ids, 'pa', CLKOUT_OFF, 'bad-page=1')
        assert t.results()[1] == (0, RTL8211F) and len(t.seen('log')) == 1, (ids, t.seen('log'))


def lost_page_select(exe):
    """Each return to the chip's page in turn is lost: a port that opens is right, and the next opening always is."""
    refused = 0
    for nth, board in product(range(1, 41), BOARDS):
        for openings in range(1, 5):
            t = Run(exe, RTL8211F, '', 'p' + 'a' * openings, *board, f'lost-home={nth}')
            codes = [r[0] for r in t.results()]
            assert codes.count(EIO) <= 1 and set(codes) <= {0, EIO}, (nth, codes)
            refused += codes[-1] == EIO
            assert not t.seen_text('write d08.24'), (nth, 'PHYCR1 written on another page')
            if codes[-1] == 0:
                t.set_up(*board)
        assert codes[-1] == 0, (nth, codes)
    assert refused, 'no lost page select was noticed'
    # the last one as the registers are noted: nothing is changed on that page
    t = Run(exe, RTL8211F, '', 'pa', 'lost-home=4')
    # but BMCR, which is the same on each page: the refused PHY is powered down
    assert t.results()[1][0] == EIO and all(line.split()[1].endswith('.0') for line in t.seen('write')), t.seen('write')
    # with EEE mode stuck on as well: two other registers are never taken for PHYCR1 and PHYCR2
    for nth in range(1, 41):
        t = Run(exe, RTL8211F, '', 'pa', f'lost-home={nth}', f'phycr2-high={EEE:x}')
        assert t.results()[1][0] == EIO, nth


def lost_delay_page(exe):
    """Each select of the delay page in turn is lost: a port that opens has its delays, and the next opening does."""
    for nth, board in product(range(1, 25), BOARDS):
        for openings in range(1, 5):
            t = Run(exe, RTL8211F, '', 'p' + 'a' * openings, *board, f'lost-delay-page={nth}')
            codes = [r[0] for r in t.results()]
            assert codes.count(EIO) <= 1 and set(codes) <= {0, EIO}, (nth, codes)
            if codes[-1] == 0:
                t.set_up(*board)
        assert codes[-1] == 0, (nth, codes)


def lost_write_and_bad_read(exe):
    """A write is lost, and one read is wrong too, in every pair: a port that opens is right. Two wrong things at one
    opening may refuse it, never the next one."""
    lost = [f'lost-write={n}' for n in range(1, 13)] + [f'lost-delay-page={n}' for n in range(1, 9)]
    bad = [f'{register}={n}' for register, reads in (('bad-delay', 12), ('bad-phycr1', 6), ('bad-phycr2', 10)) for n in range(1, reads + 1)]
    for write, read, how in product(lost, bad, 'xud'):
        t = Run(exe, RTL8211F, '', 'pa', CLKOUT_OFF, write, read, f'bad-how={how}')
        if t.results()[1][0] == 0:
            t.set_up(CLKOUT_OFF, events=False)
        else:
            t = Run(exe, RTL8211F, '', 'paa', CLKOUT_OFF, write, read, f'bad-how={how}')
            assert t.results()[1:] == [(EIO, RTL8211F), (0, RTL8211F)], (write, read, how, t.results())
            t.set_up(CLKOUT_OFF, events=False)


def each_interface(exe):
    """rgmii, rgmii-id, rgmii-rxid, rgmii-txid: the delays that the name says. Another interface: no refusal."""
    for interface, tx, rx in ((0, 0, 0), (1, 0x100, 8), (2, 0, 8), (3, 0x100, 0)):
        t = Run(exe, RTL8211F, '', 'pa', f'interface={interface}')
        got = t.registers()
        assert t.results()[1][0] == 0 and (got['txcr'] & 0x100, got['rxcr'] & 8) == (tx, rx), (interface, got)
    assert Run(exe, RTL8211F, '', 'pa', 'interface=4').results()[1][0] == 0


def bad_set_up_read(exe):
    for register, how in product(('bad-phycr2', 'bad-phycr1', 'bad-delay'), 'xud'):
        one_bad_read(exe, register, 1, f'bad-how={how}')
    # the last read is the read-back's: it is asked again, and nothing is refused
    for board in BOARDS:
        last = len(Run(exe, RTL8211F, '', 'pa', *board).seen('phycr2-read'))
        t = Run(exe, RTL8211F, '', 'pa', *board, f'bad-phycr2={last}')
        assert t.results()[1][0] == 0 and not t.seen('log'), (last, t.seen('log'))
        t.set_up(*board)


def right_at_the_last_reset(exe):
    """PHYCR2 may take effect at a soft reset only: whatever is misread before it, the last one finds each bit right."""
    for nth, how, board in product(range(1, 16), 'xud', BOARDS):
        t = Run(exe, RTL8211F, '', 'pa', *board, f'bad-phycr2={nth}', f'bad-how={how}')
        if t.results()[1][0] == 0:
            at_reset = int(t.seen('soft-reset')[-1].split()[2], 16)
            assert at_reset == t.registers()['phycr2'], (nth, how, board, t.seen('soft-reset'))
    # what the reset itself changes is in the log, and put back
    t = Run(exe, RTL8211F, '', 'pa', 'reset-clears=2')
    t.set_up()
    assert t.seen('info', 'log') == ['info a soft reset changed register 0x19 from 0x0043 to 0x0041'], t.seen('info', 'log')
    t = Run(exe, RTL8211F, '', 'pa', 'reset-restores-eee')
    t.set_up()
    assert t.seen('info', 'log') == ['info a soft reset changed register 0x19 from 0x0043 to 0x0063'], t.seen('info', 'log')
    assert not Run(exe, RTL8211F, '', 'pa').seen('info'), 'nothing changed, nothing said'


def lost_reset(exe):
    """Each write that starts a soft reset is lost, in turn: the chip still gets one with each bit of PHYCR2 right."""
    for board in BOARDS:
        writes = Run(exe, RTL8211F, '', 'pa', *board).seen('write')
        resets = [n for n, line in enumerate(writes, 1) if re.match(r'write \w+\.0 [89a-f]', line)]
        assert len(resets) == 2 + len(board), ('two, and mainline\'s own for the clock output', writes)
        for n in resets:
            t = Run(exe, RTL8211F, '', 'pa', *board, f'lost-write={n}')
            assert t.results()[1][0] == 0 and len(t.seen('soft-reset')) == len(resets) - 1, (n, t.lines)
            assert int(t.seen('soft-reset')[-1].split()[2], 16) == t.registers()['phycr2'], (n, board, t.seen('soft-reset'))


def changes_by_itself(exe):
    """A bit the driver does not know, set by each soft reset for good: the port opens, and the log names the bit."""
    for board in BOARDS:
        t = Run(exe, RTL8211F, '', 'pa', *board, 'changes-itself=4000')
        assert t.results()[1][0] == 0, t.results()
        assert t.seen('log') == ['log warn register 0x19: bits 0x4000 are not as after the reset'], t.seen('log')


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
    stuck_bits: 'each compared bit that is not as the device tree asks fails the attach, alone; no other bit does',
    aldps_asked_for: 'realtek,aldps-enable keeps ALDPS',
    bad_page_read: 'one bad read of the page register, at any point, leaves the set-up right and the chip on its page',
    equal_bad_page_reads: 'two equal bad reads of the page last until the next opening at most',
    equal_reads_not_running: 'two equal bad reads of the page with a right one between them: refused, the bad page is not taken',
    page_not_readable: 'a page that cannot be read is named in the log, not taken for a missing or another ID',
    lost_page_select: 'a lost page select, wherever it is, leaves no open port on a wrong page',
    lost_delay_page: 'RGMII delays that did not take are written again, or keep the port closed; the next opening sets them',
    lost_write_and_bad_read: 'a lost write and one bad read, in every pair: no open port with a wrong bit',
    each_interface: 'each RGMII interface has its delays and opens',
    bad_set_up_read: 'one bad read of PHYCR1, PHYCR2 or a delay register, all ones or shifted, never leaves an open port '
                     'with a wrong bit; the next opening is right',
    right_at_the_last_reset: 'the last soft reset finds each bit of PHYCR2 right, and what it changes is logged and put back',
    lost_reset: 'a lost soft reset, whichever it is: another one follows with each bit right',
    changes_by_itself: 'a bit that the chip changes by itself is named in the log and refuses nothing',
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

SETTLED = '\tret = rtl8211f_settle_set_up(phydev);\n'
ONE_READ = 'last >= 0 && !((value ^ last) & mask)'
MUTANTS = {
    # the rule: nothing read once is believed
    'one read is enough': (ONE_READ, '1', bad_set_up_read),
    'two equal reads need not be running': ('\t\tlast = value;\n', '\t\tif (!(i & 1))\n\t\t\tlast = value;\n', equal_reads_not_running),
    'all ones is a value': ('\t\tif (value == 0xffff)\n\t\t\tvalue = -EIO;\n', '', equal_bad_page_reads),
    'one wrong read ends it': ('i <= RTL8211F_READS; i++) {\n\t\tvalue = rtl8211f_read_at', 'i < 2; i++) {\n\t\tvalue = rtl8211f_read_at', page_not_readable),
    # each bit of the four registers
    'EEE not a setting': ('bits = RTL8211F_PHYCR2_PHY_EEE_ENABLE |\n\t\t       ', 'bits = ', own_chip),
    'SYSCLK spread spectrum not a setting': ('\t\t       RTL8211F_SYSCLK_SSC_EN | RTL8211F_CLKOUT_SSC_EN;', '\t\t       RTL8211F_CLKOUT_SSC_EN;', stuck_bits),
    'CLKOUT spread spectrum not a setting': ('\t\t       RTL8211F_SYSCLK_SSC_EN | RTL8211F_CLKOUT_SSC_EN;', '\t\t       RTL8211F_SYSCLK_SSC_EN;', stuck_bits),
    'the tree\'s SYSCLK spread spectrum ignored': ('\t\t\t*value |= RTL8211F_SYSCLK_SSC_EN;', '\t\t\t;', stuck_bits),
    'the tree\'s CLKOUT spread spectrum ignored': ('\t\t\t*value |= RTL8211F_CLKOUT_SSC_EN |\n\t\t\t\t  RTL8211F_CLKOUT_SSC_CAP;', '\t\t\t*value |= RTL8211F_CLKOUT_SSC_CAP;', stuck_bits),
    'its strength not a setting': ('\t\t\tbits |= RTL8211F_CLKOUT_SSC_CAP;\n', '', stuck_bits),
    'the clock output not a setting': ('\t\t\tbits |= RTL8211F_CLKOUT_EN;', '\t\t\t;', own_chip),
    'ALDPS not a setting': ('\t\treturn RTL8211F_ALDPS;', '\t\treturn 0;', own_chip),
    'ALDPS off when asked for': ('\t\tif (priv->enable_aldps)\n\t\t\t*value', '\t\tif (0)\n\t\t\t*value', aldps_asked_for),
    'the transmit delay not a setting': ('? RTL8211F_TX_DELAY : 0;', '? 0 : 0;', stuck_bits),
    'the receive delay not a setting': ('? RTL8211F_RX_DELAY : 0;', '? 0 : 0;', stuck_bits),
    'rgmii-id is taken for no delay': ('phydev->interface == PHY_INTERFACE_MODE_RGMII_ID;', 'false;', each_interface),
    'the delays of rgmii-txid and rgmii-rxid swapped': (
        '\t\tif (id || phydev->interface == PHY_INTERFACE_MODE_RGMII_TXID)', '\t\tif (id || phydev->interface == PHY_INTERFACE_MODE_RGMII_RXID)',
        each_interface),
    # how they are settled
    'not settled at all': (SETTLED, '\tret = 0;\n', stuck_bits),
    'settled before mainline\'s set-up': (
        '\tret = rtl8211f_config_init(phydev);\n\tif (ret)\n\t\treturn ret;\n\n' + SETTLED,
        '\tret = rtl8211f_settle_set_up(phydev) ?: rtl8211f_config_init(phydev);\n', own_chip),
    'the other bits not looked at': ('\t\twrong = ret ^ want;', '\t\twrong = (ret ^ want) & bits;', bad_set_up_read),
    'a setting that does not take is let through': ('\tif (wrong & bits)\n\t\treturn -EIO;\n', '', stuck_bits),
    'a bit the chip changes by itself refuses': ('\tif (wrong & bits)\n', '\tif (wrong)\n', changes_by_itself),
    'a bit the chip changes by itself not named': ('\tif (wrong && last)', '\tif (0)', changes_by_itself),
    'no soft reset': ('\tif (!ret)\n\t\tret = rtl8211f_soft_reset(phydev);\n', '', soft_reset_after_eee),
    'one soft reset only': ('\tif (!ret)\n\t\tret = genphy_soft_reset(phydev);\n', '', lost_reset),
    'not looked at again after the soft reset': ('\tif (!ret)\n\t\tret = rtl8211f_settle_all(phydev, true);\n', '', own_chip),
    'what the soft reset changed not said': ('\tif (before != after)\n', '\tif (0)\n', right_at_the_last_reset),
    'the soft reset before the repair': (
        '\tret = rtl8211f_settle_all(phydev, false);\n\tif (!ret)\n\t\tret = rtl8211f_soft_reset(phydev);\n',
        '\tret = rtl8211f_soft_reset(phydev);\n', right_at_the_last_reset),
    'the page is not checked before the registers are settled': (
        '\tret = rtl8211f_check_page(phydev);\n\tfor (i = 0;', '\tret = 0;\n\tfor (i = 0;', lost_page_select),
    'the page is not checked after they are noted': (
        '\treturn rtl8211f_check_page(phydev);\n}\n', '\treturn 0;\n}\n', lost_page_select),
    'a late right ID counts at the first read only': (
        'if (id == phydev->drv->phy_id) {', 'if (id == phydev->drv->phy_id && (!phydev->attached_dev || !i)) {', late_right_read),
    'the page is read before each paged access': ('.read_page\t= rtl8211f_read_page', '.read_page\t= rtl821x_read_page',
                                                  bad_page_read),
    'the page is noted once': ('\tret = rtl8211f_note_reset_values(phydev);\n',
                               '\tret = priv->page_known ? 0 : rtl8211f_note_reset_values(phydev);\n', equal_bad_page_reads),
    'the page is not checked after the interrupts': (
        '\tret = rtl8211f_check_page(phydev);\n\tif (ret)\n\t\tphydev_err', '\tif (ret)\n\t\tphydev_err', lost_page_select),
    'mainline\'s probe': ('.probe\t\t= rtl8211f_probe', '.probe\t\t= rtl821x_probe', own_chip),
    'mainline\'s suspend': ('.suspend\t= rtl8211f_suspend', '.suspend\t= rtl821x_suspend', other_chip),
    'mainline\'s config_intr': ('.config_intr\t= &rtl8211f_checked_config_intr', '.config_intr\t= &rtl8211f_config_intr', other_chip),
    'one read': ('RTL8211F_READS\t3', 'RTL8211F_READS\t1', bad_reads_then_right),
    'one other ID is named': ('\t\tif (id == last)\n', '\t\tif (id)\n', not_right_at_probe),
    'the high word is not looked at': ('(u32)high << 16 | low', '0x001c0000 | low', other_chip),
    'half an answer counts': (' || high == 0xffff || low == 0xffff', '', not_right_at_probe),
    'phy_id not stored': ('\t\tphydev->phy_id = other;\n', '', other_chip),
    'phy_id left at the bad ID': ('\t\t\tphydev->phy_id = id;\n', '', not_right_at_probe),
    'the attach goes on': ('\t\tif (!priv->id_right)\n\t\t\treturn rtl8211f_refuse(phydev, other);\n',
                           '\t\tif (!priv->id_right)\n\t\t\trtl8211f_refuse(phydev, other);\n', other_chip),
    'the suspend writes': ('\tif (!priv->page_known)\n\t\treturn 0;\n\n\tret = rtl821x_susp', '\tret = rtl821x_susp', other_chip),
    'the wake-up events left on': ('\tret = rtl8211f_disable_pme(phydev);\n', '\tret = 0;\n', own_chip),
    'mainline\'s config_init': ('.config_init\t= &rtl8211f_checked_config_init', '.config_init\t= &rtl8211f_config_init',
                                own_chip),
}
survivors = []
for name, (text, instead, case) in MUTANTS.items():
    assert driver.count(text) == 1, (name, driver.count(text))
    exe = build('mutant-' + re.sub(r'\W+', '-', name), driver.replace(text, instead))
    try:
        case(exe)
    except AssertionError:
        continue
    survivors.append(f'FAIL mutant "{name}" passes: {CASES[case]}')
if survivors:
    sys.exit('\n'.join(survivors))
print(f'PASS each of the {len(MUTANTS)} mutants fails its case')
