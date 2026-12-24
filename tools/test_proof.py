#!/usr/bin/env python3
"""The proof harness judges what it must (tools/proof, docs/developer/image-proofs.md).

The identity fixture gives its three answers and fails closed; make release refuses a fixture-patched tree; the
fixture steps are make release's steps; a boot stamp is read from the command line, not a comment; the modules
are hashed where the slot keeps them; the comparison fails on one planted byte, a differing artifact, a stale
stamp, another commit, a receipt field that may not differ, and a replay that does not rebuild the bundle.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools/proof'))
import collect  # noqa: E402
import compare  # noqa: E402
import fixture  # noqa: E402

GIT = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'init.defaultBranch=main']


def git(folder, *args):
    return subprocess.run([*GIT, '-C', str(folder), *args], check=True, capture_output=True, text=True).stdout.strip()


# the version tool: this BSP's entry point, the shared tool and the module it reads lists with, and the lists
VERSION_TOOL = ('tools/version.py', 'tools/shared_tool.py', 'common/tools/version.py', 'common/tools/bsp_lists.py',
                'tools/bsp-lists.toml')


def copy(names, bsp):
    """This BSP's files NAMES, at the same places in the stand-in BSP."""
    for name in names:
        (bsp / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, bsp / name)


def tree(path, version='4.2.0-rc1'):
    """A committed stand-in BSP with the real version tool and this BSP's lists."""
    path.mkdir(parents=True)
    copy(VERSION_TOOL, path)
    (path / 'VERSION').write_text(version + '\n')
    git(path.parent, 'init', '-q', str(path))
    git(path, 'add', '-A')
    git(path, 'commit', '-qm', 'c')
    return git(path, 'rev-parse', 'HEAD')


class FixtureTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        tree(self.t / 'bsp')

    def tearDown(self):
        self.tmp.cleanup()

    def answers(self, folder):
        return [subprocess.run([sys.executable, 'tools/version.py', a], cwd=folder, capture_output=True,
                               text=True, check=True).stdout.strip() for a in ('version', 'build-id', 'epoch')]

    def test_the_three_answers_and_the_literal_file(self):
        fixture.apply(self.t / 'bsp')
        self.assertEqual(self.answers(self.t / 'bsp'), [fixture.VERSION, fixture.BUILD_ID, fixture.EPOCH])
        self.assertEqual((self.t / 'bsp/VERSION').read_text(), fixture.VERSION + '\n')

    def test_two_trees_answer_alike(self):
        # a version-changing pair: other VERSION, other commit, other date; one identity once patched
        other = self.t / 'other'
        tree(other, version='4.2.0-rc0')
        for folder in (self.t / 'bsp', other):
            fixture.apply(folder)
        self.assertEqual(self.answers(self.t / 'bsp'), self.answers(other))

    def test_it_fails_closed(self):
        fixture.apply(self.t / 'bsp')
        with self.assertRaisesRegex(fixture.FixtureError, 'applied already'):
            fixture.apply(self.t / 'bsp')
        second = self.t / 'two'
        tree(second)
        (second / 'common').mkdir(exist_ok=True)
        shutil.copy(ROOT / 'common/tools/version.py', second / 'common/version.py')
        git(second, 'add', '-A')
        git(second, 'commit', '-qm', 'two tools')
        with self.assertRaisesRegex(fixture.FixtureError, 'expected one version tool'):
            fixture.apply(second)

    def test_check_refuses_an_unpatched_tree(self):
        with self.assertRaisesRegex(fixture.FixtureError, 'not'):
            fixture.check(self.t / 'bsp')


