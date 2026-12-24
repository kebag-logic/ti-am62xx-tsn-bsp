#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Boot the release card twice under QEMU and judge it (docs/developer/qemu-smoke.md).

Boot 1 is the card as shipped, DIAG off: rcS's failures, checks a1-a4, the planted exporter, then avb-diag on.
Boot 2 starts from the same overlay, DIAG on: rcS's failures, checks b1-b5, the deleted nft table.
The card is the read-only backing file of a qcow2 overlay: every write of both boots lands in the overlay.

usage: smoke.py --kernel IMAGE --card CARD.img --check-disk QS.ext4 --release-script SCRIPT --work DIR
Prints one "qemu-smoke: PASS|FAIL <id> ..." line a check and a summary; exit 0 = every check passed and every bite
failed as it must, 1 = any other outcome.
"""
from __future__ import annotations

import argparse
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPECTED = HERE / 'expected-failures'
CHECKS = {'off': ('a1', 'a2', 'a3', 'a4'), 'on': ('b1', 'b2', 'b3', 'b4', 'b5')}
# each bite must make this check fail
BITES = {'bite-off': 'a1', 'bite-on': 'b2'}
BOOTS = (('off', ('rcs', 'off', 'bite-off', 'diag-on')), ('on', ('rcs', 'on', 'bite-on')))
# the first boot grows the data partition and makes the SSH host keys: 49 to 116 s seen
LOGIN_BOUND_S = 240
COMMAND_S = 120
PANIC = re.compile(r'Kernel panic|Oops|BUG:|Unable to handle kernel')
# rcS: "<uptime> rcS: <step> exited <code>"
RCS_LINE = re.compile(r'^\S+ rcS: (?P<step>.+) exited (?P<code>\d+)$')
GUEST_LINE = re.compile(r'^QS (?P<kind>PASS|FAIL|RCS) ?(?P<rest>.*)$')
# a 4 GiB SD card: QEMU wants a power of two, and the card is 3.84 GiB
OVERLAY_SIZE = '4G'


def say(line: str) -> None:
    print(f'qemu-smoke: {line}', flush=True)


# ------------------------------------------------------------------------------------------------- judging
def guest_lines(text: str) -> list[tuple[str, str]]:
    """The (kind, rest) of every QS line of a command's output."""
    found = []
    for raw in text.splitlines():
        m = GUEST_LINE.match(raw.strip())
        if m:
            found.append((m['kind'], m['rest']))
    return found


def judge_checks(mode: str, text: str) -> list[tuple[bool, str]]:
    """(ok, line) for each check a mode must print; a missing or doubled check fails."""
    results = {}
    out = []
    for kind, rest in guest_lines(text):
        if kind == 'RCS':
            continue
        cid = rest.split(' ', 1)[0]
        if cid in results:
            out.append((False, f'{cid} printed twice'))
        results[cid] = kind == 'PASS'
        out.append((kind == 'PASS', rest))
    for cid in CHECKS[mode]:
        if cid not in results:
            out.append((False, f'{cid} not reported'))
    for cid in results:
        if cid not in CHECKS[mode]:
            out.append((False, f'{cid} is not a check of {mode}'))
    return out


def judge_bite(mode: str, text: str) -> tuple[bool, str]:
    """A bite passes when its check fails."""
    cid = BITES[mode]
    kinds = [kind for kind, rest in guest_lines(text) if rest.split(' ', 1)[0] == cid]
    planted = {'bite-off': 'with a planted exporter', 'bite-on': 'with the nft table deleted'}[mode]
    if kinds == ['FAIL']:
        return True, f'{mode} {planted}, {cid} fails'
    return False, f'{mode} {planted}, {cid} gave {kinds or "nothing"}: the check does not bite'


def read_expected(path: Path = EXPECTED) -> dict[str, set[tuple[str, int]]]:
    """expected-failures: 'DIAG EXIT STEP -- why', DIAG off, on or both."""
    want: dict[str, set[tuple[str, int]]] = {'off': set(), 'on': set()}
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        head, sep, why = line.partition(' -- ')
        fields = head.split(None, 2)
        if len(fields) == 3:
            fields[2] = ' '.join(fields[2].split())
        if not sep or not why.strip() or len(fields) != 3 or fields[0] not in ('off', 'on', 'both') \
                or not fields[1].isdigit():
            raise ValueError(f'{path.name}:{n}: not "off|on|both EXIT STEP -- why": {raw!r}')
        for diag in (('off', 'on') if fields[0] == 'both' else (fields[0],)):
            want[diag].add((fields[2], int(fields[1])))
    return want


