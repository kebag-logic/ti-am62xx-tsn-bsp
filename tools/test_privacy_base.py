#!/usr/bin/env python3
"""tools/privacy-base.sh: the privacy workflow takes the scanner and its lists from the base, in either layout,
never from the head, and fails a head that drops a listed word. The workflow runs the base's copy of the script."""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT

from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools/privacy-base.sh'
GIT = ['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'init.defaultBranch=main']

SCANNER = 'base scanner\n'
WORDS = '# comment line\nword ' + 'a' * 64 + '\nprefix ' + 'b' * 64 + '\n'
PRODUCT_PATHS = '/data/etc/\n'
ORIGINAL = {
    'tools/check_privacy.py': SCANNER,
    'tools/privacy-words.sha256': WORDS,
    'tools/privacy-product-paths': PRODUCT_PATHS,
}


def write(repo, files):
    for name, text in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def commit(repo):
    for command in (['add', '-A'], ['commit', '-qm', 'c']):
        subprocess.run(GIT + command, cwd=repo, check=True, capture_output=True)
    return subprocess.run(
        GIT + ['rev-parse', 'HEAD'],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class RepoTestCase(unittest.TestCase):
    """Each test has one repository and an uncommitted working-tree head."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        self.repo = self.t / 'repo'
        self.repo.mkdir()
        subprocess.run(GIT + ['init', '-q'], cwd=self.repo, check=True, capture_output=True)
        self.out = self.t / 'out'
        self.out.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def base(self, files):
        write(self.repo, files)
        # The script reads this commit, while later edits form the uncommitted head.
        return commit(self.repo)

    def assert_files(self, files):
        for name, text in files.items():
            self.assertEqual((self.out / name).read_text(), text)


class PrivacyBaseTests(RepoTestCase):

    def run_script(self, base_sha=None):
        args = [] if base_sha is None else [base_sha, str(self.out)]
        return subprocess.run(['bash', str(SCRIPT), *args], cwd=self.repo, capture_output=True, text=True)

    def test_the_original_layout(self):
        base_sha = self.base(ORIGINAL)
        result = self.run_script(base_sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, '')
        self.assertIn('from its tools/', result.stdout)
        self.assert_files({
            'check_privacy.py': SCANNER,
            'privacy-words.sha256': WORDS,
            'privacy-product-paths': PRODUCT_PATHS,
        })

    def test_the_common_layout(self):
        files = {
            'common/tools/check_privacy.py': SCANNER,
            'common/tools/privacy-words.sha256': WORDS,
            'tools/privacy-product-paths': PRODUCT_PATHS,
        }
        base_sha = self.base(files)
        result = self.run_script(base_sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('from its common/tools/', result.stdout)
        self.assert_files({
            'check_privacy.py': SCANNER,
            'privacy-words.sha256': WORDS,
            'privacy-product-paths': PRODUCT_PATHS,
        })

    def test_the_head_scanner_is_never_taken(self):
        base_sha = self.base(ORIGINAL)
        write(self.repo, {
            'tools/check_privacy.py': 'weaker head scanner\n',
            'tools/privacy-product-paths': '/data/\n',
        })
        result = self.run_script(base_sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.out / 'check_privacy.py').read_text(), SCANNER)
        self.assertEqual((self.out / 'privacy-product-paths').read_text(), PRODUCT_PATHS)

    def test_a_base_without_a_scanner_fails(self):
        base_sha = self.base({
            'tools/privacy-product-paths': PRODUCT_PATHS,
            'unrelated': 'text\n',
        })
        # the head brings a scanner: the base has none, so the job fails all the same
        write(self.repo, ORIGINAL)
        result = self.run_script(base_sha)
        self.assertEqual(result.returncode, 1)
        self.assertIn('holds no word list', result.stderr)

    def test_a_base_without_product_paths_fails(self):
        files = {name: text for name, text in ORIGINAL.items() if name != 'tools/privacy-product-paths'}
        base_sha = self.base(files)
        # the head's list is never a stand-in for the base's
        write(self.repo, ORIGINAL)
        result = self.run_script(base_sha)
        self.assertEqual(result.returncode, 1)
        self.assertIn('has no tools/privacy-product-paths', result.stderr)

    def test_a_head_that_drops_a_word_fails(self):
        base_sha = self.base(ORIGINAL)
        # Keep the comment and one word, dropping the prefix line from the head.
        write(self.repo, {
            'tools/privacy-words.sha256': '# comment line\nword ' + 'a' * 64 + '\n',
        })
        result = self.run_script(base_sha)
        self.assertEqual(result.returncode, 1)
        self.assertIn('drops 1 listed word', result.stderr)

    def test_a_head_may_add_a_word(self):
        base_sha = self.base(ORIGINAL)
        with (self.repo / 'tools/privacy-words.sha256').open('a') as words:
            words.write('exact ' + 'c' * 64 + '\n')
        result = self.run_script(base_sha)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_head_moved_its_words(self):
        base_sha = self.base(ORIGINAL)
        # The head uses common/tools; the base's tools/ list remains authoritative.
        write(self.repo, {'common/tools/privacy-words.sha256': WORDS})
        (self.repo / 'tools/privacy-words.sha256').unlink()
        result = self.run_script(base_sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.out / 'privacy-words.sha256').read_text(), WORDS)

    def test_usage(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 2)


WORKFLOW = ROOT / '.github/workflows/privacy.yml'
STEP = 'The scanner and its lists from the base'
STAND_IN = '#!/bin/bash\necho "{} script"\n'


def step_script(name=STEP):
    """The run block of the privacy workflow's step whose name starts with NAME, as a runner writes it."""
    lines = WORKFLOW.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip().startswith(f'- name: {name}'))
    run = next(i for i in range(start, len(lines)) if lines[i].strip() == 'run: |')
    indent = len(lines[run + 1]) - len(lines[run + 1].lstrip())
    body = []
    for line in lines[run + 1:]:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        body.append(line[indent:])
    return '\n'.join(body) + '\n'


class WorkflowStepTests(RepoTestCase):
    """The workflow runs the base's privacy-base.sh, never the head's, and a base from before the script gives
    the three files from its tools/, with no fallback to the head."""

    def run_step(self, base_sha):
        # the runners' shell: bash --noprofile --norc -eo pipefail
        return subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', step_script()],
                              cwd=self.repo, capture_output=True, text=True,
                              env={'PATH': '/usr/bin:/bin', 'BASE': base_sha, 'RUNNER_TEMP': str(self.out)})

    def test_the_base_script_runs(self):
        base_sha = self.base({**ORIGINAL, 'tools/privacy-base.sh': STAND_IN.format('base')})
        write(self.repo, {'tools/privacy-base.sh': STAND_IN.format('head')})
        result = self.run_step(base_sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'base script\n')

    def test_a_base_from_before_the_script(self):
        base_sha = self.base(ORIGINAL)
        write(self.repo, {'tools/privacy-base.sh': STAND_IN.format('head'),
                          'tools/check_privacy.py': 'weaker head scanner\n'})
        result = self.run_step(base_sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('head script', result.stdout)
        self.assert_files({'check_privacy.py': SCANNER, 'privacy-words.sha256': WORDS,
                           'privacy-product-paths': PRODUCT_PATHS})

    def test_a_base_from_before_the_script_without_a_file_fails(self):
        base_sha = self.base({n: t for n, t in ORIGINAL.items() if n != 'tools/privacy-product-paths'})
        write(self.repo, ORIGINAL)
        self.assertNotEqual(self.run_step(base_sha).returncode, 0)


if __name__ == '__main__':
    unittest.main()