class ReleaseStepsTests(unittest.TestCase):
    """release-steps.sh runs make release's build steps, in its order, and only its guard is missing."""

    def steps(self, path):
        text = (ROOT / path).read_text()
        return re.findall(r'(make --no-print-directory [a-z -]+|python3 tools/release_guard.py (?:kernel|tools))',
                          text)

    def test_the_same_steps(self):
        release = self.steps('tools/release.sh')
        self.assertGreaterEqual(len(release), 7)
        self.assertEqual(self.steps('tools/proof/release-steps.sh'), release)

    def test_the_same_fixed_environment(self):
        line = 'export PATH=/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin LANG=C CCACHE_DISABLE=1'
        for path in ('tools/release.sh', 'tools/proof/release-steps.sh'):
            self.assertIn(line, (ROOT / path).read_text().splitlines(), path)


class MakeReleaseRefusesTheFixtureTests(unittest.TestCase):

    def test_a_fixture_tree_is_not_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            bsp = Path(tmp, 'bsp')
            copy(('Makefile', 'tools/release.sh', 'tools/release_guard.py', 'common/tools/release_guard.py',
                  'buildroot.pin', 'linux.pin', *VERSION_TOOL), bsp)
            (bsp / 'VERSION').write_text('4.2.0-rc1\n')
            git(Path(tmp), 'init', '-q', str(bsp))
            git(bsp, 'add', '-A')
            git(bsp, 'commit', '-qm', 'c')
            fixture.apply(bsp)
            br = Path(tmp, 'buildroot')
            br.mkdir()
            run = subprocess.run(['make', '--no-print-directory', 'release', 'LOADERS=/L', f'BR_SRC={br}',
                                  f'KL_RELEASE_ROOT={tmp}/release'], cwd=bsp, capture_output=True, text=True,
                                 env={'PATH': '/usr/bin:/bin', 'HOME': tmp})
            self.assertNotEqual(run.returncode, 0)
            self.assertIn('is not a clean checkout', run.stderr)
            self.assertIn('VERSION', run.stderr)


class BootStampTests(unittest.TestCase):
    """The boot script's stamp is read from its command line, never from a comment that names the key."""

    def stamp(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp, 'boot.scr')
            script.write_bytes(b'\x27\x05\x19\x56header' + text.encode())
            return collect.boot_id(script, 'pb2.boot')

    def test_a_comment_is_not_the_stamp(self):
        text = '\n# Linux reads pb2.boot=), so it can tell\nsetenv cargs "panic=5 pb2.boot=4.2.0-rc1+0123456789ab"\n'
        self.assertEqual(self.stamp(text), '4.2.0-rc1+0123456789ab')

    def test_two_values_are_no_stamp(self):
        self.assertIsNone(self.stamp('\nsetenv a "pb2.boot=1+a"\nsetenv b "pb2.boot=2+b"\n'))
        self.assertIsNone(self.stamp('\nsetenv a "panic=5"\n'))


def slot(path, modules):
    """A stand-in slot archive with a merged /usr, as the AM62x root has: lib is a link, the modules in usr/lib."""
    def add(tar, name, body=b'', link=None):
        info = tarfile.TarInfo(name)
        if link:
            info.type, info.linkname = tarfile.SYMTYPE, link
        else:
            info.size = len(body)
        tar.addfile(info, None if link else io.BytesIO(body))
    with tarfile.open(path, 'w:gz') as tar:
        add(tar, './lib', link='usr/lib')
        add(tar, './etc/os-release', b'VERSION_ID=9.9.99\n')
        add(tar, './etc/bsp-version', b'9.9.99\n')
        for name, body in modules.items():
            add(tar, f'./usr/lib/modules/7.3.0/{name}', body)
    return path


class SlotModulesTests(unittest.TestCase):
    """The modules row hashes the modules where the slot keeps them, and a slot without any fails the collection."""

    def row(self, modules):
        with tempfile.TemporaryDirectory() as tmp:
            hashes, _ = collect.slot_members(slot(Path(tmp, 'slot.tar.gz'), modules))
            return hashes['slot modules']

    def test_one_changed_module_changes_the_row(self):
        modules = {'kernel/a.ko': b'a', 'modules.dep': b'kernel/a.ko:\n'}
        self.assertEqual(self.row(modules), self.row(dict(modules)))
        self.assertNotEqual(self.row(modules), self.row({**modules, 'kernel/a.ko': b'b'}))

    def test_a_slot_without_modules_fails(self):
        with self.assertRaisesRegex(SystemExit, 'no modules in lib/modules/ or usr/lib/modules/'):
            self.row({})


