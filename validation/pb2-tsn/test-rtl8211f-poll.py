#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A bad read over MDIO does not change a polled RTL8211F's link, and a real change is seen as before.

Usage: test-rtl8211f-poll.py <patched linux tree> WORKDIR

No RTL8211F board has run this: the test is a model (rtl8211f-poll-harness.c). It runs the driver's read_status with
phylib's functions, both taken from the tree. Mainline's read_status, rtlgen_read_status, runs beside it.

- Without a bad read both give the MAC the same events at the same polls.
- One bad read, of each register, at each place, with each kind of value: a link that is up stays up at the MAC, and one
  that comes up gets the right mode, at most one poll later. Mainline fails these cases, so the model shows the fault.
- A real loss with one bad read beside it is seen at that poll, or at the next one.
- A link back at another speed between two polls goes down once, so that the MAC gets the new mode.
- A MAC that runs at another mode than the link gets the right one: mainline leaves it so.
- A failed choice of master and slave stops the PHY as before, at the first readable read of the partner's STAT1000. A
  read without an answer does not, nor one that shows a fault but no partner with 1000 Mb/s, however often: the link
  then stays down for that poll. stat1000_table.py gives the driver every value of STAT1000 at both reads, and compares
  it with genphy_read_lpa.
- The limit: a master whose partner offers 1000 Mb/s half duplex too, STAT1000 a bit late. It stops, as with mainline.
- A chip whose PHYSR has no link bit comes up all the same, after three held polls, if BMSR shows the link twice alike.
- ethtool shows the role, and the role that the user set, as they are, also after a bad read.
- With an interrupt or a forced link the driver does what mainline does.
- Each mutant fails its case.

Fixtures are retained in WORKDIR.
"""
from itertools import product
from pathlib import Path
import errno
import os
import re
import subprocess
import sys

import stat1000_table

kernel = Path(sys.argv[1]).resolve()
work = Path(sys.argv[2]).resolve()
work.mkdir(parents=True, exist_ok=True)
here = Path(__file__).resolve().parent
BMCR, BMSR, LPA, CTRL1000, STAT1000, PHYSR = 0, 1, 5, 9, 10, 26
REGISTERS = (BMCR, BMSR, LPA, CTRL1000, STAT1000, PHYSR)
# no answer, all zeros, a bit late, a bit early (the harness shifts the right value)
WRONG = ('0xffff', '0', '-1', '-2')
OTHER_MODE = '0x1c'                              # PHYSR of a link at 100 Mb/s, full duplex
OTHER_ROLE = ('0x2c', '0x82c')                   # at 1000 Mb/s, this end slave, and master
GIGABIT, FAST, HALF = 'up=1000,1', 'up=100,1', 'up=100,0'
# each link with the MAC's event, and the role at 1000 Mb/s and the one the user set
LINKS = (((), GIGABIT, 'up 1000 1'), (('slave',), GIGABIT, 'up 1000 1'), (('slave', 'set-slave'), GIGABIT, 'up 1000 1'),
         ((), FAST, 'up 100 1'), ((), HALF, 'up 100 0'))
HOLDS = 3

driver = (kernel / 'drivers/net/phy/realtek/realtek_main.c').read_text()
phy_device = (kernel / 'drivers/net/phy/phy_device.c').read_text()

PHYLIB = ('genphy_update_link', 'genphy_read_lpa', 'genphy_read_master_slave', 'genphy_read_status')
MAINLINE = ('rtlgen_decode_physr', 'rtlgen_read_status')


def functions(text):
    """name: text, for each function defined at the left margin"""
    found = re.finditer(r'^(?:static )?(?:int|void|bool)\s+(\w+)\([^;{]*\)\n\{\n.*?^\}\n', text, re.M | re.S)
    return {m[1]: m[0] for m in found}


def guard(text):
    """The driver's own part, from its first comment to the last statistic."""
    return re.search(r'^#define RTL8211F_PHYSR_LINK\b.*?^static void rtl8211f_get_stats\(.*?^\}\n', text, re.M | re.S)[0]


