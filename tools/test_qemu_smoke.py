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
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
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
PLANT = "QS STEP plant ok milan-telemetryd started by hand, PID 777\n"
SEEN = "QS FAIL a1 running: milan-telemetryd '777', telemetry-supervise ''\n"
BITE = 'QS PASS a1 none\n' + PLANT + SEEN + 'QS STEP restore ok PID 777 stopped\nQS PASS a1 none\n'


def failed(results):
    return [line for ok, line in results if not ok]


# what the console shows when init exits: a guest booted with init=/bin/false panic=0, which then holds
INIT_PANIC = b'[ 2.9] Run /bin/false as init process\r\n[ 3.0] Kernel panic - not syncing: Attempted to kill init!\r\n'


def hanging_qemu(tmp: Path, console: bytes) -> Path:
    """A stand-in QEMU whose ttyS3 sends console, then nothing: no login, ever. tmp/starts counts its starts."""
    qemu = tmp / 'qemu'
    qemu.write_text(textwrap.dedent(f'''\
        #!{sys.executable}
        import socket, sys, time
        with open({str(tmp / 'starts')!r}, 'a') as f:
            f.write('start\\n')
        path = next(a for a in sys.argv if a.startswith('socket,id=s3,')).split('path=')[1].split(',')[0]
        server = socket.socket(socket.AF_UNIX)
        server.bind(path)
        server.listen(1)
        conn, _ = server.accept()
        conn.sendall({console!r})
        time.sleep(60)
        '''))
    qemu.chmod(0o755)
    return qemu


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
        self.assertEqual(len(failed(smoke.judge_checks('on', 'QS FAIL b0 no stand-in\n' + END))), 8)

    def test_a_probe_error_fails_its_check(self):
        text = OFF_PASS.replace('QS PASS a2 fine', 'QS ERROR a2 ss failed: x')
        self.assertEqual(failed(smoke.judge_checks('off', text)), ['a2 the probe could not look: ss failed: x'])

    def test_a_console_line_is_not_a_check(self):
        text = '[   80.1] virtio_net virtio1 usb0: renamed from eth1\n' + OFF_PASS
        self.assertEqual(failed(smoke.judge_checks('off', text)), [])


