#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Hold the QEMU smoke test's verdicts, expected list, command line and gate to their rules, without QEMU."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools/qemu-smoke'))
import smoke  # noqa: E402

RUN = ROOT / 'tools/qemu-smoke/run.sh'
OFF_PASS = '\n'.join(f'QS PASS {c} fine' for c in ('a1', 'a2', 'a3', 'a4')) + '\nQS END\n'
# what rcS writes, as check.sh rcs prints it
RCS = ''.join(f'QS RCS 11.{n} rcS: {step} exited {code}\n'
              for n, (step, code) in enumerate(sorted(smoke.read_expected()['off'])))


def failed(results):
    return [line for ok, line in results if not ok]


class Checks(unittest.TestCase):
    def test_all_pass(self):
        self.assertEqual(failed(smoke.judge_checks('off', OFF_PASS)), [])

    def test_a_failed_check_fails(self):
        text = OFF_PASS.replace('QS PASS a1 fine', 'QS FAIL a1 running: 412:milan-telemetry')
        self.assertEqual(failed(smoke.judge_checks('off', text)), ['a1 running: 412:milan-telemetry'])

    def test_a_missing_check_fails(self):
        text = OFF_PASS.replace('QS PASS a4 fine\n', '')
        self.assertEqual(failed(smoke.judge_checks('off', text)), ['a4 not reported'])

    def test_a_check_twice_fails(self):
        self.assertEqual(failed(smoke.judge_checks('off', OFF_PASS + 'QS PASS a2 again\n')), ['a2 printed twice'])

    def test_a_check_of_another_mode_fails(self):
        self.assertEqual(failed(smoke.judge_checks('off', OFF_PASS + 'QS PASS b1 x\n')), ['b1 is not a check of off'])

    def test_a_console_line_is_not_a_check(self):
        text = '[   80.1] virtio_net virtio1 usb0: renamed from eth1\n' + OFF_PASS
        self.assertEqual(failed(smoke.judge_checks('off', text)), [])


class Bites(unittest.TestCase):
    def test_a_bite_passes_when_its_check_fails(self):
        self.assertTrue(smoke.judge_bite('bite-off', 'QS FAIL a1 running\nQS PASS a2 x\n')[0])
        self.assertTrue(smoke.judge_bite('bite-on', 'QS FAIL b2 no nft table inet telemetry\n')[0])

    def test_a_bite_that_passes_fails(self):
        ok, line = smoke.judge_bite('bite-off', 'QS PASS a1 no milan-telemetryd\n')
        self.assertFalse(ok)
        self.assertIn('does not bite', line)

    def test_a_silent_bite_fails(self):
        self.assertFalse(smoke.judge_bite('bite-on', 'QS END\n')[0])


class Expected(unittest.TestCase):
    def write(self, text):
        tmp = tempfile.NamedTemporaryFile('w', suffix='-expected', delete=False)
        self.addCleanup(os.unlink, tmp.name)
        tmp.write(text)
        tmp.close()
        return Path(tmp.name)

    def test_the_shipped_list(self):
        want = smoke.read_expected()
        for diag in ('off', 'on'):
            self.assertIn(('ordinary S02provision', 1), want[diag])

    def test_diag_on_alone(self):
        want = smoke.read_expected(self.write('# a comment\non  1  modprobe x  --  the M4F\n'))
        self.assertEqual(want, {'off': set(), 'on': {('modprobe x', 1)}})

    def test_a_malformed_line_is_refused(self):
        for line in ('both 1 ordinary S03cpufreq\n', 'maybe 1 ordinary S03cpufreq -- why\n',
                     'both x ordinary S03cpufreq -- why\n', 'both 1 ordinary S03cpufreq --  \n'):
            with self.subTest(line=line), self.assertRaises(ValueError):
                smoke.read_expected(self.write(line))


