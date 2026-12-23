#!/usr/bin/env python3
"""Each released board maps to one pinned kernel defconfig, and a release merges nothing else.

The PocketBeagle 2 and the SK name the same file; the MYIR, developer only, names none. The kernel folder holds that
file and developer.config alone. The real config() of build-tdm8-uac2-pb2.sh, run against a stand-in kernel tree,
merges the defconfig, and developer.config only for a developer build; a caller's KERNEL_DEFCONFIG does not reach
it. The SK script refuses a board file that names another kernel. No step of make release builds the MYIR. The
stage table of docs/build/uboot.md is the board files' (docs/build/config-map.md#kernel-configuration).

The kernel's own expansion is evidence of the change that made the one file, not a test here: it needs the release
container's compilers.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RELEASED = ('pb2', 'sk')
STAGES = ('tiboot3.bin', 'tispl.bin', 'u-boot.img')
BOARD_NAMES = {'PocketBeagle 2': 'pb2', 'SK-AM62B-P1': 'sk', 'MYIR MYD-YM62X': 'myir'}


def conf(board, key, root=ROOT):
    """KEY of boards/BOARD.conf, or None when the board sets none."""
    run = subprocess.run(['sh', str(root / 'tools/board-conf.sh'), board, key], capture_output=True, text=True)
    return run.stdout.strip() if run.returncode == 0 else None


def tracked(path):
    return subprocess.run(['git', '-C', str(ROOT), 'ls-files', '--', path], capture_output=True, text=True,
                          check=True).stdout.split()


def fragments(names, defconfigs):
    """The files of a kernel folder that are neither a board's defconfig nor the developer switch."""
    return sorted(set(names) - set(defconfigs) - {'developer.config'})


class BoardTests(unittest.TestCase):

    def test_both_released_boards_name_one_pinned_defconfig(self):
        named = {board: conf(board, 'KERNEL_DEFCONFIG') for board in RELEASED}
        self.assertEqual(len(set(named.values())), 1, named)
        path = named['pb2']
        self.assertRegex(path, r'^res/kernel/\w+_defconfig$')
        self.assertEqual(tracked(path), [path])

    def test_the_developer_board_names_none(self):
        self.assertIsNone(conf('myir', 'KERNEL_DEFCONFIG'))

    def test_the_kernel_folder_holds_no_fragment(self):
        defconfig = Path(conf('pb2', 'KERNEL_DEFCONFIG')).name
        names = [Path(p).name for p in tracked('res/kernel')]
        self.assertEqual(fragments(names, [defconfig]), [])
        # an injected fragment is named
        self.assertEqual(fragments(names + ['board-extra.config'], [defconfig]), ['board-extra.config'])


class MergeTests(unittest.TestCase):
    """config() itself, from build-tdm8-uac2-pb2.sh, with only the kernel's tools stood in."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ksrc = Path(self.tmp.name, 'linux')
        tool = self.ksrc / 'scripts/kconfig/merge_config.sh'
        tool.parent.mkdir(parents=True)
        tool.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > merge.args\n')
        tool.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def merged(self, developer, env=None):
        """The merge's arguments when config() runs; M, the checks and the command line are stood in."""
        body = re.search(r'^config\(\) \{\n.*?^\}\n', (ROOT / 'build-tdm8-uac2-pb2.sh').read_text(), re.M | re.S)
        script = '\n'.join([
            'set -e', '. "$HERE/scripts/lib/board-build.sh"', '. "$HERE/boards/pb2.conf"', body.group(0),
            'M() { :; }; cmdline_slot() { :; }; config_holds() { :; }', 'config_require() { :; }; config_refuse() { :; }',
            'config'])
        run = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                             env={'PATH': '/usr/bin:/bin', 'HERE': str(ROOT), 'KSRC': str(self.ksrc),
                                  'KL_DEVELOPER': str(developer), **(env or {})})
        self.assertEqual(run.returncode, 0, run.stderr)
        return (self.ksrc / 'merge.args').read_text().splitlines()

    def test_a_release_merges_the_defconfig_alone(self):
        defconfig = str(ROOT / conf('pb2', 'KERNEL_DEFCONFIG'))
        self.assertEqual(self.merged(0), ['-m', '-O', '.', '.config', defconfig])

    def test_a_developer_build_adds_the_switch_last(self):
        defconfig = str(ROOT / conf('pb2', 'KERNEL_DEFCONFIG'))
        self.assertEqual(self.merged(1), ['-m', '-O', '.', '.config', defconfig,
                                          str(ROOT / 'res/kernel/developer.config')])

    def test_a_callers_defconfig_does_not_reach_the_merge(self):
        defconfig = str(ROOT / conf('pb2', 'KERNEL_DEFCONFIG'))
        self.assertEqual(self.merged(0, {'KERNEL_DEFCONFIG': 'res/kernel/other_defconfig'})[-1], defconfig)

    def test_config_merges_its_parts_only(self):
        body = re.search(r'^config\(\) \{\n(.*?)^\}\n', (ROOT / 'build-tdm8-uac2-pb2.sh').read_text(),
                         re.M | re.S).group(1)
        self.assertIn('mapfile -t parts < <(kernel_config_parts "$KERNEL_DEFCONFIG")', body)
        self.assertEqual(re.findall(r'config_merge.*', body), ['config_merge "${parts[@]}"'])
        self.assertNotRegex(body, r'parts\+?=|merge_config|KCONFIG_|\.config"?\s*<')


