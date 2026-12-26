#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Tests of tools/dt-schema.sh: only pinned files, one fetch per cache, no half-filled entry.

Each test has pins of its own, which name stand-in wheels in a folder: pip runs for real, but no test
reaches the network.
usage: python3 tools/test_dt_schema.py      (tools/local-ci.sh runs it)
"""

import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'tools/dt-schema.sh'
CHECK = ROOT / 'validation/pb2-tsn/test-dt-schema.py'
VERSION = '9.9'


def wheel(folder, name, version, files):
    """A wheel pip accepts; returns its pin."""
    path = folder / f'{name}-{version}-py3-none-any.whl'
    info = f'{name}-{version}.dist-info'
    files = {**files, f'{info}/METADATA': f'Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n',
             f'{info}/WHEEL': 'Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n'}
    with zipfile.ZipFile(path, 'w') as out:
        for file, text in files.items():
            out.writestr(file, text)
        out.writestr(f'{info}/RECORD', ''.join(f'{file},,\n' for file in [*files, f'{info}/RECORD']))
    return f'{name}=={version} \\\n    --hash=sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}\n'


class DtSchemaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.wheels, self.pins, self.cache = self.tmp / 'wheels', self.tmp / 'pins', self.tmp / 'cache'
        self.wheels.mkdir()
        self.pins.mkdir()
        self.pin()

    def pin(self, says=VERSION, damage=''):
        """Pins of a dtschema whose dt-validate says a version; damage changes its pinned hash."""
        tool = wheel(self.wheels, 'dtschema', VERSION, {
            'dtschema/__init__.py': f'version = "{says}"\n',
            f'dtschema-{VERSION}.data/scripts/dt-validate': '#!python\nimport dtschema\nprint(dtschema.version)\n'})
        local = f'--no-index\n--find-links {self.wheels}\n'
        if damage:
            tool = tool.replace('sha256:' + tool.split('sha256:')[1][:4], f'sha256:{damage}')
        (self.pins / 'requirements.txt').write_text(local + tool)
        (self.pins / 'build-requirements.txt').write_text(local + wheel(self.wheels, 'buildtool', '1', {'buildtool.py': ''}))

    def command(self, **env):
        keep = {key: value for key, value in os.environ.items() if not key.startswith(('KL_', 'PIP_', 'PYTHON'))}
        return {'args': ['sh', str(HELPER)], 'text': True, 'stdout': subprocess.PIPE, 'stderr': subprocess.PIPE,
                'env': {**keep, 'KL_DTSCHEMA_PINS': str(self.pins), 'KL_DTSCHEMA_CACHE': str(self.cache), **env}}

    def run_helper(self, **env):
        return subprocess.run(**self.command(**env))

    def entries(self):
        return sorted(path.name for path in self.cache.glob('dtschema-*'))

    def refused(self, run, text):
        self.assertEqual((run.returncode, run.stdout), (1, ''), run.stderr)
        self.assertIn(text, run.stderr)
        self.assertEqual(self.entries(), [], 'a refused fetch left an entry')
        self.assertEqual(list(self.cache.glob('.tmp/fetch.*')), [], 'a refused fetch left its work folder')

    def test_fetched_once(self):
        first = self.run_helper()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn('fetching dtschema 9.9', first.stderr)
        self.assertTrue((Path(first.stdout.strip()) / 'bin/dt-validate').is_file())
        shutil.rmtree(self.wheels)
        second = self.run_helper(KL_DTSCHEMA_FETCH='0')
        self.assertEqual((second.returncode, second.stdout, second.stderr), (0, first.stdout, ''))

    def test_wrong_hash(self):
        self.pin(damage='0000')
        self.refused(self.run_helper(), 'cannot fetch or build dtschema')

    def test_no_hash(self):
        pins = self.pins / 'requirements.txt'
        pins.write_text(''.join(line for line in pins.read_text().replace(' \\\n', ' \n').splitlines(True) if '--hash' not in line))
        self.refused(self.run_helper(), 'cannot fetch or build dtschema')

    def test_another_version_inside(self):
        self.pin(says='1.0')
        self.refused(self.run_helper(), 'is no dtschema 9.9')

    def test_no_fetch(self):
        self.refused(self.run_helper(KL_DTSCHEMA_FETCH='0'), 'KL_DTSCHEMA_FETCH=0 forbids')

    def test_host_lacks_something(self):
        """The message names what to install, not only that the fetch failed."""
        stand_in, python = self.tmp / 'bin/python3', shutil.which('python3')
        stand_in.parent.mkdir()
        for asked, text in (('*version_info*3,?12*', 'need Python 3.12 or later'), ('*Python.h*', 'install python3-dev'),
                            ('*-m?pip*', 'install python3-pip')):
            with self.subTest(text):
                stand_in.write_text(f'#!/bin/sh\ncase "$*" in {asked}) exit 1 ;; esac\nexec {python} "$@"\n')
                stand_in.chmod(0o755)
                self.refused(self.run_helper(PATH=f'{stand_in.parent}:{os.environ["PATH"]}'), text)

    def test_new_pins_new_entry(self):
        first = self.run_helper().stdout
        with open(self.pins / 'requirements.txt', 'a', encoding='utf-8') as pins:
            pins.write('# another set\n')
        second = self.run_helper()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotEqual(first, second.stdout)

    def test_broken_entry_replaced(self):
        entry = Path(self.run_helper().stdout.strip())
        (entry / 'bin/dt-validate').unlink()
        again = self.run_helper()
        self.assertEqual((again.returncode, again.stdout.strip()), (0, str(entry)), again.stderr)
        self.assertTrue((entry / 'bin/dt-validate').is_file())

    def test_callers_python_ignored(self):
        """Neither the caller's modules nor its pip settings reach the tool."""
        other = self.tmp / 'other/dtschema'
        other.mkdir(parents=True)
        (other / '__init__.py').write_text('version = "1.0"\n')
        (self.tmp / 'pip.conf').write_text('[global]\nrequire-virtualenv = true\n')
        for setting in ({'PYTHONPATH': str(other.parent)}, {'PIP_CONFIG_FILE': str(self.tmp / 'pip.conf')},
                        {'PIP_REQUIRE_VIRTUALENV': 'true'}):
            with self.subTest(setting):
                run = self.run_helper(KL_DTSCHEMA_CACHE=str(self.tmp / f'cache-{"".join(setting)}'), **setting)
                self.assertEqual(run.returncode, 0, run.stderr)

    def test_two_at_once(self):
        both = [subprocess.Popen(**self.command()) for _ in range(2)]
        said = [run.communicate(timeout=120) for run in both]
        self.assertEqual([run.returncode for run in both], [0, 0], said)
        self.assertEqual(said[0][0], said[1][0])
        self.assertEqual(len(self.entries()), 1)

    def test_check_fails_without_it(self):
        """The tree check fails, never skips, without the checker."""
        bindings = self.tmp / 'kernel/Documentation/devicetree/bindings/net'
        bindings.mkdir(parents=True)
        (bindings / 'ethernet-phy.yaml').touch()
        run = subprocess.run(['python3', str(CHECK), str(self.tmp / 'kernel'), str(self.tmp / 'work')],
                             **{key: value for key, value in self.command(KL_DTSCHEMA_FETCH='0').items() if key != 'args'})
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('KL_DTSCHEMA_FETCH=0 forbids', run.stderr)


if __name__ == '__main__':
    unittest.main()
