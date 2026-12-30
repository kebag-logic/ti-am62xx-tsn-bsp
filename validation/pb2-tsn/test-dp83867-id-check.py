#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The DP83867 driver writes nothing to a chip that is not a DP83867, and nothing else changes for one that is.

Usage: test-dp83867-id-check.py <patched linux tree> WORKDIR

The device tree names the PHY's ID, so phylib binds the driver without asking the chip. ethcap-patches/0059 reads the
chip's ID first. The driver's functions and phylib's phy_init_hw, phy_suspend and phy_may_wakeup are taken from the
tree and run against a model of the chip (dp83867-id-check-harness.c), with 0059 and without it. The boards' PHY
properties are those of res/dt-tables.

- A DP83867: every register write, sleep, reset line change and result is the same with and without 0059, on the cap
  and the SK. 0059 adds one read of the ID at probe, none later.
- One right read among the six of a probe and an attach makes it a DP83867, whatever the others gave.
- Another chip: no write at probe, at an attach, or in the clean-up after it, if two of the six reads gave the same
  ID. The attach fails, the chip's ID is in phy_id, one error line names both IDs, and the driver stays bound.
- Fewer than two such reads: no write at probe, then attached as without 0059. A silent DP83867 is then reset and
  set up as before (0053), write for write.
- Each mutant of the check fails its case.

Fixtures are retained in WORKDIR.
"""
from collections import Counter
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
root = here.parents[1]
patch, = (root / 'res/tdm8-pb2/ethcap-patches').glob('0059-*.patch')
DRIVER = 'drivers/net/phy/dp83867.c'
DP83867, RTL8211F = '2000a231', '001cc916'
NEW = ('dp83867_read_id', 'dp83867_id_word_slipped', 'dp83867_id_slipped', 'dp83867_note_stray_id', 'dp83867_check_id', 'dp83867_refuse', 'dp83867_soft_reset')
CHANGED = ('dp83867_get_wol', 'dp83867_config_intr', 'dp83867_suspend', 'dp83867_probe')
EXTRACTED = ('dp83867_int_output_polled', 'dp83867_int_output_set', 'dp83867_int_output_powerup', 'dp83867_get_wol',
             'dp83867_ack_interrupt', 'dp83867_config_intr', 'dp83867_int_poll_release', 'dp83867_int_line_wrong',
             'dp83867_int_poll_arm', 'dp83867_int_poll_setup', 'dp83867_int_poll_probe', 'dp83867_bit_slip',
             'dp83867_id_answers', 'dp83867_mdio_check', 'dp83867_wedge_setup', 'dp83867_mdio_wedge',
             'dp83867_config_port_mirroring', 'dp83867_of_init_io_impedance', 'dp83867_of_init', 'dp83867_suspend',
             'dp83867_phy_reset', 'dp83867_read_ctrl1000', 'dp83867_boot_train', 'dp83867_config_init',
             'dp83867_probe')
PHYLIB = ('phy_drv_wol_enabled', 'phy_may_wakeup', 'phy_init_hw', 'phy_suspend')


def board(table, node, *needs):
    """The PHY's properties in a table of res/dt-tables, as the harness takes them."""
    text = re.search(rf'^/\S*/{node} \{{\n(.*?)^\}}', (root / 'res/dt-tables' / table).read_text(), re.M | re.S)[1]
    props = [f'{name}={value}' if value else name
             for name, value in re.findall(r'^\t([\w,-]+)(?: = (?:<(\d+)>|[^;]*))?;', text, re.M)]
    assert set(needs) <= set(props), (table, props)
    return tuple(props)


CAP = board('k3-am62-pocketbeagle2-ethcap.table', 'ethernet-phy@0', 'kebag-logic,boot-training', 'reset-gpios',
            'kebag-logic,int-poll-gpios', 'enet-phy-lane-swap')
SK = board('k3-am625-sk-usb.table', 'ethernet-phy@1', 'kebag-logic,boot-training', 'ti,int-pwdn-output')
PLAIN = tuple(p for p in CAP if p != 'kebag-logic,int-poll-gpios')     # Wake-on-LAN is offered


def untrained(props):
    return tuple(p for p in props if p != 'kebag-logic,boot-training')


