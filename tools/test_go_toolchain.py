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


def go_script(version):
    """A stand-in go, as Go's own behaves: 'env GOVERSION' prints version, 'env CGO_ENABLED' 0, and
    'build ... -o FILE ...' leaves a FILE. Each call is logged to GO_LOG, when the caller's environment still holds
    it, with the go's own path and the GOROOT whose compiler it would take: GOROOT, else one saved by go env -w
    unless GOENV=off, else the folder above its own bin."""
    return ('#!/bin/sh\n'
            'saved=$( [ "${GOENV:-}" = off ] || sed -n "s/^GOROOT=//p" "${XDG_CONFIG_HOME:-$HOME/.config}/go/env" 2>/dev/null)\n'
            'own=$(cd "$(dirname "$0")/.." && pwd)\n'
            '[ -z "${GO_LOG:-}" ] || echo "$0 compiler=${GOROOT:-${saved:-$own}} GOTOOLCHAIN=${GOTOOLCHAIN:-}'
            ' GOENV=${GOENV:-} GOFLAGS=${GOFLAGS:-} GOOS=${GOOS:-} CGO_CFLAGS=${CGO_CFLAGS:-} $*" >> "$GO_LOG"\n'
            'case "$1 ${2:-}" in\n'
            f'"env GOVERSION") echo go{version} ;;\n'
            '"env CGO_ENABLED") echo 0 ;;\n'
            '"build "*) while [ $# -gt 1 ]; do [ "$1" != -o ] || echo stand-in > "$2"; shift; done ;;\n'
            'esac\n')