class SkTests(unittest.TestCase):
    """The SK runs the PocketBeagle 2's kernel: its script refuses a board file that names another."""

    def run_config(self, sk_defconfig=None):
        with tempfile.TemporaryDirectory() as tmp:
            bsp = Path(tmp)
            for name in ('build-tdm8-uac2-sk.sh', 'tools/board-conf.sh', 'boards/pb2.conf', 'boards/sk.conf',
                         'res/build-date.sh', 'scripts/lib/board-build.sh'):
                (bsp / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / name, bsp / name)
            pb2 = bsp / 'build-tdm8-uac2-pb2.sh'
            pb2.write_text('#!/bin/sh\necho "$@" >> "$(dirname "$0")/pb2.calls"\n')
            pb2.chmod(0o755)
            if sk_defconfig:
                sk = bsp / 'boards/sk.conf'
                sk.write_text(re.sub(r'^KERNEL_DEFCONFIG=.*$', f'KERNEL_DEFCONFIG={sk_defconfig}',
                                     sk.read_text(), flags=re.M))
            run = subprocess.run(['bash', str(bsp / 'build-tdm8-uac2-sk.sh'), 'config'], capture_output=True,
                                 text=True, env={'PATH': '/usr/bin:/bin', 'HOME': tmp, 'SOURCE_DATE_EPOCH': '1'})
            calls = (bsp / 'pb2.calls').read_text() if (bsp / 'pb2.calls').exists() else ''
            return run, calls

    def test_the_one_kernel_is_configured(self):
        run, calls = self.run_config()
        self.assertEqual((run.returncode, calls), (0, 'config\n'), run.stderr)

    def test_another_kernel_is_refused(self):
        run, calls = self.run_config('res/kernel/sk_only_defconfig')
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('boards/sk.conf names res/kernel/sk_only_defconfig', run.stderr)
        self.assertEqual(calls, '')


class ReleaseTests(unittest.TestCase):

    def recipe(self, makefile, target, seen):
        """The prerequisites and recipe lines of TARGET and of every target it needs, once each."""
        if target in seen:
            return ''
        seen.add(target)
        match = re.search(rf'^{re.escape(target)}:([^\n]*)\n((?:\t[^\n]*\n)*)', makefile, re.M)
        if not match:
            return ''
        needs = match.group(1).split()
        return match.group(0) + ''.join(self.recipe(makefile, need, seen) for need in needs)

    def test_no_release_step_builds_the_developer_board(self):
        steps = re.findall(r'make --no-print-directory ([a-z-]+)', (ROOT / 'tools/release.sh').read_text())
        self.assertGreaterEqual(len(steps), 5)
        makefile, seen = (ROOT / 'Makefile').read_text(), set()
        text = ''.join(self.recipe(makefile, step, seen) for step in steps)
        self.assertTrue(text)
        self.assertNotRegex(text, r'myir|build-tdm8-uac2\.sh')


class StageTableTests(unittest.TestCase):
    """docs/build/uboot.md lists each board's stages; the board files and pin lists are what it says."""

    def rows(self):
        text = (ROOT / 'docs/build/uboot.md').read_text()
        section = text.split("## Each board's stages", 1)[1].split('\n## ', 1)[0]
        for line in section.splitlines():
            cells = [cell.strip() for cell in line.strip('|').split('|')]
            if len(cells) == 4 and cells[0] in BOARD_NAMES:
                yield BOARD_NAMES[cells[0]], cells[1].split('`')[1], cells[2], cells[3]

    def test_every_board_and_stage_once(self):
        rows = [(board, stage) for board, stage, _, _ in self.rows()]
        self.assertEqual(rows, [(b, s) for b in ('pb2', 'sk', 'myir') for s in (*STAGES, 'Image')])

    def test_the_configurations_are_the_board_files(self):
        for board, stage, configuration, _ in self.rows():
            key = {'tiboot3.bin': 'UBOOT_R5_CONFIG', 'Image': 'KERNEL_DEFCONFIG'}.get(stage, 'UBOOT_A53_CONFIG')
            value = conf(board, key)
            if value is None:
                self.assertEqual((board, stage), ('myir', 'Image'))
                continue
            self.assertIn(f'`{Path(value).name}`', configuration, (board, stage))

    def test_a_released_stage_is_pinned(self):
        for board, stage, _, pinned in self.rows():
            if stage == 'Image':
                continue
            if board not in RELEASED:
                self.assertEqual(pinned, 'none: developer only')
                continue
            pins = ROOT / f'res/sdcard/{board}-loaders.sha256'
            self.assertIn(f'(../../res/sdcard/{pins.name})', pinned)
            self.assertRegex(pins.read_text(), rf'(?m)^[0-9a-f]{{64}}  {re.escape(stage)}$')


if __name__ == '__main__':
    unittest.main()