with_0059 = (kernel / DRIVER).read_text()
bare = work / 'without-0059'
(bare / DRIVER).parent.mkdir(parents=True, exist_ok=True)
(bare / DRIVER).write_text(with_0059)
subprocess.run(['patch', '-s', '-R', '-p1', '-d', str(bare), '-i', str(patch)], check=True)
without_0059 = (bare / DRIVER).read_text()
phy_device = (kernel / 'drivers/net/phy/phy_device.c').read_text()


def functions(text):
    """name: text, for each function defined at the left margin; of two, the first (CONFIG_OF_MDIO's)"""
    found = re.finditer(r'^(?:static )?(?:const )?(?:int|void|bool|u32|char)\s+\*?(\w+)\([^;{]*\)\n\{\n.*?^\}\n',
                        text, re.M | re.S)
    first = {}
    for m in found:
        first.setdefault(m[1], m[0])
    return first


def extracted(driver):
    f = functions(driver)
    phylib = functions(phy_device)
    struct = re.search(r'^struct dp83867_private \{\n.*?^\};\n', driver, re.M | re.S)[0]
    mirroring = re.search(r'^enum \{\n\tDP83867_PORT_MIRROING_KEEP,.*?^\};\n', driver, re.M | re.S)[0]
    defines = re.findall(r'^#define (?:MII_)?DP83867_\w+[ \t]+(?:.*\\\n)*.*\n', driver, re.M)
    missing = {*EXTRACTED} - {*f} | {*PHYLIB} - {*phylib}
    assert not missing, missing
    return '\n'.join([*defines, mirroring, struct, *[f[n] for n in f if n in EXTRACTED + NEW],
                      *[re.sub('^(?!static )', 'static ', phylib[n]) for n in PHYLIB]])


def build(name, driver, *flags):
    d = work / name
    d.mkdir(exist_ok=True)
    (d / 'extracted.inc').write_text(extracted(driver))
    exe = d / 'harness'
    subprocess.run([os.environ.get('HOSTCC', 'cc'), '-std=gnu11', '-Wall', '-Wno-unused-function', '-Werror', *flags,
                    '-I', str(d), '-o', str(exe), str(here / 'dp83867-id-check-harness.c')], check=True)
    return exe


def run(exe, chip, faults, steps, *props):
    out = subprocess.run([str(exe), chip, faults, steps, *props], text=True, capture_output=True, check=True)
    return out.stdout.splitlines()


def seen(trace, *kinds):
    return [line for line in trace if line.split()[0] in kinds]


def acts(trace):
    """All but the ID reads and the log: what reaches the chip, the time slept, and each step's result."""
    return [line for line in trace if line.split()[0] not in ('id-read', 'log')]


def step(trace, name, n=0):
    """The n-th step of that name, its events only."""
    starts = [i for i, line in enumerate(trace) if line == f'step {name}']
    end = next((i for i in range(starts[n] + 1, len(trace)) if trace[i].startswith('step ')), len(trace))
    return trace[starts[n] + 1:end]


BOOT = 'paoodaoo'     # probe, open, two polls, close, open, two polls
WARNING = 'log warn PHY ID 0x2000a231 not read at probe: '


def right_chip(new, old):
    for props in (CAP, SK, PLAIN):
        a, b = (run(exe, DP83867, '', BOOT, *props) for exe in (new, old))
        assert acts(a) == acts(b), props
        assert seen(a, 'log') == seen(b, 'log'), props
        assert len(seen(a, 'id-read')) == len(seen(b, 'id-read')) + 2, 'one read of the ID, at probe'
        assert len(seen(step(a, 'probe'), 'id-read')) == 2
        assert 'log info started copper autonegotiation at probe' in step(a, 'probe'), props
        assert seen(a, 'result') == ['result 0 phy_id 2000a231'] * 3 and a[-1] == 'link 1', props
    assert any('INT/PWDN pin armed' in line for line in step(run(new, DP83867, '', BOOT, *CAP), 'attach'))


def other_revision(new, old):
    a, b = (run(exe, '2000a233', '', BOOT, *CAP) for exe in (new, old))
    assert acts(a) == acts(b) and 'result 0 phy_id 2000a231' in a


