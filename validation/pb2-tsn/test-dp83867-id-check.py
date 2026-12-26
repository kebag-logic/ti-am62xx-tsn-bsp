#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The DP83867 driver writes nothing to a chip that is not a DP83867, and nothing else changes for one that is.

Usage: test-dp83867-id-check.py <patched linux tree> WORKDIR

The device tree names the PHY's ID, so phylib binds the driver without asking the chip. ethcap-patches/0059 reads the
chip's ID first. The driver's functions and phylib's phy_init_hw and phy_suspend are taken from the tree and run
against a model of the chip (dp83867-id-check-harness.c), with 0059 and without it.

- A DP83867: every register write, the reset line and each result are the same with and without 0059, for the cap
  (reset line, training at probe) and the SK (INT/PWDN an output). 0059 adds one read of the ID at probe, none later.
- One or two bad reads, then a right one: the same as no bad read.
- Another chip: three reads, then no write at probe, at the attach phylib refuses, or in the clean-up after it. The
  chip's ID is in phy_id, one error line names both IDs, and the driver stays bound.
- No answer at probe, or reads that do not agree: no write at probe, asked again at the attach.
- A DP83867 silent at the attach too is attached, reset and set up as without 0059 (0053), write for write.
- Each mutant of the check fails its case.

Fixtures are retained in WORKDIR.
"""
from pathlib import Path
import os
import re
import subprocess
import sys

kernel = Path(sys.argv[1]).resolve()
work = Path(sys.argv[2]).resolve()
work.mkdir(parents=True, exist_ok=True)
here = Path(__file__).resolve().parent
patch, = (here.parents[1] / 'res/tdm8-pb2/ethcap-patches').glob('0059-*.patch')
DRIVER = 'drivers/net/phy/dp83867.c'
DP83867, RTL8211F = '2000a231', '001cc916'
CAP, SK = ('reset', 'train'), ('int-output',)
NEW = ('dp83867_read_id', 'dp83867_check_id', 'dp83867_soft_reset')
CHANGED = ('dp83867_config_intr', 'dp83867_suspend', 'dp83867_probe')

with_0059 = (kernel / DRIVER).read_text()
bare = work / 'without-0059'
(bare / DRIVER).parent.mkdir(parents=True, exist_ok=True)
(bare / DRIVER).write_text(with_0059)
subprocess.run(['patch', '-s', '-R', '-p1', '-d', str(bare), '-i', str(patch)], check=True)
without_0059 = (bare / DRIVER).read_text()
phy_device = (kernel / 'drivers/net/phy/phy_device.c').read_text()


def functions(text):
    """name: text, for each function defined at the left margin"""
    found = re.finditer(r'^(?:static )?(?:int|void|bool|u32)\s+(\w+)\([^;{]*\)\n\{\n.*?^\}\n', text, re.M | re.S)
    return {m[1]: m[0] for m in found}


def extracted(driver):
    f = functions(driver)
    phylib = functions(phy_device)
    struct = re.search(r'^struct dp83867_private \{\n.*?^\};\n', driver, re.M | re.S)[0]
    mirroring = re.search(r'^enum \{\n\tDP83867_PORT_MIRROING_KEEP,.*?^\};\n', driver, re.M | re.S)[0]
    wanted = ['dp83867_ack_interrupt', 'dp83867_config_intr', 'dp83867_suspend', 'dp83867_bit_slip',
              'dp83867_id_answers', 'dp83867_mdio_check', 'dp83867_wedge_setup', 'dp83867_mdio_wedge',
              'dp83867_phy_reset', 'dp83867_boot_train', *[n for n in NEW if n in f], 'dp83867_probe']
    defines = re.findall(r'^#define (?:MII_)?DP83867_\w+[ \t]+(?:.*\\\n)*.*\n', driver, re.M)
    return '\n'.join([*defines, mirroring, struct, *[f[n] for n in wanted],
                      *['static ' + phylib[n] for n in ('phy_init_hw', 'phy_suspend')]])


def build(name, driver, *flags):
    d = work / name
    d.mkdir(exist_ok=True)
    (d / 'extracted.inc').write_text(extracted(driver))
    exe = d / 'harness'
    subprocess.run([os.environ.get('HOSTCC', 'cc'), '-std=gnu11', '-Wall', '-Wno-unused-function', '-Werror', *flags,
                    '-I', str(d), '-o', str(exe), str(here / 'dp83867-id-check-harness.c')], check=True)
    return exe


def run(exe, chip, faults, steps, *board):
    out = subprocess.run([str(exe), chip, faults, steps, *board], text=True, capture_output=True, check=True)
    return out.stdout.splitlines()


def seen(trace, *kinds):
    return [line for line in trace if line.split()[0] in kinds]


def acts(trace):
    """All but the ID reads and the log: what reaches the chip, and each step's result."""
    return [line for line in trace if line.split()[0] not in ('id-read', 'log')]