def extracted(text):
    f, phylib = functions(text), functions(phy_device)
    defines = re.findall(r'^#define (?:RTL_PHYSR|RTL8211F_READS)\w*[ \t]+.*\n', text, re.M)
    struct = re.search(r'^struct rtl821x_priv \{\n.*?^\};\n', text, re.M | re.S)[0]
    return '\n'.join(['struct clk;', *defines, struct, *['static ' + phylib[n] for n in PHYLIB],
                      *[f[n] for n in MAINLINE], f['rtl8211f_read_twice'], guard(text)])


def callback(text):
    entry = re.search(r'PHY_ID_MATCH_EXACT\(0x001cc916\),\n(.*?)\n\t\}', text, re.S)[1]
    return re.search(r'\.read_status\s*= &?(\w+),', entry)[1]


def build(name, text, read_status, statistics=True):
    d = work / name
    d.mkdir(exist_ok=True)
    (d / 'extracted.inc').write_text(extracted(text))
    subprocess.run([os.environ.get('HOSTCC', 'cc'), '-std=gnu11', '-Wall', '-Wno-unused', '-Werror',
                    f'-DREAD_STATUS={read_status}', *(['-DSTATISTICS'] if statistics else []),
                    '-I', str(d), '-o', str(d / 'harness'), str(here / 'rtl8211f-poll-harness.c')], check=True)
    return d / 'harness'


class Run:
    def __init__(self, exe, *steps):
        out = subprocess.run([str(exe), *steps], text=True, capture_output=True, check=True)
        self.lines = out.stdout.splitlines()

    def mac(self):
        """What the MAC was told, as [(poll, event)], the first poll being 0."""
        events, poll = [], 0
        for line in self.lines:
            if line.startswith('mac '):
                events.append((poll, line[4:]))
            poll += line.startswith('poll ')
        return events

    def polls(self):
        return [line.split(' reads')[0] for line in self.lines if line.startswith('poll ')]

    def reads(self, poll):
        """{register: number of reads} of that poll"""
        line = [line for line in self.lines if line.startswith('poll ')][poll]
        return {int(r): int(n) for r, n in (word.split(':') for word in line.split('reads')[1].split())}

    def hit(self):
        return 'fault' in self.lines

    def logs(self):
        return [line for line in self.lines if line.startswith('log ')]

    def statistics(self):
        words = self.lines[-1].split()[1:]
        return {name: int(value) for name, value in zip(words[::2], words[1::2])}


def one_bad_read(poll_reads):
    """Each read of a poll in turn, with each wrong value."""
    for register in REGISTERS:
        values = (*WRONG, OTHER_MODE, *OTHER_ROLE) if register == PHYSR else WRONG
        for nth, value in product(range(1, poll_reads.get(register, 0) + 1), values):
            yield f'bad={register},{nth},{value}'


def same_without_faults(exe, mainline):
    sequences = [(first, 'poll', 'poll', *change, 'poll', 'poll', 'poll')
                 for first in (GIGABIT, FAST, HALF)
                 for change in ((), ('down',), ('down', 'poll', GIGABIT), ('restart',), ('silent',),
                                ('silent', 'poll', 'poll', 'answers'), ('drop', 'up=100,0' if first != HALF else FAST))]
    sequences += [('poll', 'down', 'poll', GIGABIT, 'downshift=100', 'poll', 'poll')]
    for steps in sequences:
        mine, theirs = Run(exe, *steps), Run(mainline, *steps)
        assert mine.mac() == theirs.mac(), (steps, mine.mac(), theirs.mac())
        assert not any(mine.statistics().values()) or 'drop' in steps, (steps, mine.statistics())


def link_stays_up(exe, mainline):
    """The link is up at each of the speeds, and one read of one poll is wrong."""
    failed = 0
    for role, up, name in LINKS:
        steady = Run(exe, *role, up, 'poll', 'poll')
        assert steady.reads(1) == {BMCR: 1, BMSR: 1, PHYSR: 1}, 'as many reads as mainline, with nothing wrong'
        for bad in one_bad_read(steady.reads(1)):
            steps = (*role, up, 'poll', bad, 'poll', 'poll', 'poll')
            t = Run(exe, *steps)
            assert t.hit() and t.mac() == [(0, name)], (steps, t.mac())
            shown = {line for line in t.polls()}
            assert len(shown) == 1, (steps, 'ethtool shows another mode or role', shown)
            failed += Run(mainline, *steps).mac() != [(0, name)]
    assert failed, 'mainline keeps the link too: the model does not show the fault'