class Bites(unittest.TestCase):
    def test_the_whole_sequence(self):
        self.assertTrue(smoke.judge_bite('bite-off', BITE + END)[0])

    def test_every_broken_sequence_fails(self):
        cases = {
            'did not pass before the plant': BITE.replace('QS PASS a1 none', 'QS FAIL a1 x', 1),
            'the plant failed': BITE.replace('plant ok', 'plant fail'),
            'does not bite': BITE.replace(SEEN, 'QS PASS a1 none\n'),
            'could not look': BITE.replace(SEEN, 'QS ERROR a1 cannot read /proc/1/cmdline: no process seen\n'),
            'is not the one seen': BITE.replace("'777'", "'412'"),
            'the restore failed': BITE.replace('restore ok', 'restore fail'),
            'does not pass after the restore': BITE[:BITE.rindex('QS PASS')] + SEEN,
            'unexpected lines': BITE.replace('QS STEP restore ok PID 777 stopped\n', ''),
        }
        for why, text in cases.items():
            with self.subTest(why):
                ok, line = smoke.judge_bite('bite-off', text + END)
                self.assertFalse(ok)
                self.assertIn(why, line)

    def bite(self, mode, cid, plant, seen):
        return smoke.judge_bite(mode, f'QS PASS {cid} fine\nQS STEP plant ok {plant}\nQS FAIL {cid} {seen}\n'
                                      f'QS STEP restore ok done\nQS PASS {cid} fine\n' + END)

    def test_each_bite_needs_its_own_fault_seen(self):
        listen = 'listening on port 9101: LISTEN 0 4 *:9101 *:* users:(("inetd",pid=812,fd=3))'
        absent = 'nft table inet telemetry is absent: nft list tables names no such table'
        other = 'nft table inet telemetry is not the expected one: table inet telemetry { chain input {'
        self.assertTrue(self.bite('bite-listen', 'a2', 'inetd on port 9101, PID 812', listen)[0])
        self.assertFalse(self.bite('bite-listen', 'a2', 'inetd on port 9101, PID 813', listen)[0])
        self.assertTrue(self.bite('bite-on', 'b2', 'nft delete table inet telemetry', absent)[0])
        self.assertFalse(self.bite('bite-on', 'b2', 'nft delete table inet telemetry', other + ' } }')[0])
        self.assertTrue(self.bite('bite-rule', 'b2', 'nft insert rule', other + ' meta nfproto ipv4 accept } }')[0])
        self.assertFalse(self.bite('bite-rule', 'b2', 'nft insert rule', other + ' } }')[0])
        self.assertFalse(self.bite('bite-rule', 'b2', 'nft insert rule', absent)[0])

    def test_the_supervisors_bites_need_its_pid_and_its_fault(self):
        started = 'a supervisor started as telemetry, PID 812'
        owner = "supervisor 812 has the uids '990 990 990 990', not root's"
        self.assertTrue(self.bite('bite-owner', 'b1', started, owner)[0])
        for seen in (owner.replace('812', '813'), "supervisor 812, exporters ''", "exporter 812 is not the supervisor's child"):
            with self.subTest(seen=seen):
                self.assertFalse(self.bite('bite-owner', 'b1', started, seen)[0])
        moved = 'supervisor moved to cgroup telemetry, PID 812'
        group = "cgroup telemetry holds '812 820', not the exporter '820' alone; the supervisor is '812'"
        self.assertTrue(self.bite('bite-group', 'b5', moved, group)[0])
        for seen in (group.replace("holds '812 820'", "holds '820 821'"), "supervisor 812 is in cgroup '/bulk', not /system"):
            with self.subTest(seen=seen):
                self.assertFalse(self.bite('bite-group', 'b5', moved, seen)[0])

    def test_the_closed_groups_bite_needs_that_group_alone_and_its_0(self):
        lacks = 'the page lacks the memory of: '
        for seen, bites in (("telemetry(up '0')", True), ("telemetry(up '')", False), ("telemetry(up '1')", False),
                            ("bulk(up '0')", False), ("bulk(up '0') telemetry(up '0')", False)):
            with self.subTest(seen=seen):
                self.assertEqual(self.bite('bite-closed', 'b7', 'chmod 0750 telemetry', lacks + seen)[0], bites)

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

    def test_panic_oops_bug_named_with_or_without_a_login(self):
        for line in ('Kernel panic - not syncing: Attempted to kill init!', 'Internal error: Oops: 96000004',
                     'BUG: scheduling while atomic'):
            for login_s in (51.0, None, 200.0):
                with self.subTest(line=line, login_s=login_s):
                    ok, verdict = smoke.judge_console(1, f'x\n[ 3.1] {line}\n', login_s)
                    self.assertFalse(ok)
                    self.assertIn(f'[ 3.1] {line}', verdict)

    def test_no_login(self):
        ok, verdict = smoke.judge_console(2, 'Welcome to Buildroot\n', None)
        self.assertFalse(ok)
        self.assertEqual(verdict, 'c0 boot 2: no login: within 180 s')

    def test_dmesg(self):
        self.assertTrue(smoke.judge_dmesg(1, '[ 1.0] Booting Linux\nQS-DONE-0\n')[0])
        for text in ('[ 9.1] WARNING: CPU: 0 PID: 1 at x\nQS-DONE-0\n', '[ 9.1] BUG: y\nQS-DONE-0\n',
                     '[ 1.0] fine\nQS-DONE-1\n'):
            with self.subTest(text=text):
                self.assertFalse(smoke.judge_dmesg(1, text)[0])