def step(trace, name, n=0):
    """The n-th step of that name, its events only."""
    starts = [i for i, line in enumerate(trace) if line == f'step {name}']
    end = next((i for i in range(starts[n] + 1, len(trace)) if trace[i].startswith('step ')), len(trace))
    return trace[starts[n] + 1:end]


WRITES = ('write', 'write-mmd')
BOOT = 'paooaoo'     # probe, open, two polls, a second open, two polls


def right_chip(new, old):
    for board in (CAP, SK):
        a, b = (run(exe, DP83867, '', BOOT, *board) for exe in (new, old))
        assert acts(a) == acts(b), board
        assert seen(a, 'log') == seen(b, 'log'), board
        assert len(seen(a, 'id-read')) == len(seen(b, 'id-read')) + 2, 'one read of the ID, at probe'
        assert len(seen(step(a, 'probe'), 'id-read')) == 2
    assert 'log info started copper autonegotiation at probe' in run(new, DP83867, '', 'p', *CAP)


def other_revision(new, old):
    a, b = (run(exe, '2000a233', '', BOOT, *CAP) for exe in (new, old))
    assert acts(a) == acts(b) and 'result 0 phy_id 2000a231' in a


def bad_reads_then_right(new, old):
    for faults in ('x', 'l', 'e', 'h', 'E', 'xl', 'll', 'xx', 'EE'):
        a, b = run(new, DP83867, faults, BOOT, *CAP), run(old, DP83867, '', BOOT, *CAP)
        assert acts(a) == acts(b), faults
        assert len(seen(step(a, 'probe'), 'id-read')) == 2 * (len(faults) + 1), faults


def other_chip(new, old):
    for board in (CAP, SK):
        t = run(new, RTL8211F, '', 'paa', *board)
        assert not seen(t, *WRITES), seen(t, *WRITES)
        assert len(seen(t, 'id-read')) == 6, 'three reads, none at the opens'
        assert seen(t, 'result') == ['result 0 phy_id 001cc916'] + ['result -19 phy_id 001cc916'] * 2
        errors = seen(t, 'log')
        assert len(errors) == 1 and errors[0].startswith('log err wrong device tree: ')
        assert '0x2000a231' in errors[0] and '0x001cc916' in errors[0], errors
        assert seen(run(old, RTL8211F, '', 'pa', *board), *WRITES), 'without 0059 the driver writes to it'


def no_answer_at_probe(new, old):
    for faults in ('xxx', 'EEE', 'hhh', 'xll', 'lex'):
        t = run(new, DP83867, faults, 'pa', *CAP)
        assert not seen(step(t, 'probe'), *WRITES), faults
        assert seen(t, 'result') == ['result 0 phy_id 2000a231'] * 2, faults
        assert any(line.startswith('log warn no PHY ID in 3 reads') for line in t), faults
        # without training at probe, the attach is the one of a tree that does not ask for it
        assert step(acts(t), 'attach') == step(acts(run(old, DP83867, '', 'pa', 'reset')), 'attach'), faults
    t = run(new, RTL8211F, 'xxx', 'pa', *CAP)
    assert not seen(t, *WRITES) and seen(t, 'result')[1] == 'result -19 phy_id 001cc916', t


def silent_as_before(new, old):
    steps = 'Spa' + 'o' * 45
    for board in (('reset',), ('reset', 'wakes'), SK):
        a, b = (run(exe, DP83867, '', steps, *board) for exe in (new, old))
        assert step(acts(a), 'attach') == step(acts(b), 'attach') and seen(step(a, 'attach'), *WRITES), board
        for n in range(45):
            assert step(acts(a), 'poll', n) == step(acts(b), 'poll', n), (board, n)
        # the wedge's own lines are the same too
        assert [m for m in seen(a, 'log') if 'MDIO' in m] == [m for m in seen(b, 'log') if 'MDIO' in m], board
        if 'wakes' in board:
            assert 'reset-line 1' in step(a, 'poll', 2) and a[-1] == 'link 1', 'reset at the third poll, then up'


