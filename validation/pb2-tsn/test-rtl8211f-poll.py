#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""A bad read over MDIO does not change a polled RTL8211F's link, and a real change is seen one poll later at most.

Usage: test-rtl8211f-poll.py <patched linux tree> WORKDIR

No RTL8211F board has run this: the test is a model (rtl8211f-poll-harness.c). It runs the driver's read_status with
phylib's functions, both taken from the tree. Mainline's read_status, rtlgen_read_status, runs beside it.

The driver reads the link's six registers as one set and has one rule for it. So the test is one table, too: from each
state of the link, each read of a poll goes wrong in each way. The MAC must hear what it hears without the fault, one
poll later at most, and ethtool must show the same in the end. Mainline fails the table, so the model shows the fault.

A second table lets the chip itself change between any two reads of a poll, a third one has one bad read in such a poll
too: the MAC must never hear a mode that the link did not have. A fourth one has two bad reads in one poll, in every pair,
from five states. The other cases are what no table covers. Mutants show that each case sees its fault.
"""
from itertools import combinations, product
from pathlib import Path
import errno
import os
import re
import subprocess
import sys

kernel = Path(sys.argv[1]).resolve()
work = Path(sys.argv[2]).resolve()
work.mkdir(parents=True, exist_ok=True)
here = Path(__file__).resolve().parent
BMCR, BMSR, LPA, CTRL1000, STAT1000, PHYSR = 0, 1, 5, 9, 10, 26
SET = 6                                          # registers read as one
WORST = 1 + 2 * SET + 1                          # reads of a poll: BMSR's kept loss, two sets, and BMSR as a link comes up
UNSURE = 3                                       # polls that may leave a link up which nothing confirms

# The ways a read goes wrong (enum kind of the harness): a value; no answer, and the chip saw no read either; a bit late,
# with either level after it; a bit early; another register's answer, also a bit late.
VALUE, MISSED, LATE, EARLY, OTHER, OTHER_LATE = range(6)
WRONG = [(VALUE, 0xffff), (VALUE, 0), (MISSED, 0), (LATE, 0), (LATE, 1), (EARLY, 0), (EARLY, 1),
         *product((OTHER, OTHER_LATE), (BMCR, BMSR, LPA, CTRL1000, STAT1000, PHYSR)),
         # PHYSR of each other link: 1000 Mb/s as slave and as master, 100 full, 100 half, 10 full, and no link
         *((VALUE, v) for v in (0x2c, 0x82c, 0x1c, 0x14, 0x0c, 0x4))]

GIGABIT, FAST, HALF, SLOW = 'up=1000,1', 'up=100,1', 'up=100,0', 'up=10,1'
LINKS = {('master', GIGABIT): 'up 1000 1', ('slave', GIGABIT): 'up 1000 1', ('slave', 'role-set=0x1000', GIGABIT): 'up 1000 1',
         (FAST,): 'up 100 1', (HALF,): 'up 100 0', (SLOW,): 'up 10 1'}
# what happens before the poll that has the fault, from a link that was up
CHANGES = {'nothing': (), 'lost': ('down',), 'autonegotiation starts anew': ('restart',), 'back at once': ('drop',),
           'back at 100 Mb/s': ('drop', FAST), 'at 100 Mb/s, the loss not seen': (FAST,), 'back at half duplex': ('drop', HALF),
           'back at 1000 Mb/s': ('drop', GIGABIT), 'back in the other role': ('drop', 'slave'), 'a new role set': ('down', 'role-set=0x1800'),
           'the partner offers PAUSE now': ('drop', 'partner=0x500')}

NO_LINK = 'poll link 0 speed -1 duplex 255 pause 00 role 1 set {} partner 0'
CONFLICT = 'no link, and a master/slave fault seen twice: check that setting at both ends'
STARTS = (('master', GIGABIT, 'poll'), ('master', GIGABIT, 'poll', 'down'), ('down', 'poll'), ('poll', 'slave', GIGABIT),
          ('master', GIGABIT, 'poll', 'drop', FAST))   # for the tables with two events in one poll

driver = (kernel / 'drivers/net/phy/realtek/realtek_main.c').read_text()
phy_device = (kernel / 'drivers/net/phy/phy_device.c').read_text()
PHYLIB = ('genphy_update_link', 'genphy_read_lpa', 'genphy_read_master_slave', 'genphy_read_status')
MAINLINE = ('rtlgen_decode_physr', 'rtlgen_read_status')


def functions(text):
    """name: text, for each function defined at the left margin"""
    found = re.finditer(r'^(?:static )?(?:int|void|bool|u32)\s+(\w+)\([^;{]*\)\n\{\n.*?^\}\n', text, re.M | re.S)
    return {m[1]: m[0] for m in found}


def extracted(text):
    """The driver's own part goes from its first define to its statistics."""
    f, phylib = functions(text), functions(phy_device)
    structs = [re.search(rf'^struct {name} \{{\n.*?^\}};\n', text, re.M | re.S)[0] for name in ('rtl8211f_link', 'rtl821x_priv')]
    own = re.search(r'^#define RTL8211F_UNSURE_POLLS\b.*?^static void rtl8211f_get_stats\(.*?^\}\n', text, re.M | re.S)[0]
    return '\n'.join(['struct clk;', *re.findall(r'^#define RTL_PHYSR\w*[ \t]+.*\n', text, re.M), *structs,
                      *['static ' + phylib[n] for n in PHYLIB], *[f[n] for n in MAINLINE], own])


