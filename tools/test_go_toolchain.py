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
import re
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'tools/go-toolchain.sh'
CHECK = ROOT / 'host/telemetry/check.sh'
VERSION = '9.9.9'


def go_script(version, switches_to=None):
    """A stand-in go, as Go's own behaves: 'env GOVERSION' prints version, or switches_to unless GOTOOLCHAIN is
    local; 'env GOROOT' prints GOROOT when set, else the folder above its own bin, links followed, as Go's does;
    'env CGO_ENABLED' prints 0. Each call
    is logged to GO_LOG, when set, with the go's own path."""
    reported = (f'if [ "${{GOTOOLCHAIN:-auto}}" != local ]; then echo go{switches_to}; else echo go{version}; fi'
                if switches_to else f'echo go{version}')
    return ('#!/bin/sh\n'
            '[ -z "${GO_LOG:-}" ] || echo "$0 GOTOOLCHAIN=${GOTOOLCHAIN:-} GOROOT=${GOROOT:-} GOENV=${GOENV:-} $*" >> "$GO_LOG"\n'
            # go env -w writes GOROOT to the env file, which every later go reads unless GOENV=off
            'saved=$( [ "${GOENV:-}" = off ] || sed -n "s/^GOROOT=//p" "${XDG_CONFIG_HOME:-$HOME/.config}/go/env" 2>/dev/null)\n'
            'case "$1 ${2:-}" in\n'
            f'"env GOVERSION") {reported} ;;\n'
            '"env GOROOT") if [ -n "${GOROOT:-$saved}" ]; then echo "${GOROOT:-$saved}"; '
            'else cd "$(dirname "$(readlink -f "$0")")/.." && pwd; fi ;;\n'
            '"env CGO_ENABLED") echo 0 ;;\n'
            'esac\n')


# A stand-in curl's first lines: OUT is what -o names, URL the last argument, whatever options come first.
CURL = ('#!/bin/sh\nfor a; do url=$a; done\nwhile [ $# -gt 0 ]; do [ "$1" != -o ] || out=$2; shift; done\n'
        'echo "$url" >> "$CURL_LOG"\n')
GOFMT = '#!/bin/sh\n[ -z "${GO_LOG:-}" ] || echo "$0 $*" >> "$GO_LOG"\n'


