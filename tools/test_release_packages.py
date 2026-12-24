#!/usr/bin/env python3
"""Tests of release_packages.py: a stand-in BSP checkout and Buildroot output, one case per rule."""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
import io
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import release_packages  # noqa: E402

GIT = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'init.defaultBranch=main']
POLICY = '''# a list of the real one's shape
forbid grafana
forbid pb2-kernel-tools
host host
made etc/hostname board/x/post-build.sh
made lib/modules/* board/common/install-kernel-modules.sh
'''
OVERLAY = '$(BR2_EXTERNAL_KL_AM62X_PATH)/board/x/rootfs-overlay'
KIT = b'global:\n  scrape_interval: 5s\n'           # a host kit file's bytes
LISTED = {'busybox': ['bin/busybox', 'bin/sh'], 'skeleton-init-sysv': ['etc/inittab']}


class PackageTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        self.bsp, self.out = self.t / 'bsp', self.t / 'out'
        overlay = self.bsp / 'br2-external/board/x/rootfs-overlay'
        (overlay / 'etc/init.d').mkdir(parents=True)
        (overlay / 'etc/init.d/S95avb').write_text('#!/bin/sh\n')
        (self.bsp / 'host/telemetry').mkdir(parents=True)
        (self.bsp / 'host/telemetry/prometheus.yml').write_bytes(KIT)
        (self.bsp / 'tools').mkdir()
        self.policy = self.bsp / 'tools/release-packages.txt'
        self.policy.write_text(POLICY)
        subprocess.run([*GIT, 'init', '-q', str(self.bsp)], check=True)
        subprocess.run([*GIT, '-C', str(self.bsp), 'add', '-A'], check=True)
        subprocess.run([*GIT, '-C', str(self.bsp), 'commit', '-qm', 'c'], check=True)
        (self.out / 'build').mkdir(parents=True)
        (self.out / 'images').mkdir()
        self.config(f'BR2_PACKAGE_BUSYBOX=y\n# BR2_PACKAGE_GRAFANA is not set\nBR2_ROOTFS_OVERLAY="{OVERLAY}"\n')
        self.listed(LISTED)
        self.files = {'bin/busybox': b'\x7fELF', 'etc/inittab': b'::sysinit\n', 'etc/init.d/S95avb': b'#!/bin/sh\n',
                      'etc/hostname': b'bosphorus\n', 'lib/modules/7.1.0/kernel/x.ko': b'ko'}
        self.links = {'bin/sh': 'busybox'}

    def config(self, text):
        (self.out / '.config').write_text(text)

    def listed(self, packages):
        lines = [f'{package},./{path}' for package, paths in packages.items() for path in paths]
        (self.out / 'build/packages-file-list.txt').write_text('\n'.join(lines) + '\n')

    def rootfs(self):
        """The tar the bundle and the cards take: every folder, file and link, and a device node."""
        with tarfile.open(self.out / 'images/rootfs.tar.gz', 'w:gz') as tar:
            for name in ('bin', 'etc', 'dev', 'data'):
                info = tarfile.TarInfo(f'./{name}')
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            node = tarfile.TarInfo('./dev/console')
            node.type = tarfile.CHRTYPE
            tar.addfile(node)
            for name, data in self.files.items():
                info = tarfile.TarInfo(f'./{name}')
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            for name, target in self.links.items():
                info = tarfile.TarInfo(f'./{name}')
                info.type, info.linkname = tarfile.SYMTYPE, target
                tar.addfile(info)

    def check(self):
        self.rootfs()
        release_packages.check(self.out, self.policy, self.bsp)

    def refused(self, *words):
        with self.assertRaises(release_packages.Refused) as caught:
            self.check()
        for word in words:
            self.assertIn(word, str(caught.exception))
        return str(caught.exception)

    def test_a_clean_root_file_system_passes(self):
        # a package's files and links, an overlay's, made ones; folders and device nodes are not files
        self.check()

    def test_a_forbidden_package_selected_is_refused(self):
        self.config(f'BR2_PACKAGE_BUSYBOX=y\nBR2_PACKAGE_PB2_KERNEL_TOOLS=y\nBR2_ROOTFS_OVERLAY="{OVERLAY}"\n')
        self.refused('BR2_PACKAGE_PB2_KERNEL_TOOLS is set: pb2-kernel-tools never ships')

    def test_a_file_of_a_forbidden_package_is_refused(self):
        # whatever the configuration says, a file the list gives to a forbidden package is refused
        self.listed({**LISTED, 'grafana': ['usr/bin/server']})
        self.files['usr/bin/server'] = b'\x7fELF'
        self.refused('/usr/bin/server: a file of grafana')

    def test_a_file_or_link_nothing_accounts_for_is_refused(self):
        for name, add in (('a file', lambda: self.files.update({'opt/kit/run': b'x'})),
                          ('a link', lambda: self.links.update({'usr/bin/run': '/opt/kit/run'}))):
            with self.subTest(name):
                add()
                out = self.refused('no package lists it, no overlay holds it, no made line names it')
                self.assertIn('/opt/kit/run' if name == 'a file' else '/usr/bin/run', out)
                self.files.pop('opt/kit/run', None)
                self.links.pop('usr/bin/run', None)

    def test_the_bytes_of_a_host_kit_file_are_refused_wherever_they_are(self):
        # even as an overlay's own file, under another name
        overlay = self.bsp / 'br2-external/board/x/rootfs-overlay/etc/avb'
        overlay.mkdir(parents=True)
        (overlay / 'scrape.yml').write_bytes(KIT)
        self.files['etc/avb/scrape.yml'] = KIT
        self.refused('/etc/avb/scrape.yml: the bytes of host/telemetry/prometheus.yml')

    def test_an_overlay_with_a_variable_this_check_cannot_expand_is_refused(self):
        self.config('BR2_PACKAGE_BUSYBOX=y\nBR2_ROOTFS_OVERLAY="$(HOME)/overlay"\n')
        self.refused('with a variable this check cannot expand')

    def test_a_list_line_of_another_shape_is_refused(self):
        for line in ('allow nginx', 'forbid', 'made /etc/hostname post-build', 'made etc/hostname'):
            with self.subTest(line):
                self.policy.write_text(POLICY + line + '\n')
                self.refused('not a forbid, made or host line')

    def test_the_real_list(self):
        # it reads, names the dashboard stack and the tracers, and the release defconfig selects none of them
        policy = release_packages.read_policy()
        self.assertLessEqual({'grafana', 'prometheus', 'nginx', 'pb2-kernel-tools'}, policy.forbidden)
        self.assertEqual(policy.host, ['host'])
        values = release_packages.config_values(ROOT / 'br2-external/configs/bb_pocketbeagle2_avb_defconfig')
        self.assertEqual(release_packages.selected_forbidden(values, policy.forbidden), [])
        self.assertTrue(release_packages.overlay_folders(values))

    def test_the_real_list_names_what_buildroot_writes_after_the_package_lists(self):
        # target-finalize and the finalize hooks of the packages the release selects (Buildroot 2026.08.x) write
        # these after each package's file list is taken: no package lists them, so the list must
        made = release_packages.read_policy().made
        for path in ('usr/lib/os-release', 'etc/os-release', 'etc/issue', 'etc/hostname', 'etc/shells',
                     'usr/lib/udev/hwdb.bin', 'usr/share/glib-2.0/schemas/gschemas.compiled'):
            with self.subTest(path):
                self.assertTrue(release_packages.made(path, release_packages.Policy(set(), made, [])))

    def test_make_release_runs_it_after_the_root_file_system(self):
        steps = (ROOT / 'tools/release.sh').read_text().splitlines()
        at = steps.index('python3 tools/release_packages.py "$BR_OUT"')
        self.assertTrue(steps[at - 1].startswith('make --no-print-directory rootfs '))
        self.assertTrue(steps[at + 1].startswith('python3 tools/release_guard.py tools '))


if __name__ == '__main__':
    unittest.main()