def bad_reads_then_right(new, old):
    for props in (CAP, SK):
        b = run(old, DP83867, '', BOOT, *props)
        for faults in ('x', 'b', 'l', 'e', 'h', 'E', 'xb', 'bb', 'xx', 'EE'):
            a = run(new, DP83867, faults, BOOT, *props)
            assert acts(a) == acts(b), faults
            assert len(seen(step(a, 'probe'), 'id-read')) == 2 * (len(faults) + 1), faults


def other_chip(new, old):
    # the second one differs from a DP83867 in the high word only
    for chip, props in product((RTL8211F, '001ca231'), (CAP, SK, PLAIN)):
        t = run(new, chip, '', 'paa', *props)
        assert not seen(t, 'write', 'sleep'), seen(t, 'write', 'sleep')
        assert [len(seen(step(t, *s), 'id-read')) for s in (('probe',), ('attach', 0), ('attach', 1))] == [6] * 3
        assert seen(t, 'result') == ['result 0 phy_id 2000a231'] + [f'result -19 phy_id {chip}'] * 2
        assert [line for line in step(t, 'probe') if line.startswith('log')][0].startswith(WARNING)
        errors = [line for line in t if line.startswith('log err')]
        assert len(errors) == 1 and errors[0].startswith('log err wrong device tree: '), errors
        assert f'names PHY ID 0x2000a231, the chip has 0x{chip}:' in errors[0], errors
        assert seen(run(old, chip, '', 'pa', *props), 'write'), 'without 0059 the driver writes to it'


def expected(chip, faults):
    """How the attach ends by the rule, from what the six reads give: 'right', 'refused' or 'unknown'."""
    ids = Counter({'r': chip, 'b': 'another'}.get(fault) for fault in faults)
    del ids[None]
    if DP83867 in ids:
        return 'right'
    return 'refused' if ids and max(ids.values()) >= 2 else 'unknown'


def six_reads(new, old):
    as_before = {props: step(acts(run(old, DP83867, '', 'pa', *untrained(props))), 'attach') for props in (CAP, SK)}
    ends = Counter()
    for chip, reads in product((DP83867, RTL8211F), product('rxb', repeat=6)):
        faults, props = ''.join(reads), CAP if reads.count('x') % 2 else SK
        if chip == DP83867 and 'r' in faults[:3]:
            continue                          # known at probe: the cases above
        t = run(new, chip, faults, 'pa', *props)
        end, result = expected(chip, faults), seen(step(t, 'attach'), 'result')
        ends[chip, end] += 1
        assert not seen(step(t, 'probe'), 'write', 'sleep'), (chip, faults)
        if end == 'refused':
            assert not seen(t, 'write', 'sleep') and result[0].startswith('result -19'), (chip, faults)
        else:
            assert result == ['result 0 phy_id 2000a231'] and seen(t, 'write'), (chip, faults)
        if chip == DP83867 and end != 'refused':
            assert step(acts(t), 'attach') == as_before[props], faults
    assert all(ends[chip, end] for chip in (DP83867, RTL8211F) for end in ('refused', 'unknown')), ends
    assert ends[DP83867, 'right'] and not ends[RTL8211F, 'right'], ends


def two_words_and_noise(new, old):
    """What the six reads above do not mix: several wrong IDs at once, and one word right, the other a bit late."""
    for chip, faults, end in ((RTL8211F, 'lerxxr', 'result -19 phy_id 001cc916'),
                              (RTL8211F, 'brrxxx', 'result -19 phy_id 001cc916'),
                              ('20004463', 'rxxxxr', 'result 0 phy_id 2000a231'),
                              ('4001a231', 'rxxxxr', 'result 0 phy_id 2000a231')):
        t = run(new, chip, faults, 'pa', *CAP)
        assert seen(t, 'result')[1] == end, (chip, faults, seen(t, 'result'))
        assert not seen(step(t, 'probe'), 'write', 'sleep'), (chip, faults)
        refused, errors = '-19' in end, [line for line in t if 'wrong device tree' in line]
        assert bool(seen(t, 'write')) != refused, (chip, faults, seen(t, 'write'))
        assert [f'the chip has 0x{chip}:' in line for line in errors] == [True] * refused, (chip, faults, errors)


