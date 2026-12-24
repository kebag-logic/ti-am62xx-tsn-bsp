#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Tests of check_host_python.py: the tree's defconfigs, and each rule on scripts of its own."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import check_host_python as chp  # noqa: E402

DEFCONFIGS = sorted((ROOT / 'br2-external/configs').glob('*_defconfig'))
PB2 = ROOT / 'br2-external/configs/bb_pocketbeagle2_avb_defconfig'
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

    def test_make_rootfs_checks_the_configuration_buildroot_resolved(self):
        # the defconfig's text is not what the build takes: a pin bump's new "depends on" shows only in .config
        recipe = (ROOT / 'Makefile').read_text().split('\nrootfs:\n', 1)[1].split('\n\n', 1)[0]
        self.assertIn('\tpython3 tools/check_host_python.py $(BR_OUT)/.config\n', recipe + '\n')


class ConfigTest(unittest.TestCase):
    """A configuration read as Kconfig reads it. The mutations of the PB2 defconfig are the round-1 review's:
    with each, the release build fails at its last hook while a reading of the text passed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def mutant(self, text):
        path = self.dir / PB2.name
        path.write_text(text)
        return chp.check(path)

    def test_a_later_unset_of_the_parent_wins(self):
        findings = self.mutant(PB2.read_text() + '# BR2_PACKAGE_HOST_PYTHON3 is not set\n')
        self.assertTrue(any('BR2_PACKAGE_HOST_PYTHON3 is set 2 times' in f for f in findings), findings)
        self.assertTrue(any('imports bz2' in f for f in findings) and any('imports lzma' in f for f in findings))

    def test_a_later_unset_of_xz_wins(self):
        findings = self.mutant(PB2.read_text() + '# BR2_PACKAGE_HOST_PYTHON3_XZ is not set\n')
        self.assertTrue(any('imports lzma' in f for f in findings), findings)
        self.assertFalse(any('imports bz2' in f for f in findings), findings)

    def test_a_quoted_y_is_no_y(self):
        text = PB2.read_text()
        self.assertIn('\nBR2_PACKAGE_HOST_PYTHON3_BZIP2=y\n', text)
        quoted = text.replace('\nBR2_PACKAGE_HOST_PYTHON3_BZIP2=y\n', '\nBR2_PACKAGE_HOST_PYTHON3_BZIP2="y"\n')
        findings = self.mutant(quoted)
        self.assertTrue(any('BR2_PACKAGE_HOST_PYTHON3_BZIP2="y": a bool is y or n' in f for f in findings), findings)
        self.assertTrue(any('imports bz2' in f for f in findings), findings)

    def test_the_last_line_wins_and_is_not_set_is_n(self):
        path = self.dir / 'x_defconfig'
        path.write_text('BR2_A=y\n# BR2_A is not set\n# BR2_B is not set\nBR2_B=y\nBR2_C="a b"\n')
        self.assertEqual(chp.config_values(path), {'BR2_A': 'n', 'BR2_B': 'y', 'BR2_C': '"a b"'})
        self.assertEqual(chp.unquoted('"a b"'), 'a b')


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

    def test_only_the_body_of_the_try_is_optional(self):
        # the handler, the else and the finally run whatever the import did; a function the try defines runs later
        for text in ('try:\n    import json\nexcept ImportError:\n    import bz2\n',
                     'try:\n    pass\nexcept ImportError:\n    pass\nelse:\n    import bz2\n',
                     'try:\n    pass\nexcept ImportError:\n    pass\nfinally:\n    import bz2\n',
                     'try:\n    def f():\n        import bz2\nexcept ImportError:\n    pass\n'):
            with self.subTest(text):
                self.assertEqual(self.failed(self.script(text), {}), {'bz2': '_bz2'})
        # a try that takes no ImportError, in the body of one that does
        nested = ('try:\n    try:\n        import bz2\n    except KeyError:\n        pass\n'
                  'except ImportError:\n    pass\n')
        self.assertEqual(self.failed(self.script(nested), {}), {})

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

    def test_no_configuration_is_a_usage_error(self):
        self.assertEqual(chp.main([]), 2)


class HookTest(unittest.TestCase):
    """The scripts a configuration's hooks run, in a tree of its own."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.external = self.root / 'br2-external'
        for name, value in (('ROOT', self.root), ('EXTERNAL', self.external)):
            patch = mock.patch.object(chp, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.file('br2-external/external.mk', '')
        self.file('tools/x.py', 'import bz2\n')

    def file(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def found(self, option, hook):
        values = {option: f'"$(BR2_EXTERNAL_KL_AM62X_PATH)/{hook}"'}
        return [str(p.relative_to(self.root)) for p in chp.scripts_run(values)]

    def test_each_hook_list_is_read(self):
        # Buildroot runs the post-image and fakeroot lists with its host Python first in PATH too
        self.file('br2-external/board/hook.sh', 'python3 "$BSP/tools/x.py"\n')
        for option in chp.HOOKS:
            with self.subTest(option):
                self.assertEqual(self.found(option, 'board/hook.sh'), ['tools/x.py'])

    def test_a_hook_that_is_a_python_script_is_checked(self):
        self.file('br2-external/board/hook.py', 'import lzma\n')
        self.assertEqual(self.found('BR2_ROOTFS_POST_BUILD_SCRIPT', 'board/hook.py'), ['br2-external/board/hook.py'])

    def test_a_shell_script_a_hook_runs_is_followed(self):
        self.file('tools/inner.sh', 'python3 "$BSP/tools/x.py" go\n')
        self.file('br2-external/board/hook.sh', 'out=$(sh "$BSP/tools/inner.sh" a)\nsh "$HERE/more.sh"\n')
        self.file('br2-external/board/more.sh', 'true\n')
        self.assertEqual(self.found('BR2_ROOTFS_POST_BUILD_SCRIPT', 'board/hook.sh'), ['tools/x.py'])

    def test_a_line_that_only_names_a_python_file_runs_none(self):
        self.file('br2-external/board/hook.sh', "find \"$TARGET_DIR/usr\" \\( -name '*-gdb.py' -o -name '*.a' \\) -exec rm {} +\n")
        self.assertEqual(self.found('BR2_ROOTFS_POST_BUILD_SCRIPT', 'board/hook.sh'), [])

    def test_python_run_any_other_way_is_a_finding(self):
        # each passed with 0 findings in round 1: the check did not see the script, so it checked nothing
        for line in ('python3 "$BR2_EXTERNAL_KL_AM62X_PATH/../tools/x.py"',
                     'python3 "$(dirname "$0")/../../tools/x.py"',
                     '"$HOST_DIR/bin/python3" "$BSP/tools/x.py"',
                     'exec "$BSP/tools/x.py" tree',
                     'out=$(env PYTHONPATH=x python3.12 -c pass)'):
            with self.subTest(line):
                self.file('br2-external/board/hook.sh', f'# a comment naming python3 is fine\n{line}\n')
                with self.assertRaises(chp.Finding) as caught:
                    self.found('BR2_ROOTFS_POST_BUILD_SCRIPT', 'board/hook.sh')
                self.assertIn('board/hook.sh:2: runs Python in a way this check cannot follow', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
