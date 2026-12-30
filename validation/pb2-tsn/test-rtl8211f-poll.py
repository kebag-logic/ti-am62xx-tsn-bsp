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
- The limits: two late words show the partner's offer too, 0xf801 and 0x8803. They stop the PHY, as with mainline.
- A chip whose PHYSR has no link bit comes up all the same, after three held polls, if BMSR shows the link twice. Later
  on its mode is watched in the same way.
- A chip that answers no read any more is reset through its reset line after three polls, and set up again: config_init,
  phylib's offer, then training. One whose ID alone is not read is not. No link counts before the set-up and phylib's
  writes are read back right, with a forced speed too, also after a lost write with a bad read of its check. A reset that
  does not help is repeated ever more seldom.
- ethtool shows the role, and the role that the user set, as they are, also after a bad read. What the partner offers,
  PAUSE too, is not checked: the model has no such list.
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
LINKS = (((), GIGABIT, 'up 1000 1'), (('slave',), GIGABIT, 'up 1000 1'), (('slave', 'set-role=5'), GIGABIT, 'up 1000 1'),
         ((), FAST, 'up 100 1'), ((), HALF, 'up 100 0'))
HOLDS = 3
ROLE_READS = 5                                   # of CTRL1000 by a poll of a silent chip, before those of the offer

driver = (kernel / 'drivers/net/phy/realtek/realtek_main.c').read_text()
phy_device = (kernel / 'drivers/net/phy/phy_device.c').read_text()

PHYLIB = ('genphy_setup_forced', 'genphy_read_status_fixed', 'genphy_update_link', 'genphy_read_lpa', 'genphy_read_master_slave',
          'genphy_read_status')
MAINLINE = ('rtlgen_decode_physr', 'rtlgen_read_status')


def functions(text):
    """name: text, for each function defined at the left margin"""
    found = re.finditer(r'^(?:static )?(?:int|void|bool|u32)\s+(\w+)\([^;{]*\)\n\{\n.*?^\}\n', text, re.M | re.S)
    return {m[1]: m[0] for m in found}


def guard(text):
    """The driver's own part, from its first comment to the last statistic."""
    return re.search(r'^#define RTL8211F_PHYSR_LINK\b.*?^static void rtl8211f_get_stats\(.*?^\}\n', text, re.M | re.S)[0]


def extracted(text):
    f, phylib = functions(text), functions(phy_device)
    defines = re.findall(r'^#define (?:RTL_PHYSR|RTL8211F_READS|RTL8211F_MMD_AN)\w*[ \t]+.*\n', text, re.M)
    struct = re.search(r'^struct rtl821x_priv \{\n.*?^\};\n', text, re.M | re.S)[0]
    return '\n'.join(['struct clk;', *defines, struct, *['static ' + phylib[n] for n in PHYLIB],
                      *[f[n] for n in MAINLINE], f['rtl8211f_read_at'], f['rtl8211f_sure'],
                      f['rtl8211f_checked_config_init'], guard(text)])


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
        assert not any(mine.statistics().values()) or 'drop' in steps or 'silent' in steps, (steps, mine.statistics())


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
        # all ones is no value, however often; another wrong word is, twice running: the limit of the rule
        bad = (*(f'bad=1,{n},{value}' for n in ((1, 2, 3) if value == '0xffff' else (1, 2))), 'poll')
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


def resets(t):
    """The polls that reset the chip, the first being 0."""
    found, poll = [], 0
    for line in t.lines:
        if line == 'reset':
            found.append(poll)
        poll += line.startswith('poll ')
    return found