def refused_then_right(new, old):
    t = run(new, DP83867, 'bbbbbb', 'paao', *CAP)
    assert seen(t, 'result') == ['result 0 phy_id 2000a231', 'result -19 phy_id 01410cc2', 'result 0 phy_id 2000a231']
    assert t[-1] == 'link 1'


def no_answer_at_probe(new, old):
    for faults, props in product(('xxx', 'EEE', 'hhh', 'xbb', 'bbx', 'bxb', 'bbe', 'bbb', 'lex', 'lll'), (CAP, SK)):
        t = run(new, DP83867, faults, 'pa', *props)
        assert not seen(step(t, 'probe'), 'write', 'sleep'), faults
        assert seen(t, 'result') == ['result 0 phy_id 2000a231'] * 2, faults
        assert [line.startswith(WARNING) for line in seen(t, 'log') if 'PHY ID' in line] == [True], faults
        # without training at probe, the attach is the one of a tree that does not ask for it
        assert step(acts(t), 'attach') == step(acts(run(old, DP83867, '', 'pa', *untrained(props))), 'attach'), faults


def no_id_at_all(new, old):
    for faults, props in product((*(f * 6 for f in 'xEhlLed'), 'lexhEb'), (CAP, SK)):
        t = run(new, DP83867, faults, 'pa', *props)
        assert not seen(step(t, 'probe'), 'write', 'sleep'), faults
        assert step(acts(t), 'attach') == step(acts(run(old, DP83867, '', 'pa', *untrained(props))), 'attach'), faults


def silent_as_before(new, old):
    steps = 'Spa' + 'o' * 45
    for props in (CAP, (*CAP, 'wakes'), SK):
        # 0059 trains no silent chip at probe
        a, b = run(new, DP83867, '', steps, *props), run(old, DP83867, '', steps, *untrained(props))
        assert not seen(step(a, 'probe'), 'write'), props
        assert step(acts(a), 'attach') == step(acts(b), 'attach') and seen(step(a, 'attach'), 'write'), props
        for n in range(45):
            assert step(acts(a), 'poll', n) == step(acts(b), 'poll', n), (props, n)
        # the wedge's own lines are the same too
        assert [m for m in seen(a, 'log') if 'MDIO' in m] == [m for m in seen(b, 'log') if 'MDIO' in m], props
        if 'wakes' in props:
            assert 'reset-line 1' in step(a, 'poll', 2) and a[-1] == 'link 1', 'reset at the third poll, then up'


def silent_later_as_before(new, old):
    steps = 'paoo' + 'S' + 'o' * 45
    a, b = (run(exe, DP83867, '', steps, *CAP, 'wakes') for exe in (new, old))
    assert acts(a) == acts(b) and seen(a, 'log') == seen(b, 'log') and a[-1] == 'link 1'
    assert len(seen(a, 'id-read')) == len(seen(b, 'id-read')) + 2, 'the ID is not read again'


def other_chip_after_reset(new, old):
    t = run(new, RTL8211F, '', 'Spa' + 'o' * 10, *CAP, 'wakes')
    polls = t[t.index('step poll'):]
    assert 'reset-line 1' in polls and not seen(polls, 'write'), 'the reset wakes it: never set up'
    assert 'link 1' not in polls


def deferred_probe(new, old):
    a, b = (run(exe, DP83867, '', 'pp', *CAP, 'defer') for exe in (new, old))
    assert acts(a) == acts(b) and seen(a, 'result') == ['result -517 phy_id 2000a231'] * 2


CASES = {
    right_chip: 'a DP83867, on the cap and the SK: the same writes, sleeps, resets and results, one ID read more',
    other_revision: 'another revision of the DP83867 is a DP83867',
    bad_reads_then_right: 'one or two bad reads, then the right ID: the same as no bad read',
    other_chip: 'another chip: no write at probe, at two opens or after them; its ID in phy_id, one error line',
    six_reads: 'any six reads: one right ID opens the port, another one twice refuses it, else as without 0059',
    two_words_and_noise: 'the RTL8211F named among other wrong IDs, and one ID word a bit late is no other chip',
    refused_then_right: 'a DP83867 refused by bad reads opens at the next right one, its ID back in phy_id',
    no_answer_at_probe: 'no right ID at probe: no write there, asked again at the attach',
    no_id_at_all: 'no answers, errors, half answers, or its own ID a bit late or early: attached as without 0059',
    silent_as_before: 'a silent DP83867: attached, reset and set up as without 0059, write for write',
    silent_later_as_before: 'a DP83867 silent later: the same, and its ID is not read again',
    other_chip_after_reset: 'another chip, silent until the reset: never set up, the link held down',
    deferred_probe: 'a probe that waits for a GPIO: as without 0059',
}