def callback(text):
    entry = re.search(r'PHY_ID_MATCH_EXACT\(0x001cc916\),\n(.*?)\n\t\}', text, re.S)[1]
    return re.search(r'\.read_status\s*= &?(\w+),', entry)[1]


def build(name, text, read_status, statistics=True):
    d = work / name
    d.mkdir(exist_ok=True)
    (d / 'extracted.inc').write_text(extracted(text))
    subprocess.run([os.environ.get('HOSTCC', 'cc'), '-std=gnu11', '-O1', '-Wall', '-Wno-unused', '-Werror',
                    f'-DREAD_STATUS={read_status}', *(['-DSTATISTICS'] if statistics else []),
                    '-I', str(d), '-o', str(d / 'harness'), str(here / 'rtl8211f-poll-harness.c')], check=True)
    return d / 'harness'


class Run:
    """What one run printed. The polls are counted from 0."""

    def __init__(self, text):
        self.lines = text.splitlines()
        self.mac, self.shown, self.reads, self.logs = [], [], [], []
        for line in self.lines:
            if line.startswith('mac '):
                self.mac.append((len(self.shown), line[4:]))        # (poll, event)
            elif line.startswith('poll '):
                shown, reads = line.split(' reads ')
                self.shown.append(shown)                            # what ethtool shows after it
                self.reads.append(int(reads.split(':')[0]))
            elif line.startswith('log '):
                self.logs.append(line[4:])
        self.hit = 'fault' in self.lines
        self.not_confirmed = int(self.lines[-1].split()[-1]) if self.lines[-1].startswith('statistics') else None

    def events(self):
        return [event for _, event in self.mac]


def runs(exe, all_steps):
    """A Run of each sequence of steps, in one process."""
    text = '\n'.join(' '.join(steps) for steps in all_steps) + '\n'
    out = subprocess.run([str(exe)], input=text, text=True, capture_output=True, check=True).stdout
    found = [Run(part) for part in out.split('end\n')[:-1]]
    assert len(found) == len(all_steps)
    return found


def run(exe, *steps):
    return runs(exe, [steps])[0]


def scenes():
    """(name, steps before the poll that the fault is in): each link as it comes up, and as each change follows"""
    yield 'no link', ('down', 'poll')
    yield 'no link, both ends want one role', ('conflict', 'poll')
    for link in LINKS:
        yield f'{" ".join(link)} comes up', ('poll', *link)
        for name, change in CHANGES.items():
            yield f'{" ".join(link)}, {name}', (*link, 'poll', *change)


def as_without(before, clean, bad):
    """Whether a run with a fault in the poll after @before is right: the MAC hears the same, each event at that poll or
    at the next; ethtool shows nothing else on the way, but for a conflict of the roles, and the same in the end."""
    events, now = bad.mac, before.count('poll')
    if 'drop' in before and events[-2:] == [(now, 'down'), (now + 1, clean.events()[-1])] and len(clean.mac) == 1:
        events = events[:-2]                     # the link was lost for a moment: that may be told, or not
    quiet = {shown.replace('role 4', 'role 1') for shown in bad.shown}
    known = {shown.replace('role 4', 'role 1') for shown in clean.shown} | {NO_LINK.format(setting) for setting in range(2, 6)}
    return ([event for _, event in events] == clean.events() and all(b - c in (0, 1) for (c, _), (b, _) in zip(clean.mac, events)) and
            bad.shown[-1] == clean.shown[-1] and quiet <= known and bad.logs.count(CONFLICT) == clean.logs.count(CONFLICT))


def differences(exe, faults, polls=4):
    """The runs of each scene with each fault that are not right: [(scene, fault, Run)], and how many runs there were."""
    wrong, count = [], 0
    for name, before in scenes():
        clean = run(exe, *before, *['poll'] * polls)
        for fault, bad in zip(faults, runs(exe, [(*before, fault, *['poll'] * polls) for fault in faults])):
            count += 1
            if not as_without(before, clean, bad):
                wrong.append((name, fault, bad))
    return wrong, count