def silent_later_as_before(new, old):
    steps = 'paoo' + 'S' + 'o' * 45
    a, b = (run(exe, DP83867, '', steps, *CAP, 'wakes') for exe in (new, old))
    assert acts(a) == acts(b) and seen(a, 'log') == seen(b, 'log') and a[-1] == 'link 1'
    assert len(seen(a, 'id-read')) == len(seen(b, 'id-read')) + 2, 'the ID is not read again'


def other_chip_after_reset(new, old):
    t = run(new, RTL8211F, '', 'Spa' + 'o' * 10, 'reset', 'wakes')
    polls = t[t.index('step poll'):]
    assert 'reset-line 1' in polls and not seen(polls, *WRITES), 'the reset wakes it: never set up'
    assert 'link 1' not in polls


def deferred_probe(new, old):
    a, b = (run(exe, DP83867, '', 'pp', *CAP, 'defer') for exe in (new, old))
    assert acts(a) == acts(b) and seen(a, 'result') == ['result -517 phy_id 2000a231'] * 2


CASES = {
    right_chip: 'a DP83867: the same writes, resets and results as without 0059, one ID read more',
    other_revision: 'another revision of the DP83867 is a DP83867',
    bad_reads_then_right: 'one or two bad reads, then the right ID: the same as no bad read',
    other_chip: 'an RTL8211F: no write at probe, at two opens or after them; its ID in phy_id, one error line',
    no_answer_at_probe: 'no answer, or no two reads alike: no write at probe, asked again at the attach',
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

MUTANTS = {
    'no check at probe': ('\tdp83867_check_id(phydev);\n\tif (dp83867->id_known && dp', '\tif (dp83867->id_known && dp',
                          other_chip),
    'one read': ('DP83867_ID_READS\t3', 'DP83867_ID_READS\t1', bad_reads_then_right),
    'four reads': ('DP83867_ID_READS\t3', 'DP83867_ID_READS\t4', other_chip),
    'reads that do not agree count': ('\t\t\tagree = false;', '\t\t\t;', no_answer_at_probe),
    'half an answer counts': (' || high == 0xffff || low == 0xffff', '', no_answer_at_probe),
    'a bus error counts': ('high < 0 || low < 0 || ', '', no_answer_at_probe),
    'the revision counts': ('phydev->drv->phy_id_mask)', '0xffffffff)', other_revision),
    'phy_id not stored': ('\tphydev->phy_id = first;\n', '', other_chip),
    'the driver lets go': ('\tif (dp83867->id_known && dp83867->hands_off)\n\t\treturn 0;',
                           '\tif (dp83867->id_known && dp83867->hands_off)\n\t\treturn -ENODEV;', other_chip),
    'training without an ID': ('!ret && !dp83867->hands_off &&', '!ret &&', no_answer_at_probe),
    'not asked again at the attach': ('\t\tdp83867_check_id(phydev);\n\t\t/* Still', '\t\t/* Still', no_answer_at_probe),
    'a silent chip refused': ('\t\tif (!dp83867->id_known)\n\t\t\tdp83867->hands_off = false;\n', '', silent_as_before),
    'the attach goes on': ('\tif (dp83867->hands_off)\n\t\treturn -ENODEV;\n', '', other_chip),
    'the suspend writes': ('\tif (dp83867->hands_off)\n\t\treturn 0;\n\n\t/* Disable PHY', '\t/* Disable PHY', other_chip),
    'the interrupt set-up writes': ('\tif (dp83867->hands_off)\n\t\treturn 0;\n\n\tif (phydev->interrupts',
                                    '\tif (phydev->interrupts', other_chip),
    'asked at every attach': ('\tif (!dp83867->id_known) {\n\t\tdp83867_check', '\tif (1) {\n\t\tdp83867_check', right_chip),
}
for name, (text, instead, case) in MUTANTS.items():
    assert with_0059.count(text) == 1, (name, with_0059.count(text))
    exe = build('mutant-' + name.replace(' ', '-'), with_0059.replace(text, instead), '-Wno-error')
    try:
        case(exe, old_exe)
    except AssertionError:
        continue
    sys.exit(f'FAIL mutant "{name}" passes: {CASES[case]}')
print(f'PASS each of the {len(MUTANTS)} mutants of the check fails its case')