# ---- 0059 changes these functions, and adds the check, only
f_new, f_old = functions(with_0059), functions(without_0059)
assert set(f_new) - set(f_old) == set(NEW) and not set(f_old) - set(f_new)
assert {n for n in f_old if f_new[n] != f_old[n]} == set(CHANGED)
assert '.soft_reset\t= dp83867_soft_reset,' in with_0059 and '.soft_reset\t= dp83867_phy_reset,' in without_0059
attach = functions(phy_device)['phy_attach_direct']
assert re.search(r'phy_init_hw\(phydev\);\n\tif \(err\)\n\t\tgoto error;', attach) and \
    re.search(r'\nerror:\n.*\n\tphy_detach\(phydev\);', attach), 'phylib: a failed phy_init_hw detaches'
assert 'phy_suspend(phydev);' in functions(phy_device)['phy_detach']
print('PASS 0059 adds', ', '.join(NEW), 'and changes', ', '.join(CHANGED), 'only')

old_exe = build('old', without_0059, '-DWITHOUT_0059')
new_exe = build('new', with_0059)
for case, what in CASES.items():
    case(new_exe, old_exe)
    print('PASS', what)

HANDS_OFF = '\tif (dp83867->hands_off)\n\t\treturn 0;\n\n'
MUTANTS = {
    'no check at probe': ('\tdp83867_check_id(phydev);\n\tdp83867->hands_off = !dp83867->id_right;\n', '', other_chip),
    'one read': ('DP83867_ID_READS\t3', 'DP83867_ID_READS\t1', bad_reads_then_right),
    'four reads': ('DP83867_ID_READS\t3', 'DP83867_ID_READS\t4', other_chip),
    'the check sleeps': ('\t\tid = dp83867_read_id(phydev);\n', '\t\tmsleep(50);\n\t\tid = dp83867_read_id(phydev);\n',
                         right_chip),
    'the high word is not looked at': ('(u32)high << 16 | low', '0x20000000 | low', other_chip),
    'one other ID refuses': ('\tfor (i = 0; i < ARRAY_SIZE(dp83867->stray_ids)', '\tdp83867->foreign_id = id;\n'
                             '\tfor (i = 0; i < ARRAY_SIZE(dp83867->stray_ids)', six_reads),
    'only the last other ID kept': ('dp83867->strays++ % ARRAY_SIZE(dp83867->stray_ids)', '0', six_reads),
    'only the first two other IDs compared': ('dp83867->stray_ids[i] == id', 'dp83867->stray_ids[i] == id && i < 2',
                                              two_words_and_noise),
    'no repeat found after three other IDs': ('dp83867->stray_ids[i] == id', 'dp83867->stray_ids[i] == id && '
                                              'dp83867->strays < 3', two_words_and_noise),
    'the first other ID reported': ('dp83867->foreign_id = id;', 'dp83867->foreign_id = dp83867->stray_ids[0];',
                                    two_words_and_noise),
    'a slip counts if both words have it': ('\treturn got == want || dp83867_bit_slip',
                                            '\tif (got == want)\n\t\treturn false;\n\treturn dp83867_bit_slip',
                                            two_words_and_noise),
    'a slip counts if the high word has it': ('\treturn (dp83867_id_word_slipped(id >> 16, want >> 16, true)',
                                              '\treturn (id >> 16 != want >> 16 && '
                                              'dp83867_id_word_slipped(id >> 16, want >> 16, true)',
                                              two_words_and_noise),
    'the probe forgotten at the attach': ('\tif (!dp83867->id_right) {\n', '\tif (!dp83867->id_right) {\n'
                                          '\t\tdp83867->strays = dp83867->foreign_id = 0;\n'
                                          '\t\tmemset(dp83867->stray_ids, 0, sizeof(dp83867->stray_ids));\n',
                                          six_reads),
    'a refusal at probe is final': ('\tif (!dp83867->id_right) {\n\t\tdp83867_check_id(phydev);\n',
                                    '\tif (!dp83867->id_right) {\n\t\tif (!dp83867->foreign_id)\n'
                                    '\t\t\tdp83867_check_id(phydev);\n', no_answer_at_probe),
    'half an answer counts': (' || high == 0xffff || low == 0xffff', '', no_id_at_all),
    'a bus error counts': ('high < 0 || low < 0 || ', '', no_id_at_all),
    'a shifted copy of its ID counts': (' && !dp83867_id_slipped(phydev, id)', '', no_id_at_all),
    'a slip counts if a 1 was shifted in early': ('late ? BIT(0) : BIT(15)', 'late ? BIT(0) : 0', no_id_at_all),
    'a slip counts if a 0 was shifted in late': ('late ? BIT(0) : BIT(15)', 'late ? 0 : BIT(15)', no_id_at_all),
    'the two IDs swapped in the error line': ('phydev->drv->phy_id, dp83867->foreign_id);',
                                              'dp83867->foreign_id, phydev->drv->phy_id);', other_chip),
    'no INT pin after a probe without an ID': ('\tif (!ret)\n\t\tret = dp83867_int_poll_probe(phydev);\n',
                                               '\tif (!ret && !dp83867->hands_off)\n'
                                               '\t\tret = dp83867_int_poll_probe(phydev);\n', no_answer_at_probe),
    'the revision counts': ('phy_id_compare(id, phydev->drv->phy_id, phydev->drv->phy_id_mask)',
                            '(id == phydev->drv->phy_id)', other_revision),
    'phy_id not stored': ('\tphydev->phy_id = dp83867->foreign_id;\n', '', other_chip),
    'phy_id left at the bad ID': ('\t\t\t\tphydev->phy_id = id;\n', '\t\t\t\t;\n', refused_then_right),
    'the driver lets go': ('\tdp83867->hands_off = !dp83867->id_right;\n\tif (dp83867->hands_off)\n',
                           '\tdp83867->hands_off = !dp83867->id_right;\n\tif (dp83867->foreign_id)\n'
                           '\t\treturn -ENODEV;\n\tif (dp83867->hands_off)\n', other_chip),
    'training without an ID': ('!ret && !dp83867->hands_off &&', '!ret &&', no_answer_at_probe),
    'the SK not trained at probe': ('!ret && !dp83867->hands_off &&',
                                    '!ret && !dp83867->hands_off && !dp83867->int_output &&', right_chip),
    'not asked again at the attach': ('\t\tdp83867_check_id(phydev);\n\t\t/* Neither', '\t\t/* Neither',
                                      no_answer_at_probe),
    'a silent chip refused': ('!dp83867->id_right && dp83867->foreign_id;', '!dp83867->id_right;', silent_as_before),
    'the attach goes on': ('\t\t\treturn dp83867_refuse(phydev);\n', '\t\t\tdp83867_refuse(phydev);\n', other_chip),
    'the suspend writes': (HANDS_OFF + '\t/* Disable PHY', '\t/* Disable PHY', other_chip),
    'the interrupt set-up writes': (HANDS_OFF + '\tif (phydev->interrupts', '\tif (phydev->interrupts', other_chip),
    'the Wake-on-LAN question writes': ('if (dp83867->hands_off || dp83867_int_output_polled',
                                        'if (dp83867_int_output_polled', other_chip),
    'asked at every attach': ('\tif (!dp83867->id_right) {\n', '\tif (1) {\n', right_chip),
}
unclear = [name for name, (text, _, _) in MUTANTS.items() if with_0059.count(text) != 1]
assert not unclear, unclear
for name, (text, instead, case) in MUTANTS.items():
    exe = build('mutant-' + name.replace(' ', '-'), with_0059.replace(text, instead), '-w')
    try:
        case(exe, old_exe)
    except AssertionError:
        continue
    sys.exit(f'FAIL mutant "{name}" passes: {CASES[case]}')
print(f'PASS each of the {len(MUTANTS)} mutants of the check fails its case')
