#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Hold the QEMU smoke test to its rules without QEMU: the verdicts, check.sh's probes on a stand-in root, the
expected list, the kernel's rules, the card, QEMU's lifecycle, the gate and the workflow."""
import contextlib
import hashlib
import io
import lzma
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools/qemu-smoke'))
import smoke  # noqa: E402

RUN = ROOT / 'tools/qemu-smoke/run.sh'
CHECK = ROOT / 'tools/qemu-smoke/check.sh'
WORKFLOW = ROOT / '.github/workflows/qemu-smoke.yml'
END = 'QS END\nQS-DONE-0\n'
OFF_PASS = ''.join(f'QS PASS {c} fine\n' for c in smoke.CHECKS['off']) + END
# what rcS writes, as check.sh rcs prints it
RCS = ''.join(f'QS RCS 11.{n} rcS: {step} exited {code}\n'
              for n, (step, code) in enumerate(sorted(smoke.read_expected()['off']))) + END
BITE = 'QS PASS a1 none\nQS STEP plant ok started\nQS FAIL a1 running\nQS STEP restore ok stopped\nQS PASS a1 none\n'


def failed(results):
    return [line for ok, line in results if not ok]


class Framing(unittest.TestCase):
    def test_one_end_last_and_exit_0(self):
        self.assertIsNone(smoke.framing('off', OFF_PASS))

    def test_bad_frames(self):
        for name, text in (('no end', OFF_PASS.replace('QS END\n', '')),
                           ('two ends', OFF_PASS.replace('QS END\n', 'QS END\nQS END\n')),
                           ('end not last', 'QS END\n' + OFF_PASS.replace('QS END\n', '')),
                           ('exit 1', OFF_PASS.replace('QS-DONE-0', 'QS-DONE-1')),
                           ('no trailer', OFF_PASS.replace('QS-DONE-0\n', ''))):
            with self.subTest(name):
                self.assertIsNotNone(smoke.framing('off', text))
                self.assertTrue(failed(smoke.judge_checks('off', text)))


class Checks(unittest.TestCase):
    def test_all_pass(self):
        self.assertEqual(failed(smoke.judge_checks('off', OFF_PASS)), [])

    def test_a_failed_check_fails(self):
        text = OFF_PASS.replace('QS PASS a1 fine', 'QS FAIL a1 running: 412:milan-telemetry')
        self.assertEqual(failed(smoke.judge_checks('off', text)), ['a1 running: 412:milan-telemetry'])

    def test_a_missing_check_fails(self):
        text = OFF_PASS.replace('QS PASS a5 fine\n', '')
        self.assertEqual(failed(smoke.judge_checks('off', text)), ['a5 not reported'])

    def test_a_check_twice_fails(self):
        text = OFF_PASS.replace('QS END', 'QS PASS a2 again\nQS END')
        self.assertEqual(failed(smoke.judge_checks('off', text)), ['a2 printed twice'])

    def test_a_foreign_line_fails(self):
        for line in ('QS PASS b1 x', 'QS STEP plant ok x', 'QS PASS usage x'):
            with self.subTest(line=line):
                self.assertTrue(failed(smoke.judge_checks('off', OFF_PASS.replace('QS END', f'{line}\nQS END'))))

    def test_d1_and_nothing_else(self):
        self.assertEqual(failed(smoke.judge_checks('diag-on', 'QS PASS d1 DIAG=1\n' + END)), [])
        self.assertTrue(failed(smoke.judge_checks('diag-on', 'QS PASS x1 DIAG=1\n' + END)))

    def test_b0_fails_every_b_check(self):
        self.assertEqual(len(failed(smoke.judge_checks('on', 'QS FAIL b0 no stand-in\n' + END))), 7)

    def test_a_console_line_is_not_a_check(self):
        text = '[   80.1] virtio_net virtio1 usb0: renamed from eth1\n' + OFF_PASS
        self.assertEqual(failed(smoke.judge_checks('off', text)), [])


class Bites(unittest.TestCase):
    def test_the_whole_sequence(self):
        self.assertTrue(smoke.judge_bite('bite-off', BITE + END)[0])

    def test_every_broken_sequence_fails(self):
        cases = {
            'failed before the plant': BITE.replace('QS PASS a1 none', 'QS FAIL a1 x', 1),
            'the plant failed': BITE.replace('plant ok', 'plant fail'),
            'does not bite': BITE.replace('QS FAIL a1 running', 'QS PASS a1 none'),
            'the restore failed': BITE.replace('restore ok', 'restore fail'),
            'fails after the restore': BITE[:BITE.rindex('QS PASS')] + 'QS FAIL a1 running\n',
            'unexpected lines': BITE.replace('QS STEP restore ok stopped\n', ''),
        }
        for why, text in cases.items():
            with self.subTest(why):
                ok, line = smoke.judge_bite('bite-off', text + END)
                self.assertFalse(ok)
                self.assertIn(why, line)

    def test_another_checks_lines_fail(self):
        self.assertFalse(smoke.judge_bite('bite-on', BITE + END)[0])

    def test_unframed_fails(self):
        self.assertFalse(smoke.judge_bite('bite-off', BITE + 'QS END\nQS-DONE-1\n')[0])
        self.assertFalse(smoke.judge_bite('bite-off', 'QS END\nQS-DONE-0\n')[0])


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
            self.assertEqual(want[diag][('ordinary S02provision', 1)], 1)

    def test_diag_on_alone(self):
        want = smoke.read_expected(self.write('# a comment\non  1  modprobe x  --  the M4F\n'))
        self.assertEqual(want, {'off': {}, 'on': {('modprobe x', 1): 1}})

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
        text = 'QS RCS 40.2 rcS: ordinary S40network exited 1\n' + RCS
        ok, line = smoke.judge_rcs('off', text, self.expected)
        self.assertFalse(ok)
        self.assertIn('unexpected: ordinary S40network exited 1', line)

    def test_a_listed_step_that_passes(self):
        ok, line = smoke.judge_rcs('off', RCS.split('\n', 1)[1], self.expected)
        self.assertFalse(ok)
        self.assertIn('expected but did not fail', line)

    def test_a_listed_step_that_fails_twice(self):
        ok, line = smoke.judge_rcs('off', RCS.split('\n', 1)[0] + '\n' + RCS, self.expected)
        self.assertFalse(ok)
        self.assertIn('x2', line)

    def test_another_exit_code(self):
        self.assertFalse(smoke.judge_rcs('off', RCS.replace('exited 1', 'exited 2', 1), self.expected)[0])

    def test_a_line_rcs_does_not_write(self):
        self.assertFalse(smoke.judge_rcs('off', 'QS RCS something else\n' + RCS, self.expected)[0])

    def test_unframed(self):
        self.assertFalse(smoke.judge_rcs('off', RCS.replace('QS-DONE-0', 'QS-DONE-2'), self.expected)[0])


class Console(unittest.TestCase):
    def test_clean(self):
        self.assertTrue(smoke.judge_console(1, 'Welcome to Buildroot\nbosphorus login: ', 51.0)[0])
        self.assertTrue(smoke.judge_console(1, 'bosphorus login: ', float(smoke.LOGIN_BOUND_S))[0])

    def test_the_agreed_bound(self):
        self.assertEqual(smoke.LOGIN_BOUND_S, 180)
        self.assertFalse(smoke.judge_console(1, 'bosphorus login: ', 180.5)[0])

    def test_panic_oops_bug(self):
        for line in ('Kernel panic - not syncing: Attempted to kill init!', 'Internal error: Oops: 96000004',
                     'BUG: scheduling while atomic'):
            with self.subTest(line=line):
                self.assertFalse(smoke.judge_console(1, f'x\n[ 3.1] {line}\n', 51.0)[0])

    def test_no_login(self):
        self.assertFalse(smoke.judge_console(2, 'Welcome to Buildroot\n', None)[0])

    def test_dmesg(self):
        self.assertTrue(smoke.judge_dmesg(1, '[ 1.0] Booting Linux\nQS-DONE-0\n')[0])
        for text in ('[ 9.1] WARNING: CPU: 0 PID: 1 at x\nQS-DONE-0\n', '[ 9.1] BUG: y\nQS-DONE-0\n',
                     '[ 1.0] fine\nQS-DONE-1\n'):
            with self.subTest(text=text):
                self.assertFalse(smoke.judge_dmesg(1, text)[0])


class Totals(unittest.TestCase):
    def test_every_line_a_passing_run_prints(self):
        # per boot c0-c3; a0-a5, d1 and two bites; b1-b6 and two bites; then c4
        self.assertEqual(smoke.expected_lines(), 4 + 6 + 1 + 2 + 4 + 6 + 2 + 1)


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


class KernelRules(unittest.TestCase):
    script = (ROOT / 'build-tdm8-uac2-pb2.sh').read_text()
    fragment = (ROOT / 'tools/qemu-smoke/qemu-virt.config').read_text()

    def parts(self):
        return [(ROOT / p).read_text() for p in smoke.release_rules(self.script)[0]]

    def test_the_release_rules(self):
        parts, refuse, require = smoke.release_rules(self.script)
        self.assertEqual(parts, ['res/kernel/bosphorus_am62x_defconfig', 'res/kernel/board-pb2-sk.config'])
        self.assertIn('CONFIG_PREEMPT_LAZY', refuse)
        self.assertIn('CONFIG_NF_CONNTRACK', refuse)
        self.assertIn('CONFIG_PREEMPT_RT', require)
        self.assertIn('CONFIG_NO_HZ_FULL', require)

    def test_the_shipped_fragment(self):
        self.assertEqual(smoke.fragment_problems(self.fragment, self.parts()), [])

    def test_a_fragment_may_not_decide_for_the_release(self):
        for line in ('CONFIG_NF_TABLES_INET=y', '# CONFIG_PREEMPT_RT is not set', 'CONFIG_CGROUPS=y',
                     'CONFIG_SND_SOC_KL_TDM8_DUMMY=y', 'CONFIG_TI_SCI_PROTOCOL=n'):
            with self.subTest(line=line):
                self.assertTrue(smoke.fragment_problems(self.fragment + line + '\n', self.parts()))

    def test_kernel_rules_fails_on_such_a_fragment(self):
        with tempfile.TemporaryDirectory() as tmp:
            frag = Path(tmp) / 'qemu-virt.config'
            frag.write_text(self.fragment + 'CONFIG_NF_TABLES_INET=y\n')
            err, out = io.StringIO(), io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                rc = smoke.main(['kernel-rules', '--release-script', str(ROOT / 'build-tdm8-uac2-pb2.sh'),
                                 '--fragment', str(frag)])
        self.assertEqual(rc, 1)
        self.assertIn('CONFIG_NF_TABLES_INET is denied', err.getvalue())
        self.assertEqual(out.getvalue(), '')

    def test_kernel_rules_prints_the_rules(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = smoke.main(['kernel-rules', '--release-script', str(ROOT / 'build-tdm8-uac2-pb2.sh'),
                             '--fragment', str(ROOT / 'tools/qemu-smoke/qemu-virt.config')])
        self.assertEqual(rc, 0)
        self.assertEqual([line.split()[0] for line in out.getvalue().splitlines()], ['PARTS', 'REFUSE', 'REQUIRE'])


class Card(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.cache = self.tmp / 'cache'
        self.data = b'\1' * 4096 + bytes(3 << 20) + b'\2' * 100
        self.xz = self.tmp / 'served.img.xz'
        self.xz.write_bytes(lzma.compress(self.data))
        self.sha = hashlib.sha256(self.xz.read_bytes()).hexdigest()

    def pin(self, sha, url=''):
        pin = self.tmp / 'card.pin'
        pin.write_text(f'CARD_VERSION=t\nCARD_NAME=sdcard-t.img.xz\nCARD_SHA256={sha}\nCARD_URL={url}\n')
        return pin

    def test_no_card_and_no_url_fails(self):
        with self.assertRaisesRegex(smoke.CardError, 'not in the tool cache'):
            smoke.take_card(self.pin(self.sha), self.cache)

    def test_a_download_with_another_sha_is_not_kept(self):
        with self.assertRaisesRegex(smoke.CardError, 'not kept'):
            smoke.take_card(self.pin('0' * 64, self.xz.as_uri()), self.cache)
        self.assertEqual(list((self.cache / 'kl-bsp-card').iterdir()), [])

    def test_a_download_at_the_pin_is_kept(self):
        card, _ = smoke.take_card(self.pin(self.sha, self.xz.as_uri()), self.cache)
        self.assertEqual(card, self.cache / 'kl-bsp-card' / f'{self.sha}.img.xz')
        self.assertEqual(sorted(p.name for p in card.parent.iterdir()), [card.name])

    def test_a_cached_card_with_another_sha_fails(self):
        card = self.cache / 'kl-bsp-card' / f'{self.sha}.img.xz'
        card.parent.mkdir(parents=True)
        card.write_bytes(b'not the card')
        with self.assertRaisesRegex(smoke.CardError, 'has sha256'):
            smoke.take_card(self.pin(self.sha), self.cache)

    def test_decompressed_sparse_and_read_only(self):
        out = self.tmp / 'card.img'
        self.assertEqual(smoke.decompress_sparse(self.xz, out), hashlib.sha256(self.data).hexdigest())
        self.assertEqual(out.read_bytes(), self.data)
        self.assertEqual(out.stat().st_mode & 0o777, 0o444)
        self.assertLess(out.stat().st_blocks * 512, len(self.data))

    def test_a_missing_card_fails_the_run(self):
        args = mock.Mock(work=self.tmp / 'work', card_pin=self.pin(self.sha), cache=self.cache)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(smoke.run_boots(args), 1)
        self.assertIn('qemu-smoke: FAIL setup:', out.getvalue())
        self.assertNotIn('qemu-smoke: PASS', out.getvalue())


class Qemu(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.args = mock.Mock(work=self.tmp, kernel=self.tmp / 'Image', check_disk=self.tmp / 'qs.ext4',
                              cmdline='console=ttyS3', qemu='qemu-system-aarch64')

    def test_the_card_is_behind_its_overlay(self):
        argv = smoke.machine(self.args, self.tmp / 'card.qcow2', self.tmp / 's.sock', 1)
        self.assertFalse([a for a in argv if 'card.img' in a])
        self.assertIn(f'if=none,id=sd,file={self.tmp / "card.qcow2"},format=qcow2', argv)
        self.assertIn(f'if=none,id=qs,file={self.tmp / "qs.ext4"},format=raw,readonly=on', argv)
        self.assertIn(f'file:{self.tmp / "pl011-1.log"}', argv)

    def boot_with(self, qemu):
        self.args.qemu = str(qemu)
        lines = []
        with mock.patch.object(smoke, 'QEMU_START_S', 1):
            clean = smoke.boot(self.args, self.tmp / 'card.qcow2', self.tmp / 'virt.dtb', 1, 'off', ('rcs',),
                               smoke.read_expected(), lambda ok, line: lines.append((ok, line)),
                               time.monotonic() + 60)
        return clean, lines

    def test_a_qemu_without_a_console_is_killed_and_reaped(self):
        qemu = self.tmp / 'qemu'
        qemu.write_text(f'#!/bin/sh\necho $$ > {self.tmp}/pid\nexec sleep 60\n')
        qemu.chmod(0o755)
        clean, lines = self.boot_with(qemu)
        self.assertFalse(clean)
        self.assertIn('opened no console', failed(lines)[0])
        pid = int((self.tmp / 'pid').read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_a_qemu_that_cannot_start_fails(self):
        clean, lines = self.boot_with(self.tmp / 'no-such-qemu')
        self.assertFalse(clean)
        self.assertEqual(len(failed(lines)), 2)


class Gate(unittest.TestCase):
    def run_sh(self, path=os.environ['PATH'], **env):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = {'PATH': path, 'HOME': tmp.name, 'RUNNER_TEMP': tmp.name, 'RUNNER_TOOL_CACHE': tmp.name}
        return subprocess.run(['bash', str(RUN)], env={**base, **env}, capture_output=True, text=True,
                              timeout=60)

    def test_never_skipped_and_never_on_a_hosted_runner(self):
        for env in ({}, {'RUNNER_ENVIRONMENT': 'self-hosted'}, {'RUNNER_ENVIRONMENT': 'github-hosted'},
                    {'ACT': 'false'}, {'ACT': 'true', 'RUNNER_ENVIRONMENT': 'github-hosted'}):
            with self.subTest(env=env):
                r = self.run_sh(**env)
                self.assertEqual(r.returncode, 1)
                self.assertIn('qemu-smoke: FAIL', r.stderr)
                self.assertNotIn('running:', r.stdout)
                self.assertNotIn('skip', r.stdout + r.stderr)

    def test_act_runs_and_meets_the_qemu_pin(self):
        with tempfile.TemporaryDirectory() as fake:
            for name in ('qemu-system-aarch64', 'qemu-img'):
                tool = Path(fake) / name
                tool.write_text('#!/bin/sh\necho "QEMU emulator version 0.0"\n')
                tool.chmod(0o755)
            r = self.run_sh(path=f'{fake}:{os.environ["PATH"]}', ACT='true', RUNNER_ENVIRONMENT='self-hosted')
        self.assertEqual(r.returncode, 1)
        self.assertIn('qemu-smoke: running: ACT=true', r.stdout)
        self.assertIn("not qemu.pin's QEMU_SYSTEM_SHA256", r.stderr)


class Workflow(unittest.TestCase):
    text = WORKFLOW.read_text()

    def test_only_the_local_runner_label(self):
        runs_on = re.findall(r'^\s+runs-on:\s*(.*)$', self.text, re.M)
        self.assertEqual(runs_on, ['[self-hosted, kl-local-ci-only]'])

    def test_on_pull_request_only_and_no_if(self):
        code = '\n'.join(line for line in self.text.splitlines() if not line.lstrip().startswith('#'))
        self.assertRegex(code, r'(?m)^on:\n  pull_request:\npermissions:')
        self.assertNotRegex(code, r'(?m)^\s+(- )?if:')
        self.assertIn('run: tools/qemu-smoke/run.sh', code)


# ---- check.sh on a stand-in root: QS_ROOT holds /proc, /etc, /run and /sys, the commands are stubs
STUBS = {
    'avb-diag': '[ "$1" = enabled ] && exit "${STUB_DIAG:-1}"; exit 0',
    'ss': 'cat "$QS_ROOT/stub/ss" 2> /dev/null; exit "${STUB_SS_RC:-0}"',
    'nft': textwrap.dedent('''\
        case "$*" in
        "list tables") cat "$QS_ROOT/stub/tables" 2> /dev/null; exit "${STUB_NFT_RC:-0}" ;;
        -D*) [ "$QS_NS" = qsref ] ;;
        "-s list table inet telemetry")
        	f=$QS_ROOT/stub/live; [ "$QS_NS" = qsref ] && f=$QS_ROOT/stub/ref
        	cat "$f" 2> /dev/null || { echo "Error: No such file or directory" >&2; exit 1; } ;;
        *) exit 1 ;;
        esac'''),
    'ip': textwrap.dedent('''\
        case "$1 $2" in
        "netns add" | "netns delete") exit 0 ;;
        "netns exec") ns=$3; shift 3; QS_NS=$ns exec "$@" ;;
        esac
        case "$*" in
        "-6 -o addr show dev usb0 scope link -tentative" | "-n host -6 -o addr show dev eth2 scope link -tentative")
        	echo "3: if0    inet6 fe80::a/64 scope link \\\\       valid_lft forever" ;;
        esac'''),
    'wget': textwrap.dedent('''\
        n=$(( $(cat "$QS_ROOT/stub/wget-n" 2> /dev/null || echo 0) + 1 )); echo $n > "$QS_ROOT/stub/wget-n"
        [ "$n" -ge "${STUB_WGET_OK_AT:-1}" ] || { echo "wget: download timed out" >&2; exit 1; }
        while [ $# -gt 0 ]; do [ "$1" = -O ] && out=$2; shift; done
        echo "  HTTP/1.1 200 OK" >&2; echo 'milan_exporter_build_info{version="t"} 1' > "$out"'''),
    'start-stop-daemon': textwrap.dedent('''\
        p=; while [ $# -gt 0 ]; do [ "$1" = -p ] && p=$2; [ "$1" = -- ] && break; shift; done
        if [ -e "$p" ]; then rm -rf "$QS_ROOT/proc/$(cat "$p")"; exit 0; fi
        mkdir -p "$QS_ROOT/proc/777"; printf '/usr/sbin/milan-telemetryd\\0-p\\0' > "$QS_ROOT/proc/777/cmdline"
        echo 777 > "$p"'''),
}
LIVE = 'table inet telemetry {\n\tchain input {\n\t\ttcp dport 9101 iifname != "usb0" counter drop\n\t}\n}\n'


class CheckSh(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bin_ = self.root / 'stub/bin'
        bin_.mkdir(parents=True)
        for name, body in STUBS.items():
            (bin_ / name).write_text(f'#!/bin/bash\n{body}\n')
            (bin_ / name).chmod(0o755)
        self.proc(1, '/sbin/init')
        self.write('etc/passwd', 'root:x:0:0::/root:/bin/sh\ntelemetry:x:990:990::/:/bin/false\n')
        self.write('etc/init.d/S98telemetry', '#!/bin/sh\necho "telemetry: diagnostics off"\n', 0o755)
        self.write('stub/ref', LIVE)
        self.env = {'PATH': f'{bin_}:{os.environ["PATH"]}', 'QS_ROOT': str(self.root)}

    def write(self, rel, text, mode=0o644):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)

    def proc(self, pid, *argv, ppid=1, uid=0):
        self.write(f'proc/{pid}/cmdline', ''.join(a + '\0' for a in argv))
        self.write(f'proc/{pid}/status', f'PPid:\t{ppid}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n'
                                         'Cpus_allowed_list:\t0\n')

    def check(self, mode, **env):
        r = subprocess.run(['bash', str(CHECK), mode], env={**self.env, **env}, capture_output=True, text=True,
                           timeout=60)
        return r.stdout + f'QS-DONE-{r.returncode}\n'

    def verdicts(self, mode, **env):
        return {line.split()[0]: ok for ok, line in smoke.judge_checks(mode, self.check(mode, **env))
                if line.split()[0] in smoke.CHECKS[mode]}

    def test_off_on_a_clean_root(self):
        self.assertEqual(failed(smoke.judge_checks('off', self.check('off'))), [])

    def test_a_diag_file_fails_a0(self):
        self.write('data/etc/avb/diag.env', 'DIAG=1\n')
        self.assertFalse(self.verdicts('off')['a0'])

    def test_a_running_exporter_fails_a1_and_a5(self):
        self.proc(412, '/usr/sbin/milan-telemetryd', '-p', '9101')
        v = self.verdicts('off')
        self.assertFalse(v['a1'])
        self.assertFalse(v['a5'])

    def test_an_exporter_started_by_s98telemetry_fails_a5(self):
        self.write('etc/init.d/S98telemetry', '#!/bin/sh\nmkdir -p "$QS_ROOT/proc/500"\n'
                   'printf "/usr/sbin/milan-telemetryd\\0" > "$QS_ROOT/proc/500/cmdline"\n'
                   'echo "telemetry: diagnostics off"\n', 0o755)
        v = self.verdicts('off')
        self.assertTrue(v['a1'])
        self.assertTrue(v['a4'])
        self.assertFalse(v['a5'])

    def test_an_unreadable_process_list_fails_a1(self):
        (self.root / 'proc/1/cmdline').write_text('')
        self.assertFalse(self.verdicts('off')['a1'])

    def test_a_listener_or_a_failed_ss_fails_a2(self):
        self.write('stub/ss', 'LISTEN 0 4 *:9101 *:* users:(("inetd",pid=9,fd=3))\n')
        self.assertFalse(self.verdicts('off')['a2'])
        (self.root / 'stub/ss').unlink()
        self.assertFalse(self.verdicts('off', STUB_SS_RC='1')['a2'])

    def test_a_table_or_a_failed_nft_fails_a3(self):
        self.write('stub/tables', 'table inet filter\ntable inet telemetry\n')
        self.assertFalse(self.verdicts('off')['a3'])
        (self.root / 'stub/tables').unlink()
        self.assertFalse(self.verdicts('off', STUB_NFT_RC='1')['a3'])

    def test_a_noisy_start_fails_a4(self):
        self.write('etc/init.d/S98telemetry', '#!/bin/sh\necho "telemetry: diagnostics off"\necho x >&2\n', 0o755)
        self.assertFalse(self.verdicts('off')['a4'])

    def test_the_exporter_bite_on_check_sh(self):
        ok, line = smoke.judge_bite('bite-off', self.check('bite-off'))
        self.assertTrue(ok, line)

    def test_b2_is_the_shipped_table_and_nothing_else(self):
        self.write('stub/live', LIVE)
        self.assertEqual(self.b('shipped_table'), 0)
        self.write('stub/live', LIVE.replace('\t\ttcp', '\t\tmeta nfproto ipv4 accept\n\t\ttcp'))
        self.assertEqual(self.b('shipped_table'), 1)
        (self.root / 'stub/live').unlink()
        self.assertEqual(self.b('shipped_table'), 1)

    def test_b1_the_supervisor_and_its_exporter_as_telemetry(self):
        self.proc(300, '/bin/sh', '/usr/sbin/telemetry-supervise', uid=990)
        self.proc(301, '/usr/sbin/milan-telemetryd', '-p', '9101', ppid=300, uid=990)
        self.assertEqual(self.b('supervised'), 0)
        self.proc(301, '/usr/sbin/milan-telemetryd', '-p', '9101', ppid=300, uid=0)
        self.assertEqual(self.b('supervised'), 1)
        self.proc(302, '/bin/sh', '/usr/sbin/telemetry-supervise', uid=990)
        self.assertEqual(self.b('supervised'), 1)

    def test_b6_listeners_on_usb0_only(self):
        self.proc(301, '/usr/sbin/milan-telemetryd', '-p', '9101')
        mine = 'LISTEN 0 8 [fe80::a]%usb0:9101 [::]:* users:(("milan-telemetry",pid=301,fd=4))\n'
        self.write('stub/ss', mine)
        self.assertEqual(self.b('usb0_listeners'), 0)
        for other in ('LISTEN 0 8 *:9101 *:* users:(("milan-telemetry",pid=301,fd=5))\n',
                      'LISTEN 0 8 [fe80::b]%eth0:9101 [::]:* users:(("milan-telemetry",pid=301,fd=5))\n',
                      'LISTEN 0 8 [fe80::a]%usb0:9101 [::]:* users:(("inetd",pid=9,fd=3))\n'):
            with self.subTest(other=other):
                self.write('stub/ss', mine + other)
                self.assertEqual(self.b('usb0_listeners'), 1)

    def test_b3_one_slow_answer_is_tried_again(self):
        self.write('stub/ss', 'LISTEN 0 8 [fe80::a]%usb0:9101 [::]:* users:(("milan-telemetry",pid=301,fd=4))\n')
        self.assertEqual(self.b('answers_on_usb0', STUB_WGET_OK_AT='2'), 0)
        (self.root / 'stub/wget-n').unlink()
        self.assertEqual(self.b('answers_on_usb0', STUB_WGET_OK_AT='3'), 1)

    def b(self, probe, **env):
        """One probe of check.sh, sourced with its case statement cut off."""
        body = CHECK.read_text().split('\ncase "$1" in', 1)[0]
        script = f'{body}\n{probe}; rc=$?; echo "$MSG" >&2; exit $rc\n'
        r = subprocess.run(['bash', '-c', script], env={**self.env, **env}, capture_output=True, text=True,
                           timeout=60)
        return r.returncode


if __name__ == '__main__':
    unittest.main()