def link_comes_up(exe, mainline):
    """The link was down; one read of the poll that finds it up is wrong."""
    failed = 0
    for role, up, name in LINKS:
        clean = Run(exe, *role, 'poll', up, 'poll')
        for bad in one_bad_read(clean.reads(1)):
            steps = (*role, 'poll', up, bad, 'poll', 'poll', 'poll')
            t = Run(exe, *steps)
            assert t.hit() and t.mac() in ([(1, name)], [(2, name)]), (steps, t.mac())
            assert t.polls()[-1] == clean.polls()[-1], (steps, 'ethtool shows another mode or role', t.polls())
            failed += Run(mainline, *steps).mac() not in ([(1, name)], [(2, name)])
    assert failed, 'mainline gives the right mode too: the model does not show the fault'


def asked_again_badly(exe, mainline):
    """The link is up, one read says down, and one of the three that ask again is wrong too: asked once more."""
    for first, again in product((BMCR, BMSR), one_bad_read({BMCR: 2, BMSR: 2, PHYSR: 1})):
        if ',1,' in again and not again.startswith('bad=26'):
            continue                             # the poll's own read, not one that asks again
        t = Run(exe, GIGABIT, 'poll', f'bad={first},1,{"0xffff" if first == BMCR else 0}', again, 'poll', 'poll')
        assert t.mac() == [(0, 'up 1000 1')], (first, again, t.mac())


def unanswered_twice(exe, mainline):
    """The link comes up, and two reads of PHYSR running get no answer: all ones twice alike is no mode."""
    t = Run(exe, 'poll', GIGABIT, 'bad=26,1,0xffff', 'bad=26,2,0xffff', 'poll', 'poll')
    assert t.mac() == [(1, 'up 1000 1')], t.mac()


def down_stays_down(exe, mainline):
    """No link, and one bad read: the MAC never hears of one."""
    for bad in one_bad_read({BMCR: 1, BMSR: 2, LPA: 1, CTRL1000: 1, STAT1000: 2, PHYSR: 4}):
        t = Run(exe, 'down', 'poll', bad, 'poll', 'poll')
        assert t.mac() == [], (bad, t.mac())


def no_link_from_bad_reads(exe, mainline):
    """No link, and BMSR without an answer or shifted at more polls running than PHYSR may hold: none is reported."""
    # the cable is out; or one bit of BMSR alone says that there is no link
    no_link = (('down',), ('no-link-bit', GIGABIT, 'link-bit-lost'), ('no-link-bit', GIGABIT, 'training'))
    for chip, value in product(no_link, ('0xffff', '0x7fff', '-2')):
        bad = (f'bad=1,1,{value}', f'bad=1,2,{value}', 'poll')
        t = Run(exe, *chip, 'poll', *bad * (HOLDS + 3), 'poll')
        assert t.hit() and t.mac() == [], (chip, value, t.mac())
        assert t.statistics()['link_up_held'] >= HOLDS, (value, 'the model does not reach the end of the holds')


def link_bit_after_a_loss(exe, mainline):
    """No link bit in PHYSR, and a loss shorter than a poll as the holds end: BMSR's latched bit does not count."""
    t = Run(exe, 'no-link-bit', 'poll', GIGABIT, *['poll'] * HOLDS, 'bad=1,3,0', 'poll', 'poll')
    assert t.hit() and t.mac() == [(1 + HOLDS, 'up 1000 1')], t.mac()


def no_speed(exe, mainline):
    """The link is up, and PHYSR shows no speed of this chip: down until it does, and no wrong mode at the MAC."""
    for value in ('0xffff', '0x22c', '0x3c'):
        bad = (*(f'bad=26,{n},{value}' for n in range(1, 8)), 'poll')
        t = Run(exe, 'poll', GIGABIT, *bad * (HOLDS + 3), 'poll')
        assert t.mac() == [(1 + HOLDS + 3, 'up 1000 1')], (value, t.mac())