def reset_of_a_silent_chip(exe, mainline):
    """Three polls without an answer: reset, set up, trained. Then the link is back."""
    t = Run(exe, GIGABIT, 'poll', 'silent', *['poll'] * 6)
    assert resets(t) == [3], t.lines
    steps = ['reset', 'set-up', 'offer', 'training']
    assert [line for line in t.lines if line in steps] == steps, t.lines
    assert t.mac() == [(0, 'up 1000 1'), (1, 'down'), (4, 'up 1000 1')] and t.statistics()['silent_resets'] == 1, t.lines
    # two silent polls are no silence, also again and again with an answer or a link between them; nor are bad reads of the
    # ID, all of it, half of it or shifted
    no_id = ('bad=2,1,0xffff', 'bad=3,1,0xffff', 'poll')
    short = ('silent', 'poll', 'poll', 'answers')
    for steps in ((*short, 'poll', 'poll'), ('down', *[*short, 'poll'] * 6), (*[*short, GIGABIT, 'poll', 'down'] * 6,), ('down', *no_id * 20),
                  ('down', *['bad=2,1,0xffff', 'poll'] * 6), ('down', *['bad=2,1,0x8000', 'poll'] * 6)):
        t = Run(exe, GIGABIT, 'poll', *steps)
        assert not resets(t), (steps, t.lines)
    # nor is a cable that is out, for as long as it is
    assert not resets(Run(exe, GIGABIT, 'poll', 'down', *['poll'] * 60))
    assert not resets(Run(exe, 'no-reset-line', GIGABIT, 'poll', 'silent', *['poll'] * 60)), 'no reset line, no reset'


def resets_ever_more_seldom(exe, mainline):
    """A chip that stays silent: 30 s to the second reset, 60 s to the third, then 120, 240 and 480 s."""
    t = Run(exe, GIGABIT, 'poll', 'silent', 'resets-needed=999', *['poll'] * 2000)
    at = resets(t)
    assert [b - a for a, b in zip(at, at[1:])] == [30, 60, 120, 240, 480, 480, 480], at
    # one that answers after the third, then falls silent once more: the wait starts anew
    t = Run(exe, GIGABIT, 'poll', 'silent', 'resets-needed=3', *['poll'] * 200, 'silent', 'resets-needed=2', *['poll'] * 60)
    assert len(resets(t)) == 5 and resets(t)[4] - resets(t)[3] == 30, resets(t)
    # silent again right after a reset that helped: not at once
    t = Run(exe, GIGABIT, 'poll', 'silent', *['poll'] * 4, 'silent', 'resets-needed=1', *['poll'] * 60)
    assert len(resets(t)) == 2 and resets(t)[1] - resets(t)[0] == 30, resets(t)


def set_up_lost(exe, mainline):
    """The chip answers after the reset, but its set-up is not confirmed: no link, whatever it says, until one is."""
    t = Run(exe, GIGABIT, 'poll', 'silent', 'set-ups-lost=2', *['poll'] * 100)
    assert len(resets(t)) == 3, resets(t)
    assert t.mac() == [(0, 'up 1000 1'), (1, 'down'), (resets(t)[2] + 1, 'up 1000 1')], t.mac()
    # ethtool -s forces 100 Mb/s meanwhile: no link before the set-up either, and no training after it
    t = Run(exe, GIGABIT, 'poll', 'silent', 'set-ups-lost=1', *['poll'] * 4, FAST, 'forced=100,1', *['poll'] * 40)
    assert len(resets(t)) == 2 and 'training' not in t.lines, t.lines
    assert [poll for poll, event in t.mac() if event.startswith('up')] == [0, resets(t)[1] + 1], t.mac()
    waiting = t.polls()[5:resets(t)[1]]
    assert all(line.startswith('poll link 0 speed 100 ') for line in waiting), ('the forced speed is lost', set(waiting))


def opened_again(exe, mainline):
    """A reset whose set-up failed, then eth0 closed and opened: the link counts at once. Silent again: reset after three
    polls, not after what was left of the wait, and 30 s to the next one."""
    t = Run(exe, GIGABIT, 'poll', 'silent', 'resets-needed=4', *['poll'] * 100, 'answers', 'open-again', 'poll', 'poll',
            'silent', 'resets-needed=9', *['poll'] * 40)
    at, opened = resets(t), 101
    assert len(at) > 5 and at[:3] == [3, 33, 93] and at[3] == opened, at           # the fourth one is the opening's own
    assert (opened, 'up 1000 1') in t.mac(), t.mac()
    assert at[4] == opened + 2 + 2 and at[5] - at[4] == 30, at