def rcs_failures(text: str) -> tuple[set[tuple[str, int]], list[str]]:
    """The (step, exit) pairs of /run/rcS.failures, and the lines that are not rcS's."""
    steps, odd = set(), []
    for kind, rest in guest_lines(text):
        if kind != 'RCS':
            continue
        m = RCS_LINE.match(rest)
        if m:
            steps.add((m['step'], int(m['code'])))
        else:
            odd.append(rest)
    return steps, odd


def judge_rcs(diag: str, text: str, expected: dict[str, set[tuple[str, int]]]) -> tuple[bool, str]:
    """/run/rcS.failures must name exactly the expected steps with their exit codes."""
    found, odd = rcs_failures(text)
    want = expected[diag]
    if odd:
        return False, f'c1 /run/rcS.failures has lines rcS does not write: {odd}'
    if found == want:
        return True, f'c1 /run/rcS.failures is exactly the expected list ({len(want)} steps, DIAG {diag})'
    problems = [f'unexpected: {s} exited {c}' for s, c in sorted(found - want)]
    problems += [f'expected but did not fail: {s} exited {c}' for s, c in sorted(want - found)]
    return False, 'c1 ' + '; '.join(problems)


def judge_console(boot: int, text: str, login_s: float | None) -> tuple[bool, str]:
    """c0: the login prompt within the bound, and no panic, Oops or BUG on the console."""
    bad = next((line.strip() for line in text.splitlines() if PANIC.search(line)), None)
    if login_s is None:
        return False, f'c0 boot {boot}: no login: within {LOGIN_BOUND_S} s'
    if bad:
        return False, f'c0 boot {boot}: {bad}'
    return True, f'c0 boot {boot}: login: after {login_s:.0f} s (bound {LOGIN_BOUND_S} s), no panic, Oops or BUG'


def release_cmdline(script: str) -> str:
    """The release's kernel arguments (build-tdm8-uac2-pb2.sh), for QEMU.

    DEFAULT_APPEND and PB2_ETHCAP_APPEND's default, then what the boot script adds but rauc.slot=: that one arms
    S04watchdog's A/B deadline, which reboots a boot that is not healthy, and no boot is healthy without the board.
    earlycon names QEMU's PL011: the release's names the AM62's UART, which is not there.
    """
    default = re.search(r'^DEFAULT_APPEND="([^"$]*)"$', script, re.M)
    ethcap = re.search(r'^PB2_ETHCAP_APPEND="\$\{PB2_ETHCAP_APPEND-([^}"$]*)\}"$', script, re.M)
    if not default or not ethcap:
        raise ValueError('no DEFAULT_APPEND="..." or PB2_ETHCAP_APPEND="${PB2_ETHCAP_APPEND-...}" in the build script')
    words = ['earlycon=pl011,mmio32,0x9000000' if w.startswith('earlycon=') else w for w in default[1].split()]
    words += ethcap[1].split() + ['panic=5', 'pb2.boot=qemu-smoke']
    if not any(w.startswith('earlycon=') for w in words) or any(w.startswith('rauc.slot=') for w in words):
        raise ValueError(f'unexpected release arguments: {" ".join(words)}')
    return ' '.join(words)