def real_loss(exe, mainline):
    """The cable is out, and one read of the first poll that could see it is wrong."""
    clean = Run(exe, GIGABIT, 'poll', 'down', 'poll', 'poll')
    assert clean.mac() == [(0, 'up 1000 1'), (1, 'down')], 'seen at the first poll'
    for bad in one_bad_read(clean.reads(1)):
        t = Run(exe, GIGABIT, 'poll', 'down', bad, 'poll', 'poll', 'poll')
        assert t.mac() in ([(0, 'up 1000 1'), (1, 'down')], [(0, 'up 1000 1'), (2, 'down')]), (bad, t.mac())
        assert t.polls()[-1].startswith('poll link 0'), bad


def new_mode_between_polls(exe, mainline):
    """Lost and back at another mode before the next poll: down once, then the new mode. Also if the loss itself is
    not seen, and with one bad read."""
    for before, back, name in ((GIGABIT, FAST, 'up 100 1'), (FAST, GIGABIT, 'up 1000 1'), (FAST, HALF, 'up 100 0')):
        for drop in (('drop',), ()):
            steps = (before, 'poll', *drop, back)
            for bad in (None, *one_bad_read(Run(exe, *steps, 'poll').reads(1))):
                t = Run(exe, *steps, *([bad] if bad else []), 'poll', 'poll', 'poll', 'poll')
                assert [event for _, event in t.mac()][1:] == ['down', name], (steps, bad, t.mac())
                assert t.mac()[-1][0] <= 3, (steps, bad, t.mac())
                assert bad or t.mac()[1][0] == 1, (steps, 'seen at the first poll', t.mac())
    # the MAC keeps the old mode under mainline if the loss was not seen
    assert Run(mainline, GIGABIT, 'poll', FAST, 'poll', 'poll').mac() == [(0, 'up 1000 1')]


def short_drop(exe, mainline):
    """Lost and back at the same mode within one poll: the link stays up, and the drop is counted."""
    t = Run(exe, GIGABIT, 'poll', 'drop', 'poll', 'poll')
    assert t.mac() == [(0, 'up 1000 1')] and t.statistics()['link_down_ignored'] == 1, t.lines


def restart(exe, mainline):
    """Autonegotiation just started: down at once, whatever the other registers still show."""
    t = Run(exe, GIGABIT, 'poll', 'restart', 'poll')
    assert t.mac() == [(0, 'up 1000 1'), (1, 'down')], t.mac()


def one_sign_of_a_loss(exe, mainline):
    """BMSR's link bit alone, or autonegotiation not complete alone, while PHYSR still shows the link: down at once."""
    for sign in ('link-bit-lost', 'training'):
        t = Run(exe, GIGABIT, 'poll', sign, 'poll', 'poll')
        assert t.mac() == [(0, 'up 1000 1'), (1, 'down')], (sign, t.mac())


def silent_chip(exe, mainline):
    """No answer at all: down at that poll, no error, and up again once the chip answers."""
    t = Run(exe, GIGABIT, 'poll', 'silent', 'poll', 'poll', 'poll', 'answers', 'poll')
    assert t.mac() == [(0, 'up 1000 1'), (1, 'down'), (4, 'up 1000 1')], t.mac()


def failed_choice(exe, mainline):
    """A failed choice of master and slave stops the PHY at the first value that can be read, as mainline does. A read
    clears that bit, so it counts too if the read before it had no answer, or the next one is clean."""
    stopped = [(1, f'down error {-errno.ENOLINK}')]
    real = ('0x8800', '0x8400', '0xbc00', '0xfc00')
    for steps in (('choice-failed',), *((f'bad=10,2,{value}',) for value in real),
                  *(('bad=10,2,0xffff', f'bad=10,3,{value}') for value in real)):
        t = Run(exe, 'poll', GIGABIT, *steps, 'poll', 'poll', 'poll')
        assert t.mac() == stopped and len(t.logs()) == 1, (steps, t.lines)
        assert 'STAT1000 0x' in t.logs()[0], t.logs()
    assert Run(mainline, 'poll', GIGABIT, 'choice-failed', 'poll', 'poll').mac() == stopped
    # phylib's read for the role takes the fault bit: up at this poll, as with mainline
    for t in (Run(exe, 'poll', GIGABIT, 'choice-failed-once', 'poll'), Run(mainline, 'poll', GIGABIT, 'choice-failed-once', 'poll')):
        assert t.mac() == [(1, 'up 1000 1')], t.mac()


