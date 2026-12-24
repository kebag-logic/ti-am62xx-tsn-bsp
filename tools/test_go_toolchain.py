#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Tests of tools/go-toolchain.sh, and that host/telemetry/check.sh fails, never skips, without Go.

Each test has a pin of its own, a stand-in archive (a go that reports the pinned version) and a curl that copies
it, or fails as an offline host does: no test reaches the network.
usage: python3 tools/test_go_toolchain.py      (tools/local-ci.sh runs it)
"""

import hashlib
import io
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'tools/go-toolchain.sh'
CHECK = ROOT / 'host/telemetry/check.sh'
VERSION = '9.9.9'


def go_script(version):
    """A stand-in go: 'go env GOVERSION' prints version."""
    return f'#!/bin/sh\n[ "$1 $2" = "env GOVERSION" ] && echo go{version}\n'


def archive(version=VERSION):
    """A tar.gz shaped as Go's: go/bin/go and go/bin/gofmt."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as tar:
        for name, text in (('go/bin/go', go_script(version)), ('go/bin/gofmt', '#!/bin/sh\n')):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(text), 0o755
            tar.addfile(info, io.BytesIO(text.encode()))
    return out.getvalue()


class GoToolchainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.archive = self.tmp / 'go.tar.gz'
        self.archive.write_bytes(archive())
        self.pin(hashlib.sha256(self.archive.read_bytes()).hexdigest())
        self.bin = self.tmp / 'bin'
        self.bin.mkdir()
        # curl -fsSL --retry 3 -o OUT URL: copies the stand-in archive, logs the URL; offline when told so
        self.tool('curl', '#!/bin/sh\necho "$6" >> "$CURL_LOG"\n[ -z "${OFFLINE:-}" ] || exit 6\n'
                          'cp "$ARCHIVE" "$5"\n')
        self.cache = self.tmp / 'cache'
        self.log = self.tmp / 'curl.log'

    def pin(self, sha256):
        self.pin_file = self.tmp / 'go.pin'
        self.pin_file.write_text(f'GO_VERSION={VERSION}\nGO_SHA256_AMD64={sha256}\nGO_SHA256_ARM64={sha256}\n')

    def tool(self, name, script):
        path = self.bin / name
        path.write_text(script)
        path.chmod(0o755)

    def env(self, **extra):
        return {'PATH': f'{self.bin}:/usr/bin:/bin', 'HOME': str(self.tmp), 'KL_GO_PIN': str(self.pin_file),
                'KL_GO_CACHE': str(self.cache), 'CURL_LOG': str(self.log), 'ARCHIVE': str(self.archive), **extra}

    def run_helper(self, **extra):
        return subprocess.run(['sh', str(HELPER)], capture_output=True, text=True, env=self.env(**extra))

    def fetches(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_fetched_once_then_taken_from_the_cache(self):
        arch = 'arm64' if platform.machine() in ('aarch64', 'arm64') else 'amd64'
        first = self.run_helper()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout.strip(), str(self.cache / f'go{VERSION}.linux-{arch}/go/bin'))
        self.assertEqual(self.fetches(), [f'https://go.dev/dl/go{VERSION}.linux-{arch}.tar.gz'])
        again = self.run_helper()
        self.assertEqual(again.stdout, first.stdout)
        self.assertEqual(len(self.fetches()), 1, 'fetched again')
        self.assertEqual([p.name for p in self.cache.iterdir()], [f'go{VERSION}.linux-{arch}'])

    def test_a_runners_tool_cache_is_the_default(self):
        # a CI runner's job gets a fresh HOME: its tool cache outlives the job, so Go is fetched once per runner
        tools = self.tmp / 'runner-tools'
        env = {k: v for k, v in self.env(RUNNER_TOOL_CACHE=str(tools)).items() if k != 'KL_GO_CACHE'}
        for home in ('home-1', 'home-2'):
            run = subprocess.run(['sh', str(HELPER)], capture_output=True, text=True,
                                 env={**env, 'HOME': str(self.tmp / home)})
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue(run.stdout.startswith(str(tools / 'kl-bsp-go') + '/'), run.stdout)
        self.assertEqual(len(self.fetches()), 1, 'fetched again')
        # KL_GO_CACHE still decides first
        run = self.run_helper(RUNNER_TOOL_CACHE=str(tools))
        self.assertTrue(run.stdout.startswith(str(self.cache) + '/'), run.stdout)

    def test_the_pinned_go_on_path_is_taken_as_it_is(self):
        self.tool('go', go_script(VERSION))
        run = self.run_helper()
        self.assertEqual((run.returncode, run.stdout.strip()), (0, str(self.bin)), run.stderr)
        self.assertEqual(self.fetches(), [])

    def test_another_go_on_path_is_not_taken(self):
        self.tool('go', go_script('1.0.0'))
        run = self.run_helper()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertNotEqual(run.stdout.strip(), str(self.bin))
        self.assertEqual(len(self.fetches()), 1)

    def test_an_archive_that_is_not_the_pinned_one_fails(self):
        self.pin('0' * 64)
        run = self.run_helper()
        self.assertEqual((run.returncode, run.stdout), (1, ''))
        self.assertIn('does not match its sha256', run.stderr)
        self.assertIn(f'need Go {VERSION}', run.stderr)
        self.assertEqual(list(self.cache.iterdir()), [], 'something was left in the cache')

    def test_an_offline_host_fails_and_says_why(self):
        run = self.run_helper(OFFLINE='1')
        self.assertEqual((run.returncode, run.stdout), (1, ''))
        self.assertIn('cannot fetch https://go.dev/dl/', run.stderr)
        self.assertIn('put it on PATH', run.stderr)

    def test_a_broken_cache_entry_is_fetched_again(self):
        self.assertEqual(self.run_helper().returncode, 0)
        [entry] = self.cache.iterdir()
        (entry / 'go/bin/go').write_text(go_script('0.0.1'))
        run = self.run_helper()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(len(self.fetches()), 2)
        self.assertIn(f'go{VERSION}', subprocess.run([str(entry / 'go/bin/go'), 'env', 'GOVERSION'],
                                                     capture_output=True, text=True).stdout)

    def test_the_launcher_checks_fail_without_go_never_skip(self):
        # what a runner without Go saw: 'gofmt: command not found', exit 127, before the launcher was checked
        run = subprocess.run(['sh', str(CHECK), str(self.tmp / 'work')], capture_output=True, text=True,
                             env=self.env(OFFLINE='1'))
        self.assertEqual(run.returncode, 1, run.stdout + run.stderr)
        self.assertIn(f'need Go {VERSION}', run.stderr)
        self.assertNotIn('command not found', run.stderr)

    def test_the_pin_is_go_mods_version_at_a_patch_release(self):
        pin = dict(line.split('=', 1) for line in (ROOT / 'host/telemetry/go.pin').read_text().splitlines()
                   if line and not line.startswith('#'))
        mod = (ROOT / 'host/telemetry/launcher/go.mod').read_text()
        [go_line] = [line for line in mod.splitlines() if line.startswith('go ')]
        self.assertTrue(pin['GO_VERSION'].startswith(go_line.split()[1] + '.'), (pin, go_line))
        for arch in ('AMD64', 'ARM64'):
            self.assertRegex(pin[f'GO_SHA256_{arch}'], r'^[0-9a-f]{64}$')

    def test_the_hosted_ci_takes_the_pin_too(self):
        workflow = (ROOT / '.github/workflows/checks.yml').read_text()
        self.assertNotIn('golang-go', workflow, 'a distribution Go would differ from the pin')
        self.assertIn('sh host/telemetry/check.sh', (ROOT / 'tools/local-ci.sh').read_text())
        self.assertIn('tools/go-toolchain.sh', CHECK.read_text())


if __name__ == '__main__':
    unittest.main()
