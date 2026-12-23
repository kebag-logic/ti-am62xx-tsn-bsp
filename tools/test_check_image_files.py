#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Tests of check_image_files.py, and that every stage of the build runs it: Buildroot's last post-build hook, the
PocketBeagle 2 slot before a bundle or a card, the cards made from a bundle, the other producers and the receipt."""
from pathlib import Path
import contextlib
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools/check_image_files.py'
HOOK = 'board/common/check-image-files.sh'
DEFCONFIGS = sorted((ROOT / 'br2-external/configs').glob('*_defconfig'))
sys.path.insert(0, str(ROOT / 'tools'))
import check_image_files  # noqa: E402

SPEC = importlib.util.spec_from_file_location('build_receipt', ROOT / 'tools/build-receipt.py')
build_receipt = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_receipt)

BIG = 300 * 1024        # over the 256 kB from which a file's content is searched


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


def tar_bytes(members, mode='w:gz'):
    """A tar archive in memory: {member name: bytes}, without folder entries."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode) as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def zip_bytes(members):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return out.getvalue()


def binary(signature=b''):
    """A file over 256 kB, the signature in its middle: a stand-in for a program's build."""
    return b'\x7fELF' + b'\0' * (BIG // 2) + signature + b'\0' * (BIG // 2)


class Folder(unittest.TestCase):
    """A temporary folder per test, and the tool run on it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def put(self, name, data):
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class TreeTests(Folder):
    def test_a_board_tree_passes(self):
        make_tree(self.tmp, ['usr/sbin/milan-telemetryd', 'etc/init.d/S98telemetry', 'etc/avb/telemetry.nft'])
        rc, out = run('tree', self.tmp)
        self.assertEqual(rc, 0, out)
        self.assertIn('image files: OK', out)

    def test_each_forbidden_name_fails_in_any_case_and_place(self):
        for name in ('usr/share/grafana/', 'usr/bin/Prometheus', 'etc/nginx/nginx.conf', 'opt/grafana-12.3.tar.gz'):
            with self.subTest(name=name):
                tree = self.tmp / name.split('/')[0] / 'case'
                make_tree(tree, ['usr/sbin/ok', name])
                rc, out = run('tree', tree)
                self.assertEqual(rc, 1, out)
                self.assertIn('names', out)

    def test_a_folder_and_its_files_are_each_a_finding(self):
        make_tree(self.tmp, ['etc/nginx/nginx.conf'])
        rc, out = run('tree', self.tmp)
        self.assertEqual(rc, 1)
        self.assertIn('etc/nginx: names nginx', out)
        self.assertIn('etc/nginx/nginx.conf: names nginx', out)

    def test_a_missing_tree_is_a_usage_error(self):
        rc, _ = run('tree', ROOT / 'no-such-folder')
        self.assertEqual(rc, 2)

    def test_a_renamed_build_is_found_by_its_content(self):
        for signature, word in check_image_files.SIGNATURES.items():
            with self.subTest(word=word):
                folder = self.tmp / word
                path = folder / 'usr/bin/gf'
                path.parent.mkdir(parents=True)
                path.write_bytes(binary(signature))
                rc, out = run('tree', folder)
                self.assertEqual(rc, 1, out)
                self.assertIn(f'usr/bin/gf: holds {signature.decode()}', out)

    def test_a_mention_of_prometheus_is_no_finding(self):
        # the exporter's own binary and text name the format it serves, never a module path or a banner
        self.put('usr/sbin/milan-telemetryd', binary(b'Prometheus text format 0.0.4; prometheus scrapes it'))
        rc, out = run('tree', self.tmp)
        self.assertEqual(rc, 0, out)

    def test_a_folder_it_cannot_list_fails_even_as_root(self):
        make_tree(self.tmp, ['usr/bin/ok', 'var/lock/x/'])
        real = os.scandir
        locked = str(self.tmp / 'var/lock/x')

        def scandir(path):
            if os.path.normpath(path) == locked:
                raise PermissionError(13, 'Permission denied', path)
            return real(path)

        scan = check_image_files.Scan()
        with mock.patch.object(check_image_files.os, 'scandir', scandir):
            scan.tree(str(self.tmp))
        self.assertEqual(scan.findings, ['var/lock/x: not checked: Permission denied'])
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(check_image_files.report(scan.findings, scan.unchecked, 'x'), 1)
        self.assertIn('image files: FAIL', printed.getvalue())

    @unittest.skipIf(os.geteuid() == 0, 'root reads a mode-000 folder')
    def test_a_mode_000_folder_fails(self):
        make_tree(self.tmp, ['usr/bin/nginx'])
        (self.tmp / 'usr/bin').chmod(0)
        try:
            rc, out = run('tree', self.tmp)
        finally:
            (self.tmp / 'usr/bin').chmod(0o755)
        self.assertEqual(rc, 1, out)
        self.assertIn('usr/bin: not checked', out)
        self.assertNotIn('image files: OK', out)


class ArchiveTests(Folder):
    PLANTED = {'usr/bin/grafana': b'x'}
    CLEAN = {'usr/sbin/milan-telemetryd': b'x', 'etc/init.d/S98telemetry': b'x'}

    def check(self, name, data):
        rc, out = run('tree', self.put(name, data).parent)
        return rc, out

    def test_a_clean_archive_passes(self):
        rc, out = self.check('opt/tools.tar.gz', tar_bytes(self.CLEAN))
        self.assertEqual(rc, 0, out)

    def test_an_archive_is_looked_into_whatever_its_name(self):
        for name, data in (('opt/tools.tar.gz', tar_bytes(self.PLANTED)), ('opt/payload', tar_bytes(self.PLANTED)),
                           ('opt/tools.tar', tar_bytes(self.PLANTED, 'w')),
                           ('opt/tools.tar.xz', tar_bytes(self.PLANTED, 'w:xz')),
                           ('opt/tools.tbz', tar_bytes(self.PLANTED, 'w:bz2')),
                           ('opt/tools.zip', zip_bytes(self.PLANTED)),
                           ('opt/outer.zip', zip_bytes({'inner.tar.gz': tar_bytes(self.PLANTED)}))):
            with self.subTest(name=name):
                rc, out = self.check(name, data)
                self.assertEqual(rc, 1, out)
                self.assertIn('usr/bin/grafana: names grafana', out)
                (self.tmp / name).unlink()

    def test_a_member_listed_without_its_folders_is_found_once(self):
        rc, out = self.check('opt/dash.tar.gz', tar_bytes({'usr/share/grafana/conf/defaults.ini': b'x',
                                                            'usr/share/grafana/conf/other.ini': b'x'}))
        self.assertEqual(rc, 1, out)
        self.assertEqual(out.count('names grafana'), 1, out)
        self.assertIn('dash.tar.gz!usr/share/grafana: names grafana', out)

    def test_a_renamed_build_inside_an_archive(self):
        rc, out = self.check('opt/tools.tar.gz', tar_bytes({'usr/bin/gf': binary(b'github.com/grafana/grafana')}))
        self.assertEqual(rc, 1, out)
        self.assertIn('usr/bin/gf: holds github.com/grafana/grafana', out)

    def test_a_compressed_file_that_is_no_archive_passes(self):
        import gzip
        rc, out = self.check('usr/share/man/man1/ls.1.gz', gzip.compress(b'.TH LS 1\n' * 100))
        self.assertEqual(rc, 0, out)

    def test_archives_nested_too_deep_are_not_checked(self):
        data = tar_bytes(self.CLEAN)
        for depth in range(check_image_files.MAX_DEPTH + 1):
            data = tar_bytes({f'level{depth}.tar.gz': data})
        rc, out = self.check('opt/deep.tar.gz', data)
        self.assertEqual(rc, 1, out)
        self.assertIn(f'not checked: archives nested deeper than {check_image_files.MAX_DEPTH}', out)

    def test_a_damaged_archive_is_not_checked(self):
        rc, out = self.check('opt/broken.zip', zip_bytes(self.CLEAN)[:60])
        self.assertEqual(rc, 1, out)
        self.assertIn('not checked: damaged archive', out)

    def test_an_archive_over_its_bounds_is_not_checked(self):
        with mock.patch.object(check_image_files, 'MAX_MEMBERS', 1):
            scan = check_image_files.Scan()
            path = self.put('opt/two.tar.gz', tar_bytes(self.CLEAN))
            scan.file(str(path), 'opt/two.tar.gz', path.stat().st_size)
        self.assertEqual(scan.unchecked, 1, scan.findings)
        self.assertIn('over 1 archive members', scan.findings[0])

    @unittest.skipIf(shutil.which('zstd') is None, 'no zstd program here')
    def test_a_zstd_tar(self):
        plain = self.put('t.tar', tar_bytes(self.PLANTED, 'w'))
        (self.tmp / 'opt').mkdir()
        subprocess.run(['zstd', '-q', str(plain), '-o', str(self.tmp / 'opt/tools.tar.zst')], check=True)
        plain.unlink()
        rc, out = run('tree', self.tmp / 'opt')
        self.assertEqual(rc, 1, out)
        self.assertIn('usr/bin/grafana: names grafana', out)

    def test_the_archive_mode(self):
        clean, dirty = self.put('clean.tar.gz', tar_bytes(self.CLEAN)), self.put('dirty.tar.gz', tar_bytes(self.PLANTED))
        self.assertEqual(run('archive', clean)[0], 0)
        rc, out = run('archive', clean, dirty)
        self.assertEqual(rc, 1, out)


# A stand-in unsquashfs: '-lc -d "" FILE' lists the bundle's files, '-cat FILE NAME' writes one of them. The bundle
# is a file starting with squashfs's magic, then a tar holding what the listing names.
UNSQUASHFS = '''#!/usr/bin/env python3
import io, sys, tarfile
args = sys.argv[1:]
data = open(args[-1] if args[0] == '-lc' else args[1], 'rb').read()[4:]
tar = tarfile.open(fileobj=io.BytesIO(data))
if args[0] == '-lc':
    print('\\n'.join('/' + m.name for m in tar.getmembers()))
else:
    sys.stdout.buffer.write(tar.extractfile(args[2]).read())
'''


class AssetTests(Folder):
    def bundle(self, rootfs_members):
        content = tar_bytes({'manifest.raucm': b'[update]\n', 'rootfs.tar.gz': tar_bytes(rootfs_members)}, 'w')
        return b'hsqs' + content

    def unsquashfs(self):
        path = self.put('bin/unsquashfs', UNSQUASHFS.encode())
        path.chmod(0o755)
        return path

    def test_a_release_folder_with_a_clean_bundle_passes(self):
        tool = self.unsquashfs()
        self.put('images/bosphorus-4.1.0.raucb', self.bundle({'usr/sbin/milan-ctrld': b'x'}))
        rc, out = run('assets', self.tmp / 'images', '--unsquashfs', tool)
        self.assertEqual(rc, 0, out)

    def test_a_bundle_whose_slot_holds_grafana_fails(self):
        tool = self.unsquashfs()
        self.put('images/bosphorus-4.1.0.raucb', self.bundle({'usr/share/grafana/conf/defaults.ini': b'x'}))
        rc, out = run('assets', self.tmp / 'images', '--unsquashfs', tool)
        self.assertEqual(rc, 1, out)
        self.assertIn('rootfs.tar.gz!usr/share/grafana: names grafana', out)

    def test_a_bundle_with_no_unsquashfs_is_not_checked(self):
        self.put('images/bosphorus-4.1.0.raucb', self.bundle({'usr/sbin/milan-ctrld': b'x'}))
        scan = check_image_files.Scan(unsquashfs=None)
        scan.tree(str(self.tmp / 'images'))
        self.assertEqual(scan.unchecked, 1, scan.findings)

    def test_an_extra_release_asset(self):
        self.put('images/nginx-4.1.0.zip', zip_bytes({'opt/nginx': b'x'}))
        rc, out = run('assets', self.tmp / 'images')
        self.assertEqual(rc, 1, out)
        self.assertIn('nginx-4.1.0.zip: names nginx', out)
        self.assertIn('nginx-4.1.0.zip!opt/nginx: names nginx', out)

    def test_the_receipt_is_not_written_for_such_a_release(self):
        self.put('images/sd/sdcard-4.1.0.img', b'\0' * 1024)
        self.put('images/nginx-4.1.0.zip', zip_bytes({'opt/nginx': b'x'}))
        with self.assertRaises(SystemExit) as stop:
            build_receipt.dashboard_check(self.tmp / 'images', ['sd/sdcard-4.1.0.img', 'nginx-4.1.0.zip'], self.tmp)
        self.assertIn('no receipt written', str(stop.exception))
        build_receipt.dashboard_check(self.tmp / 'images', ['sd/sdcard-4.1.0.img'], self.tmp)   # a clean one is

    def test_the_receipt_runs_the_check_before_writing(self):
        source = (ROOT / 'tools/build-receipt.py').read_text()
        body = source.split('def receipt(', 1)[1]
        self.assertLess(body.index('dashboard_check('), body.index('return {'))


class ConfigTests(Folder):
    def check(self, text):
        return run('config', self.put('x_defconfig', text.encode()))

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

    def test_make_rootfs_checks_the_resolved_configuration_before_building(self):
        recipe = (ROOT / 'Makefile').read_text().split('\nrootfs:\n', 1)[1].split('\n\n', 1)[0]
        check = recipe.index('tools/check_image_files.py config $(BR_OUT)/.config')
        self.assertLess(recipe.index('olddefconfig'), check)
        self.assertLess(check, recipe.index('BR2_JLEVEL'))


def post_build_scripts(defconfig):
    """The defconfig's post-build hooks, in the order Buildroot runs them."""
    line = re.search(r'^BR2_ROOTFS_POST_BUILD_SCRIPT="([^"]*)"', defconfig.read_text(), re.M).group(1)
    return line.split()


class WiringTests(Folder):
    def test_every_defconfig_runs_the_check_hook_last(self):
        for defconfig in DEFCONFIGS:
            with self.subTest(defconfig=defconfig.name):
                hooks = post_build_scripts(defconfig)
                self.assertTrue(hooks[-1].endswith(HOOK), hooks)
                self.assertEqual(sum(h.endswith(HOOK) for h in hooks), 1, hooks)

    def test_the_hook_stops_the_build_on_a_finding(self):
        hook = ROOT / 'br2-external' / HOOK
        make_tree(self.tmp, ['usr/sbin/milan-ctrld'])
        clean = subprocess.run(['sh', str(hook), str(self.tmp)], capture_output=True, text=True)
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
        make_tree(self.tmp, ['usr/share/grafana/conf/defaults.ini'])
        dirty = subprocess.run(['sh', str(hook), str(self.tmp)], capture_output=True, text=True)
        self.assertEqual(dirty.returncode, 1)
        self.assertIn('usr/share/grafana: names grafana', dirty.stdout)

    @unittest.skipIf(shutil.which('fakeroot') is None, 'no fakeroot here')
    def test_a_late_overlay_on_the_slot_stops_the_bundle_and_the_card(self):
        """tools/slot-finish.sh, the step bundle and abcard take after every addition to the slot."""
        make_tree(self.tmp / 'slot', ['usr/sbin/milan-ctrld', 'boot/Image.gz'])
        make_tree(self.tmp / 'clean', ['etc/hostname'])
        make_tree(self.tmp / 'dirty', ['usr/share/grafana/conf/defaults.ini'])
        finish = ['fakeroot', '--', 'sh', str(ROOT / 'tools/slot-finish.sh'), str(self.tmp / 'slot')]
        clean = subprocess.run([*finish, str(self.tmp / 'clean')], capture_output=True, text=True)
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
        self.assertTrue((self.tmp / 'slot/etc/hostname').is_file())
        dirty = subprocess.run([*finish, str(self.tmp / 'dirty')], capture_output=True, text=True)
        self.assertEqual(dirty.returncode, 1, dirty.stdout + dirty.stderr)
        self.assertIn('usr/share/grafana: names grafana', dirty.stdout)

    def test_bundle_and_abcard_finish_their_slot_after_every_addition(self):
        source = (ROOT / 'build-tdm8-uac2-pb2.sh').read_text()
        for action, pack in (('bundle', 'tar -C "$1/slot"'), ('abcard', 'mke2fs -q -t ext4 -L rootfs.A')):
            with self.subTest(action=action):
                body = source.split(f'\n{action}() {{', 1)[1].split("fakeroot -- bash -c '", 1)[1].split("\n\t' _", 1)[0]
                self.assertLess(body.index('ab_slot_tree'), body.index('tools/slot-finish.sh'))
                self.assertLess(body.index('tools/slot-finish.sh'), body.index(pack))
                self.assertNotIn('cp -a', body)         # no overlay laid after the check

    def test_every_other_producer_checks_its_slot_before_it_ships(self):
        for script, after, before in (
                ('res/sdcard/build-sdcard.py', '"-xzf", args.rootfs_tar', 'layout = json.loads'),
                ('build-rauc-bundle.sh', 'sudo cp -a "$MODDIR"', 'sudo tar -C "$SLOT" -czf'),
                ('build-spare-sd.sh', 'sudo tar -C "$MR" -xzf', 'sudo sync; sudo umount "$MR"; rmdir "$MR"'),
                ('build-spare-sd-ab.sh', 'sudo cp -a "$MODDIR"', 'sudo umount "$MA" "$MBp"')):
            with self.subTest(script=script):
                text = (ROOT / script).read_text()
                check = text.index('tools/check_image_files.py')
                self.assertLess(text.index(after), check)
                self.assertLess(check, text.index(before))

    def test_local_ci_checks_the_defconfigs_directly(self):
        self.assertIn('python3 tools/check_image_files.py config br2-external/configs/*_defconfig',
                      (ROOT / 'tools/local-ci.sh').read_text())


if __name__ == '__main__':
    unittest.main()