def one_bad_read(exe, mainline):
    faults = [f'bad={nth},{kind},{value}' for nth in range(1, WORST + 1) for kind, value in WRONG]
    wrong, count = differences(exe, faults)
    assert not wrong, (len(wrong), wrong[0][:2], wrong[0][2].lines)
    failed, _ = differences(mainline, faults)
    assert failed, 'mainline passes too: the model does not show the fault'
    return f'{count} runs, of which mainline fails {len(failed)}'


def change_within_a_poll(exe, mainline):
    """The chip loses the link, gets one or gets another mode just before any read of a poll."""
    steps = ('down', GIGABIT, FAST, HALF)
    count = 0
    for name, before in scenes():
        if 'restart' in before:
            continue                             # it goes on until told otherwise, whatever the link
        for step, nth in product(steps, range(1, WORST + 1)):
            new, seen = run(exe, *before, step, *['poll'] * 5), run(exe, *before, f'at={nth},{step}', *['poll'] * 5)
            count += 1
            ends = (seen.shown[-1] == new.shown[-1], seen.events()[-1:] == new.events()[-1:] or not new.mac)
            assert all(ends), (name, step, nth, seen.lines, new.lines)
            last = seen.mac[-1][0] if seen.mac else 0
            assert last <= before.count('poll') + 2, (name, step, nth, 'later than two polls after it', seen.lines)
    return f'{count} runs'


def change_and_bad_read(exe, mainline):
    """The chip changes just before any read of a poll, and any read of it is bad. One bad read may hide the change for a
    poll, or tell of a short loss, but it makes no mode that the link had neither before nor after."""
    modes = {link: event for (*_, link), event in LINKS.items()}
    faults = [f'bad={nth},{kind},{value}' for nth in range(1, WORST + 1) for kind, value in WRONG]
    count = 0
    for before, step in product(STARTS, ('down', GIGABIT, FAST, HALF)):
        new, now = run(exe, *before, step, *['poll'] * 5), before.count('poll')
        real = {modes[s] for s in (*before, step) if s in modes} | {'down'}
        steps = [(*before, f'at={nth},{step}', fault, *['poll'] * 5) for nth in range(1, WORST + 1) for fault in faults]
        for what, seen in zip(steps, runs(exe, steps)):
            count += 1
            assert set(seen.events()) <= real, (what, 'a mode that the link never had', seen.lines)
            assert seen.shown[now + 2:] == new.shown[now + 2:], (what, seen.lines, new.lines)
            assert not seen.mac or seen.mac[-1][0] <= now + 2, (what, 'later than two polls after it', seen.lines)
            assert seen.events()[-1:] == new.events()[-1:] or not new.mac, (what, seen.lines)
    return f'{count} runs'


def two_bad_reads(exe, mainline):
    """In one poll, in every pair. Two that are wrong in the same way can pass for a value: that is the rule's limit. The
    MAC may get a wrong mode then, or lose the link. The next good poll drops it, the one after it brings it back."""
    faults = [' '.join(f'bad={nth},{kind},{value}' for nth, (kind, value) in ((a, x), (b, y)))
              for a, b in combinations(range(1, WORST + 1), 2) for x, y in product(WRONG, WRONG)]
    count = drops = 0
    for before in STARTS:
        clean, at = run(exe, *before, *['poll'] * 5), before.count('poll')
        for fault, bad in zip(faults, runs(exe, [(*before, fault, *['poll'] * 5) for fault in faults])):
            count += 1
            drops += bad.events().count('down') - clean.events().count('down')
            assert bad.shown[at + 2:] == clean.shown[at + 2:], (before, fault, bad.lines)
            assert all(poll <= at + 2 for poll, _ in bad.mac) and bad.events()[-1:] == clean.events()[-1:] or not clean.mac, \
                (before, fault, 'not right after two good polls', bad.lines)
            assert bad.events().count('down') <= clean.events().count('down') + 1, (before, fault, 'more than one drop', bad.lines)
            assert not any('error' in event for event in bad.events()), (before, fault, bad.lines)
    return f'{count} runs, one drop more in {drops}'


def as_mainline(exe, mainline):
    """Without a bad read: the same events at the same polls, for each link and each change that mainline sees."""
    for name, before in scenes():
        if any(word in name for word in ('back', 'the loss not seen', 'both ends', 'PAUSE')):
            continue                             # mainline drops the link, or keeps a wrong mode
        mine, theirs = (run(d, *before, *['poll'] * 3) for d in (exe, mainline))
        assert mine.mac == theirs.mac, (name, mine.mac, theirs.mac)
    # the MAC keeps the old mode under mainline if the loss was not seen
    assert run(mainline, GIGABIT, 'poll', FAST, 'poll', 'poll').events() == ['up 1000 1']