def stand_in_payload():
    payload = bytearray(8192)
    payload[40:48] = (5000).to_bytes(8, 'little')  # bytes_used: N rounds up to 8192
    return bytes(payload)


def record(folder, mode, commit, stamps, artifacts=None):
    """A stand-in DIR/artifacts: a 'bundle' of an 8 KiB payload and a short signing output, and hashes.json."""
    folder.mkdir(parents=True)
    bundle = stand_in_payload() + b'SIGNATURE-' + mode.encode()
    (folder / 'bundle.raucb').write_bytes(bundle)
    receipt = {'tools': {'rauc': '1.15.2'}, 'release': {'output_dir': str(folder)}}
    (folder / 'receipt.json').write_text(json.dumps(receipt))
    sha = lambda b: hashlib.sha256(b).hexdigest()  # noqa: E731
    pinned = {'tiboot3.bin': 'a', 'tispl.bin': 'b', 'u-boot.img': 'c'}
    data = {'mode': mode, 'commit': commit, 'stamps': stamps,
            'artifacts': artifacts or {'bundle payload': sha(bundle[:8192]), 'pb2 card': 'p', 'sk card': 's'},
            'bundle': {'payload_end': 8192, 'sha256': sha(bundle), 'size': len(bundle)},
            'loaders': {b: {'card': pinned, 'pinned': pinned, 'given': pinned} for b in ('pb2', 'sk')}}
    data['kept'] = {p.name: sha(p.read_bytes()) for p in sorted(folder.iterdir())}
    (folder / 'hashes.json').write_text(json.dumps(data))
    return data


def signed_by(path, _cert):
    """The stand-in verifier: a bundle verifies when its payload is intact and its signing output whole."""
    data = Path(path).read_bytes()
    return data[:8192] == stand_in_payload() and data[8192:] in (b'SIGNATURE-fixture', b'SIGNATURE-release')


class CompareTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.commit = tree(self.t / 'repo')
        self.bare = '4.2.0-rc1'
        self.real = compare.expected_stamps(self.bare, f'{self.bare}+{self.commit[:12]}')
        self.fake = compare.expected_stamps(fixture.VERSION, fixture.BUILD_ID)

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, proof, commit=None):
        class A:
            pass
        a = A()
        a.proof, a.a, a.b, a.cert = proof, str(self.t / 'a'), str(self.t / 'b'), 'c'
        a.repo, a.report = self.t / 'repo', None
        a.commit = commit or self.commit
        return a

    def problems(self, proof, **kw):
        return compare.judge(self.args(proof, **kw), verify=signed_by)[-1]

    def pair(self, mode, stamps_a, stamps_b=None, commit_b=None):
        record(self.t / 'a', mode, self.commit, stamps_a)
        return record(self.t / 'b', mode, commit_b or self.commit, stamps_b or stamps_a)

    def test_two_equal_builds_pass(self):
        self.pair('fixture', self.fake)
        self.assertEqual(self.problems('proof1'), [])
        shutil.rmtree(self.t / 'a'), shutil.rmtree(self.t / 'b')
        self.pair('release', self.real)
        self.assertEqual(self.problems('proof2'), [])

    def test_one_planted_byte(self):
        self.pair('release', self.real)
        data = bytearray((self.t / 'b/bundle.raucb').read_bytes())
        data[100] ^= 1
        (self.t / 'b/bundle.raucb').write_bytes(bytes(data))
        self.assertIn('b/bundle.raucb: changed since collected', self.problems('proof2'))

    def test_a_differing_artifact(self):
        record(self.t / 'a', 'fixture', self.commit, self.fake)
        b = record(self.t / 'b', 'fixture', self.commit, self.fake)
        b['artifacts']['sk card'] = 'other'
        (self.t / 'b/hashes.json').write_text(json.dumps(b))
        self.assertIn('artifact sk card differs', self.problems('proof1'))
        del b['artifacts']['sk card']
        (self.t / 'b/hashes.json').write_text(json.dumps(b))
        self.assertIn('artifact sk card differs', self.problems('proof1'))

    def test_a_stale_stamp(self):
        stale = dict(self.real, **{'sk.boot': '4.2.0-rc0+000000000000'})
        self.pair('release', self.real, stale)
        self.assertEqual(self.problems('proof2'),
                         [f"B: sk.boot is '4.2.0-rc0+000000000000', not '{self.real['sk.boot']}'"])

    def test_bsp_version_is_the_bare_version(self):
        # /etc/bsp-version holds VERSION, not the build ID
        wrong = dict(self.real, **{'bsp-version': self.real['os-release BUILD_ID']})
        self.pair('release', wrong)
        self.assertIn(f"A: bsp-version is '{self.real['os-release BUILD_ID']}', not '{self.bare}'",
                      self.problems('proof2'))

    def test_another_commit_than_the_tag_target(self):
        self.pair('release', self.real)
        (self.t / 'repo/x').write_text('x')
        git(self.t / 'repo', 'add', 'x')
        git(self.t / 'repo', 'commit', '-qm', 'later')
        later = git(self.t / 'repo', 'rev-parse', 'HEAD')
        problems = self.problems('proof2', commit=later)
        self.assertIn(f'a: built from {self.commit[:12]}, not {later[:12]}', problems)

    def test_a_fixture_build_is_no_release_build(self):
        self.pair('fixture', self.fake)
        self.assertIn('a: a fixture build, not release', self.problems('proof2'))

    def test_no_replay_tools_no_comparison(self):
        # a PATH without rauc and unsquashfs: the comparison does not start, so no bundle reads as failing
        empty = self.t / 'empty-path'
        empty.mkdir()
        run = subprocess.run([sys.executable, str(ROOT / 'tools/proof/compare.py'), 'proof1', 'a', 'b', '--cert', 'c'],
                             capture_output=True, text=True, env={'PATH': str(empty)})
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn('rauc and unsquashfs not on PATH', run.stderr)

    def test_the_replay(self):
        self.pair('release', self.real)
        # B's payload under A's signing output gives A's bundle and verifies; the tampered forms do not
        self.assertEqual(compare.replay(self.t / 'a', json.loads((self.t / 'a/hashes.json').read_text()),
                                        self.t / 'b', json.loads((self.t / 'b/hashes.json').read_text()),
                                        'c', signed_by), [])
        always = lambda _p, _c: True  # noqa: E731
        problems = compare.replay(self.t / 'a', json.loads((self.t / 'a/hashes.json').read_text()),
                                  self.t / 'b', json.loads((self.t / 'b/hashes.json').read_text()), 'c', always)
        self.assertEqual(problems, ['altered payload bundle passes verification',
                                    'cut signing output bundle passes verification'])

    def test_receipt_fields(self):
        self.pair('release', self.real)
        receipt = json.loads((self.t / 'b/receipt.json').read_text())
        apart, differ = compare.receipts(self.t / 'a', self.t / 'b')
        self.assertEqual((apart, differ), (['release.output_dir'], []))
        receipt['tools']['rauc'] = '1.16'
        (self.t / 'b/receipt.json').write_text(json.dumps(receipt))
        self.assertEqual(compare.receipts(self.t / 'a', self.t / 'b')[1], ['receipt field tools.rauc differs'])


if __name__ == '__main__':
    unittest.main()