def the_limit(exe, mainline):
    """A master whose partner offers 1000 Mb/s half duplex too: STAT1000 a bit late is 0xf801, as a real fault."""
    for t in (Run(exe, 'partner-half', 'poll', GIGABIT, 'bad=10,2,-1', 'poll'),
              Run(mainline, 'partner-half', 'poll', GIGABIT, 'bad=10,2,-1', 'poll')):
        assert t.hit() and t.mac() == [(1, f'down error {-errno.ENOLINK}')], t.mac()


def missed_choice(exe, mainline):
    """STAT1000 without an answer: down for that poll, with no mode shown, also if the second read is clean: the first one
    may have cleared a fault. Up at the first poll that reads it, however late. Mainline stops the PHY."""
    # 0x7800 a bit late; no partner; register 13, then 5, a bit late: the extra clock edge fell in the address
    for value in ('0xffff', '0xfffe', '0x8100', '0x8200', '0xf001', '0x8000', '0x803f', '0x8003'):
        for second in ((), (f'bad=10,3,{value}',)):
            for missed in (1, HOLDS + 3):
                poll = (f'bad=10,2,{value}', *second, 'poll')
                t = Run(exe, 'poll', GIGABIT, *poll * missed, 'poll', 'poll')
                assert t.mac() == [(1 + missed, 'up 1000 1')], (value, second, missed, t.mac())
                assert set(t.polls()[1:1 + missed]) == {'poll link 0 speed -1 duplex 255 role 1 set 3'}, t.polls()     # unknown, but the setting
                assert t.reads(1)[STAT1000] == 3, (t.reads(1), 'one for the role, two for the partner')
                assert t.statistics()['link_up_held'] == missed and not t.statistics()['link_up_unconfirmed'], t.statistics()
    # polls held for STAT1000 do not use up those of PHYSR
    t = Run(exe, 'no-link-bit', 'poll', GIGABIT, *('bad=10,2,0xffff', 'poll') * 5, *['poll'] * (HOLDS + 1))
    assert t.mac() == [(1 + 5 + HOLDS, 'up 1000 1')], t.mac()
    assert Run(mainline, 'poll', GIGABIT, 'bad=10,2,0xffff', 'poll', 'poll').mac() == [(1, f'down error {-errno.ENOLINK}')]


def read_error(exe, mainline):
    """The bus reports an error, for the first read of the partner or the second: handed on at once, as mainline does."""
    for steps in ((f'bad=10,2,{-errno.EIO}',), ('bad=10,2,0xffff', f'bad=10,3,{-errno.EIO}'), (f'bad=5,1,{-errno.EIO}',)):
        t = Run(exe, 'poll', GIGABIT, *steps, 'poll', 'poll')
        assert t.mac() == [(1, f'down error {-errno.EIO}')], (steps, t.mac())


def never_confirmed(exe, mainline):
    """PHYSR shows no link bit: held, then up, as BMSR shows the link. Then no poll takes it down."""
    t = Run(exe, 'no-link-bit', GIGABIT, *['poll'] * (HOLDS + 4))
    assert t.mac() == [(HOLDS, 'up 1000 1')], t.mac()
    assert t.statistics()['link_up_held'] == HOLDS and t.statistics()['link_up_unconfirmed'] == 1, t.statistics()
    t = Run(exe, 'no-link-bit', GIGABIT, *['poll'] * (HOLDS + 1), 'bad=0,1,0xffff', 'poll', 'poll')
    assert t.mac() == [(HOLDS, 'up 1000 1')], ('one bad read of BMCR', t.mac())
    # the count starts anew at each loss
    t = Run(exe, 'no-link-bit', GIGABIT, 'poll', 'down', 'poll', GIGABIT, *['poll'] * (HOLDS + 1))
    assert t.mac() == [(2 + HOLDS, 'up 1000 1')], t.mac()