def lost_offer(exe, mainline):
    """Each write of the offer after the reset is lost, in turn: EEE, the role, registers 4 and 9. And one bad read."""
    for options, right in (((), 'registers 101 200 0 1140'), (('set-role=4',), 'registers 101 1a00 0 1140'),
                           (('set-role=5',), 'registers 101 1200 0 1140'),
                           (('set-role=2',), 'registers 101 600 0 1140'), (('set-role=3',), 'registers 101 200 0 1140'),
                           (('eee',), 'registers 101 200 4 1140')):
        steps = (*options, GIGABIT, 'poll', 'silent')
        for write in (None, 1, 2, 3, 4):
            if write == 2 and options in ((), ('set-role=3',), ('eee',)):
                continue                         # no role to write, or the one after a reset
            t = Run(exe, *steps, *([f'lost-write={write}'] if write else []), *['poll'] * 20, 'writes-take', *['poll'] * 20)
            assert len(resets(t)) == (2 if write else 1), (options, write, resets(t))
            assert t.mac() == [(0, 'up 1000 1'), (1, 'down'), (resets(t)[-1] + 1, 'up 1000 1')], (options, write, t.mac())
            assert [line for line in t.lines if line.startswith('registers')][-1] == right, (options, write, t.lines[-3:])
        # the read-back is asked again after one bad read
        for (register, nth), value in product(((4, 1), (CTRL1000, ROLE_READS + 1), (31, 1)), WRONG):
            t = Run(exe, *steps, 'poll', 'poll', f'bad={register},{nth},{value}', 'poll', 'poll')
            assert t.hit() and len(resets(t)) == 1 and t.mac()[-1] == (4, 'up 1000 1'), (options, register, value, t.lines)
    # a test mode that phylib wrote back from a bad read
    for bit in (0x2000, 0x4000, 0x8000):
        t = Run(exe, *(GIGABIT, 'poll', 'silent', 'poll', 'poll'), *(f'bad={CTRL1000},{ROLE_READS + n},{bit | 0x200}' for n in range(1, 5)), 'poll', 'poll')
        assert t.hit() and t.mac()[-1] == (1, 'down'), (bit, t.mac())


def lost_write_and_bad_read(exe, mainline):
    """A write after the reset is lost, and a read of its check is wrong too, in every pair: no link before the chip has
    what phylib wrote."""
    for mode, writes, registers in ((None, 4, (4, CTRL1000, 31)), ('forced=100,1', 2, (BMCR,)), ('forced=1000,1', 3, (4, CTRL1000))):
        setting = (mode,) if mode else ()
        for write, register, nth, value in product(range(1, writes + 1), registers, range(1, 5), WRONG):
            nth += {CTRL1000: ROLE_READS, BMCR: 2}.get(register, 0) if not mode else {BMCR: 1}.get(register, 0)
            t = Run(exe, GIGABIT, 'poll', 'silent', 'set-ups-lost=1', *['poll'] * 4, *setting, f'lost-write={write}', *['poll'] * 28,
                    f'bad={register},{nth},{value}', *['poll'] * 4)
            assert t.mac()[:2] == [(0, 'up 1000 1'), (1, 'down')], (mode, write, t.mac())
            if len(t.mac()) > 2:
                now = [line for line in t.lines if line.startswith('registers')][-1]
                want = {None: 'registers 101 200 0 ', 'forced=100,1': now.rsplit(' ', 1)[0] + ' 2100', 'forced=1000,1': 'registers 1 200 '}[mode]
                assert now.startswith(want), (mode, write, register, nth, value, now)


