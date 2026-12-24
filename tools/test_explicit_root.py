#!/usr/bin/env python3
"""Each shared tool reads the BSP root it is given (--root), and a fault in one root fails that root only."""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'common' / 'tools'  # the shared tools, given each root
DOCS_PYTHON = os.environ.get('DOC_PYTHON', sys.executable)
GIT = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'init.defaultBranch=main']


def run(tool, *args, python=sys.executable, cwd=None, env=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [python, str(TOOLS / tool), *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=env,
    )


def lists(product):
    """A stand-in BSP's own lists (tools/bsp-lists.toml), naming PRODUCT: a tool that read another root's fails."""
    return f'''[version]
artifacts = ["{product}-{{version}}.img"]
[release]
inputs = ["{product.upper()}_INPUT"]
packaging_tools = []
[receipt]
recorded_programs = []
[receipt.host_tools]
[receipt.buildroot_tools]
[docs]
literals = ["{product.upper()}"]
'''


def repo(path, files, product=None):
    """A BSP checkout of FILES, with the lists of PRODUCT (its folder's name by default), committed."""
    path.mkdir(parents=True)
    files = {'tools/bsp-lists.toml': lists(product or path.name), **files}
    for name, text in files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    for command in (['init', '-q'], ['add', '-A'], ['commit', '-qm', 'c']):
        subprocess.run(GIT + command, cwd=path, check=True, capture_output=True)
    return subprocess.run(
        GIT + ['rev-parse', 'HEAD'],
        cwd=path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class TwoRoots(unittest.TestCase):
    """A temporary folder for the roots, and a third folder, no BSP, that each tool runs in."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.elsewhere = self.t / 'elsewhere'
        self.elsewhere.mkdir()

    def tearDown(self):
        self.tmp.cleanup()


class VersionTests(TwoRoots):
    """Version output and commit-derived metadata come from the selected root."""

    def setUp(self):
        super().setUp()
        self.a = self.t / 'a'
        self.b = self.t / 'b'
        self.a_sha = repo(self.a, {'VERSION': '1.02.3\n'})
        self.b_sha = repo(self.b, {'VERSION': '1.2.3\n'})

    def test_version_rejects_leading_zero(self):
        a = run('version.py', 'version', '--root', str(self.a), cwd=self.elsewhere)
        b = run('version.py', 'version', '--root', str(self.b), cwd=self.elsewhere)
        self.assertNotEqual(a.returncode, 0, a.stderr)
        self.assertEqual(b.returncode, 0, b.stderr)
        self.assertEqual(b.stdout, '1.2.3\n')

    def test_build_id_is_the_roots_commit(self):
        a = run('version.py', 'build-id', '--root', str(self.a), cwd=self.elsewhere)
        self.assertNotEqual(a.returncode, 0, a.stderr)
        b = run('version.py', 'build-id', '--root', str(self.b), cwd=self.elsewhere)
        self.assertEqual(b.returncode, 0, b.stderr)
        self.assertEqual(b.stdout.strip(), '1.2.3+' + self.b_sha[:12])
        c = self.t / 'c'
        c_sha = repo(c, {'VERSION': '1.2.4\n'})
        c_result = run('version.py', 'build-id', '--root', str(c), cwd=self.elsewhere)
        self.assertEqual(c_result.returncode, 0, c_result.stderr)
        self.assertEqual(c_result.stdout.strip(), '1.2.4+' + c_sha[:12])

    def test_epoch_is_the_roots_commit(self):
        b = run('version.py', 'epoch', '--root', str(self.b), cwd=self.elsewhere)
        self.assertEqual(b.returncode, 0, b.stderr)
        expected = subprocess.run(
            GIT + ['-C', str(self.b), 'log', '-1', '--format=%ct'],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        self.assertEqual(b.stdout.strip(), expected)


    def test_an_artifact_is_named_by_its_roots_list(self):
        alpha, beta = self.t / 'alpha', self.t / 'beta'
        repo(alpha, {'VERSION': '1.2.3\n'})
        repo(beta, {'VERSION': '1.2.3\n'})
        own = run('version.py', 'artifact', '--artifact', 'alpha-1.2.3.img', '--root', str(alpha), cwd=self.elsewhere)
        other = run('version.py', 'artifact', '--artifact', 'alpha-1.2.3.img', '--root', str(beta), cwd=self.elsewhere)
        self.assertEqual(own.returncode, 0, own.stderr)
        self.assertNotEqual(other.returncode, 0)
        self.assertIn('Artifact filename disagrees with VERSION', other.stderr)

    def test_a_root_without_lists_stops_the_tool(self):
        c = self.t / 'c'
        repo(c, {'VERSION': '1.2.3\n'})
        (c / 'tools/bsp-lists.toml').unlink()
        result = run('version.py', 'version', '--root', str(c), cwd=self.elsewhere)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f'{c}/tools/bsp-lists.toml: missing', result.stderr)


class ReleaseGuardTests(TwoRoots):
    """The release guard checks the kernel checkout in its own root, and takes its inputs from that root."""

    def test_kernel_rev_must_match_the_root_checkout(self):
        roots = (self.t / 'a', self.t / 'b')
        for root in roots:
            sha = repo(root / 'linux', {'f': 'x\n'})
            (root / 'linux.pin').write_text('KERNEL_REV=' + sha + '\n')
        (roots[0] / 'linux.pin').write_text('KERNEL_REV=' + '0' * 40 + '\n')
        a = run('release_guard.py', '--root', str(roots[0]), 'kernel', cwd=self.elsewhere)
        b = run('release_guard.py', '--root', str(roots[1]), 'kernel', cwd=self.elsewhere)
        self.assertEqual(a.returncode, 1, a.stderr)
        self.assertIn(str(roots[0] / 'linux'), a.stderr)
        self.assertEqual(b.returncode, 0, b.stderr)

    def test_an_input_is_one_its_root_lists(self):
        for name in ('a', 'b'):
            repo(self.t / name, {'f': 'x\n'})
        env = {'PATH': '/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin', 'LANG': 'C',
               'CCACHE_DISABLE': '1', 'A_INPUT': '1'}
        a = run('release_guard.py', '--root', str(self.t / 'a'), 'env', cwd=self.elsewhere, env=env)
        b = run('release_guard.py', '--root', str(self.t / 'b'), 'env', cwd=self.elsewhere, env=env)
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(b.returncode, 1, b.stderr)
        self.assertIn('not a release input: A_INPUT', b.stderr)


class ReceiptTests(TwoRoots):
    """Receipts contain the commit and image list from the selected root."""

    def test_receipt_is_written_for_the_selected_root(self):
        roots = (self.t / 'a', self.t / 'b')
        images = (self.t / 'img-a', self.t / 'img-b')
        shas = []
        for root, image_dir in zip(roots, images):
            shas.append(repo(root, {'f': 'x\n'}))
            image_dir.mkdir()
            (image_dir / 'card.img').write_bytes(b'c')
        (images[1] / 'BOOT.BIN').write_bytes(b'b')
        env = dict(os.environ, SOURCE_DATE_EPOCH='1')

        def receipt(root, image_dir):
            return run(
                'build-receipt.py',
                '--root', str(root),
                '--version', '1',
                '--images', str(image_dir),
                '--br-src', str(self.t / 'none'),
                '--br-host', str(self.t / 'none'),
                '--artifact', 'card.img',
                '--artifact', 'BOOT.BIN',
                cwd=self.elsewhere,
                env=env,
            )

        a = receipt(roots[0], images[0])
        self.assertNotEqual(a.returncode, 0, a.stderr)
        self.assertIn('BOOT.BIN', a.stderr)
        b = receipt(roots[1], images[1])
        self.assertEqual(b.returncode, 0, b.stderr)
        data = json.loads((images[1] / 'receipt-1.json').read_text())
        self.assertEqual(data['bsp']['commit'], shas[1])
        self.assertEqual(set(data['images']), {'BOOT.BIN', 'card.img'})
        # the stand-in lists name no tool and no program: none of this BSP's is recorded
        self.assertEqual(data['tools'], {'host': {}, 'buildroot': {}})
        self.assertEqual(data['host']['programs'], {})


@unittest.skipUnless(
    subprocess.run([DOCS_PYTHON, '-c', 'import markdown_it'], capture_output=True).returncode == 0,
    'markdown-it-py is not installed',
)
class DocTests(TwoRoots):
    """Documentation checks reject faults only in the root supplied to them."""

    clean_files = {
        'docs/README.md': (
            '# Docs\n\n## Placeholders\n\n| Placeholder | Stands for |\n'
            '|---|---|\n| `BOARD` | the board |\n'
        ),
        'docs/use.md': '# Use\n\nSee the [index](README.md).\n\n```sh\nmake BOARD\n```\n',
    }

    def make_roots(self, a_use):
        a_files = dict(self.clean_files)
        a_files['docs/use.md'] = a_use
        a = self.t / 'a'
        b = self.t / 'b'
        repo(a, a_files)
        repo(b, self.clean_files)
        return a, b

    def check(self, tool, root):
        return run(tool, '--root', str(root), python=DOCS_PYTHON, cwd=self.elsewhere)

    def assert_fault_is_root_local(self, tool, a_use):
        a, b = self.make_roots(a_use)
        a_result = self.check(tool, a)
        b_result = self.check(tool, b)
        self.assertNotEqual(a_result.returncode, 0, a_result.stderr)
        self.assertIn('docs/use.md', a_result.stdout)
        self.assertEqual(b_result.returncode, 0, b_result.stdout + b_result.stderr)

    def test_links(self):
        self.assert_fault_is_root_local(
            'check_doc_links.py', self.clean_files['docs/use.md'].replace('README.md', 'missing.md')
        )

    def test_style(self):
        a_use = self.clean_files['docs/use.md'] + '\n' + 'word ' * 31 + '\n'
        self.assert_fault_is_root_local('check_doc_style.py', a_use)

    def test_placeholders(self):
        self.assert_fault_is_root_local(
            'check_doc_placeholders.py', self.clean_files['docs/use.md'].replace('make BOARD', 'make OTHER')
        )

    def test_a_literal_is_one_its_root_lists(self):
        # beta lists BETA: the same document fails in alpha only
        use = self.clean_files['docs/use.md'].replace('make BOARD', 'make BOARD BETA')
        files = {**self.clean_files, 'docs/use.md': use}
        alpha, beta = self.t / 'alpha', self.t / 'beta'
        repo(alpha, files)
        repo(beta, files)
        a_result = self.check('check_doc_placeholders.py', alpha)
        b_result = self.check('check_doc_placeholders.py', beta)
        self.assertEqual(a_result.returncode, 1, a_result.stdout + a_result.stderr)
        self.assertIn('docs/use.md:6: BETA is not in the placeholders table', a_result.stdout)
        self.assertEqual(b_result.returncode, 0, b_result.stdout + b_result.stderr)


class PackageHashTests(TwoRoots):
    """The package hash check reads the defconfig and packages below its root."""

    def make_root(self, name, with_hash):
        root = self.t / name
        root.mkdir()
        (root / 'cfg').write_text('BR2_DOWNLOAD_FORCE_CHECK_HASHES=y\n')
        package = root / 'br2-external/package/foo'
        package.mkdir(parents=True)
        (package / 'foo.mk').write_text('FOO_SITE = https://example.invalid/foo\n')
        if with_hash:
            (package / 'foo.hash').write_text('sha256  ' + 'a' * 64 + '  foo-1.tar.gz\n')
        return root

    def test_missing_archive_hash_fails_only_its_root(self):
        a = self.make_root('a', False)
        b = self.make_root('b', True)
        a_result = run('check_package_hashes.py', '--root', str(a), '--defconfig', 'cfg', cwd=self.elsewhere)
        b_result = run('check_package_hashes.py', '--root', str(b), '--defconfig', 'cfg', cwd=self.elsewhere)
        self.assertEqual(a_result.returncode, 1, a_result.stdout + a_result.stderr)
        self.assertIn('br2-external/package/foo', a_result.stdout)
        self.assertEqual(b_result.returncode, 0, b_result.stdout + b_result.stderr)


class PrivacyTests(TwoRoots):
    """Privacy findings are reported for the checkout named by the root."""

    def test_private_path_fails_only_its_root(self):
        a = self.t / 'a'
        b = self.t / 'b'
        repo(a, {'notes.txt': 'see /ho' + 'me/someone/x\n'})
        repo(b, {'notes.txt': 'fine\n'})
        paths = ('--product-paths', str(ROOT / 'tools/privacy-product-paths'))
        a_result = run('check_privacy.py', '--root', str(a), '--tree', 'HEAD', *paths, cwd=self.elsewhere)
        b_result = run('check_privacy.py', '--root', str(b), '--tree', 'HEAD', *paths, cwd=self.elsewhere)
        self.assertEqual(a_result.returncode, 1, a_result.stdout + a_result.stderr)
        self.assertIn('notes.txt:1: home path', a_result.stdout)
        self.assertNotIn('someone', a_result.stdout)
        self.assertEqual(b_result.returncode, 0, b_result.stdout + b_result.stderr)


if __name__ == '__main__':
    unittest.main()