# ------------------------------------------------------------------------------------------------- QEMU
def machine(args, overlay: Path, sock: Path | None) -> list[str]:
    """The machine: virt with the board's CPUs and memory, the card as an SD card, ttyS3 on a PCI UART."""
    console = f'socket,id=s3,path={sock},server=on,wait=on' if sock else 'null,id=s3'
    return [
        args.qemu, '-M', 'virt,gic-version=3', '-cpu', 'cortex-a53', '-smp', '4', '-m', '512M',
        '-display', 'none', '-no-reboot', '-nodefaults',
        '-kernel', str(args.kernel), '-append', args.cmdline,
        '-device', 'sdhci-pci,addr=0x5', '-drive', f'if=none,id=sd,file={overlay},format=qcow2',
        '-device', 'sd-card,drive=sd',
        '-drive', f'if=none,id=qs,file={args.check_disk},format=raw,readonly=on',
        '-device', 'virtio-blk-pci,drive=qs,addr=0x6',
        # ttyS0-ttyS3; the image's console and getty are on ttyS3, as on the board
        '-chardev', 'null,id=s0', '-chardev', 'null,id=s1', '-chardev', 'null,id=s2', '-chardev', console,
        '-device', 'pci-serial-4x,addr=0x7,chardev1=s0,chardev2=s1,chardev3=s2,chardev4=s3',
        '-serial', f'file:{args.work / "pl011.log"}',
        # eth0..eth3 in this order: eth0-eth3 on hub 0 (the LAN), eth1-eth2 on hub 1 (usb0's stand-in)
        '-netdev', 'hubport,id=n0,hubid=0', '-device', 'virtio-net-pci,netdev=n0,addr=0x8',
        '-netdev', 'hubport,id=n1,hubid=1', '-device', 'virtio-net-pci,netdev=n1,addr=0x9',
        '-netdev', 'hubport,id=n2,hubid=1', '-device', 'virtio-net-pci,netdev=n2,addr=0xa',
        '-netdev', 'hubport,id=n3,hubid=0', '-device', 'virtio-net-pci,netdev=n3,addr=0xb',
    ]