def times(exe, mainline):
    """The changes with the poll at which the MAC hears of them; the first one after the change is poll 1."""
    up = (0, 'up 1000 1')
    for change, events in ((('down',), [(1, 'down')]), (('restart',), [(1, 'down')]), (('training',), [(1, 'down')]), (('drop',), []),
                           (('drop', FAST), [(1, 'down'), (2, 'up 100 1')]), ((FAST,), [(1, 'down'), (2, 'up 100 1')]),
                           (('drop', 'slave'), [])):
        t = run(exe, GIGABIT, 'poll', *change, *['poll'] * 4)
        assert t.mac == [up, *events], (change, t.mac)


def number_of_reads(exe, mainline):
    """Six with a link and seven without, 14 at worst."""
    assert set(run(exe, GIGABIT, *['poll'] * 6).reads[1:]) == {SET}
    assert set(run(exe, 'down', *['poll'] * 6).reads) == {1 + SET}
    assert set(run(exe, 'down', 'role-set=0x1800', *['poll'] * 6).reads[1:]) == {1 + SET}, 'the role that was set is known'
    assert run(exe, 'down', 'poll', GIGABIT, 'poll').reads[1] == WORST
    assert run(exe, GIGABIT, 'poll', 'silent', 'poll', 'poll', 'poll', 'poll').reads[1:] == [2, 2, 2, 3], 'a void set is read no further'


def rise(exe, mainline):
    """The last read of the poll in which a link comes up: silence, no link or autonegotiation begun anew put it off."""
    for fault in (f'bad={WORST},{MISSED},0', f'bad={WORST},{VALUE},0x7969', f'bad={WORST},{VALUE},0x794d', f'at={WORST},drop'):
        t = run(exe, 'down', 'poll', GIGABIT, fault, 'poll', 'poll')
        assert t.reads[1] == WORST and t.mac == [(2, 'up 1000 1')] and t.not_confirmed == 1, (fault, t.lines)


def silent_chip(exe, mainline):
    """No answer to any read: the link goes down at the third poll, without an error, and comes back with the answers."""
    t = run(exe, GIGABIT, 'poll', 'silent', *['poll'] * 6, 'answers', 'poll', 'poll')
    assert t.mac == [(0, 'up 1000 1'), (UNSURE, 'down'), (7, 'up 1000 1')], t.mac
    assert t.logs == ['link not readable at three polls: link down'], t.logs
    # two such polls, again and again, with one good poll between them
    t = run(exe, GIGABIT, 'poll', *['silent', 'poll', 'poll', 'answers', 'poll'] * 5)
    assert t.mac == [(0, 'up 1000 1')] and not t.logs, t.lines
    # the same if only the second set of the poll between them could be read
    t = run(exe, GIGABIT, 'poll', *['silent', 'poll', 'poll', 'answers', f'bad=1,{VALUE},0xffff', 'poll'] * 5)
    assert t.mac == [(0, 'up 1000 1')], t.lines


def two_sets_deny_it(exe, mainline):
    """Two readable sets, neither with the accepted link, and not the same: down at this poll, not at the third."""
    t = run(exe, GIGABIT, 'poll', 'drop', FAST, 'poll', 'poll')
    assert t.mac == [(0, 'up 1000 1'), (1, 'down'), (2, 'up 100 1')], t.mac
    assert t.logs == ['two readings deny the link: link down'], t.logs
    # both have the link and its mode, but another word of the partner is wrong in each: no reason to drop it
    t = run(exe, GIGABIT, 'poll', f'bad={LPA_AT},{VALUE},0x4501', f'bad={SET + LPA_AT},{VALUE},0x4901', 'poll', 'poll')
    assert t.mac == [(0, 'up 1000 1')] and t.not_confirmed == 1 and len(set(t.shown)) == 1, t.lines


def no_speed(exe, mainline):
    """PHYSR shows no speed of this chip as the link comes up: no link until it does, and no wrong mode at the MAC."""
    for value in (0x22c, 0x3c, 0x20c, 0x43c):
        bad = [f'bad={1 + n * SET + PHYSR_AT},{VALUE},{value}' for n in (0, 1)]
        t = run(exe, 'poll', GIGABIT, *[*bad, 'poll'] * 5, 'poll')
        assert t.mac == [(6, 'up 1000 1')], (value, t.mac)


