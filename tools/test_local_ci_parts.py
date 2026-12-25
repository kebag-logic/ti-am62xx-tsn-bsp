#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Every check of tools/local-ci.sh belongs to exactly one part, and CI runs every part.

CI runs each part as a job of its own (docs/developer/ci.md#the-parts-of-make-check). A check in no part
would never run there, and nothing would say so. So this test runs the script itself, whole and part by
part, with stand-ins that only write down the commands they get, and compares the two lists.
"""
import os
import re
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools/local-ci.sh'
# the programs that run checks; the script's own mkdir, mktemp and dirname stay real
STOOD_IN = ('python3', 'sh', 'bash', 'cc', 'make', 'sudo', 'unshare')
# Writes its name and arguments as one line. As cc, it also leaves such a program where -o says,
# because the script runs what it has built.
RECORDER = '''#!/bin/sh
echo "${0##*/} $*" >> "$RECORD"
[ "${0##*/}" = cc ] || exit 0
while [ "$1" != -o ]; do shift; done
cp "$0" "$2"
'''


def run(script, *args):
    """The script's exit code, the commands it ran in order, and what it said on stderr."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / 'bin').mkdir()
        for name in STOOD_IN:
            (tmp / 'bin' / name).write_text(RECORDER)
            (tmp / 'bin' / name).chmod(0o755)
        header = tmp / 'kernel/drivers/usb/gadget/u_ms_os_20.h'
        header.parent.mkdir(parents=True)
        header.touch()
        record = tmp / 'record'
        record.touch()
        env = dict(os.environ, PATH=f'{tmp}/bin:{os.environ["PATH"]}', RECORD=str(record),
                   PATCHED_KERNEL=str(tmp / 'kernel'), FLEXPTP_TREE='/flexptp', BR_SRC='/buildroot',
                   CI_OUTPUT_DIR=str(tmp / 'out'))
        done = subprocess.run(['/bin/sh', str(script), *args], env=env, capture_output=True, text=True)
        return done.returncode, record.read_text().replace(str(tmp), 'TMP').splitlines(), done.stderr


def parts_of(script):
    return re.search(r"^PARTS='([a-z ]+)'$", script.read_text(), re.M).group(1).split()


def faults(script):
    """What is wrong with the script's parts: an empty list when each check is in exactly one."""
    found = []
    text = script.read_text()
    parts = parts_of(script)
    defined = re.findall(r'^part_([a-z]+)\(\)', text, re.M)
    if defined != parts:
        found.append(f'parts listed {parts}, parts defined {defined}')
    code, whole, said = run(script)
    if code != 0:
        found.append(f'the whole script exits {code}: {said}')
    apart = []
    for part in parts:
        code, commands, said = run(script, '--part', part)
        if code != 0 or not commands:
            found.append(f'part {part} exits {code} after {len(commands)} checks: {said}')
        apart += commands
    found += [f'more than once: {c}' for c, n in Counter(apart).items() if n > 1]
    found += [f'in the whole only: {c}' for c in Counter(whole) - Counter(apart)]
    found += [f'in a part only: {c}' for c in Counter(apart) - Counter(whole)]
    return found


class Parts(unittest.TestCase):
    def test_each_check_in_exactly_one_part(self):
        self.assertEqual(faults(SCRIPT), [])

    def test_an_unknown_part_runs_nothing(self):
        code, commands, said = run(SCRIPT, '--part', 'nonesuch')
        self.assertEqual((code, commands), (2, []))
        self.assertIn('nonesuch', said)

    def test_the_base_reaches_the_version_gate(self):
        first = parts_of(SCRIPT)[0]
        for args in (['origin/some'], ['--part', first, 'origin/some']):
            self.assertIn('python3 tools/version.py check --base origin/some', run(SCRIPT, *args)[1])

    def test_ci_runs_every_part(self):
        workflow = (ROOT / '.github/workflows/checks.yml').read_text()
        listed = re.findall(r'^ +part: \[([a-z, ]+)\]$', workflow, re.M)
        self.assertEqual([names.split(', ') for names in listed], [parts_of(SCRIPT)])
        self.assertIn('run: make check-${{ matrix.part }} ', workflow)

    def test_make_has_a_target_for_every_part(self):
        listed = re.findall(r'^CHECK_PARTS := (.+)$', (ROOT / 'Makefile').read_text(), re.M)
        self.assertEqual([names.split() for names in listed], [parts_of(SCRIPT)])


class Planted(unittest.TestCase):
    """The same comparison on damaged copies of the script: each fault must be named."""

    def damaged(self, old, new):
        text = SCRIPT.read_text()
        self.assertEqual(text.count(old), 1, old)
        # the script changes to its parent folder's parent, so the copy sits in a tools/ of its own
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        copy = Path(folder.name) / 'tools/local-ci.sh'
        copy.parent.mkdir()
        copy.write_text(text.replace(old, new))
        return ' '.join(faults(copy))

    def test_a_check_outside_the_parts(self):
        self.assertIn('more than once: python3 stray.py', self.damaged('\nset -eu\n', '\nset -eu\npython3 stray.py\n'))

    def test_a_check_in_two_parts(self):
        parts = parts_of(SCRIPT)
        gate = 'python3 tools/version.py check'
        self.assertIn(f'more than once: {gate}', self.damaged(f'part_{parts[1]}() {{\n', f'part_{parts[1]}() {{\n'
                                                              f'    {gate} --base "$BASE"\n'))

    def test_a_part_that_is_not_listed(self):
        last = parts_of(SCRIPT)[-1]
        self.assertIn('parts defined', self.damaged(f' {last}\'\n', '\'\n'))


if __name__ == '__main__':
    unittest.main()