def other_modes(exe, mainline):
    """An interrupt or a forced link: mainline's function, read for read."""
    for mode in ('interrupts', 'forced'):
        for steps in ((GIGABIT, 'poll', 'poll', 'down', 'poll'), (GIGABIT, 'poll', 'bad=0,1,0xffff', 'poll', 'poll')):
            mine, theirs = Run(exe, mode, *steps), Run(mainline, mode, *steps)
            assert mine.lines[:-1] == theirs.lines, (mode, steps, mine.lines)


def counted(exe, mainline):
    for steps, name in (((GIGABIT, 'poll', 'bad=0,1,0xffff', 'poll'), 'link_down_ignored'),
                        ((GIGABIT, 'poll', FAST, 'poll'), 'link_mode_corrected')):
        t = Run(exe, *steps)
        assert t.statistics() == {**dict.fromkeys(t.statistics(), 0), name: 1} and len(t.logs()) == 1, (steps, t.lines)


CASES = {
    same_without_faults: 'without a bad read, the MAC hears the same as with mainline, at the same polls',
    link_stays_up: 'one bad read of any register: a link that is up stays up, at its mode; mainline drops it',
    link_comes_up: 'one bad read as the link comes up: the right mode and role, one poll later at most; not so mainline',
    asked_again_badly: 'one more bad read among those that ask again: the link still stays up',
    unanswered_twice: 'two reads of PHYSR without an answer as the link comes up: not taken for a mode',
    down_stays_down: 'one bad read without a link: none is reported',
    no_link_from_bad_reads: 'BMSR misread at six polls running without a link: none is reported',
    link_bit_after_a_loss: 'one bad read of BMSR as the holds end: up at the same poll',
    no_speed: 'PHYSR without a speed of this chip: no link until it shows one',
    real_loss: 'a real loss with one bad read beside it: seen at that poll or at the next',
    new_mode_between_polls: 'a link back at another mode between two polls: down once, then the new mode',
    short_drop: 'a drop shorter than a poll, back at the same mode: the link stays up, and the drop is counted',
    restart: 'a restart of autonegotiation: down at once',
    one_sign_of_a_loss: 'the link bit lost, or autonegotiation not complete, and nothing else: down at once',
    silent_chip: 'a silent chip: down at that poll, no error, up again once it answers',
    failed_choice: 'a failed choice of master and slave: stopped at the first readable value of the partner, as before',
    the_limit: 'a partner with 1000 half duplex too, a late word: stopped, as mainline. This limit stays',
    missed_choice: 'STAT1000 not read, or late: down for that poll, however often; mainline stops the PHY',
    read_error: 'an error of the bus as STAT1000 or LPA is read: handed on as before',
    never_confirmed: 'a PHYSR without a link bit: up after three held polls',
    other_modes: 'with an interrupt or a forced link: as mainline, read for read',
    counted: 'each repair counted once and logged',
}

def table(name, text):
    """The first STAT1000 value for which rtl8211f_read_lpa and the hold after it are not right, or ''."""
    f = functions(text)
    parts = ['struct clk;', re.search(r'^struct rtl821x_priv \{\n.*?^\};\n', text, re.M | re.S)[0],
             re.search(r'^#define RTL8211F_STAT1000_RESERVED.*\n', text, re.M)[0],
             'static ' + functions(phy_device)['genphy_read_lpa'],
             *(f[n] for n in ('rtl8211f_set_link_down', 'rtl8211f_hold_link', 'rtl8211f_read_lpa')),
             'static int read_lpa(struct phy_device *p)\n{\n\tint ret = rtl8211f_read_lpa(p);\n\n'
             '\treturn ret > 0 ? rtl8211f_hold_link(p), 1 : ret;\n}\n']
    return stat1000_table.check(work, name, '\n'.join(parts), 'read_lpa', 'struct rtl821x_priv', 'link_up_held')


assert callback(driver) == 'rtl8211f_read_status', callback(driver)
harness = build('driver', driver, callback(driver))
before = build('mainline', driver, 'rtlgen_read_status', statistics=False)
for case, what in CASES.items():
    case(harness, before)
    print('PASS RTL8211F polls:', what)