def forgotten_link(exe, mainline):
    """eth0 is closed and opened, and the link is lost after the first set of that poll: one set is no proof, though it is
    the link that was there before."""
    t = run(exe, GIGABIT, 'poll', 'poll', 'open-again', f'at={2 + SET},down', 'poll', 'poll')
    assert t.mac == [(0, 'up 1000 1')], t.mac
    # and the drop before it costs nothing later
    t = run(exe, GIGABIT, 'poll', 'silent', 'poll', 'poll', 'open-again', 'answers', 'poll', 'silent', 'poll', 'poll', 'answers', 'poll')
    assert t.mac == [(0, 'up 1000 1'), (3, 'up 1000 1')], t.mac


def conflict(exe, mainline):
    """Both ends want the same role: ethtool shows it, one line in the log for each time without a link, no error."""
    error, line = 'role 4 ', CONFLICT
    t = run(exe, 'conflict', *['poll'] * 5, GIGABIT, 'poll', 'poll', 'down', 'poll', 'conflict', *['poll'] * 3)
    assert t.events() == ['up 1000 1', 'down'] and t.logs == [line] * 2, t.lines
    assert all(error in shown for shown in t.shown[:5] + t.shown[-3:]) and not any(error in shown for shown in t.shown[5:8]), t.shown
    # a read clears the bit: seen in the first set only, it is still shown
    t = run(exe, 'down', 'poll', 'conflict-once', 'poll', 'poll')
    assert [error in shown for shown in t.shown] == [False, True, False] and not t.logs, t.lines
    t = run(exe, 'down', 'poll', 'conflict-once', *['poll'] * 5, 'conflict-once', 'poll')
    assert t.logs == [line], ('logged at the second sight: the first can be a bad read', t.lines)
    # a link in between, also a forced one, starts the count anew
    for link in ((GIGABIT, 'poll'), ('forced', FAST, 'poll', 'negotiated')):
        t = run(exe, 'down', 'conflict-once', 'poll', *link, 'down', 'conflict-once', 'poll', 'poll')
        assert len(t.mac) == 2 and not t.logs, (link, t.lines)
    # with a link it is a bad read, or old: nothing happens. Mainline stops the PHY as the link comes up.
    for steps in ((GIGABIT, 'poll', f'bad={STAT1000_AT},{VALUE},0x8800', 'poll', 'poll'), ('poll', GIGABIT, 'conflict', 'poll', 'poll')):
        t = run(exe, *steps)
        assert 'down' not in ' '.join(t.events()) and len(t.mac) == 1 and not t.logs, t.lines
    assert run(mainline, 'poll', GIGABIT, 'conflict', 'poll').mac == [(1, f'down error {-errno.ENOLINK}')]


def shown_to_the_user(exe, mainline):
    """The role, the role that was set, the partner's offer and PAUSE: as mainline shows them for a new link; and after a
    change that the link survives."""
    for link in LINKS:
        # each offer of the partner alone, then PAUSE with 100 Mb/s, then the role that was set
        offers = [(f'partner={bit}',) for bit in (0x20, 0x40, 0x80, 0x100, 0x400, 0x800, 0x500, 0xd00)]
        for more in ((), *offers, ('role-set=0x1800',), ('role-set=0x400',)):
            mine, theirs = (run(d, 'poll', *more, *link, 'poll') for d in (exe, mainline))
            assert mine.shown[-1] == theirs.shown[-1], (link, more, mine.shown[-1], theirs.shown[-1])
    t = run(exe, 'master', GIGABIT, 'poll', 'drop', 'slave', 'partner=0x500', 'poll', 'poll', 'poll')
    want = run(exe, 'slave', 'partner=0x500', GIGABIT, 'poll')
    assert t.shown[-1] == want.shown[-1] and t.events() == ['up 1000 1'], t.lines


def bus_error(exe, mainline):
    """The bus itself reports an error, at any read: handed on at once, as mainline does."""
    for before, reads in (((GIGABIT, 'poll', 'drop'), 2 * SET), (('down', 'poll', GIGABIT), WORST)):
        for nth in range(1, reads + 1):
            t = run(exe, *before, f'bad={nth},{VALUE},{-errno.EIO}', 'poll')
            assert t.hit and t.mac[-1:] == [(1, f'down error {-errno.EIO}')] or len(before) == 3 and before[0] == 'down' and \
                f'down error {-errno.EIO}' in t.events(), (before, nth, t.lines)