# A stand-in curl's first lines: OUT is what -o names, URL the last argument, whatever options come first. With
# STALL set, its transfer never ends.
CURL = ('#!/bin/sh\nfor a; do url=$a; done\nwhile [ $# -gt 0 ]; do [ "$1" != -o ] || out=$2; shift; done\n'
        'echo "$url" >> "$CURL_LOG"\n[ -z "${STALL:-}" ] || exec sleep 60\n')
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
        # curl ... -o OUT URL: copies the stand-in archive, logs the URL; offline when told so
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

    def toolchain(self, name, version):
        """A Go installation of its own, NAME/bin/go and gofmt, as a PATH or a GOROOT may name one."""
        bin_dir = self.tmp / name / 'bin'
        bin_dir.mkdir(parents=True)
        for tool, text in (('go', go_script(version)), ('gofmt', GOFMT)):
            (bin_dir / tool).write_text(text)
            (bin_dir / tool).chmod(0o755)
        return bin_dir

    def root(self, cache=None):
        """The GOROOT the helper prints for a cache."""
        return (cache or self.cache) / f'go{VERSION}.linux-{self.arch()}/go'

    def entries(self):
        """The cache's entries, the helper's own .kl-go-tmp aside."""
        return sorted(p for p in self.cache.iterdir() if not p.name.startswith('.'))

    def stages(self):
        """What fetches have left in .kl-go-tmp, its lock aside."""
        tmp = self.cache / '.kl-go-tmp'
        return sorted(p.name for p in tmp.iterdir() if p.name != 'lock') if tmp.exists() else []

    def fetches(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    @staticmethod
    def arch():
        return 'arm64' if platform.machine() in ('aarch64', 'arm64') else 'amd64'

    def test_fetched_once_then_taken_from_the_cache(self):
        arch = self.arch()
        first = self.run_helper()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout.strip(), str(self.root()))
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

    def test_no_go_on_path_is_ever_taken(self):
        # a go of the pinned version on PATH may be built otherwise, or switch, or take a GOROOT of its own
        on_path = self.toolchain('on-path', VERSION)
        path = f'{on_path}:{self.bin}:/usr/bin:/bin'
        offline = self.run_helper(PATH=path, KL_GO_FETCH='0')
        self.assertEqual((offline.returncode, offline.stdout), (1, ''), offline.stderr)
        run = self.run_helper(PATH=path)
        self.assertEqual((run.returncode, run.stdout.strip()), (0, str(self.root())), run.stderr)
        self.assertEqual(len(self.fetches()), 1)

    def test_the_callers_go_settings_never_reach_the_version_probe(self):
        # a GOROOT, exported or saved by go env -w, a toolchain switch or GOFLAGS: each would change what go reports
        wrong = self.toolchain('wrong', '1.0.0')
        config = self.tmp / 'config'
        (config / 'go').mkdir(parents=True)
        (config / 'go/env').write_text(f'GOROOT={wrong.parent}\n')
        log = self.tmp / 'go.log'
        self.assertEqual(self.run_helper().returncode, 0)
        run = self.run_helper(GOROOT=str(wrong.parent), XDG_CONFIG_HOME=str(config), GOTOOLCHAIN='go1.0.0',
                              GOFLAGS='-tags=wrong', GO_LOG=str(log))
        self.assertEqual((run.returncode, run.stdout.strip()), (0, str(self.root())), run.stderr)
        # the probe runs in an environment of its own: not even GO_LOG reaches it
        self.assertFalse(log.exists(), log.read_text() if log.exists() else '')

    def test_a_toolchain_without_gofmt_is_not_taken(self):
        self.assertEqual(self.run_helper().returncode, 0)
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
        self.assertEqual(run.stdout.strip(), str(self.root(work / 'relative-cache')))

    def test_an_archive_that_is_not_the_pinned_one_fails(self):
        self.pin('0' * 64)
        run = self.run_helper()
        self.assertEqual((run.returncode, run.stdout), (1, ''))
        self.assertIn('does not match its sha256', run.stderr)
        self.assertIn(f'need Go {VERSION}', run.stderr)
        self.assertEqual(self.entries(), [], 'an entry was left in the cache')
        self.assertEqual(self.stages(), [], 'a stage was left')

    def test_an_offline_host_fails_and_says_why(self):
        run = self.run_helper(OFFLINE='1')
        self.assertEqual((run.returncode, run.stdout), (1, ''))
        self.assertIn('cannot fetch https://go.dev/dl/', run.stderr)
        self.assertIn('fill its cache', run.stderr)

    def test_a_broken_cache_entry_is_fetched_again(self):
        self.assertEqual(self.run_helper().returncode, 0)
        [entry] = self.entries()
        (entry / 'go/bin/go').write_text(go_script('0.0.1'))
        run = self.run_helper()
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(len(self.fetches()), 2)
        self.assertIn(f'go{VERSION}', subprocess.run([str(entry / 'go/bin/go'), 'env', 'GOVERSION'],
                                                     capture_output=True, text=True).stdout)

    def logging_archive(self):
        """The stand-in archive, its go and gofmt logging to a fixed file: the check passes them no GO_LOG."""
        log = self.tmp / 'go.log'
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode='w:gz') as tar:
            for name, text in (('go/bin/go', go_script(VERSION)), ('go/bin/gofmt', GOFMT)):
                text = text.replace('#!/bin/sh\n', f'#!/bin/sh\nGO_LOG={log}\n', 1)
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(text), 0o755
                tar.addfile(info, io.BytesIO(text.encode()))
        self.archive.write_bytes(out.getvalue())
        self.pin(hashlib.sha256(self.archive.read_bytes()).hexdigest())
        return log

    def test_the_launcher_checks_run_the_pinned_go_after_their_cd(self):
        # a relative cache once named a folder that the check's cd left behind: PATH then gave it another go
        log = self.logging_archive()
        other = self.toolchain('other', '1.0.0')
        caller = self.tmp / 'caller'
        caller.mkdir()
        run = subprocess.run(['sh', str(CHECK), str(self.tmp / 'check-work')], capture_output=True, text=True,
                             cwd=caller, env=self.env(PATH=f'{other}:{self.bin}:/usr/bin:/bin',
                                                      KL_GO_CACHE='relative-cache'))
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        calls = [call for call in log.read_text().splitlines() if not call.endswith(' env GOVERSION')]
        root = self.root(caller / 'relative-cache')
        self.assertEqual({call.split()[0] for call in calls}, {f'{root}/bin/go', f'{root}/bin/gofmt'}, calls)
        self.assertTrue(any(' vet ' in call for call in calls) and any(' test ' in call for call in calls), calls)

    def test_no_go_setting_of_the_callers_reaches_the_launcher_checks(self):
        # a GOROOT saved by go env -w once gave the pinned go another release's compiler and vet
        log = self.logging_archive()
        wrong = self.toolchain('wrong', '1.0.0')
        config = self.tmp / 'config'
        (config / 'go').mkdir(parents=True)
        (config / 'go/env').write_text(f'GOROOT={wrong.parent}\n')
        for extra in ({'XDG_CONFIG_HOME': str(config)},
                      {'GOROOT': str(wrong.parent), 'GOTOOLCHAIN': 'go1.0.0', 'GOFLAGS': '-tags=wrong',
                       'GOOS': 'plan9', 'CGO_CFLAGS': '-DWRONG', 'GOENV': str(config / 'go/env')}):
            with self.subTest(settings=sorted(extra)):
                if log.exists():
                    log.unlink()
                run = subprocess.run(['sh', str(CHECK), str(self.tmp / 'check-work')], capture_output=True,
                                     text=True, env=self.env(**extra))
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                go_calls = [call for call in log.read_text().splitlines()
                            if call.split()[0].endswith('/go') and not call.endswith(' env GOVERSION')]
                self.assertTrue(go_calls)
                # the pinned compiler, no switch, no saved settings, only the check's own flags and targets
                clean = (re.escape(f' compiler={self.root()} GOTOOLCHAIN=local GOENV=off GOFLAGS=-mod=vendor ')
                         + r'GOOS=(darwin|windows)? CGO_CFLAGS= ')
                for call in go_calls:
                    self.assertRegex(call, clean)

    def test_two_repairs_at_once_keep_a_usable_toolchain(self):
        # a broken entry, repaired by several jobs at once: each fetches, and each is given the one entry placed
        self.assertEqual(self.run_helper().returncode, 0)
        [entry] = self.entries()
        (entry / 'go/bin/go').write_text(go_script('0.0.1'))
        self.tool('curl', CURL + 'sleep 0.3\ncp "$ARCHIVE" "$out"\n')
        jobs = [subprocess.Popen(['sh', str(HELPER)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 env=self.env()) for _ in range(6)]
        results = [job.communicate() + (job.returncode,) for job in jobs]
        for out, err, rc in results:
            self.assertEqual(rc, 0, err)
            self.assertEqual(out.strip(), str(self.root()))
        self.assertEqual(subprocess.run([str(self.root() / 'bin/go'), 'env', 'GOVERSION'], capture_output=True,
                                        text=True).stdout.strip(), f'go{VERSION}')
        self.assertEqual(self.entries(), [entry])
        self.assertEqual(self.stages(), [], 'a work folder was left')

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

    def test_an_interrupted_fetch_leaves_no_work_folder(self):
        # ^C reaches the helper and its curl alike
        job = self.start_helper(STALL='1')
        self.wait_for_fetch(job)
        os.killpg(job.pid, signal.SIGINT)
        job.communicate(timeout=10)
        self.assertNotEqual(job.returncode, 0)
        self.assertEqual(self.entries(), [])
        self.assertEqual(self.stages(), [])

    def test_a_stalled_fetch_holds_up_no_other_job(self):
        # a stalled transfer once kept the cache's lock, even once the helper was cancelled or killed
        stalled = self.start_helper(STALL='1')
        self.wait_for_fetch(stalled)
        try:
            run = subprocess.run(['sh', str(HELPER)], capture_output=True, text=True, env=self.env(), timeout=10)
        except subprocess.TimeoutExpired:
            self.fail('the next job waited for the stalled one')
        self.assertEqual((run.returncode, run.stdout.strip()), (0, str(self.root())), run.stderr)
        # the stalled helper killed alone, its curl living on: the caller's stdout is not held, the cache is kept
        os.kill(stalled.pid, signal.SIGKILL)
        stalled.wait(timeout=10)
        self.assertEqual(stalled.stdout.read(), '', "the caller's stdout is held by what the helper started")
        warm = self.run_helper(KL_GO_FETCH='0')
        self.assertEqual((warm.returncode, warm.stdout.strip()), (0, str(self.root())), warm.stderr)

    def test_a_transfer_is_bounded(self):
        # a stall ends within half a minute, any transfer within 5; a retry would multiply both
        call = re.search(r'^curl .*\n.*$', HELPER.read_text(), re.M).group(0)
        for option in ('--fail', '--speed-limit', '--speed-time 30', '--connect-timeout 20'):
            self.assertIn(option, call)
        self.assertLessEqual(int(re.search(r'--max-time (\d+)', call).group(1)), 300, call)
        self.assertNotIn('--retry', call)

    def test_only_the_helpers_own_old_work_folders_are_swept(self):
        # a caller's cache may hold other tools' files; a live fetch's folder is young
        self.cache.mkdir()
        tmp = self.cache / '.kl-go-tmp'
        tmp.mkdir()
        kept = (self.cache / '.fetch.notes', self.cache / '.fetch.other-tool/kept', self.cache / 'other-tool/kept',
                tmp / 'notes', tmp / 'fetch.1.live/go.tar.gz')
        for path in kept:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('not to sweep')
        old = tmp / 'fetch.2.killed'
        (old / 'entry/go/bin').mkdir(parents=True)
        hour_ago = time.time() - 2 * 3600
        for path in (old / 'entry/go/bin', old / 'entry/go', old / 'entry', old):
            os.utime(path, (hour_ago, hour_ago))
        run = self.run_helper()
        self.assertEqual(run.returncode, 0, run.stderr)
        for path in kept:
            self.assertTrue(path.exists(), f'{path} was swept')
        self.assertFalse(old.exists(), 'a killed fetch was left')

    def test_a_pin_without_a_well_formed_sha256_says_so(self):
        # a pin given by KL_GO_PIN is not the repository's, which a test holds to its form
        for line in ('', 'not-a-digest'):
            with self.subTest(line=line):
                self.pin_file.write_text(f'GO_VERSION={VERSION}\nGO_SHA256_AMD64={line}\nGO_SHA256_ARM64={line}\n')
                run = self.run_helper()
                self.assertEqual(run.returncode, 1)
                self.assertIn('pins no sha256 for linux-', run.stderr)
                self.assertEqual(self.fetches(), [], 'fetched with no sha256 to check it against')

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