assert not table('driver', driver), table('driver', driver)
print('PASS RTL8211F polls: each of the 65536 values of STAT1000 at both reads: verdict, reads, hold and modes are right')
OFFER = 'stat & (LPA_1000FULL | LPA_1000HALF)'
CONVERTED = 'mod_linkmode_lpa_t(phydev->lp_advertising, '
WRONG_TABLES = {
    'only the offer of 1000 full looked at': (OFFER, 'stat & LPA_1000FULL'),
    'only the offer of 1000 half looked at': (OFFER, 'stat & LPA_1000HALF'),
    'a reserved bit alone is no answer': (f' &&\n\t\t    {OFFER}', ''),
    'only reserved bit 8 looked at': ('GENMASK(9, 8)', 'GENMASK(8, 8)'),
    'only reserved bit 9 looked at': ('GENMASK(9, 8)', 'GENMASK(9, 9)'),
    'a fault with idle errors on the second read missed': (
        '\t\tif (stat < 0)\n', '\t\tif (i && stat & 0xff)\n\t\t\tstat = 0xffff;\n\t\tif (stat < 0)\n'),
    "the partner's LPA lost": (f'mii_lpa_{CONVERTED}lpa)', f'mii_lpa_{CONVERTED}0)'),
    "the partner's STAT1000 lost": (f'mii_stat1000_{CONVERTED}stat)', f'mii_stat1000_{CONVERTED}0)'),
    "the partner's old modes kept in a hold": (
        '\tlinkmode_zero(phydev->lp_advertising);\n\tpriv->physr = -1;', '\tpriv->physr = -1;'),
}
for name, (text, instead) in WRONG_TABLES.items():
    assert driver.count(text) == 1, (name, driver.count(text))
    assert table('wrong-' + re.sub(r'\W+', '-', name), driver.replace(text, instead)), f'FAIL "{name}" passes the table'
print(f'PASS each of the {len(WRONG_TABLES)} wrong ways to read STAT1000 fails the table')