def forced_speed(exe, mainline):
    """The speed is forced while the set-up is still due: the MAC gets that speed, once the chip has it."""
    for mode, name, lost in (('100,1', 'up 100 1', 2), ('100,0', 'up 100 0', 2), ('10,1', 'up 10 1', 2), ('1000,1', 'up 1000 1', 3)):
        for write in (None, lost):
            t = Run(exe, GIGABIT, 'poll', 'silent', 'set-ups-lost=1', *['poll'] * 4, f'forced={mode}', *([f'lost-write={write}'] if write else []),
                    *['poll'] * 40, 'writes-take', *['poll'] * 60)
            assert len(resets(t)) == (3 if write else 2), (mode, write, resets(t))
            assert t.mac() == [(0, 'up 1000 1'), (1, 'down'), (resets(t)[-1] + 1, name)], (mode, write, t.mac())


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


def the_limits(exe, mainline):
    """Two late words that look like a real fault: 0xf801, STAT1000 of a master whose partner offers 1000 Mb/s half duplex
    too; and 0x8803, LPA of a partner that offers 1000 Mb/s only, with symmetric PAUSE."""
    for steps, driver in product((('partner-half', 'poll', GIGABIT, 'bad=10,2,-1'), ('poll', GIGABIT, 'bad=10,2,0x8803')), (exe, mainline)):
        t = Run(driver, *steps, 'poll')
        assert t.hit() and t.mac() == [(1, f'down error {-errno.ENOLINK}')], (steps, t.mac())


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


def new_mode_without_the_link_bit(exe, mainline):
    """No link bit in PHYSR, and the link comes back at another mode within a poll: down once, then the new mode, after the
    held polls. Also with one bad read."""
    first = ('no-link-bit', GIGABIT, *['poll'] * (HOLDS + 1))
    for drop in (('drop',), ()):
        steps = (*first, *drop, FAST)
        for bad in (None, *one_bad_read(Run(exe, *steps, 'poll').reads(HOLDS + 1))):
            t = Run(exe, *steps, *([bad] if bad else []), *['poll'] * (HOLDS + 4))
            assert [event for _, event in t.mac()] == ['up 1000 1', 'down', 'up 100 1'], (steps, bad, t.mac())
            assert t.mac()[1][0] <= HOLDS + 2, (steps, bad, 'seen at the first poll, or the next', t.mac())
    # and nothing of it with one bad read alone
    for bad in one_bad_read(Run(exe, *first, 'poll').reads(HOLDS + 1)):
        t = Run(exe, *first, bad, 'poll', 'poll')
        assert t.hit() and t.mac() == [(HOLDS, 'up 1000 1')], (bad, t.mac())


def up_without_the_link_bit(exe, mainline):
    """One bad read at the poll that takes a link without the link bit: the right mode, at the latest after the held polls
    once more, as a poll that sees no link starts their count anew."""
    for up, name in ((GIGABIT, 'up 1000 1'), (FAST, 'up 100 1'), (HALF, 'up 100 0')):
        before = ('no-link-bit', up, *['poll'] * HOLDS)
        for bad in one_bad_read(Run(exe, *before, 'poll').reads(HOLDS)):
            t = Run(exe, *before, bad, *['poll'] * (HOLDS + 2))
            assert t.hit() and [event for _, event in t.mac()] == [name] and t.mac()[0][0] <= 2 * HOLDS + 1, (up, bad, t.mac())


def new_role_setting(exe, mainline):
    """The user sets another role, and one read of it as the link comes up is wrong: ethtool shows the new one."""
    wrong = 0
    for role, value in product((2, 4, 5), WRONG):
        for nth in range(1, 4):
            steps = ('poll', f'set-role={role}', GIGABIT, f'bad={CTRL1000},{nth},{value}', 'poll', 'poll')
            t = Run(exe, *steps)
            assert t.hit() and all(line.endswith(f' set {role}') for line in t.polls()[1:]), (role, nth, value, t.polls())
        wrong += not Run(mainline, 'poll', f'set-role={role}', GIGABIT, f'bad={CTRL1000},1,{value}', 'poll', 'poll').polls()[-1].endswith(f' set {role}')
    assert wrong, 'mainline shows it too: the model does not show the fault'


