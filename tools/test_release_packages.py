#!/usr/bin/env python3
"""Tests of release_packages.py: a stand-in BSP checkout and Buildroot output, one case per rule."""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
import io
import os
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
modules .kstage board/common/install-kernel-modules.sh
'''
OVERLAY = '$(BR2_EXTERNAL_KL_AM62X_PATH)/board/x/rootfs-overlay'
KIT = b'global:\n  scrape_interval: 5s\n'           # a host kit file's bytes
LISTED = {'busybox': ['bin/busybox', 'bin/sh'], 'skeleton-init-sysv': ['etc/inittab']}
INSTALLER = ROOT / 'br2-external/board/common/install-kernel-modules.sh'
# the PB2's stage, where make kernel puts the modules the installer copies
STAGE = subprocess.run(['sh', str(ROOT / 'tools/board-conf.sh'), 'pb2', 'STAGE_DIR'], capture_output=True, text=True,
                       check=True).stdout.strip()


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
        self.stage('.kstage', '7.1.0')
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
                      'etc/hostname': b'bosphorus\n', 'lib/modules/7.1.0/kernel/x.ko': b'ko',
                      'lib/modules/7.1.0/modules.order': b'kernel/x.ko\n'}
        self.links = {'bin/sh': 'busybox'}

    def stage(self, stage, release):
        """A kernel's modules as make kernel stages them: with build and source links into its tree."""
        moddir = self.bsp / stage / 'lib/modules' / release
        (moddir / 'kernel').mkdir(parents=True)
        (moddir / 'kernel/x.ko').write_bytes(b'ko')
        (moddir / 'modules.order').write_bytes(b'kernel/x.ko\n')
        for name in ('build', 'source'):
            (moddir / name).symlink_to('/nonexistent/linux')
        return moddir.parent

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
        # a made pattern too: "made lib/modules/*" gave every file below the folder to the module installer
        for line in ('allow nginx', 'forbid', 'made /etc/hostname post-build', 'made etc/hostname',
                     'made lib/modules/* installer', 'made usr/share/board/sk-am62b/etc/[a-z]* hook',
                     'modules /abs/stage installer', 'modules .kstage'):
            with self.subTest(line):
                self.policy.write_text(POLICY + line + '\n')
                self.refused('not a forbid, made, modules or host line')

    def test_a_module_the_staged_kernel_does_not_hold_is_refused(self):
        # nor its build and source links, which the installer removes
        for name, add in (('a module', lambda: self.files.update({'lib/modules/7.1.0/extra/y.ko': b'ko'})),
                          ('a link', lambda: self.links.update({'lib/modules/7.1.0/build': '/nonexistent/linux'}))):
            with self.subTest(name):
                add()
                self.refused('no package lists it, no overlay holds it, no made line names it')
                self.files.pop('lib/modules/7.1.0/extra/y.ko', None)
                self.links.pop('lib/modules/7.1.0/build', None)

    def test_no_staged_kernel_is_refused(self):
        for name in ('build', 'source'):
            (self.bsp / '.kstage/lib/modules/7.1.0' / name).unlink()
        (self.bsp / '.kstage/lib/modules/7.1.0/modules.order').unlink()
        self.refused('no staged kernel modules in .kstage/lib/modules: make kernel first')

    def test_a_name_with_a_trailing_space_is_another_name(self):
        # tar keeps "etc/hostname " beside etc/hostname: it is not the package's, the overlay's or the made one
        for name, data in (('bin/busybox ', b'\x7fELF'), ('etc/init.d/S95avb ', b'#!/bin/sh\n'),
                           ('etc/hostname ', b'x\n'), ('lib/modules/7.1.0/kernel/x.ko ', b'ko')):
            with self.subTest(name=name):
                self.files[name] = data
                self.refused(f'/{name}: no package lists it')
                del self.files[name]

    def test_a_merged_usr_image_holds_the_staged_modules_under_usr_lib(self):
        # the PB2 sets BR2_ROOTFS_MERGED_USR: lib is a link to usr/lib, and the installer writes through it.
        # The real installer, the real list; the tar as Buildroot packs the target folder.
        self.policy.write_text(release_packages.POLICY.read_text())
        moddir = self.stage(STAGE, '7.3.0-tdm8-pb2-rt')
        target = self.t / 'target'
        (target / 'usr/lib').mkdir(parents=True)
        (target / 'lib').symlink_to('usr/lib')
        env = dict(os.environ, KL_KERNEL_TREE=str(self.t / 'no-kernel'))
        subprocess.run(['sh', str(INSTALLER), str(target), str(moddir)], check=True, env=env, capture_output=True)
        self.listed({'skeleton-init-common': ['lib']})
        self.config('BR2_ROOTFS_MERGED_USR=y\n')
        with tarfile.open(self.out / 'images/rootfs.tar.gz', 'w:gz') as tar:
            tar.add(target, arcname='.')
        names = tarfile.open(self.out / 'images/rootfs.tar.gz').getnames()
        self.assertIn('./usr/lib/modules/7.3.0-tdm8-pb2-rt/kernel/x.ko', names)
        self.assertNotIn('./usr/lib/modules/7.3.0-tdm8-pb2-rt/build', names)
        release_packages.check(self.out, self.policy, self.bsp)
        # a stray module beside them is still no one's
        with tarfile.open(self.out / 'images/rootfs.tar.gz', 'w:gz') as tar:
            tar.add(target, arcname='.')
            info = tarfile.TarInfo('./usr/lib/modules/7.3.0-tdm8-pb2-rt/extra/y.ko')
            tar.addfile(info, io.BytesIO())
        with self.assertRaises(release_packages.Refused) as caught:
            release_packages.check(self.out, self.policy, self.bsp)
        self.assertIn('/usr/lib/modules/7.3.0-tdm8-pb2-rt/extra/y.ko: no package lists it', str(caught.exception))

    def test_only_the_sk_hooks_own_files_are_made_in_its_profile(self):
        # the real list: the four files the SK hook writes pass; another file or a link below the profile, which
        # the board detector would bind over the image's, is refused
        self.policy.write_text(release_packages.POLICY.read_text().replace(
            f'modules {STAGE}', 'modules .kstage'))
        board = 'usr/share/board/sk-am62b/'
        for name in ('etc/avb/avb.env', 'etc/avb/uac2-milan.env', 'etc/tdm8/tdm8.env', 'etc/inittab'):
            self.files[board + name] = b'x\n'
        self.check()
        for name, add in (('a file', lambda: self.files.update({board + 'etc/hostname': b'x\n'})),
                          ('a link', lambda: self.links.update({board + 'usr/sbin/x': '/usr/bin/perf'}))):
            with self.subTest(name):
                add()
                self.refused('no package lists it, no overlay holds it, no made line names it')
                self.files.pop(board + 'etc/hostname', None)
                self.links.pop(board + 'usr/sbin/x', None)

    def test_the_real_list(self):
        # it reads, names the dashboard stack and the tracers, and the release defconfig selects none of them
        policy = release_packages.read_policy()
        self.assertLessEqual({'grafana', 'prometheus', 'nginx', 'pb2-kernel-tools'}, policy.forbidden)
        self.assertEqual(policy.host, ['host'])
        # the stage the PB2's post-build hook gives the module installer
        self.assertEqual(policy.modules, [STAGE])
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
                self.assertIn(path, made)

    def test_make_release_runs_it_after_the_root_file_system(self):
        steps = (ROOT / 'tools/release.sh').read_text().splitlines()
        at = steps.index('python3 tools/release_packages.py "$BR_OUT"')
        self.assertTrue(steps[at - 1].startswith('make --no-print-directory rootfs '))
        self.assertTrue(steps[at + 1].startswith('python3 tools/release_guard.py tools '))


if __name__ == '__main__':
    unittest.main()