REAL = f'if (!(stat & RTL8211F_STAT1000_RESERVED) &&\n\t\t    {OFFER}) {{'
NEW_MODE = '\t\tif (rtl8211f_physr_mode(physr) !=\n\t\t    rtl8211f_physr_mode(priv->physr)) {\n'
ROUND = '\tint i, bmcr, bmsr, mode;\n\n\tfor (i = 0; i < '
MUTANTS = {
    'a loss is not asked again': ('if (!rtl8211f_link_still_up(phydev)) {', 'if (1) {', link_stays_up),
    'a loss is never believed': ('if (!rtl8211f_link_still_up(phydev)) {', 'if (0) {', real_loss),
    'BMCR is not asked again': ('(bmcr & (RTL8211F_BMCR_RESERVED | BMCR_ANRESTART))', '(0)', restart),
    'the link bit is not asked again': (' && bmsr & BMSR_LSTATUS &&', ' &&', one_sign_of_a_loss),
    'autonegotiation is not asked again': ('\t\t    bmsr & BMSR_ANEGCOMPLETE &&\n', '', one_sign_of_a_loss),
    'the mode is not compared': ('\t\t    mode == rtl8211f_physr_mode(priv->physr))', '\t\t    1)', new_mode_between_polls),
    'phylib asked again after a loss': ('\t\t\trtl8211f_set_link_down(phydev);\n\t\t\treturn 0;\n\t\t}\n\t\tphydev->link = 1;',
                                        '\t\t\treturn genphy_read_status(phydev);\n\t\t}\n\t\tphydev->link = 1;',
                                        new_mode_between_polls),
    'a new mode is left': (NEW_MODE, '\t\tif (0) {\n', new_mode_between_polls),
    'one read is a new mode': ('\t\tphysr = rtl8211f_confirmed_physr(phydev);\n\t\tif (physr < 0)\n\t\t\treturn 0;\n', '',
                               link_stays_up),
    'one read is enough as the link comes up': (' && last >= 0 &&\n\t\t    !((physr ^ last) & RTL8211F_PHYSR_USED))', ')', link_comes_up),
    'PHYSR without its link bit': (' || !(physr & RTL8211F_PHYSR_LINK))', ')', never_confirmed),
    'a speed the chip has not': (' && (physr & RTL_PHYSR_SPEED_MASK) <= 0x0020', '', unanswered_twice),
    'held for ever': ('if (priv->link_up_holds < RTL8211F_LINK_UP_HOLDS) {', 'if (1) {', never_confirmed),
    'never held': ('if (priv->link_up_holds < RTL8211F_LINK_UP_HOLDS) {', 'if (0) {', never_confirmed),
    'one round of asking again': (f'{ROUND}RTL8211F_READS', f'{ROUND}1', asked_again_badly),
    'BMSR not asked again after the holds': ('bmsr < 0 || !(bmsr & BMSR_LSTATUS) || !(bmsr & BMSR_ANEGCOMPLETE) ||\n\t    ', '',
                                            no_link_from_bad_reads),
    'one read of BMSR is enough after the holds': ('int bmsr = rtl8211f_read_twice(phydev, MII_BMSR);',
                                                   'int bmsr = phy_read(phydev, MII_BMSR);', link_bit_after_a_loss),
    'the link bit not looked at after the holds': ('!(bmsr & BMSR_LSTATUS) || ', '', no_link_from_bad_reads),
    'autonegotiation not looked at after the holds': (' || !(bmsr & BMSR_ANEGCOMPLETE) ||', ' ||', no_link_from_bad_reads),
    'no speed is a speed after the holds': ('||\n\t    !rtl8211f_physr_has_speed(physr))', '||\n\t    physr < 0)', no_speed),
    'another role is not asked again': ('RTL8211F_PHYSR_MODE | \\\n\t\t\t\t\t RTL_PHYSR_MASTER)', 'RTL8211F_PHYSR_MODE)', link_stays_up),
    'always master': ('\t\tpriv->physr = physr;\n\t}\n\trtlgen_decode_physr(phydev, physr);\n',
                      '\t\tpriv->physr = physr;\n\t}\n\trtlgen_decode_physr(phydev, physr | RTL_PHYSR_MASTER);\n', link_stays_up),
    'the role that the user set, from one read': ('ret = rtl8211f_read_role(phydev);', 'ret = genphy_read_master_slave(phydev);', link_comes_up),
    'the role of a held link not cleared': ('\tphydev->master_slave_state = MASTER_SLAVE_STATE_UNKNOWN;\n\tphydev->pause = 0;',
                                            '\tphydev->pause = 0;', missed_choice),
    'holds not counted anew': ('\tif (ret || !phydev->link) {\n\t\tpriv->link_up_holds = 0;\n', '\tif (ret || !phydev->link) {\n',
                               never_confirmed),
    'a missed STAT1000 stops the PHY': (REAL, 'if (1) {', missed_choice),
    'a failed choice is held': (REAL, 'if (0) {', failed_choice),
    'a fault without a partner stops the PHY': (REAL, 'if (!(stat & RTL8211F_STAT1000_RESERVED)) {', missed_choice),
    'a clean second read hides a missed one': ('\t\tmissed = true;\n', '', missed_choice),
    'STAT1000 not asked again': ('for (i = 0; i < 2; i++) {\n\t\tstat', 'for (i = 0; i < 1; i++) {\n\t\tstat', failed_choice),
    'an error of the bus taken for a value': ('\t\tif (stat < 0)\n\t\t\treturn stat;\n', '', read_error),
    'polls held for STAT1000 use up those of PHYSR': ('\tif (ret > 0)\n\t\treturn rtl8211f_hold_link',
                                                      '\tif (ret > 0 && ++priv->link_up_holds)\n\t\treturn rtl8211f_hold_link',
                                                      missed_choice),
    'an interrupt is polled': ('!phy_polling_mode(phydev) || ', '', other_modes),
    'a forced link is asked again': (' || phydev->autoneg != AUTONEG_ENABLE)', ')', other_modes),
    'nothing counted': ('\t\tpriv->link_down_ignored++;\n', '', counted),
}
for name, (text, instead, case) in MUTANTS.items():
    assert driver.count(text) == 1, (name, driver.count(text))
    exe = build('mutant-' + re.sub(r'\W+', '-', name), driver.replace(text, instead), callback(driver))
    try:
        case(exe, before)
    except AssertionError:
        continue
    sys.exit(f'FAIL mutant "{name}" passes: {CASES[case]}')
print(f'PASS each of the {len(MUTANTS)} mutants fails its case')