def archive(version=VERSION):
    """A tar.gz shaped as Go's: go/bin/go and go/bin/gofmt."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w:gz') as tar:
        for name, text in (('go/bin/go', go_script(version)), ('go/bin/gofmt', GOFMT)):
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
        self.tool('curl', CURL + '[ -z "${OFFLINE:-}" ] || exit 6\n'
                          'cp "$ARCHIVE" "$out"\n')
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

    def run_helper(self, cwd=None, **extra):
        return subprocess.run(['sh', str(HELPER)], capture_output=True, text=True, env=self.env(**extra), cwd=cwd)

    def toolchain(self, name, version, switches_to=None, gofmt=True):
        """A Go installation of its own, NAME/bin/go (and gofmt), as a PATH may hold one."""
        bin_dir = self.tmp / name / 'bin'
        bin_dir.mkdir(parents=True)
        (bin_dir / 'go').write_text(go_script(version, switches_to))
        (bin_dir / 'go').chmod(0o755)
        if gofmt:
            (bin_dir / 'gofmt').write_text(GOFMT)
            (bin_dir / 'gofmt').chmod(0o755)
        return bin_dir

    def entries(self):
        """The cache's entries, its lock and work folders aside."""
        return sorted(p for p in self.cache.iterdir() if not p.name.startswith('.'))

    def fetches(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    @staticmethod
    def arch():
        return 'arm64' if platform.machine() in ('aarch64', 'arm64') else 'amd64'

    def test_fetched_once_then_taken_from_the_cache(self):
        arch = self.arch()
        first = self.run_helper()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout.strip(), str(self.cache / f'go{VERSION}.linux-{arch}/go/bin'))
        self.assertEqual(self.fetches(), [f'https://go.dev/dl/go{VERSION}.linux-{arch}.tar.gz'])
        again = self.run_helper()
        self.assertEqual(again.stdout, first.stdout)
        self.assertEqual(len(self.fetches()), 1, 'fetched again')
        self.assertEqual([p.name for p in self.entries()], [f'go{VERSION}.linux-{arch}'])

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
        other = self.toolchain('pinned', VERSION)
        run = self.run_helper(PATH=f'{other}:{self.bin}:/usr/bin:/bin')
        self.assertEqual((run.returncode, run.stdout.strip()), (0, str(other)), run.stderr)
        self.assertEqual(self.fetches(), [])

    def test_a_go_that_would_switch_to_the_pin_is_not_taken(self):
        # GOTOOLCHAIN makes a go of another release run, and report, the one it names: probed so, 1.0.0 would pass
        other = self.toolchain('other', '1.0.0', switches_to=VERSION)
        log = self.tmp / 'go.log'
        run = self.run_helper(PATH=f'{other}:{self.bin}:/usr/bin:/bin', GOTOOLCHAIN=f'go{VERSION}', GO_LOG=str(log))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertNotEqual(run.stdout.strip(), str(other))
        self.assertEqual(len(self.fetches()), 1)
        calls = log.read_text().splitlines()
        self.assertTrue(calls and all(' GOTOOLCHAIN=local ' in call for call in calls), calls)

    def test_an_inherited_goroot_is_not_the_toolchains(self):
        # a GOROOT from the caller makes any go take that release's compiler and tools
        other = self.toolchain('pinned', VERSION)
        wrong = self.toolchain('wrong', '1.0.0')
        run = self.run_helper(PATH=f'{other}:{self.bin}:/usr/bin:/bin', GOROOT=str(wrong.parent))
        self.assertEqual((run.returncode, run.stdout.strip()), (0, str(other)), run.stderr)

    def test_a_goroot_saved_in_gos_own_settings_is_not_taken(self):
        # go env -w GOROOT=... outlives the environment: every go would take that release's compiler
        pinned = self.toolchain('pinned', VERSION)
        wrong = self.toolchain('wrong', '1.0.0')
        config = self.tmp / 'config'
        (config / 'go').mkdir(parents=True)
        (config / 'go/env').write_text(f'GOROOT={wrong.parent}\n')
        run = self.run_helper(PATH=f'{pinned}:{self.bin}:/usr/bin:/bin', XDG_CONFIG_HOME=str(config))
        self.assertEqual((run.returncode, run.stdout.strip()), (0, str(pinned)), run.stderr)

    def test_a_go_on_path_is_taken_with_its_own_gofmt(self):
        # a folder of links that holds a go but no gofmt: a later gofmt on PATH would be another release's
        pinned = self.toolchain('pinned', VERSION)
        links = self.tmp / 'links'
        links.mkdir()
        (links / 'go').symlink_to(pinned / 'go')
        run = self.run_helper(PATH=f'{links}:{self.bin}:/usr/bin:/bin')
        self.assertEqual((run.returncode, run.stdout.strip()), (0, str(pinned)), run.stderr)

    def test_a_toolchain_without_gofmt_is_not_taken(self):
        without = self.toolchain('without', VERSION, gofmt=False)
        run = self.run_helper(PATH=f'{without}:{self.bin}:/usr/bin:/bin')
        self.assertNotEqual(run.stdout.strip(), str(without))
        self.assertEqual(run.returncode, 0, run.stderr)
        [entry] = self.entries()
        (entry / 'go/bin/gofmt').unlink()
        again = self.run_helper()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(len(self.fetches()), 2, 'an entry without gofmt was taken')
        self.assertTrue((entry / 'go/bin/gofmt').exists())

    def test_a_relative_cache_gives_an_absolute_folder(self):
        work = self.tmp / 'work'
        work.mkdir()
        run = self.run_helper(cwd=work, KL_GO_CACHE='relative-cache')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), str(work / f'relative-cache/go{VERSION}.linux-{self.arch()}/go/bin'))

    def test_another_go_on_path_is_not_taken(self):
        other = self.toolchain('other', '1.0.0')
        run = self.run_helper(PATH=f'{other}:{self.bin}:/usr/bin:/bin')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertNotEqual(run.stdout.strip(), str(other))
        self.assertEqual(len(self.fetches()), 1)

    def test_an_archive_that_is_not_the_pinned_one_fails(self):
        self.pin('0' * 64)
        run = self.run_helper()
        self.assertEqual((run.returncode, run.stdout), (1, ''))
        self.assertIn('does not match its sha256', run.stderr)
        self.assertIn(f'need Go {VERSION}', run.stderr)
        self.assertEqual(self.entries(), [], 'an entry was left in the cache')
        self.assertEqual(list((self.cache / '.kl-bsp-go-staging').iterdir()), [], 'a stage was left')

    def test_an_offline_host_fails_and_says_why(self):
        run = self.run_helper(OFFLINE='1')
        self.assertEqual((run.returncode, run.stdout), (1, ''))
        self.assertIn('cannot fetch https://go.dev/dl/', run.stderr)
        self.assertIn('put it on PATH', run.stderr)

    def test_a_broken_cache_entry_is_fetched_again(self):
        self.assertEqual(self.run_helper().returncode, 0)
        [entry] = self.entries()
        (entry / 'go/bin/go').write_text(go_script('0.0.1'))
        run = self.run_helper()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(len(self.fetches()), 2)
        self.assertIn(f'go{VERSION}', subprocess.run([str(entry / 'go/bin/go'), 'env', 'GOVERSION'],
                                                     capture_output=True, text=True).stdout)

    def test_the_launcher_checks_run_the_selected_go_after_their_cd(self):
        # a relative cache once named a folder that the check's cd left behind: PATH then gave it another go
        other = self.toolchain('other', '1.0.0')
        log = self.tmp / 'go.log'
        work = self.tmp / 'caller'
        work.mkdir()
        run = subprocess.run(['sh', str(CHECK), str(self.tmp / 'check-work')], capture_output=True, text=True,
                             cwd=work, env=self.env(PATH=f'{other}:{self.bin}:/usr/bin:/bin', GO_LOG=str(log),
                                                    KL_GO_CACHE='relative-cache', GOROOT=str(other.parent)))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        # the check's own commands, the helper's version probes aside
        calls = [call for call in log.read_text().splitlines() if not re.search(' env GO(VERSION|ROOT)$', call)]
        used = {call.split()[0] for call in calls}
        selected = str(work / f'relative-cache/go{VERSION}.linux-{self.arch()}/go/bin')
        self.assertEqual(used, {f'{selected}/go', f'{selected}/gofmt'}, calls)
        self.assertTrue(any(' vet ' in call for call in calls) and any(' test ' in call for call in calls), calls)
        # neither the caller's GOROOT nor a switch of toolchain reaches a go the check runs
        go_calls = [call for call in calls if call.split()[0].endswith('/go')]
        self.assertTrue(all(' GOTOOLCHAIN=local GOROOT= GOENV=off ' in call for call in go_calls), go_calls)

    def test_two_repairs_at_once_keep_a_usable_toolchain(self):
        # a broken entry, repaired by several jobs at once: one fetch, and no job removes another's toolchain
        self.assertEqual(self.run_helper().returncode, 0)
        [entry] = self.entries()
        (entry / 'go/bin/go').write_text(go_script('0.0.1'))
        self.tool('curl', CURL + 'sleep 0.3\ncp "$ARCHIVE" "$out"\n')
        jobs = [subprocess.Popen(['sh', str(HELPER)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 env=self.env()) for _ in range(6)]
        results = [job.communicate() + (job.returncode,) for job in jobs]
        for out, err, rc in results:
            self.assertEqual(rc, 0, err)
            self.assertEqual(subprocess.run([f'{out.strip()}/go', 'env', 'GOVERSION'], capture_output=True,
                                            text=True).stdout.strip(), f'go{VERSION}')
        self.assertEqual(len(self.fetches()), 2, 'the repair was fetched more than once')
        self.assertEqual(self.entries(), [entry])
        self.assertEqual([p.name for p in self.cache.iterdir() if p.name.startswith('.fetch')], [])

    def test_a_fetch_says_so_before_it_starts(self):
        # curl copies what the helper had written to stderr when it ran
        self.tool('curl', CURL + 'cp "$STDERR_FILE" "$CURL_SAW"\ncp "$ARCHIVE" "$out"\n')
        stderr, saw = self.tmp / 'stderr', self.tmp / 'saw'
        with open(stderr, 'w') as err:
            run = subprocess.run(['sh', str(HELPER)], stdout=subprocess.PIPE, stderr=err, text=True,
                                 env=self.env(STDERR_FILE=str(stderr), CURL_SAW=str(saw)))
        self.assertEqual(run.returncode, 0)
        said = saw.read_text()
        self.assertIn(f'fetching Go {VERSION} from https://go.dev/dl/', said)
        self.assertIn(str(self.cache), said)
        self.assertIn('KL_GO_FETCH=0', said)

    def test_no_fetch_when_the_caller_forbids_it(self):
        run = self.run_helper(KL_GO_FETCH='0')
        self.assertEqual((run.returncode, run.stdout), (1, ''))
        self.assertEqual(self.fetches(), [])
        self.assertIn('KL_GO_FETCH=0', run.stderr)
        self.assertIn(f'need Go {VERSION}', run.stderr)
        # a warm cache needs no fetch
        self.assertEqual(self.run_helper().returncode, 0)
        warm = self.run_helper(KL_GO_FETCH='0')
        self.assertEqual(warm.returncode, 0, warm.stderr)

    def start_helper(self, **extra):
        """The helper in the background, reaped when the test ends."""
        job = subprocess.Popen(['sh', str(HELPER)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               env=self.env(**extra), start_new_session=True)
        self.addCleanup(self.reap, job)
        return job

    @staticmethod
    def reap(job):
        """The helper and all it started: a curl that outlived it holds its pipes."""
        try:
            os.killpg(job.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        job.communicate()

    def wait_for_fetch(self, job, seconds=10):
        """Until curl has been called; a helper that ends first fails the test with what it said."""
        end = time.monotonic() + seconds
        while not self.fetches():
            if job.poll() is not None:
                self.fail(f'the helper ended before fetching: {job.communicate()[1]}')
            if time.monotonic() > end:
                self.fail('the helper never fetched')
            time.sleep(0.05)

    def stalled_curl(self):
        """A curl whose transfer never ends: it logs, then waits."""
        self.tool('curl', CURL + 'exec sleep 60\n')

    def test_an_interrupted_fetch_leaves_no_work_folder(self):
        self.stalled_curl()
        job = self.start_helper()
        self.wait_for_fetch(job)
        job.send_signal(signal.SIGTERM)
        job.communicate(timeout=10)
        self.assertNotEqual(job.returncode, 0)
        self.assertEqual(self.entries(), [])
        self.assertEqual([p.name for p in self.cache.rglob('*') if 'stag' in p.name or p.name.startswith('.fetch')
                          if p.is_dir() and any(p.iterdir())], [])

    def test_a_cancelled_or_killed_fetch_frees_the_cache_for_the_next(self):
        # a stalled transfer once kept the lock: curl had it open, and outlived the helper
        for how in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(signal=how.name):
                self.stalled_curl()
                job = self.start_helper()
                self.wait_for_fetch(job)
                os.kill(job.pid, how)                   # the helper alone, not its group
                job.wait(timeout=10)                    # a killed helper's curl may still hold its stderr
                self.assertEqual(job.stdout.read(), '', "the caller's stdout is held by what the helper started")
                self.tool('curl', CURL + 'cp "$ARCHIVE" "$out"\n')
                started = time.monotonic()
                run = subprocess.run(['sh', str(HELPER)], capture_output=True, text=True, env=self.env(),
                                     timeout=30)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertLess(time.monotonic() - started, 5, 'the next job waited for the stalled one')
                shutil.rmtree(self.cache)
                self.log.unlink()

    def test_a_transfer_is_bounded_below_the_lock_wait(self):
        # each try, and all the tries, end before another job stops waiting for the lock
        text = HELPER.read_text()
        call = re.search(r'^curl .*$', text, re.M).group(0)
        tries = 1 + int(re.search(r'--retry (\d+)', call).group(1))
        each = int(re.search(r'--max-time (\d+)', call).group(1))
        wait = int(re.search(r'flock -w (\d+)', text).group(1))
        self.assertLess(tries * each, wait, call)

    def test_old_stages_are_swept_and_nothing_else(self):
        # a caller's cache may hold other tools' files: only this helper's own stages go
        self.cache.mkdir()
        (self.cache / '.fetch.notes').write_text('not ours')
        (self.cache / '.fetch.other-tool').mkdir()
        (self.cache / '.fetch.other-tool/kept').write_text('not ours')
        (self.cache / 'other-tool').mkdir()
        self.stalled_curl()
        job = self.start_helper()
        self.wait_for_fetch(job)
        os.killpg(job.pid, signal.SIGKILL)              # a stage left behind, as a host crash leaves one
        job.communicate(timeout=10)
        self.tool('curl', CURL + 'cp "$ARCHIVE" "$out"\n')
        run = self.run_helper()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual((self.cache / '.fetch.notes').read_text(), 'not ours')
        self.assertEqual((self.cache / '.fetch.other-tool/kept').read_text(), 'not ours')
        self.assertTrue((self.cache / 'other-tool').is_dir())
        stages = [p for p in self.cache.rglob('*') if p.is_dir() and p.parent.name.endswith('staging')]
        self.assertEqual(stages, [], 'a stage was left')

    def test_the_pin_is_data_never_run(self):
        for line in (ROOT / 'host/telemetry/go.pin').read_text().splitlines():
            if line and not line.startswith('#'):
                self.assertRegex(line, r'^[A-Z0-9_]+=[0-9a-f.]+$')
        marker = self.tmp / 'ran'
        self.pin_file.write_text(self.pin_file.read_text() + f'touch {marker}\n')
        self.run_helper()
        self.assertFalse(marker.exists(), 'the pin was run as a script')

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