def make_dtb(args, overlay: Path) -> Path:
    """QEMU's own device tree, with an mmc0 alias, so the SD card's host is mmc1 and the card mmcblk1."""
    dtb = args.work / 'virt.dtb'
    subprocess.run(machine(args, overlay, None) + ['-machine', f'dumpdtb={dtb}'], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(['fdtput', '-c', str(dtb), '/aliases'], check=False, stderr=subprocess.DEVNULL)
    subprocess.run(['fdtput', '-t', 's', str(dtb), '/aliases', 'mmc0', '/chosen'], check=True)
    return dtb


class Guest:
    """One boot: QEMU, its ttyS3 on a Unix socket, the console's log."""

    def __init__(self, args, overlay: Path, dtb: Path, boot: int):
        self.sock = args.work / f'ttyS3-{boot}.sock'
        self.sock.unlink(missing_ok=True)
        self.log = (args.work / f'console-{boot}.log').open('wb')
        # QEMU's own messages (the hubs' "not connected to host network" among them) go to qemu-N.log
        with (args.work / f'qemu-{boot}.log').open('wb') as err:
            self.qemu = subprocess.Popen(machine(args, overlay, self.sock) + ['-dtb', str(dtb)],
                                         stdin=subprocess.DEVNULL, stdout=err, stderr=subprocess.STDOUT)
        end = time.monotonic() + 30
        while not self.sock.exists():
            if self.qemu.poll() is not None or time.monotonic() > end:
                raise RuntimeError(f'QEMU did not start (exit {self.qemu.poll()})')
            time.sleep(0.05)
        self.conn = socket.socket(socket.AF_UNIX)
        self.conn.connect(str(self.sock))
        self.conn.settimeout(0.5)
        self.started = time.monotonic()
        self.buf = b''
        self.seen = b''

    def until(self, pattern: bytes, limit: float) -> bytes:
        """Read until pattern; what came before it, pattern included."""
        end = time.monotonic() + limit
        while pattern not in self.buf:
            if time.monotonic() > end:
                raise TimeoutError(f'no {pattern.decode()!r} within {limit:.0f} s')
            try:
                data = self.conn.recv(65536)
            except socket.timeout:
                if self.qemu.poll() is not None:
                    raise RuntimeError(f'QEMU exited ({self.qemu.returncode})') from None
                continue
            if not data:
                raise RuntimeError('the console closed')
            self.log.write(data)
            self.log.flush()
            self.seen += data
            self.buf += data
        i = self.buf.index(pattern) + len(pattern)
        got, self.buf = self.buf[:i], self.buf[i:]
        return got

    def login(self) -> float | None:
        try:
            self.until(b'login: ', LOGIN_BOUND_S)
        except TimeoutError:
            return None
        took = time.monotonic() - self.started
        self.conn.sendall(b'root\r')
        self.until(b'Password: ', 30)
        self.conn.sendall(b'root\r')
        self.until(b'# ', 30)
        # the kernel's messages stay off the console, so no line of the checks is cut
        self.run('dmesg -n 1 && mkdir -p /run/qs && mount -r /dev/vda /run/qs', 30)
        return took

    def run(self, command: str, limit: float = COMMAND_S) -> str:
        """The output of command; its echo is never mistaken for the end marker."""
        self.conn.sendall(command.encode() + b"; echo QS-DO''NE-$?\r")
        text = self.until(b'QS-DONE-', limit) + self.until(b'\n', 10)
        return text.decode(errors='replace').replace('\r', '')

    def poweroff(self) -> None:
        self.conn.sendall(b'poweroff\r')
        try:
            self.qemu.wait(120)
        except subprocess.TimeoutExpired:
            self.qemu.kill()
            self.qemu.wait()
        self.close()

    def close(self) -> None:
        if self.qemu.poll() is None:
            self.qemu.kill()
            self.qemu.wait()
        self.conn.close()
        self.log.close()


def boot(args, overlay: Path, dtb: Path, n: int, diag: str, modes, expected, report) -> None:
    """One boot: log in, run its modes, power off; c0 last, over the whole console."""
    guest = Guest(args, overlay, dtb, n)
    took = None
    try:
        took = guest.login()
        if took is None:
            return
        for mode in modes:
            text = guest.run(f'bash /run/qs/check.sh {mode}')
            if mode == 'rcs':
                report(*judge_rcs(diag, text, expected))
            elif mode in BITES:
                report(*judge_bite(mode, text))
            elif mode in CHECKS:
                for ok, line in judge_checks(mode, text):
                    report(ok, line)
            else:
                lines = guest_lines(text)
                ok = bool(lines) and all(kind == 'PASS' for kind, _ in lines)
                report(ok, lines[0][1] if lines else f'{mode}: no answer')
        guest.poweroff()
    except (TimeoutError, RuntimeError) as e:
        report(False, f'boot {n}: {e}')
    finally:
        guest.close()
        report(*judge_console(n, guest.seen.decode(errors='replace'), took))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    p.add_argument('--kernel', type=Path, required=True)
    p.add_argument('--card', type=Path, required=True)
    p.add_argument('--check-disk', type=Path, required=True)
    p.add_argument('--release-script', type=Path, required=True, help='build-tdm8-uac2-pb2.sh')
    p.add_argument('--work', type=Path, required=True)
    p.add_argument('--qemu', default='qemu-system-aarch64')
    p.add_argument('--qemu-img', default='qemu-img')
    args = p.parse_args(argv)
    args.cmdline = release_cmdline(args.release_script.read_text())
    args.work.mkdir(parents=True, exist_ok=True)
    expected = read_expected()
    t0 = time.monotonic()
    counts = {'pass': 0, 'fail': 0}

    def report(ok: bool, line: str) -> None:
        counts['pass' if ok else 'fail'] += 1
        say(f'{"PASS" if ok else "FAIL"} {line}')

    overlay = args.work / 'card.qcow2'
    overlay.unlink(missing_ok=True)
    subprocess.run([args.qemu_img, 'create', '-q', '-f', 'qcow2', '-b', str(args.card.resolve()), '-F', 'raw',
                    str(overlay), OVERLAY_SIZE], check=True)
    dtb = make_dtb(args, overlay)
    for n, (diag, modes) in enumerate(BOOTS, 1):
        boot(args, overlay, dtb, n, diag, modes, expected, report)
    took = time.monotonic() - t0
    if counts['fail']:
        for n in (1, 2):
            for name, last in ((f'qemu-{n}.log', 10), (f'console-{n}.log', 60)):
                log = args.work / name
                if log.exists():
                    say(f'{name}, its last {last} lines:')
                    for line in log.read_bytes().decode(errors='replace').splitlines()[-last:]:
                        print(f'  | {line.rstrip()}')
        say(f'FAIL {counts["fail"]} of {counts["pass"] + counts["fail"]} lines failed, {took:.0f} s')
        return 1
    say(f'PASS 2 boots, {counts["pass"]} lines, {took:.0f} s')
    return 0


if __name__ == '__main__':
    sys.exit(main())