class Totals(unittest.TestCase):
    def test_every_line_a_passing_run_prints(self):
        # per boot c0-c3; a0-a5, d1 and two bites; b1-b6 and four bites; then c4
        self.assertEqual(smoke.expected_lines(), 4 + 6 + 1 + 2 + 4 + 7 + 5 + 1)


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

    def test_a_part_behind_a_condition_is_not_the_release(self):
        script = self.script.replace('\techo "$HERE/res/kernel/board-pb2-sk.config"',
                                     '\t[ -n "$X" ] && echo "$HERE/res/kernel/board-pb2-sk.config"')
        self.assertEqual(smoke.release_rules(script)[0], ['res/kernel/bosphorus_am62x_defconfig'])

    def test_config_not_taking_config_parts(self):
        with self.assertRaises(ValueError):
            smoke.release_rules(self.script.replace('< <(config_parts)', '< <(other_parts)'))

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
        self.assertEqual(argv[0], 'qemu-system-aarch64')
        self.assertEqual(argv[argv.index('-monitor') + 1], f'unix:{self.tmp / "qemu-1.mon"},server=on,wait=off')
        self.assertNotIn('-monitor', smoke.machine(self.args, self.tmp / 'card.qcow2', None, 0))

    def test_the_main_loop_wakes_and_the_guest_sees_no_network_for_it(self):
        argv = smoke.machine(self.args, self.tmp / 'card.qcow2', self.tmp / 's.sock', 1)
        self.assertIn(('-netdev', 'user,id=wake,restrict=on'), list(zip(argv, argv[1:])))
        self.assertFalse([a for a in argv if 'netdev=wake' in a])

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
        self.assertIs(clean, False)
        self.assertIn('opened no console', failed(lines)[0])
        pid = int((self.tmp / 'pid').read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_a_qemu_that_cannot_start_fails(self):
        clean, lines = self.boot_with(self.tmp / 'no-such-qemu')
        self.assertIs(clean, False)
        self.assertEqual(len(failed(lines)), 2)

    def test_a_boot_without_a_start_leaves_no_cpu_state(self):
        (self.tmp / 'qemu-1-hang.txt').write_text('from an earlier run')
        self.boot_with(self.tmp / 'no-such-qemu')
        self.assertFalse((self.tmp / 'qemu-1-hang.txt').exists())

    def test_a_boot_with_no_login_fails_c0_and_names_the_panic(self):
        with mock.patch.object(smoke, 'LOGIN_BOUND_S', 1):
            clean, lines = self.boot_with(hanging_qemu(self.tmp, INIT_PANIC))
        self.assertIs(clean, False)
        self.assertEqual(failed(lines), ['c0 boot 1: no login: within 1 s; the console holds: '
                                         '[ 3.0] Kernel panic - not syncing: Attempted to kill init!'])
        self.assertIn('== info cpus', (self.tmp / 'qemu-1-hang.txt').read_text())


class Poweroff(unittest.TestCase):
    """c3 on a stand-in console: the guest end of a socket pair answers poweroff with what a test gives."""

    def guest(self, answer: bytes, close=True, rc=0):
        here, there = socket.socketpair()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        g = smoke.Guest.__new__(smoke.Guest)
        g.conn, g.buf, g.seen, g.deadline = here, b'', b'', time.monotonic() + 60
        g.log = (Path(tmp.name) / 'console.log').open('wb')
        g.qemu = subprocess.Popen(['sh', '-c', f'exit {rc}'])

        def console():
            there.recv(64)
            there.sendall(answer)
            if close:
                there.close()
        t = threading.Thread(target=console)
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(g.close)
        if not close:
            self.addCleanup(there.close)
        return g

    def test_a_poweroff(self):
        ok, line = self.guest(b'The system is going down NOW!\r\n[ 9.1] reboot: Power down\r\n').poweroff()
        self.assertTrue(ok, line)

    def test_what_is_no_poweroff(self):
        cases = {
            'reset': (b'[ 9.1] reboot: Restarting system\r\n', True, 0),
            'no power-down line': (b'The system is going down NOW!\r\n', True, 0),
            'exited 1': (b'[ 9.1] reboot: Power down\r\n', True, 1),
        }
        for why, (answer, close, rc) in cases.items():
            with self.subTest(why):
                ok, line = self.guest(answer, close, rc).poweroff()
                self.assertFalse(ok, line)
                self.assertIn(why, line)

    def test_a_console_that_never_closes(self):
        with mock.patch.object(smoke, 'POWEROFF_S', 1):
            ok, line = self.guest(b'[ 9.1] reboot: Power down\r\n', close=False).poweroff()
        self.assertFalse(ok)
        self.assertIn('did not close', line)


class Run(unittest.TestCase):
    """run_boots around stand-in boots, or the real boot() on a stand-in QEMU: the order, c4 and the cleanup."""

    def run_with(self, outcomes=(), card_sha=None, qemu=None):
        """outcomes: what each stand-in boot() does, 'clean' or 'failed'; a stand-in boot prints the lines a boot of
        its modes prints, all passing when it is clean. With qemu, the real boot() starts that QEMU instead."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name)
        args = mock.Mock(work=work, card_pin=work / 'card.pin', cache=work, qemu_img='qemu-img', qemu=str(qemu),
                         kernel=work / 'Image', check_disk=work / 'qs.ext4', cmdline='console=ttyS3')
        self.starts = []

        def decompress(xz, raw, deadline=None):
            raw.write_bytes(b'card')
            return card_sha or hashlib.sha256(b'card').hexdigest()

        def qemu_img(argv, **kwargs):
            Path(argv[-2]).write_bytes(b'overlay as made')

        todo = list(outcomes)

        def fake_boot(args, overlay, dtb, n, diag, modes, expected, report, deadline):
            self.starts.append((n, overlay.read_bytes()))
            overlay.write_bytes(f'overlay after boot {n}'.encode())
            outcome = todo.pop(0)
            for _ in range(4 + sum(len(smoke.CHECKS.get(m, ())) + (m in smoke.BITES) for m in modes) - 1):
                report(outcome == 'clean', 'a line')
            report(True, 'c0')
            return outcome == 'clean'

        out = io.StringIO()
        with mock.patch.object(smoke, 'take_card', return_value=(work / 'x.img.xz', {'CARD_NAME': 'c', 'CARD_SHA256': 's'})), \
                mock.patch.object(smoke, 'decompress_sparse', side_effect=decompress), \
                mock.patch.object(smoke.subprocess, 'run', side_effect=qemu_img), \
                mock.patch.object(smoke, 'make_dtb', return_value=work / 'virt.dtb'), \
                mock.patch.object(smoke, 'LOGIN_BOUND_S', 1 if qemu else smoke.LOGIN_BOUND_S), \
                (contextlib.nullcontext() if qemu else mock.patch.object(smoke, 'boot', side_effect=fake_boot)), \
                contextlib.redirect_stdout(out):
            rc = smoke.run_boots(args)
        self.assertFalse((work / 'card.img').exists())
        self.assertEqual(list(work.glob('*.qcow2')), [])
        return rc, out.getvalue()

    def test_two_clean_boots_pass(self):
        rc, out = self.run_with(['clean', 'clean'])
        self.assertEqual(rc, 0, out)
        self.assertIn('qemu-smoke: PASS 2 boots, 30 lines', out)

    def test_boot_2_never_starts_after_an_unclean_boot_1(self):
        rc, out = self.run_with(['failed', 'clean'])
        self.assertEqual((rc, len(self.starts)), (1, 1))
        self.assertIn('FAIL boot 2 not started', out)
        self.assertIn('PASS c4', out)

    def test_a_first_boot_with_no_login_fails_the_run(self):
        """The real boot() on a guest that panics and holds: one start, c0 failed with the panic, no repeat."""
        with tempfile.TemporaryDirectory() as tmp:
            qemu = hanging_qemu(Path(tmp), INIT_PANIC)
            rc, out = self.run_with(qemu=qemu)
            starts = (Path(tmp) / 'starts').read_text().count('start')
        self.assertEqual((rc, starts), (1, 1), out)
        self.assertIn('qemu-smoke: FAIL c0 boot 1: no login: within 1 s; the console holds: '
                      '[ 3.0] Kernel panic - not syncing: Attempted to kill init!', out)
        self.assertIn('qemu-smoke: FAIL boot 2 not started', out)
        self.assertIn("qemu-smoke: qemu-1-hang.txt, QEMU's CPUs when boot 1 gave no login:", out)
        self.assertRegex(out, r'qemu-smoke: FAIL \d+ lines failed')
        self.assertNotIn('RETRY', out)

    def test_c4_fails_on_a_changed_card(self):
        rc, out = self.run_with(['clean', 'clean'], card_sha='0' * 64)
        self.assertEqual(rc, 1)
        self.assertIn('FAIL c4', out)

    def test_both_boots_inside_the_jobs_limit(self):
        minutes = int(re.search(r'(?m)^\s+timeout-minutes:\s*(\d+)$', WORKFLOW.read_text())[1])
        # the kernel's build takes 1 to 3 minutes on the local runner; 10 leaves it room
        self.assertLessEqual(smoke.RUN_S + 10 * 60, minutes * 60)

    def test_setup_has_the_runs_deadline(self):
        with self.assertRaises(TimeoutError):
            smoke.left(time.monotonic() - 1)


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
    # while a planted inetd runs: a listener of its own, or ss failing
    'ss': textwrap.dedent('''\
        pidf=$QS_ROOT/run/qs-tmp/inetd.pid
        if [ -e "$pidf" ] && [ "$STUB_SS_PLANTED" = error ]; then echo "ss: observation failed" >&2; exit 2; fi
        if [ -e "$pidf" ] && [ "$STUB_SS_PLANTED" = listen ]; then
            echo "LISTEN 0 4 *:9101 *:* users:((\"inetd\",pid=$(cat "$pidf"),fd=3))"; exit 0
        fi
        cat "$QS_ROOT/stub/ss" 2> /dev/null; exit "${STUB_SS_RC:-0}"'''),
    # the match on nft's list of tables fails with exit 2 at its STUB_GREP_BROKEN_AT-th call
    'grep': textwrap.dedent('''\
        if [ "$*" = "-qx table inet telemetry" ]; then
            n=$(( $(cat "$QS_ROOT/stub/grep-n" 2> /dev/null || echo 0) + 1 )); echo $n > "$QS_ROOT/stub/grep-n"
            [ "$n" != "$STUB_GREP_BROKEN_AT" ] || { echo "grep: (standard input): Input/output error" >&2; exit 2; }
        fi
        PATH=${PATH#*:} exec grep "$@"'''),
    'avb-cgroup.sh': 'exit "${STUB_CGROUP_RC:-0}"',
    'inetd': 'mkdir -p "$QS_ROOT/proc/$$"; printf "inetd\\0" > "$QS_ROOT/proc/$$/cmdline"; exec sleep 30',
    # the reference namespace loads what -f names, as nft lists it here: without comments, the port set
    'nft': textwrap.dedent('''\
        case "$*" in
        "list tables") cat "$QS_ROOT/stub/tables" 2> /dev/null; exit "${STUB_NFT_RC:-0}" ;;
        "delete table inet telemetry")
            sed -i '/^table inet telemetry$/d' "$QS_ROOT/stub/tables"; rm "$QS_ROOT/stub/live" ;;
        "list table inet telemetry") cat "$QS_ROOT/stub/counted" 2> /dev/null ;;
        "-s list table inet telemetry")
            f=$QS_ROOT/stub/live; [ "$QS_NS" = qsref ] && f=$QS_ROOT/stub/ref-loaded
            cat "$f" 2> /dev/null || { echo "Error: No such file or directory" >&2; exit 1; } ;;
        -D*)
            out=ref-loaded; [ "$QS_NS" = qsref ] || { out=live; echo 'table inet telemetry' >> "$QS_ROOT/stub/tables"; }
            grep -v '^#' "$4" | sed "s/\\$TELEMETRY_PORT/${2#TELEMETRY_PORT=}/" > "$QS_ROOT/stub/$out" ;;
        *) exit 1 ;;
        esac'''),
    'ip': textwrap.dedent('''\
        case "$1 $2" in
        "netns add" | "netns delete") exit 0 ;;
        "netns exec") ns=$3; shift 3; QS_NS=$ns exec "$@" ;;
        esac
        case "$*" in
        "-6 -o addr show dev usb0 scope link -tentative" | "-n host -6 -o addr show dev eth2 scope link -tentative" | \
        "-6 -o addr show dev eth0 scope link -tentative")
            echo "3: if0    inet6 fe80::a/64 scope link \\\\       valid_lft forever" ;;
        esac'''),
    # each call counts; it answers from the STUB_WGET_OK_AT-th on, with stub/page after the first line; STUB_DROP: the drop counter counts the try
    'wget': textwrap.dedent('''\
        n=$(( $(cat "$QS_ROOT/stub/wget-n" 2> /dev/null || echo 0) + 1 )); echo $n > "$QS_ROOT/stub/wget-n"
        if [ -n "$STUB_DROP" ]; then
            c=$(sed -n 's/.*counter packets \\([0-9]*\\) .*/\\1/p' "$QS_ROOT/stub/counted")
            sed -i "s/counter packets $c /counter packets $((c + 1)) /" "$QS_ROOT/stub/counted"
        fi
        [ "$n" -ge "${STUB_WGET_OK_AT:-1}" ] || { echo "wget: ${STUB_WGET_ERR:-download timed out}" >&2; exit 1; }
        while [ $# -gt 0 ]; do [ "$1" = -O ] && out=$2; shift; done
        echo "  HTTP/1.1 200 OK" >&2; echo 'milan_exporter_build_info{version="t"} 1' > "$out"
        cat "$QS_ROOT/stub/page" >> "$out" 2> /dev/null; exit 0'''),
    # STUB_BLIND: the planted exporter leaves the process list unreadable until it is stopped
    'start-stop-daemon': textwrap.dedent('''\
        p=; while [ $# -gt 0 ]; do [ "$1" = -p ] && p=$2; [ "$1" = -- ] && break; shift; done
        if [ -e "$p" ]; then
            rm -rf "$QS_ROOT/proc/$(cat "$p")"; printf '/sbin/init\\0' > "$QS_ROOT/proc/1/cmdline"; exit 0
        fi
        mkdir -p "$QS_ROOT/proc/777"; printf '/usr/sbin/milan-telemetryd\\0-p\\0' > "$QS_ROOT/proc/777/cmdline"
        [ -z "$STUB_BLIND" ] || : > "$QS_ROOT/proc/1/cmdline"
        echo 777 > "$p"'''),
}


def listed(nft: str, port: str = '9101') -> str:
    """A table file as the nft stub lists it."""
    return ''.join(line for line in nft.splitlines(True) if not line.startswith('#')).replace('$TELEMETRY_PORT', port)


EXPECTED_NFT = (ROOT / 'tools/qemu-smoke/telemetry-expected.nft').read_text()
LIVE = listed(EXPECTED_NFT)
# a card whose own rule drops only IPv6: loaded live, and as the card's telemetry.nft
IPV6_ONLY = LIVE.replace('tcp dport 9101', 'meta nfproto ipv6 tcp dport 9101')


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
        self.write('etc/avb/telemetry.nft', EXPECTED_NFT)
        self.env = {'PATH': f'{bin_}:{os.environ["PATH"]}', 'QS_ROOT': str(self.root),
                    'QS_DIR': str(ROOT / 'tools/qemu-smoke')}

    def write(self, rel, text, mode=0o644):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)

    def proc(self, pid, *argv, ppid=1, uid=0, uids=None, group='/system'):
        self.write(f'proc/{pid}/cmdline', ''.join(a + '\0' for a in argv))
        uids = uids or (uid,) * 4
        self.write(f'proc/{pid}/status', f'PPid:\t{ppid}\nUid:\t' + '\t'.join(map(str, uids)) + '\n'
                                         'Cpus_allowed_list:\t0\n')
        self.write(f'proc/{pid}/cgroup', f'0::{group}\n')

    def check(self, mode, **env):
        r = subprocess.run(['bash', str(CHECK), mode], env={**self.env, **env}, capture_output=True, text=True,
                           timeout=60)
        return r.stdout + f'QS-DONE-{r.returncode}\n'

    def kinds(self, mode, **env):
        """What check.sh printed for each check: PASS, FAIL or ERROR."""
        return {rest.split()[0]: kind for kind, rest in smoke.guest_lines(self.check(mode, **env))
                if kind in ('PASS', 'FAIL', 'ERROR')}

    def b(self, probe, **env):
        """One probe of check.sh, sourced with its case statement cut off: 0 holds, 1 violated, 2 blind."""
        body = CHECK.read_text().split('\ncase "$1" in', 1)[0]
        script = f'{body}\n{probe}; rc=$?; echo "$MSG" >&2; exit $rc\n'
        r = subprocess.run(['bash', '-c', script], env={**self.env, **env}, capture_output=True, text=True,
                           timeout=60)
        return r.returncode

    def test_off_on_a_clean_root(self):
        self.assertEqual(failed(smoke.judge_checks('off', self.check('off'))), [])

    def test_a_diag_file_fails_a0(self):
        self.write('data/etc/avb/diag.env', 'DIAG=1\n')
        self.assertEqual(self.kinds('off')['a0'], 'FAIL')
        (self.root / 'data/etc/avb/diag.env').unlink()
        self.assertEqual(self.kinds('off', STUB_DIAG='3')['a0'], 'ERROR')

    def test_a_running_exporter_fails_a1_and_a5(self):
        self.proc(412, '/usr/sbin/milan-telemetryd', '-p', '9101')
        k = self.kinds('off')
        self.assertEqual((k['a1'], k['a5']), ('FAIL', 'FAIL'))

    def test_an_exporter_started_by_s98telemetry_fails_a5(self):
        self.write('etc/init.d/S98telemetry', '#!/bin/sh\nmkdir -p "$QS_ROOT/proc/500"\n'
                   'printf "/usr/sbin/milan-telemetryd\\0" > "$QS_ROOT/proc/500/cmdline"\n'
                   'echo "telemetry: diagnostics off"\n', 0o755)
        k = self.kinds('off')
        self.assertEqual((k['a1'], k['a4'], k['a5']), ('PASS', 'PASS', 'FAIL'))

    def test_a_blind_probe_is_an_error_never_an_absence(self):
        (self.root / 'proc/1/cmdline').write_text('')
        self.assertEqual(self.kinds('off')['a1'], 'ERROR')
        self.proc(1, '/sbin/init')
        self.assertEqual(self.kinds('off', STUB_SS_RC='1')['a2'], 'ERROR')
        self.assertEqual(self.kinds('off', STUB_NFT_RC='1')['a3'], 'ERROR')
        self.assertEqual(self.kinds('off', STUB_NFT_RC='1')['a5'], 'ERROR')

    def test_a_listener_fails_a2_and_a_table_a3(self):
        self.write('stub/ss', 'LISTEN 0 4 *:9101 *:* users:(("inetd",pid=9,fd=3))\n')
        self.write('stub/tables', 'table inet filter\ntable inet telemetry\n')
        k = self.kinds('off')
        self.assertEqual((k['a2'], k['a3']), ('FAIL', 'FAIL'))

    def test_a_noisy_start_fails_a4(self):
        self.write('etc/init.d/S98telemetry', '#!/bin/sh\necho "telemetry: diagnostics off"\necho x >&2\n', 0o755)
        self.assertEqual(self.kinds('off')['a4'], 'FAIL')

    def test_the_exporter_bite(self):
        ok, line = smoke.judge_bite('bite-off', self.check('bite-off'))
        self.assertTrue(ok, line)
        ok, line = smoke.judge_bite('bite-off', self.check('bite-off', STUB_BLIND='1'))
        self.assertFalse(ok)
        self.assertIn('could not look', line)

    def test_the_listener_bite(self):
        ok, line = smoke.judge_bite('bite-listen', self.check('bite-listen', STUB_SS_PLANTED='listen'))
        self.assertTrue(ok, line)

    def test_an_ss_error_while_planted_fails_the_listener_bite(self):
        text = self.check('bite-listen', STUB_SS_PLANTED='error')
        self.assertEqual([k for k, _ in smoke.guest_lines(text)], ['PASS', 'STEP', 'ERROR', 'STEP', 'PASS', 'END'])
        ok, line = smoke.judge_bite('bite-listen', text)
        self.assertFalse(ok)
        self.assertIn('could not look', line)

    def test_b2_is_the_expected_table_and_nothing_else(self):
        self.write('stub/tables', 'table inet telemetry\n')
        self.write('stub/live', LIVE)
        self.assertEqual(self.b('expected_table'), 0)
        self.write('stub/live', LIVE.replace('        tcp', '        meta nfproto ipv4 accept\n        tcp'))
        self.assertEqual(self.b('expected_table'), 1)
        self.write('stub/tables', 'table inet filter\n')
        self.assertEqual(self.b('expected_table'), 1)
        self.assertEqual(self.b('expected_table', STUB_NFT_RC='1'), 2)

    def test_a_failed_match_on_the_tables_is_an_error_never_an_absence(self):
        self.assertEqual(self.kinds('off', STUB_GREP_BROKEN_AT='1')['a3'], 'ERROR')
        (self.root / 'stub/grep-n').unlink()
        self.write('stub/tables', 'table inet telemetry\n')
        self.write('stub/live', LIVE)
        self.assertEqual(self.b('expected_table', STUB_GREP_BROKEN_AT='1'), 2)

    def test_the_table_bite(self):
        self.write('stub/tables', 'table inet telemetry\n')
        self.write('stub/live', LIVE)
        ok, line = smoke.judge_bite('bite-on', self.check('bite-on'))
        self.assertTrue(ok, line)

    def test_a_failed_match_once_the_table_is_deleted_fails_the_bite(self):
        """The listing succeeds and still names no table, but the match on it fails: no proof of the deletion."""
        self.write('stub/tables', 'table inet telemetry\n')
        self.write('stub/live', LIVE)
        text = self.check('bite-on', STUB_GREP_BROKEN_AT='2')
        self.assertEqual([k for k, _ in smoke.guest_lines(text)], ['PASS', 'STEP', 'ERROR', 'STEP', 'PASS', 'END'])
        ok, line = smoke.judge_bite('bite-on', text)
        self.assertFalse(ok)
        self.assertIn('could not look', line)

    def test_b2_a_wrong_shipped_rule_is_not_its_own_reference(self):
        self.write('stub/tables', 'table inet telemetry\n')
        self.write('etc/avb/telemetry.nft', IPV6_ONLY)
        self.write('stub/live', IPV6_ONLY)
        self.assertEqual(self.b('expected_table'), 1)

    def telemetry(self, supervisor=None, exporter=None, members='301\n'):
        """The two processes as S98telemetry runs them: supervisor and exporter change what proc() is given."""
        self.proc(300, '/bin/sh', '/usr/sbin/telemetry-supervise', **(supervisor or {}))
        self.proc(301, '/usr/sbin/milan-telemetryd', '-p', '9101',
                  **{'ppid': 300, 'uid': 990, 'group': '/telemetry', **(exporter or {})})
        self.write('sys/fs/cgroup/telemetry/cgroup.procs', members)
        self.write('sys/fs/cgroup/telemetry/cpuset.cpus.effective', '0\n')

    def test_b1_the_supervisor_as_root_and_its_exporter_as_telemetry(self):
        self.telemetry()
        self.assertEqual(self.b('supervised'), 0)
        for name, wrong in (('the supervisor as telemetry', {'supervisor': {'uid': 990}}),
                            ('the supervisor with one uid of another', {'supervisor': {'uids': (0, 0, 990, 0)}}),
                            ('the exporter as root', {'exporter': {'uid': 0}}),
                            ('the exporter with a saved root uid', {'exporter': {'uids': (990, 990, 0, 990)}}),
                            ('an exporter of another parent', {'exporter': {'ppid': 1}})):
            with self.subTest(name):
                self.telemetry(**wrong)
                self.assertEqual(self.b('supervised'), 1)
        self.telemetry()
        self.proc(302, '/bin/sh', '/usr/sbin/telemetry-supervise')
        self.assertEqual(self.b('supervised'), 1)

    def test_b5_the_exporter_alone_in_its_group_and_the_supervisor_in_system(self):
        self.telemetry()
        self.assertEqual(self.b('pinned_cgroup'), 0)
        self.assertEqual(self.b('pinned_cgroup', STUB_CGROUP_RC='1'), 1)
        for name, wrong in (('the supervisor in the group', {'members': '300\n301\n'}),
                            ('a stranger in the group', {'members': '301\n400\n'}),
                            ('an empty group', {'members': ''}),
                            ('the supervisor in another group', {'supervisor': {'group': '/bulk'}})):
            with self.subTest(name):
                self.telemetry(**wrong)
                self.assertEqual(self.b('pinned_cgroup'), 1)

    def test_b3_one_slow_answer_is_tried_again(self):
        self.write('stub/ss', 'LISTEN 0 8 [fe80::a]%usb0:9101 [::]:* users:(("milan-telemetry",pid=301,fd=4))\n')
        self.assertEqual(self.b('answers_on_usb0', STUB_WGET_OK_AT='2'), 0)
        (self.root / 'stub/wget-n').unlink()
        self.assertEqual(self.b('answers_on_usb0', STUB_WGET_OK_AT='3'), 1)

    def test_b4_only_a_counted_drop_passes(self):
        self.write('stub/counted', '\t\ttcp dport 9101 iifname != "usb0" counter packets 0 bytes 0 drop\n')
        self.assertEqual(self.b('dropped_on_eth0', STUB_WGET_OK_AT='99', STUB_DROP='1'), 0)
        self.assertEqual(self.b('dropped_on_eth0', STUB_WGET_OK_AT='99'), 1)
        (self.root / 'stub/counted').unlink()
        self.assertEqual(self.b('dropped_on_eth0', STUB_WGET_OK_AT='99'), 2)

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

    def groups(self, gone=(), **up):
        """b7 on a page with every group's rows but those gone, each group up unless named with another value."""
        rows = []
        for group in ('sessions', 'system', 'bulk', 'telemetry'):
            rows += [f'board_cgroup_memory_bytes{{group="{group}"}} 4096',
                     f'board_cgroup_memory_events_total{{group="{group}",event="high"}} 0',
                     f'board_cgroup_memory_events_total{{group="{group}",event="oom_kill"}} 0',
                     f'board_cgroup_memory_up{{group="{group}"}} {up.get(group, 1)}']
        self.write('stub/page', '\n'.join(row for row in rows if not any(g in row for g in gone)) + '\n')
        return self.b('sleep() { :; }; memory_groups')

    def test_b7_every_groups_memory_on_the_page(self):
        self.assertEqual(self.groups(), 0)
        self.assertEqual(self.groups(telemetry=0), 1)
        for gone in ('bytes{group="telemetry"', 'total{group="telemetry",event="high"',
                     'total{group="bulk",event="oom_kill"', 'up{group="sessions"', '"telemetry"'):
            with self.subTest(gone=gone):
                self.assertEqual(self.groups(gone=(gone,)), 1)

    def test_b7_waits_for_the_limiter_and_never_judges_without_a_page(self):
        self.groups()
        for tries, error, rc in ((3, 'server returned error: HTTP/1.1 429 Too Many Requests', 0),
                                 (99, 'server returned error: HTTP/1.1 429 Too Many Requests', 2),
                                 (3, 'server returned error: HTTP/1.1 503 Service Unavailable', 2)):
            with self.subTest(tries=tries, error=error):
                (self.root / 'stub/wget-n').unlink(missing_ok=True)
                self.assertEqual(self.b('sleep() { :; }; memory_groups', STUB_WGET_OK_AT=str(tries),
                                        STUB_WGET_ERR=error), rc)


if __name__ == '__main__':
    unittest.main()
