#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Tests of check_image_files.py, and that the build and the defconfigs run it."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools/check_image_files.py'
POSTS = (ROOT / 'br2-external/board/bb-pocketbeagle2/post-build.sh', ROOT / 'br2-external/board/myir-am62x/post-build.sh')
DEFCONFIGS = sorted((ROOT / 'br2-external/configs').glob('*_defconfig'))


def run(*args):
    """Run the tool; return (exit status, output)."""
    done = subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


def make_tree(root, names):
    """Make each name under root: a folder when it ends with '/', else an empty file."""
    for name in names:
        path = root / name
        if name.endswith('/'):
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('')


class TreeTests(unittest.TestCase):
    def check(self, names):
        with tempfile.TemporaryDirectory() as tmp:
            make_tree(Path(tmp), names)
            return run('tree', tmp)

    def test_a_board_tree_passes(self):
        rc, out = self.check(['usr/sbin/milan-telemetryd', 'etc/init.d/S98telemetry', 'etc/avb/telemetry.nft'])
        self.assertEqual(rc, 0, out)
        self.assertIn('image files: OK', out)

    def test_each_forbidden_name_fails_in_any_case_and_place(self):
        for name in ('usr/share/grafana/', 'usr/bin/Prometheus', 'etc/nginx/nginx.conf', 'opt/grafana-12.3.tar.gz'):
            with self.subTest(name=name):
                rc, out = self.check(['usr/sbin/ok', name])
                self.assertEqual(rc, 1, out)
                self.assertIn('names', out)

    def test_a_folder_and_its_files_are_each_a_finding(self):
        rc, out = self.check(['etc/nginx/nginx.conf'])
        self.assertEqual(rc, 1)
        self.assertIn('etc/nginx: names nginx', out)
        self.assertIn('etc/nginx/nginx.conf: names nginx', out)

    def test_a_missing_tree_is_a_usage_error(self):
        rc, _ = run('tree', ROOT / 'no-such-folder')
        self.assertEqual(rc, 2)


class ConfigTests(unittest.TestCase):
    def check(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            defconfig = Path(tmp) / 'x_defconfig'
            defconfig.write_text(text)
            return run('config', defconfig)

    def test_a_forbidden_package_set_fails(self):
        for line in ('BR2_PACKAGE_NGINX=y', 'BR2_PACKAGE_PROMETHEUS_NODE_EXPORTER=y', 'BR2_PACKAGE_GRAFANA="x"'):
            with self.subTest(line=line):
                rc, out = self.check(f'BR2_PACKAGE_BUSYBOX=y\n{line}\n')
                self.assertEqual(rc, 1, out)

    def test_unset_and_other_options_pass(self):
        rc, out = self.check('# BR2_PACKAGE_NGINX is not set\nBR2_PACKAGE_NGINX=n\nBR2_TARGET_GENERIC_HOSTNAME="nginx"\n')
        self.assertEqual(rc, 0, out)

    def test_the_tree_defconfigs_pass(self):
        rc, out = run('config', *DEFCONFIGS)
        self.assertEqual(rc, 0, out)


class WiringTests(unittest.TestCase):
    def test_the_board_build_stops_on_grafana_in_its_tree(self):
        # the fixture of test_runtime_cleanup.py: what post-build.sh edits must be there
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'target'
            make_tree(target, ['usr/sbin/bridge-provision.sh', 'etc/init.d/S00hostname', 'etc/init.d/S02provision',
                               'etc/fstab', 'etc/hosts', 'etc/ssh/sshd_config'])
            env = dict(os.environ, KL_MODDIR='none')
            clean = subprocess.run(['sh', str(POSTS[0]), str(target)], env=env, capture_output=True, text=True)
            self.assertEqual(clean.returncode, 0, clean.stderr)
            make_tree(target, ['usr/share/grafana/conf/defaults.ini'])
            dirty = subprocess.run(['sh', str(POSTS[0]), str(target)], env=env, capture_output=True, text=True)
            self.assertNotEqual(dirty.returncode, 0)
            self.assertIn('usr/share/grafana: names grafana', dirty.stdout)

    def test_each_post_build_runs_the_tree_check_and_stops_on_a_finding(self):
        for post in POSTS:
            with self.subTest(post=post.parent.name):
                text = post.read_text()
                self.assertIn('tools/check_image_files.py" tree "$TARGET_DIR"', text)
                self.assertIn('\nset -e\n', text)


if __name__ == '__main__':
    unittest.main()
