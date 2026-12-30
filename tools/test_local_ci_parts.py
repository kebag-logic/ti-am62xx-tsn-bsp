#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Every check of tools/local-ci.sh belongs to exactly one part, and CI runs every part.

CI runs each part as a job of its own (docs/developer/ci.md#the-parts-of-make-check). A check in no part
would never run there, and nothing would say so. So this test runs a copy of the script, whole and part by
part, with stand-ins that only write down the commands they get, and compares the two lists.

The copy runs in an empty folder. A check started by its own path is not recorded, but it is not found there
either: the shell says so on stderr, which counts as a fault, and the check does not run for real.

Each make-check job runs this test itself: a part missing from the workflow is reported by the parts left.
"""
import os
import re
import subprocess
import tempfile
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / 'tools/local-ci.sh').read_text()
# no check: it fetches the milan-fpga tree unless that is there, so each part that needs the tree starts with it
SETUP = 'sh milan-linux/tools/fetch-milan-fpga.sh --with-submodules'
# the parts that only the signed local CI runs, each with a workflow of its own: NAME.yml
LOCAL_ONLY = ['timing']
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


def run(text, *args):
    """The exit code of a script with this text, the commands it ran in order, and what it said on stderr."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / 'bin').mkdir()
        for name in STOOD_IN:
            (tmp / 'bin' / name).write_text(RECORDER)
            (tmp / 'bin' / name).chmod(0o755)
        script = tmp / 'tree/tools/local-ci.sh'
        script.parent.mkdir(parents=True)
        script.write_text(text)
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


def parts_of(text):
    return re.search(r"^PARTS='([a-z ]+)'$", text, re.M).group(1).split()


def not_recorded(text):
    """The parts' lines that do not start with a stood-in program: an if, a loop, a script started by its path."""
    lines = []
    for body in re.findall(r'^part_\w+\(\) \{\n(.*?)^\}', text, re.M | re.S):
        for line in body.replace('\\\n', ' ').splitlines():
            command = re.sub(r'^\s*(\w+=\S* )*(as_root )?', '', line)
            own = command.startswith(('mkdir ', '"$CI_OUTPUT_DIR/'))
            if command and not command.startswith('#') and not own and command.split()[0] not in STOOD_IN:
                lines.append(line.strip())
    return lines


def faults(text):
    """What is wrong with the script's parts: an empty list when each check is in exactly one."""
    parts = parts_of(text)
    found = [f'not started by one of {STOOD_IN}: {line}' for line in not_recorded(text)]
    # any other function would be a part that nobody listed, whatever its name
    defined = re.findall(r'^\s*([^\s()#]+)\s*\(\s*\)', text, re.M)
    if defined != ['as_root'] + [f'part_{part}' for part in parts]:
        found.append(f'parts listed {parts}, functions defined {defined}')
    code, whole, said = run(text)
    if code != 0 or said:
        found.append(f'the whole script exits {code}: {said}')
    apart = []
    for part in parts:
        code, commands, said = run(text, '--part', part)
        if code != 0 or said or not commands:
            found.append(f'part {part} exits {code} after {len(commands)} checks: {said}')
        apart += commands
    found += [f'more than once: {c}' for c, n in Counter(apart).items() if n > 1 and c != SETUP]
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
        self.assertEqual([names.split(', ') + LOCAL_ONLY for names in listed], [parts_of(SCRIPT)])
        # in this order in the one job: a part missing from the list is then reported by each part left
        self.assertRegex(workflow, r'(?s)run: python3 tools/test_local_ci_parts\.py\n'
                                   r'.*run: make check-\$\{\{ matrix\.part \}\} ')

    def test_a_local_part_has_its_own_workflow(self):
        for part in LOCAL_ONLY:
            workflow = (ROOT / f'.github/workflows/{part}.yml').read_text()
            self.assertRegex(workflow, r'(?m)^  pull_request:$')
            self.assertRegex(workflow, r'(?m)^    runs-on: \[self-hosted, kl-local-ci-only\]$')
            self.assertRegex(workflow, rf'(?m)^        run: make check-{part}$')

    def test_make_has_a_target_for_every_part(self):
        listed = re.findall(r'^CHECK_PARTS := (.+)$', (ROOT / 'Makefile').read_text(), re.M)
        self.assertEqual([names.split() for names in listed], [parts_of(SCRIPT)])


class Planted(unittest.TestCase):
    """The same comparison on damaged copies of the script: each fault must be named."""

    def damaged(self, *changes):
        text = SCRIPT
        for old, new in changes:
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        return ' '.join(faults(text))

    @staticmethod
    def into(part, line):
        return f'\npart_{part}() {{\n', f'\npart_{part}() {{\n    {line}\n'

    def test_a_check_outside_the_parts(self):
        self.assertIn('more than once: python3 stray.py',
                      self.damaged(('\nset -eu\n', '\nset -eu\npython3 stray.py\n')))

    def test_a_check_in_two_parts(self):
        gate = 'python3 tools/version.py check'
        self.assertIn(f'more than once: {gate}', self.damaged(self.into(parts_of(SCRIPT)[1], f'{gate} --base "$BASE"')))

    def test_a_part_that_is_not_listed(self):
        last = parts_of(SCRIPT)[-1]
        self.assertIn('functions defined', self.damaged((f' {last}\'\n', '\'\n')))

    def test_a_function_that_is_no_part(self):
        loop = '\nfor part in $run; do\n'
        for name in ('part_usb()', 'part_usb2()', 'part_usb_audio()', 'part_usb ()', 'usb_checks()'):
            with self.subTest(name):
                self.assertIn('functions defined', self.damaged(
                    (loop, f'\n{name} {{\n    python3 new.py\n}}\n{loop}')))

    def test_a_check_started_by_its_path(self):
        path = 'validation/new/test-new.sh'
        missing = f' {path}: '    # how each shell's own message names what it cannot start
        first, second = parts_of(SCRIPT)[:2]
        self.assertIn(f'not started by one of {STOOD_IN}: {path}',
                      self.damaged(self.into(first, path), self.into(second, path)))
        for line in (f'if true; then {path}; fi', f'python3 a.py && {path}', f'python3 a.py; {path} || true'):
            with self.subTest(line):
                self.assertIn(missing, self.damaged(self.into(first, line)))
        loop = '\nfor part in $run; do\n'
        for line in (path, f'if [ "$run" = "$PARTS" ]; then {path}; fi', f'{path} || true'):
            with self.subTest(outside=line):
                self.assertIn(missing, self.damaged((loop, f'\n{line}{loop}')))


if __name__ == '__main__':
    unittest.main()