def other_modes(exe, mainline):
    """An interrupt or a forced link: mainline's function, read for read."""
    for mode in ('interrupts', 'forced=100,1'):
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
    reset_of_a_silent_chip: 'three silent polls: reset, set up, offered, trained; not for a cable that is out or bad ID reads',
    resets_ever_more_seldom: 'a chip that stays silent: 30 s to the next reset, doubled up to 480 s; anew after one that helped',
    set_up_lost: 'no link before the set-up after a reset is confirmed, nor with a speed forced meanwhile',
    opened_again: 'eth0 closed and opened after a reset that failed: the link counts, and the watch starts anew',
    lost_offer: "each write of phylib's offer lost after a reset: no link until the chip offers what it should",
    forced_speed: 'a speed forced while the set-up is due: the MAC gets that one, also if its write got lost once',
    lost_write_and_bad_read: 'a lost write after a reset and one bad read of its check, in every pair: no link on a wrong setting',
    failed_choice: 'a failed choice of master and slave: stopped at the first readable value of the partner, as before',
    the_limits: 'two late words that show the partner\'s offer too: stopped, as mainline. These limits stay',
    missed_choice: 'STAT1000 not read, or late: down for that poll, however often; mainline stops the PHY',
    read_error: 'an error of the bus as STAT1000 or LPA is read: handed on as before',
    never_confirmed: 'a PHYSR without a link bit: up after three held polls',
    up_without_the_link_bit: 'the same with one bad read: the right mode, after the held polls once more at most',
    new_mode_without_the_link_bit: 'the same, and another mode between two polls: down once, then the new mode',
    new_role_setting: 'another role set by the user, and one bad read of it: ethtool shows the new one; not so mainline',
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
    print('PASS RTL8211F polls:', what, flush=True)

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
STILL_UP = 'if (!rtl8211f_link_still_up(phydev)) {'
NEW_MODE = '\t\tif ((physr ^ priv->physr) & RTL8211F_PHYSR_MODE) {\n'
KNOWN_LINK_BIT = 'phydev, priv->physr &\n\t\t\t\t\t\t    RTL8211F_PHYSR_LINK)'
CHECKED = '\tret = rtl8211f_check_config(phydev);\n'
DUE = '\tif (priv->set_up_due) {\n\t\tphydev->link = 0;'
MUTANTS = {
    # the rule: nothing read once is believed
    'one read is enough': ('last >= 0 && !((value ^ last) & mask)', '1', link_comes_up),
    'all ones is a value': ('\t\tif (value == 0xffff)\n\t\t\tvalue = -EIO;\n', '', no_link_from_bad_reads),
    'one wrong read ends it': ('i <= RTL8211F_READS; i++) {\n\t\tvalue = rtl8211f_read_at', 'i < 2; i++) {\n\t\tvalue = rtl8211f_read_at', asked_again_badly),
    # a link that was up
    'a loss is not asked again': (STILL_UP, 'if (1) {', link_stays_up),
    'a loss is never believed': (STILL_UP, 'if (0) {', real_loss),
    'BMCR is not asked again': ('\tif (rtl8211f_sure(phydev, 0, MII_BMCR,\n\t\t\t  RTL8211F_BMCR_RESERVED | BMCR_ANRESTART) ||', '\tif (', restart),
    'the link bit is not asked again': ('(BMSR_LSTATUS | BMSR_ANEGCOMPLETE)', '(BMSR_ANEGCOMPLETE)', one_sign_of_a_loss),
    'autonegotiation is not asked again': ('(BMSR_LSTATUS | BMSR_ANEGCOMPLETE)', '(BMSR_LSTATUS)', one_sign_of_a_loss),
    'the mode is not compared': ('return physr >= 0 && !((physr ^ priv->physr) & RTL8211F_PHYSR_MODE);', 'return physr >= 0;', new_mode_between_polls),
    'one read is a new mode': (f'\t\tphysr = rtl8211f_link_physr({KNOWN_LINK_BIT};\n', '', link_stays_up),
    'a new mode is left': (NEW_MODE, '\t\tif (0) {\n', new_mode_between_polls),
    'a new mode needs the link bit': (KNOWN_LINK_BIT, 'phydev, true)', new_mode_without_the_link_bit),
    'a loss is asked again with the link bit only': ('rtl8211f_link_physr(phydev, priv->physr & RTL8211F_PHYSR_LINK)', 'rtl8211f_link_physr(phydev, true)',
                                                     new_mode_without_the_link_bit),
    # one that comes up
    'PHYSR without its link bit': ('return physr & RTL8211F_PHYSR_LINK ? physr : -1;', 'return physr;', never_confirmed),
    'a speed the chip has not': (' || (physr & RTL_PHYSR_SPEED_MASK) > 0x0020', '', no_speed),
    'PHYSR read once after the holds': ('\tint physr = rtl8211f_sure(phydev, 0, RTL_PHYSR, RTL8211F_PHYSR_USED);',
                                        '\tint physr = link_bit ? rtl8211f_sure(phydev, 0, RTL_PHYSR, RTL8211F_PHYSR_USED) : phy_read(phydev, RTL_PHYSR);',
                                        up_without_the_link_bit),
    'BMSR not asked again after the holds': ('\treturn rtl8211f_sure(phydev, 0, MII_BMSR, RTL8211F_BMSR_UP) ==\n\t       RTL8211F_BMSR_UP ? physr : -1;', '\treturn physr;',
                                            no_link_from_bad_reads),
    'BMSR read once after the holds': ('\treturn rtl8211f_sure(phydev, 0, MII_BMSR, RTL8211F_BMSR_UP) ==\n\t       RTL8211F_BMSR_UP ?', '\treturn (phy_read(phydev, MII_BMSR) & RTL8211F_BMSR_UP) ==\n\t       RTL8211F_BMSR_UP ?',
                                       link_bit_after_a_loss),
    'another role is not asked again': ('RTL8211F_PHYSR_MODE | \\\n\t\t\t\t\t RTL_PHYSR_MASTER)', 'RTL8211F_PHYSR_MODE)', link_stays_up),
    'the role that the user set, as it was': ('\tif (set < 0)\n\t\tphydev->master_slave_get = last;', '\tif (1)\n\t\tphydev->master_slave_get = last;', new_role_setting),
    # the check after a reset
    'not checked': (CHECKED, '\tret = 0;\n', lost_offer),
    'a forced speed not checked': (CHECKED, '\tret = phydev->autoneg ? rtl8211f_check_config(phydev) : 0;\n', forced_speed),
    'a forced duplex not checked': ('GENMASK(15, 6)', '(BMCR_SPEED1000 | BMCR_SPEED100 | BMCR_ANENABLE)', forced_speed),
    'a forced 1000 Mb/s taken for BMCR\'s': ('if (!aneg && phydev->speed < SPEED_1000)', 'if (!aneg)', forced_speed),
    'register 4 not checked': ('ADVERTISE_PAUSE_ASYM, adv);\n\tif (ret)\n\t\treturn ret;', 'ADVERTISE_PAUSE_ASYM, adv);', lost_offer),
    'CTRL1000 not checked': ('\tif (ret || !aneg)\n\t\treturn ret;', '\tif (!aneg)\n\t\treturn ret;', lost_offer),
    'EEE for 1000 Mb/s not compared': ('MDIO_EEE_100TX | MDIO_EEE_1000T, eee', 'MDIO_EEE_100TX, eee', lost_offer),
    'EEE for 100 Mb/s not compared': ('MDIO_EEE_100TX | MDIO_EEE_1000T, eee', 'MDIO_EEE_1000T, eee', lost_offer),
    'a test mode not seen': ('u32 known = GENMASK(15, 13) | ', 'u32 known = ', lost_offer),
    'a link without a set-up counts': (DUE, '\tif (0) {\n\t\tphydev->link = 0;', set_up_lost),
    'a forced link without a set-up counts': (DUE, '\tif (priv->set_up_due && phydev->autoneg) {\n\t\tphydev->link = 0;', set_up_lost),
    'the forced speed cleared': (DUE, '\tif (priv->set_up_due) {\n\t\trtl8211f_set_link_down(phydev);', set_up_lost),
    'the first half of the ID alone is asked': ('{ MII_PHYSID1, MII_PHYSID2, MII_BMCR }', '{ MII_PHYSID1 }', reset_of_a_silent_chip),
    'the ID alone is asked': ('{ MII_PHYSID1, MII_PHYSID2, MII_BMCR }', '{ MII_PHYSID1, MII_PHYSID2 }', reset_of_a_silent_chip),
    'phylib asked again after a loss': ('\t\t\trtl8211f_set_link_down(phydev);\n\t\t\treturn 0;\n\t\t}\n\t\tphydev->link = 1;',
                                        '\t\t\treturn genphy_read_status(phydev);\n\t\t}\n\t\tphydev->link = 1;',
                                        new_mode_between_polls),
    'held for ever': ('if (priv->link_up_holds < RTL8211F_LINK_UP_HOLDS) {', 'if (1) {', never_confirmed),
    'never held': ('if (priv->link_up_holds < RTL8211F_LINK_UP_HOLDS) {', 'if (0) {', never_confirmed),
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
    'a forced link is asked again': (' || phydev->autoneg != AUTONEG_ENABLE) {', ') {', other_modes),
    'one silent poll is enough': ('RTL8211F_SILENT_POLLS\t\t3', 'RTL8211F_SILENT_POLLS\t\t1', reset_of_a_silent_chip),
    'silent polls added up over good ones': ('\t\tpriv->silent_polls = 0;\n\t\tif (!priv->set_up_due)', '\t\tif (!priv->set_up_due)',
                                            reset_of_a_silent_chip),
    'silent polls added up over a link': ('\tif (phydev->link)\n\t\tpriv->silent_polls = 0;\n', '\tif (phydev->link)\n\t\t;\n', reset_of_a_silent_chip),
    'the reset line is not asked for': ('!phy_device_has_reset(phydev) ||', '0 ||', reset_of_a_silent_chip),
    'reset at each poll': ('(priv->silent_resets && time_before(jiffies, priv->next_reset))', '0', resets_ever_more_seldom),
    'the wait is not doubled': ('clamp(2 * priv->reset_wait_s,', 'clamp(0,', resets_ever_more_seldom),
    'the wait stays long after a reset that helped': ('priv->reset_wait_s = ret ? wait_s : 0;', 'priv->reset_wait_s = wait_s;', resets_ever_more_seldom),
    'a forced link is trained': ('\tif (ret || phydev->autoneg != AUTONEG_ENABLE)\n\t\treturn ret;', '\tif (ret)\n\t\treturn ret;', set_up_lost),
    'no offer after a reset': ('\tret = phy_config_aneg(phydev);\n', '\tret = 0;\n', reset_of_a_silent_chip),
    'the user\'s role not compared': ('\tif (role >= 0) {', '\tif (0) {', lost_offer),
    'still due after eth0 was opened': ('\tpriv->set_up_due = false;\n', '', opened_again),
    'the old wait after eth0 was opened': ('\tpriv->next_reset = jiffies;\n', '', opened_again),
    'the old doubling after eth0 was opened': ('\tpriv->reset_wait_s = 0;\n', '', opened_again),
    'a failed set-up is forgotten': ('\tpriv->set_up_due = ret;\n', '', set_up_lost),
    'nothing counted': ('\t\tpriv->link_down_ignored++;\n', '', counted),
}
survivors = []
for name, (text, instead, case) in MUTANTS.items():
    assert driver.count(text) == 1, (name, driver.count(text))
    exe = build('mutant-' + re.sub(r'\W+', '-', name), driver.replace(text, instead), callback(driver))
    try:
        case(exe, before)
    except AssertionError:
        continue
    survivors.append(f'FAIL mutant "{name}" passes: {CASES[case]}')
if survivors:
    sys.exit('\n'.join(survivors))
print(f'PASS each of the {len(MUTANTS)} mutants fails its case')
