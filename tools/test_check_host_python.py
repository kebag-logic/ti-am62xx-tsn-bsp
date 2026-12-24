#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Tests of check_host_python.py: the tree's defconfigs, and each rule on scripts of its own."""

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import check_host_python as chp  # noqa: E402

DEFCONFIGS = sorted((ROOT / 'br2-external/configs').glob('*_defconfig'))
WITH_BOTH = {chp.PARENT: 'y', 'BR2_PACKAGE_HOST_PYTHON3_BZIP2': 'y', 'BR2_PACKAGE_HOST_PYTHON3_XZ': 'y'}


class TreeTest(unittest.TestCase):
    def test_every_defconfig_passes(self):
        # 4.1.0's release build stopped at its last post-build hook: import bz2, under a host Python without _bz2
        for defconfig in DEFCONFIGS:
            with self.subTest(defconfig.name):
                self.assertEqual(chp.check(defconfig), [])

    def test_the_release_build_runs_the_hook_scripts_it_checks(self):
        values = chp.config_values(ROOT / 'br2-external/configs/bb_pocketbeagle2_avb_defconfig')
        found = {str(script.relative_to(ROOT)) for script in chp.scripts_run(values)}
        self.assertLessEqual({'tools/check_image_files.py', 'tools/version.py',
                              'br2-external/board/common/libtool-no-build-rpath.py'}, found)

    def test_local_ci_runs_it(self):
        steps = (ROOT / 'tools/local-ci.sh').read_text().splitlines()
        self.assertIn('python3 tools/test_check_host_python.py', steps)
        self.assertIn('python3 tools/check_host_python.py br2-external/configs/*_defconfig', steps)


class ImportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def script(self, text, name='hook.py'):
        path = self.dir / name
        path.write_text(text)
        return path

    def failed(self, script, values):
        return chp.failed_imports(chp.absent_from(values), chp.imports_of(script))

    def test_a_module_the_host_python_lacks_fails(self):
        script = self.script('import bz2\nimport lzma\nimport zlib\n')
        self.assertEqual(self.failed(script, {}), {'bz2': '_bz2', 'lzma': '_lzma'})
        self.assertEqual(self.failed(script, WITH_BOTH), {})

    def test_an_option_without_host_python3_is_dropped(self):
        # olddefconfig drops BR2_PACKAGE_HOST_PYTHON3_BZIP2 when BR2_PACKAGE_HOST_PYTHON3 is unset
        script = self.script('import bz2\n')
        self.assertEqual(self.failed(script, {'BR2_PACKAGE_HOST_PYTHON3_BZIP2': 'y'}), {'bz2': '_bz2'})

    def test_imports_in_functions_count_and_optional_ones_do_not(self):
        script = self.script('def f():\n    import lzma\ntry:\n    import bz2\nexcept ImportError:\n    bz2 = None\n')
        self.assertEqual(self.failed(script, {}), {'lzma': '_lzma'})

    def test_the_trees_own_modules_are_followed(self):
        self.script('import lzma\n', 'helper.py')
        script = self.script('import helper\nfrom helper import x\n')
        self.assertEqual(self.failed(script, WITH_BOTH), {})
        self.assertEqual(self.failed(script, {}), {'lzma': '_lzma'})

    def test_a_module_host_python_never_has_fails_whatever_the_options(self):
        script = self.script('import sqlite3\n')
        self.assertEqual(self.failed(script, WITH_BOTH), {'sqlite3': '_sqlite3'})
        self.assertIn('_sqlite3 is never in it', chp.why('_sqlite3'))

    def test_a_module_loaded_before_the_check_stops_it(self):
        # Python 3.12's importlib.abc loads zipfile, and so _bz2: once in sys.modules it is never looked for again,
        # and bz2 passed in CI where it fails in Buildroot
        with self.assertRaises(chp.Finding) as caught:
            chp.failed_imports(['json'], ['bz2'])
        self.assertIn('loaded before the check could take them away: json', str(caught.exception))

    def test_a_stdlib_module_with_its_own_fallback_passes(self):
        # zipfile and hashlib take bz2, lzma and _hashlib if they are there
        self.assertEqual(self.failed(self.script('import zipfile\nimport hashlib\n'), {}), {})


class RunsTest(unittest.TestCase):
    def test_the_runs_of_a_hook_and_of_external_mk(self):
        text = ('python3 "$BSP/tools/version.py" stamp\n'
                'exec python3 "$BSP/tools/check_image_files.py" tree "$1"\n'
                '\tpython3 $(BR2_EXTERNAL_KL_AM62X_PATH)/board/common/libtool-no-build-rpath.py $(@D)\n')
        self.assertEqual(chp.RUNS.findall(text), [('$BSP', 'tools/version.py'), ('$BSP', 'tools/check_image_files.py'),
                                                  ('$(BR2_EXTERNAL_KL_AM62X_PATH)',
                                                   'board/common/libtool-no-build-rpath.py')])

    def test_a_hook_path_with_another_variable_is_a_finding(self):
        with self.assertRaises(chp.Finding):
            chp.expand('$(HOME)/post-build.sh')

    def test_no_defconfig_is_a_usage_error(self):
        self.assertEqual(chp.main([]), 2)


if __name__ == '__main__':
    unittest.main()