def other_modes(exe, mainline):
    """An interrupt or a forced link: mainline's function, read for read. Then polled and negotiated again."""
    for mode in ('interrupts', 'forced'):
        for steps in ((GIGABIT, 'poll', 'poll', 'down', 'poll'), (GIGABIT, 'poll', f'bad=1,{VALUE},0xffff', 'poll', 'poll')):
            mine, theirs = run(exe, mode, *steps), run(mainline, mode, *steps)
            assert mine.lines[:-1] == theirs.lines, (mode, steps, mine.lines)
    # the mode that was forced is not the accepted link: the MAC gets the new one
    t = run(exe, 'forced', FAST, 'poll', 'poll', 'negotiated', GIGABIT, *['poll'] * 3)
    assert t.mac == [(0, 'up 100 1'), (2, 'down'), (3, 'up 1000 1')], t.mac
    t = run(exe, 'forced', FAST, 'poll', 'negotiated', 'down', 'poll')
    assert t.mac == [(0, 'up 100 1'), (1, 'down')], t.mac
    # but the same mode is no new one: no drop and no line, also if that poll has a bad read
    for bad in ((), (f'bad=1,{VALUE},0xffff',)):
        t = run(exe, FAST, 'forced', 'poll', 'negotiated', *bad, 'poll', 'poll')
        assert t.mac == [(0, 'up 100 1')] and not t.logs, (bad, t.lines)
    # the MAC keeps the mode with which the link came up. Another one read while it is up is not what the MAC has
    t = run(exe, 'forced', FAST, 'poll', HALF, 'poll', 'negotiated', 'drop', 'partner=0x80', *['poll'] * 3)
    assert t.mac == [(0, 'up 100 1'), (2, 'down'), (3, 'up 100 0')], t.lines
    t = run(exe, 'forced', FAST, 'poll', HALF, 'poll', FAST, 'poll', 'negotiated', 'poll', 'poll')
    assert t.mac == [(0, 'up 100 1')] and not t.logs, t.lines
    # unsure polls from before it do not count after it
    t = run(exe, GIGABIT, 'poll', 'silent', 'poll', 'poll', 'answers', 'forced', 'poll', 'negotiated', 'silent', 'poll', 'answers', 'poll')
    assert t.mac == [(0, 'up 1000 1')], t.lines
    # nor is the link from before the speed was forced
    t = run(exe, GIGABIT, 'poll', 'forced', 'down', 'poll', FAST, 'poll', 'negotiated', GIGABIT, 'poll', 'poll')
    assert t.mac[2:] == [(2, 'up 100 1'), (3, 'down'), (4, 'up 1000 1')], t.mac


def counted(exe, mainline):
    """link_change_not_confirmed: a bad read and a drop shorter than a poll, one each. Not a real change, nor a quiet link."""
    for steps, count in (((GIGABIT, *['poll'] * 9, 'down', *['poll'] * 9, FAST, 'poll', 'poll'), 0), (('drop', 'poll'), 1),
                         ((f'bad=2,{VALUE},0', 'poll'), 1), ((f'bad=1,{VALUE},0xffff', 'poll', 'poll'), 1), (('silent', 'poll', 'poll'), 2)):
        t = run(exe, *(() if steps[0] == GIGABIT else (GIGABIT, 'poll')), *steps)
        assert t.not_confirmed == count, (steps, count, t.lines)


PHYSR_AT, STAT1000_AT, LPA_AT = 3, 5, 6          # the place of each in a set, from 1
CASES = {
    one_bad_read: 'each read of a poll wrong in each way, from each state: the right link, one poll later at most',
    change_within_a_poll: 'the link lost, found or at another mode between any two reads of a poll: right after two polls',
    change_and_bad_read: 'such a change and one bad read in the same poll: the MAC hears no mode that the link did not have',
    two_bad_reads: 'two bad reads in one poll, in every pair, from five states: one drop at most, right after two good polls',
    as_mainline: 'without a bad read, the MAC hears the same as with mainline, at the same polls',
    times: 'a loss, a restart and another mode are seen at the next poll; a drop and back at the same mode is none',
    number_of_reads: 'six reads a poll with a link, seven without, 14 at worst',
    rise: 'a link that comes up is looked at once more: without it, or without an answer, up one poll later',
    silent_chip: 'a silent chip: down at the third poll, no error, up again once it answers',
    two_sets_deny_it: 'two sets that deny the link in two ways: down at once; two that deny other things: not',
    no_speed: 'PHYSR without a speed of this chip: no link until it shows one',
    forgotten_link: 'eth0 closed and opened: a set like the old link is no proof of a new one',
    conflict: 'both ends want one role: shown and logged once, no error; mainline stops the PHY',
    shown_to_the_user: "the role, its setting, the partner's offer and PAUSE: as mainline shows them, and up to date",
    bus_error: 'an error of the bus: handed on, as before',
    other_modes: 'with an interrupt or a forced link: as mainline, read for read',
    counted: 'what was not confirmed is counted once a poll, a real change is not',
}