class RcsFailures(unittest.TestCase):
    expected = smoke.read_expected()

    def test_exactly_the_list(self):
        self.assertTrue(smoke.judge_rcs('off', RCS, self.expected)[0])

    def test_an_unlisted_failure(self):
        ok, line = smoke.judge_rcs('off', RCS + 'QS RCS 40.2 rcS: ordinary S40network exited 1\n', self.expected)
        self.assertFalse(ok)
        self.assertIn('unexpected: ordinary S40network exited 1', line)

    def test_a_listed_step_that_passes(self):
        ok, line = smoke.judge_rcs('off', RCS.split('\n', 1)[1], self.expected)
        self.assertFalse(ok)
        self.assertIn('expected but did not fail', line)

    def test_another_exit_code(self):
        text = RCS.replace('exited 1', 'exited 2', 1)
        self.assertFalse(smoke.judge_rcs('off', text, self.expected)[0])

    def test_a_line_rcs_does_not_write(self):
        self.assertFalse(smoke.judge_rcs('off', RCS + 'QS RCS something else\n', self.expected)[0])


class Console(unittest.TestCase):
    def test_clean(self):
        self.assertTrue(smoke.judge_console(1, 'Welcome to Buildroot\nbosphorus login: ', 51.0)[0])

    def test_panic_oops_bug(self):
        for line in ('Kernel panic - not syncing: Attempted to kill init!', 'Internal error: Oops: 96000004',
                     'BUG: scheduling while atomic'):
            with self.subTest(line=line):
                self.assertFalse(smoke.judge_console(1, f'x\n[ 3.1] {line}\n', 51.0)[0])

    def test_no_login(self):
        self.assertFalse(smoke.judge_console(2, 'Welcome to Buildroot\n', None)[0])


class Cmdline(unittest.TestCase):
    def test_the_release_arguments(self):
        words = smoke.release_cmdline((ROOT / 'build-tdm8-uac2-pb2.sh').read_text()).split()
        for w in ('console=ttyS3,115200n8', 'root=/dev/mmcblk1p2', 'ro', 'net.ifnames=0',
                  'isolcpus=domain,managed_irq,1-3', 'nohz_full=1-3', 'panic=5', 'earlycon=pl011,mmio32,0x9000000'):
            self.assertIn(w, words)
        self.assertFalse([w for w in words if w.startswith('rauc.slot=') or '0x02800000' in w])

    def test_no_arguments_found(self):
        with self.assertRaises(ValueError):
            smoke.release_cmdline('')


class Gate(unittest.TestCase):
    def run_sh(self, path=os.environ['PATH'], **env):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = {'PATH': path, 'HOME': tmp.name, 'RUNNER_TEMP': tmp.name, 'RUNNER_TOOL_CACHE': tmp.name}
        return subprocess.run(['bash', str(RUN)], env={**base, **env}, capture_output=True, text=True,
                              timeout=60)

    def test_skipped_on_a_hosted_runner(self):
        r = self.run_sh(RUNNER_ENVIRONMENT='github-hosted')
        self.assertEqual(r.returncode, 0)
        self.assertIn('qemu-smoke: skipped: GitHub-hosted runner', r.stdout)

    def test_never_skipped_elsewhere(self):
        for env in ({}, {'RUNNER_ENVIRONMENT': 'self-hosted'}, {'ACT': 'false', 'RUNNER_ENVIRONMENT': 'github-hosted'}):
            with self.subTest(env=env):
                r = self.run_sh(**env)
                self.assertEqual(r.returncode, 1)
                self.assertIn('not skipped', r.stderr)
                self.assertNotIn('skipped:', r.stdout)

    def test_act_runs_and_meets_the_qemu_pin(self):
        with tempfile.TemporaryDirectory() as fake:
            for name in ('qemu-system-aarch64', 'qemu-img'):
                tool = Path(fake) / name
                tool.write_text('#!/bin/sh\necho "QEMU emulator version 0.0"\n')
                tool.chmod(0o755)
            r = self.run_sh(path=f'{fake}:{os.environ["PATH"]}', ACT='true', RUNNER_ENVIRONMENT='github-hosted')
        self.assertEqual(r.returncode, 1)
        self.assertIn('qemu-smoke: running: ACT=true', r.stdout)
        self.assertIn("not qemu.pin's QEMU_SYSTEM_SHA256", r.stderr)


if __name__ == '__main__':
    unittest.main()