EQUAL = 'confirmed = first_read && second_read &&\n\t\t\t    rtl8211f_same(&first, &second);'
RISE = '\t\tif (confirmed && first.up && !phydev->link)\n\t\t\tconfirmed = rtl8211f_still_up(phydev);\n'
STILL = 'return bmsr != 0xffff && bmsr & BMSR_LSTATUS && bmsr & BMSR_ANEGCOMPLETE;'
DOWN = "\tif (val[BMCR] & BMCR_ANRESTART || !(val[BMSR] & BMSR_LSTATUS) ||\n\t    !(val[BMSR] & BMSR_ANEGCOMPLETE)) {"
SAME = '\tif (first_read && rtl8211f_same(&first, &priv->accepted)) {\n\t\tpriv->unsure_polls = 0;\n'
CONFIRMED = '\t    (b && rtl8211f_same_mode(b, &priv->accepted))) {\n\t\tpriv->unsure_polls = 0;\n'
MUTANTS = {
    # what a set is
    'all ones is a value': ('\t\tif (val[i] == 0xffff)\n\t\t\treturn 0;\n', '', silent_chip),
    'a restart is not looked at': (DOWN, DOWN.replace('val[BMCR] & BMCR_ANRESTART || ', ''), times),
    'the link bit is not looked at': (DOWN, DOWN.replace('!(val[BMSR] & BMSR_LSTATUS) ||\n\t    ', ''), counted),
    'autonegotiation is not looked at': (DOWN, DOWN.replace(' ||\n\t    !(val[BMSR] & BMSR_ANEGCOMPLETE)', ''), times),
    'a speed the chip has not': ('\tif ((val[PHYSR] & RTL_PHYSR_SPEED_MASK) > 0x0020)\n\t\treturn 0;\n', '', no_speed),
    'the role is not in it': ('(RTL8211F_PHYSR_MODE | RTL_PHYSR_MASTER)', '(RTL8211F_PHYSR_MODE)', shown_to_the_user),
    "the partner's offer of 1000 Mb/s is not in it": ('now->stat1000 = val[STAT1000]', 'now->stat1000 = 0', shown_to_the_user),
    'the idle errors are in it': (' & (LPA_1000FULL | LPA_1000HALF);', ';', number_of_reads),
    **{f'{bit} is not in it': (f' LPA_{bit}{after}', ' 0' + after, shown_to_the_user)
       for bit, after in (('100FULL', ' |'), ('100HALF', ' |'), ('10FULL', ' |'), ('10HALF', ');'))},
    'PAUSE is not in it': ('LPA_LPACK | LPA_PAUSE_CAP | LPA_PAUSE_ASYM', 'LPA_LPACK', shown_to_the_user),
    # the rule
    'one set is enough': (EQUAL, 'confirmed = first_read;', one_bad_read),
    'the second set is enough': (EQUAL, 'confirmed = first_read && second_read;', one_bad_read),
    'nothing is ever accepted': (EQUAL, 'confirmed = 0;', times),
    'a rise is not looked at again': (RISE, '', change_and_bad_read),
    'no answer confirms a rise': (STILL, STILL.replace('bmsr != 0xffff && ', ''), rise),
    'a rise without the link bit': (STILL, STILL.replace(' && bmsr & BMSR_LSTATUS', ''), rise),
    'a rise with autonegotiation begun anew': (STILL, STILL.replace(' && bmsr & BMSR_ANEGCOMPLETE', ''), rise),
    'an error of the bus at a rise is passed over': ('\t\tif (confirmed < 0)\n\t\t\treturn confirmed;\n', '', bus_error),
    'a new mode is left at the MAC': ('\tif (phydev->link && now->up &&\n', '\tif (0 && phydev->link && now->up &&\n', times),
    'only the link is compared, not its mode': ('return a->up == b->up && !((a->physr ^ b->physr) & RTL8211F_PHYSR_MODE);', 'return a->up == b->up;', times),
    'two that deny the link wait for the third poll': ('if (!(a && b) && ++priv', 'if (++priv', two_sets_deny_it),
    'any two that differ drop the link': ('((a && rtl8211f_same_mode(a, &priv->accepted)) ||\n\t    (b && rtl8211f_same_mode(b, &priv->accepted)))',
                                          '((a && rtl8211f_same(a, &priv->accepted)) ||\n\t    (b && rtl8211f_same(b, &priv->accepted)))', two_sets_deny_it),
    'one silent poll drops the link': ('RTL8211F_UNSURE_POLLS\t3', 'RTL8211F_UNSURE_POLLS\t1', silent_chip),
    'a silent chip keeps its link': ('++priv->unsure_polls < RTL8211F_UNSURE_POLLS)', '1)', silent_chip),
    'silent polls add up over good ones': (SAME, SAME.replace('priv->unsure_polls = 0;', ';'), silent_chip),
    'silent polls add up over a second set': (CONFIRMED, CONFIRMED.replace('priv->unsure_polls = 0;', ';'), silent_chip),
    'the old link is not forgotten': ('\t\trtl8211f_forget_link(priv);\n\t\t/* BMSR', '\t\t/* BMSR', forgotten_link),
    "BMSR's kept loss is not read first": ('\t\tret = phy_read(phydev, MII_BMSR);\n', '\t\tret = 0;\n', as_mainline),
    # what is told
    'the role set by the user is forgotten': ('\t\t.role_set = priv->accepted.role_set,\n', '', number_of_reads),
    'no PAUSE': ('\t\tphy_resolve_aneg_linkmode(phydev);\t/* for PAUSE */\n', '', shown_to_the_user),
    "the partner's old offer stays": ('\tlinkmode_zero(phydev->lp_advertising);\n\tphydev->master_slave_state', '\tphydev->master_slave_state', one_bad_read),
    'a conflict is not shown': ('conflict ? MASTER_SLAVE_STATE_ERR :\n\t\t\t\t\t\tMASTER_SLAVE_STATE_UNKNOWN;', 'MASTER_SLAVE_STATE_UNKNOWN;', conflict),
    'a conflict is logged at once': ('++priv->conflicts == 2', '++priv->conflicts == 1', conflict),
    'a conflict is logged at each poll': ('++priv->conflicts == 2', '++priv->conflicts >= 2', conflict),
    'a conflict is logged once for ever': ('\t\tpriv->conflicts = 0;\n', '', conflict),
    'a conflict from before a forced link counts after it': ('\tpriv->conflicts = 0;\n\trtl8211f_forget_link', '\trtl8211f_forget_link', conflict),
    'an error of the bus is no answer': ('\t\tif (val[i] < 0)\n\t\t\treturn val[i];\n', '\t\tif (val[i] < 0)\n\t\t\treturn 0;\n', bus_error),
    'an error of the bus at the first read is passed over': ('\t\tif (ret < 0)\n\t\t\treturn ret;\n\t}\n\n\tfirst_read', '\t}\n\n\tfirst_read', bus_error),
    # when it is used
    'an interrupt is polled': ('phy_polling_mode(phydev) && phydev->autoneg == AUTONEG_ENABLE', 'phydev->autoneg == AUTONEG_ENABLE', other_modes),
    'a forced link is polled so': ('phy_polling_mode(phydev) && phydev->autoneg == AUTONEG_ENABLE', 'phy_polling_mode(phydev)', other_modes),
    'the link before a forced one is kept': ('\trtl8211f_adopt_link(phydev, was_up);\n', '', other_modes),
    'each forced reading is taken for what the MAC has': ('\tif (was_up || !phydev->link)\n', '\tif (!phydev->link)\n', other_modes),
    'unsure polls stay over a forced link': ('\tpriv->unsure_polls = 0;\n\tif (was_up', '\tif (was_up', other_modes),
    'a forced link is not known after it': ('\tpriv->accepted.up = 1;\n', '', other_modes),
    'its duplex is not known': ('\tif (phydev->duplex == DUPLEX_FULL)\n\t\tpriv->accepted.physr |= RTL_PHYSR_DUPLEX;\n', '', other_modes),
    'its speed is not known': ('\telse if (phydev->speed == SPEED_100)\n\t\tpriv->accepted.physr = 0x0010;\n', '', other_modes),
    'nothing is counted': ('\tpriv->link_change_not_confirmed++;\n', '', counted),
}


def surviving(name):
    text, instead, case = MUTANTS[name]
    assert driver.count(text) == 1, (name, driver.count(text))
    exe = build('mutant-' + re.sub(r'\W+', '-', name), driver.replace(text, instead), callback(driver))
    try:
        case(exe, before)
    except AssertionError:
        return None
    return f'FAIL mutant "{name}" passes: {CASES[case]}'


if __name__ == '__main__':
    assert callback(driver) == 'rtl8211f_read_status', callback(driver)
    harness = build('driver', driver, callback(driver))
    before = build('mainline', driver, 'rtlgen_read_status', statistics=False)
    for case, what in CASES.items():
        detail = case(harness, before)
        print('PASS RTL8211F polls:', what + (f' ({detail})' if detail else ''), flush=True)
    survivors = [found for found in map(surviving, MUTANTS) if found]
    if survivors:
        sys.exit('\n'.join(survivors))
    print(f'PASS each of the {len(MUTANTS)} mutants fails its case')
