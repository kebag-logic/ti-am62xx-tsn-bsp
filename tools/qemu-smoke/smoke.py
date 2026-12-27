#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Boot the release card twice under QEMU and judge it (docs/developer/qemu-smoke.md).

Boot 1 is the card as shipped, DIAG off: rcS's failures, checks a0-a5, two bites, then avb-diag on.
Boot 2 starts from the same overlay, DIAG on: rcS's failures, checks b1-b6, four bites.
The card is a read-only file behind a qcow2 overlay: every write of both boots lands in the overlay, and its sha256
is compared at the end.

usage: smoke.py boot --kernel IMAGE --card-pin PIN --cache DIR --check-disk QS.ext4 --release-script SCRIPT --work DIR
       smoke.py kernel-rules --release-script SCRIPT --fragment FRAGMENT
boot prints one "qemu-smoke: PASS|FAIL <id> ..." line a check and a summary; exit 0 = every line the run must print
was printed and passed, 1 = any other outcome. kernel-rules prints the release's configuration parts and its
refused and required symbols for run.sh, or exits 1 when the fragment sets a symbol it may not.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import lzma
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXPECTED = HERE / 'expected-failures'
CHECKS = {'off': ('a0', 'a1', 'a2', 'a3', 'a4', 'a5'), 'on': ('b1', 'b2', 'b3', 'b4', 'b5', 'b6', 'b7'),
          'diag-on': ('d1',), 'rcs': ()}
# each bite: the check that must pass, fail once planted, and pass again once restored
BITES = {'bite-off': 'a1', 'bite-listen': 'a2', 'bite-on': 'b2', 'bite-rule': 'b2',
         'bite-owner': 'b1', 'bite-group': 'b5', 'bite-closed': 'b7'}
PLANTED = {'bite-off': 'with an exporter started by hand', 'bite-listen': 'with a listener on the port',
           'bite-on': 'with the nft table deleted', 'bite-rule': 'with an accept rule ahead of the drop',
           'bite-owner': 'with a supervisor that is not root\'s', 'bite-group': 'with the supervisor in the exporter\'s group',
           'bite-closed': 'with the exporter\'s group closed to it'}
BOOTS = (('off', ('rcs', 'off', 'bite-off', 'bite-listen', 'diag-on')),
         ('on', ('rcs', 'on', 'bite-on', 'bite-rule', 'bite-owner', 'bite-group', 'bite-closed')))
# the agreed bound (design, 12-24). Seen: 19 to 23 s on the local runner's CPUs, up to 146 s on a loaded host
LOGIN_BOUND_S = 180
# a mode's bound: on waits up to 20 s for the listener and 40 s for two answers
COMMAND_S = 180
POWEROFF_S = 120
QEMU_START_S = 30
# the whole of both boots, below the job's timeout-minutes with the kernel's build
RUN_S = 15 * 60
PANIC = re.compile(r'Kernel panic|Oops|BUG:|Unable to handle kernel')
# dmesg before the poweroff holds what dmesg -n 1 kept off the console
DMESG_BAD = re.compile(r'Kernel panic|Oops|BUG:|Unable to handle kernel|WARNING:')
# rcS: "<uptime> rcS: <step> exited <code>"
RCS_LINE = re.compile(r'^\S+ rcS: (?P<step>.+) exited (?P<code>\d+)$')
GUEST_LINE = re.compile(r'^QS (?P<kind>PASS|FAIL|ERROR|STEP|RCS|END)\b ?(?P<rest>.*)$')
TRAILER = re.compile(r'QS-DONE-(\d+)')
# the kernel's last line on a poweroff, and on a reset
POWER_DOWN = b'reboot: Power down'
RESET = b'reboot: Restarting system'
# a 4 GiB SD card: QEMU wants a power of two, and the card is 3.84 GiB
OVERLAY_SIZE = '4G'
# The symbols qemu-virt.config may set: QEMU's devices. Of these, the release parts set only LOCALVERSION,
# MMC_SDHCI and VIRTIO_MENU. A symbol outside the list, or one of DENIED, fails the job.
FRAGMENT_ALLOWED = frozenset({
    'LOCALVERSION', 'PCI', 'PCI_HOST_GENERIC', 'SERIAL_AMBA_PL011', 'SERIAL_AMBA_PL011_CONSOLE', 'SERIAL_8250_PCI',
    'MMC_SDHCI', 'MMC_SDHCI_PCI', 'VIRTIO_MENU', 'VIRTIO_PCI', 'VIRTIO_BLK', 'VIRTIO_NET'})
FRAGMENT_OVERRIDES = frozenset({'LOCALVERSION', 'MMC_SDHCI', 'VIRTIO_MENU'})
DENIED = re.compile(r'^(NF_|NFT_|NETFILTER|IP_NF|IP6_NF|BRIDGE_NETFILTER|CGROUP|CPUSETS|MEMCG|PREEMPT|NO_HZ|RCU_'
                    r'|HZ_|NAMESPACES|NET_NS|USER_NS|IPV6|INET|BPF|XDP|HUGETLB|SECURITY|MODULES|CMDLINE)')
SYMBOL = re.compile(r'^(?:CONFIG_(\w+)=|# CONFIG_(\w+) is not set$)')


def say(line: str) -> None:
    print(f'qemu-smoke: {line}', flush=True)


def left(deadline: float | None) -> float | None:
    """The seconds left before the run's deadline; past it, TimeoutError."""
    if deadline is None:
        return None
    s = deadline - time.monotonic()
    if s <= 0:
        raise TimeoutError(f'the run\'s {RUN_S // 60} min deadline passed')
    return s


# ------------------------------------------------------------------------------------------------- judging
def guest_lines(text: str) -> list[tuple[str, str]]:
    """The (kind, rest) of every QS line of a command's output."""
    found = []
    for raw in text.splitlines():
        m = GUEST_LINE.match(raw.strip())
        if m:
            found.append((m['kind'], m['rest']))
    return found


def framing(mode: str, text: str) -> str | None:
    """What is wrong with a mode's frame: one QS END, last, and the command's exit 0. None when it holds."""
    lines = guest_lines(text)
    ends = [i for i, (kind, _) in enumerate(lines) if kind == 'END']
    trailer = TRAILER.findall(text)
    if len(ends) != 1 or ends[0] != len(lines) - 1:
        return f'{mode}: {len(ends)} QS END, not one at the end'
    if trailer != ['0']:
        return f'{mode}: check.sh exited {trailer or "without a trailer"}'
    return None


def judge_checks(mode: str, text: str) -> list[tuple[bool, str]]:
    """(ok, line) for each check a mode must print; a missing, doubled or foreign line fails."""
    bad = framing(mode, text)
    out = [(False, bad)] if bad else []
    seen = set()
    for kind, rest in guest_lines(text):
        if kind == 'END' or (kind == 'RCS' and mode == 'rcs'):
            continue
        cid = rest.split(' ', 1)[0]
        if kind not in ('PASS', 'FAIL', 'ERROR') or cid not in CHECKS[mode]:
            out.append((False, f'{mode}: unexpected line: QS {kind} {rest}'))
            continue
        if cid in seen:
            out.append((False, f'{cid} printed twice'))
        seen.add(cid)
        out.append((kind == 'PASS', rest if kind != 'ERROR' else f'{cid} the probe could not look: {rest[len(cid):].strip()}'))
    for cid in CHECKS[mode]:
        if cid not in seen:
            out.append((False, f'{cid} not reported'))
    return out


def planted(mode: str, plant: str, seen: str) -> str | None:
    """What is wrong with the middle check's line: it must show the fault the plant made, not any failure."""
    if mode in ('bite-off', 'bite-listen', 'bite-owner', 'bite-group'):
        pid = re.search(r'PID (\d+)$', plant)
        if not pid:
            return f'the plant names no PID: {plant}'
        shown = re.search(r"milan-telemetryd '([^']*)'", seen) if mode == 'bite-off' else None
        if mode == 'bite-off' and not (shown and pid[1] in shown[1].split()):
            return f'the planted exporter, PID {pid[1]}, is not the one seen'
        if mode == 'bite-listen' and f'pid={pid[1]},' not in seen:
            return f'the planted listener, PID {pid[1]}, is not the one seen'
        if mode == 'bite-owner' and not re.match(rf"b1 supervisor {pid[1]} has the uids '[^']*', not root's$", seen):
            return f'the planted supervisor, PID {pid[1]}, is not seen with its wrong owner'
        if mode == 'bite-group':
            held = re.match(r"b5 cgroup telemetry holds '([^']*)', not the exporter ", seen)
            if not (held and pid[1] in held[1].split()):
                return f'the supervisor, PID {pid[1]}, is not seen in the exporter\'s group'
    elif mode == 'bite-on' and not seen.startswith('b2 nft table inet telemetry is absent:'):
        return 'the table is not seen absent'
    elif mode == 'bite-rule' and not (seen.startswith('b2 nft table inet telemetry is not the expected one:')
                                      and 'meta nfproto ipv4 accept' in seen):
        return 'the inserted rule is not seen in the table'
    elif mode == 'bite-closed' and seen != "b7 the page lacks the memory of: telemetry(up '0')":
        return 'the closed group, and no other, is not seen as one the exporter cannot read'
    return None


def judge_bite(mode: str, text: str) -> tuple[bool, str]:
    """A bite counts only when its check passed, the plant took, the check failed on the planted fault, the restore
    took and the check passed again. A probe that could not look never counts as the fault."""
    cid = BITES[mode]
    name = f'{mode} {PLANTED[mode]}'
    bad = framing(mode, text)
    if bad:
        return False, f'{name}: {bad}'
    seq = [(kind, rest) for kind, rest in guest_lines(text) if kind != 'END']
    shape_ok = len(seq) == 5 and all(
        (kind == 'STEP' and rest.split(' ', 1)[0] == ('plant' if i == 1 else 'restore')) if i in (1, 3)
        else (kind in ('PASS', 'FAIL', 'ERROR') and rest.split(' ', 1)[0] == cid)
        for i, (kind, rest) in enumerate(seq))
    if not shape_ok:
        return False, f'{name}: unexpected lines: {seq}'
    (k0, r0), (_, plant), (k2, r2), (_, restore), (k4, r4) = seq
    if k0 != 'PASS':
        return False, f'{name}: not exercised, {cid} did not pass before the plant: {r0}'
    if not plant.startswith('plant ok'):
        return False, f'{name}: not exercised, the plant failed: {plant}'
    if k2 == 'ERROR':
        return False, f'{name}: the probe could not look once planted: {r2}'
    if k2 != 'FAIL':
        return False, f'{name}: {cid} still passes, the check does not bite: {r2}'
    wrong = planted(mode, plant, r2)
    if wrong:
        return False, f'{name}: {cid} failed, but {wrong}: {r2}'
    if not restore.startswith('restore ok'):
        return False, f'{name}: the restore failed: {restore}'
    if k4 != 'PASS':
        return False, f'{name}: {cid} does not pass after the restore: {r4}'
    return True, f'{name}: {cid} passes, fails on the planted fault, passes again once restored'


def read_expected(path: Path = EXPECTED) -> dict[str, collections.Counter]:
    """expected-failures: 'DIAG EXIT STEP -- why', DIAG off, on or both."""
    want: dict[str, collections.Counter] = {'off': collections.Counter(), 'on': collections.Counter()}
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
            want[diag][(fields[2], int(fields[1]))] += 1
    return want


def rcs_failures(text: str) -> tuple[collections.Counter, list[str]]:
    """The (step, exit) pairs of /run/rcS.failures, each as often as rcS wrote it, and the lines not rcS's."""
    steps, odd = collections.Counter(), []
    for kind, rest in guest_lines(text):
        if kind != 'RCS':
            continue
        m = RCS_LINE.match(rest)
        if m:
            steps[(m['step'], int(m['code']))] += 1
        else:
            odd.append(rest)
    return steps, odd


def judge_rcs(diag: str, text: str, expected: dict[str, collections.Counter]) -> tuple[bool, str]:
    """/run/rcS.failures must name exactly the expected steps, each once, with their exit codes."""
    bad = framing('rcs', text)
    if bad:
        return False, f'c1 {bad}'
    found, odd = rcs_failures(text)
    want = expected[diag]
    if odd:
        return False, f'c1 /run/rcS.failures has lines rcS does not write: {odd}'
    if found == want:
        return True, f'c1 /run/rcS.failures is exactly the expected list ({sum(want.values())} steps, DIAG {diag})'
    problems = [f'unexpected: {s} exited {c}' + (f' x{found[(s, c)]}' if found[(s, c)] > 1 else '')
                for (s, c) in sorted(found - want)]
    problems += [f'expected but did not fail: {s} exited {c}' for (s, c), _ in sorted((want - found).items())]
    return False, 'c1 ' + '; '.join(problems)


def judge_console(boot: int, text: str, login_s: float | None) -> tuple[bool, str]:
    """c0: the login prompt within the bound, and no panic, Oops or BUG on the whole console, that of a boot with no
    login included. A failure names the console's first such line."""
    bad = next((line.strip() for line in text.splitlines() if PANIC.search(line)), None)
    held = f'; the console holds: {bad}' if bad else ''
    if login_s is None:
        return False, f'c0 boot {boot}: no login: within {LOGIN_BOUND_S} s{held}'
    if login_s > LOGIN_BOUND_S:
        return False, f'c0 boot {boot}: login: after {login_s:.1f} s, past the bound of {LOGIN_BOUND_S} s{held}'
    if bad:
        return False, f'c0 boot {boot}: {bad}'
    return True, f'c0 boot {boot}: login: after {login_s:.0f} s (bound {LOGIN_BOUND_S} s), no panic, Oops or BUG'


def judge_dmesg(boot: int, text: str) -> tuple[bool, str]:
    """c2: the kernel's whole log before the poweroff, levels the console did not show included."""
    trailer = TRAILER.findall(text)
    if trailer != ['0']:
        return False, f'c2 boot {boot}: dmesg exited {trailer or "without a trailer"}'
    bad = [line.strip() for line in text.splitlines() if DMESG_BAD.search(line)]
    if bad:
        return False, f'c2 boot {boot}: the kernel log holds {bad[:3]}'
    return True, f'c2 boot {boot}: dmesg holds no panic, Oops, BUG or WARNING'


def expected_lines() -> int:
    """Every line a passing run prints: per boot c0-c3, its modes' checks and bites; then c4."""
    n = 1
    for _, modes in BOOTS:
        n += 4 + sum(len(CHECKS.get(mode, ())) + (mode in BITES) for mode in modes)
    return n


# ------------------------------------------------------------------------------------------------- kernel rules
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


def shell_function(script: str, name: str) -> str:
    m = re.search(rf'^{name}\(\) \{{\n(.*?)^\}}', script, re.M | re.S)
    if not m:
        raise ValueError(f'no {name}() in the build script')
    return m[1].replace('\\\n', ' ')


def release_rules(script: str) -> tuple[list[str], list[str], list[str]]:
    """config()'s parts, every symbol it refuses, and those it requires for the real-time bridge.

    The parts are the lines config_parts() echoes without a condition: a part behind a condition, such as
    developer.config, is not in the release."""
    body = shell_function(script, 'config')
    if '< <(config_parts)' not in body:
        raise ValueError('config() does not take its parts from config_parts()')
    paths = re.findall(r'^\s*echo "\$HERE/([^"]+)"$', shell_function(script, 'config_parts'), re.M)
    refuse = [s for line in re.findall(r'config_refuse ([^\n]*)', body) for s in line.split()]
    require = [s for line in re.findall(r"config_require y 'must be =y \(real-time bridge\)' ([^\n]*)", body)
               for s in line.split()]
    if not paths or not refuse or not require:
        raise ValueError(f'config() rules not found: parts {paths}, refuse {refuse}, require {require}')
    return paths, refuse, require


def fragment_problems(fragment: str, parts: list[str]) -> list[str]:
    """What qemu-virt.config may not do: set a symbol outside FRAGMENT_ALLOWED or one DENIED, or override a
    release symbol other than FRAGMENT_OVERRIDES."""
    def symbols(text):
        return {m[1] or m[2] for m in map(SYMBOL.match, text.splitlines()) if m}
    mine = symbols(fragment)
    released = set().union(*(symbols(p) for p in parts))
    problems = [f'CONFIG_{s} is not a QEMU device symbol (FRAGMENT_ALLOWED)' for s in sorted(mine - FRAGMENT_ALLOWED)]
    problems += [f'CONFIG_{s} is denied: the release decides it' for s in sorted(mine) if DENIED.match(s)]
    problems += [f'CONFIG_{s} overrides the release configuration'
                 for s in sorted((mine & released) - FRAGMENT_OVERRIDES)]
    return problems


# ------------------------------------------------------------------------------------------------- the card
class CardError(Exception):
    pass


def pinned(pin: Path) -> dict[str, str]:
    """A pin is data, KEY=VALUE, never run."""
    values = {}
    for line in pin.read_text().splitlines():
        m = re.match(r'^([A-Z0-9_]+)=([0-9A-Za-z.:/_-]*)$', line)
        if m:
            values[m[1]] = m[2]
    return values


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def take_card(pin: Path, cache: Path, deadline: float | None = None) -> tuple[Path, dict[str, str]]:
    """The pinned card from the tool cache, fetched there once from CARD_URL; checked before it is kept."""
    values = pinned(pin)
    want = values.get('CARD_SHA256', '')
    if not values.get('CARD_NAME') or not re.fullmatch(r'[0-9a-f]{64}', want):
        raise CardError(f'{pin.name} names no CARD_NAME and CARD_SHA256')
    card = cache / 'kl-bsp-card' / f'{want}.img.xz'
    if not card.exists():
        url = values.get('CARD_URL', '')
        if not url:
            raise CardError(f'{card} is not in the tool cache, and {pin.name} has no CARD_URL: '
                            'a candidate card goes there by hand (docs/developer/qemu-smoke.md)')
        card.parent.mkdir(parents=True, exist_ok=True)
        part = card.with_name(card.name + '.part')
        try:
            with urllib.request.urlopen(url, timeout=60) as r, part.open('wb') as f:
                while chunk := r.read(1 << 20):
                    left(deadline)
                    f.write(chunk)
        except (OSError, TimeoutError) as e:
            part.unlink(missing_ok=True)
            raise CardError(f'cannot fetch {url}: {e}') from None
        have = sha256_of(part)
        if have != want:
            part.unlink()
            raise CardError(f'{url} has sha256 {have}, not {pin.name}\'s {want}: not kept')
        part.rename(card)
    have = sha256_of(card)
    if have != want:
        raise CardError(f'{card} has sha256 {have}, not {pin.name}\'s {want}')
    return card, values


def decompress_sparse(xz: Path, out: Path, deadline: float | None = None) -> str:
    """The card, sparse (it is mostly empty partitions), read-only; the sha256 of its bytes."""
    h = hashlib.sha256()
    zero = bytes(1 << 20)
    with lzma.open(xz) as src, out.open('wb') as dst:
        while chunk := src.read(1 << 20):
            left(deadline)
            h.update(chunk)
            if chunk == zero[:len(chunk)]:
                dst.seek(len(chunk), os.SEEK_CUR)
            else:
                dst.write(chunk)
        dst.truncate()
    out.chmod(0o444)
    return h.hexdigest()


# ------------------------------------------------------------------------------------------------- QEMU
def machine(args, overlay: Path, sock: Path | None, boot: int) -> list[str]:
    """The machine: virt with the board's CPUs and memory, the card behind its overlay as an SD card, ttyS3 on a
    PCI UART. The card file itself is never on QEMU's command line: only the overlay, whose backing file QEMU
    opens read-only."""
    console = f'socket,id=s3,path={sock},server=on,wait=on' if sock else 'null,id=s3'
    early = f'file:{args.work / f"pl011-{boot}.log"}' if sock else 'null'
    # the monitor, read only when a boot gives no login: where its CPUs are
    monitor = ['-monitor', f'unix:{args.work / f"qemu-{boot}.mon"},server=on,wait=off'] if sock else []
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
        '-serial', early,
        # eth0..eth3 in this order: eth0-eth3 on hub 0 (the LAN), eth1-eth2 on hub 1 (usb0's stand-in)
        '-netdev', 'hubport,id=n0,hubid=0', '-device', 'virtio-net-pci,netdev=n0,addr=0x8',
        '-netdev', 'hubport,id=n1,hubid=1', '-device', 'virtio-net-pci,netdev=n1,addr=0x9',
        '-netdev', 'hubport,id=n2,hubid=1', '-device', 'virtio-net-pci,netdev=n2,addr=0xa',
        '-netdev', 'hubport,id=n3,hubid=0', '-device', 'virtio-net-pci,netdev=n3,addr=0xb',
        # no device uses this network: with it QEMU's main loop sleeps 1 s at most. QEMU 11.2 can lose the wake-up for
        # a new guest timer while it reads the SD card; without the limit the guest then stands still, with no login
        '-netdev', 'user,id=wake,restrict=on',
    ] + monitor


def make_dtb(args, overlay: Path, deadline: float | None = None) -> Path:
    """QEMU's own device tree, with an mmc0 alias, so the SD card's host is mmc1 and the card mmcblk1."""
    dtb = args.work / 'virt.dtb'
    subprocess.run(machine(args, overlay, None, 0) + ['-machine', f'dumpdtb={dtb}'], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=left(deadline))
    subprocess.run(['fdtput', '-c', str(dtb), '/aliases'], check=False, stderr=subprocess.DEVNULL,
                   timeout=left(deadline))
    subprocess.run(['fdtput', '-t', 's', str(dtb), '/aliases', 'mmc0', '/chosen'], check=True, timeout=left(deadline))
    return dtb


def monitor(path: Path, command: str) -> str:
    """One command of QEMU's human monitor, and what it printed; what went wrong if it could not."""
    out = b''
    try:
        with socket.socket(socket.AF_UNIX) as m:
            m.settimeout(5)
            m.connect(str(path))
            m.sendall(command.encode() + b'\n')
            end = time.monotonic() + 5
            while time.monotonic() < end:
                try:
                    data = m.recv(65536)
                except socket.timeout:
                    break
                if not data:
                    break
                out += data
    except OSError as e:
        return f'(the monitor did not answer: {e})'
    # the monitor echoes its line editing: what is left is the answer
    text = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', out.decode(errors='replace')).replace('\r', '')
    return '\n'.join(line for line in text.splitlines() if not line.startswith(('QEMU ', '(qemu)'))) + '\n'



class Guest:
    """One boot: QEMU, its ttyS3 on a Unix socket, the console's log. QEMU is killed on any failure from the
    moment it is started."""

    def __init__(self, args, overlay: Path, dtb: Path, boot: int, deadline: float):
        self.deadline = deadline
        self.qemu = None
        self.conn = None
        self.buf = b''
        self.seen = b''
        self.sock = args.work / f'ttyS3-{boot}.sock'
        self.sock.unlink(missing_ok=True)
        self.mon = args.work / f'qemu-{boot}.mon'
        self.mon.unlink(missing_ok=True)
        self.log = (args.work / f'console-{boot}.log').open('wb')
        try:
            # QEMU's own messages (the hubs' "not connected to host network" among them) go to qemu-N.log
            with (args.work / f'qemu-{boot}.log').open('wb') as err:
                self.qemu = subprocess.Popen(machine(args, overlay, self.sock, boot) + ['-dtb', str(dtb)],
                                             stdin=subprocess.DEVNULL, stdout=err, stderr=subprocess.STDOUT)
            end = time.monotonic() + QEMU_START_S
            while not self.sock.exists():
                if self.qemu.poll() is not None:
                    raise RuntimeError(f'QEMU exited ({self.qemu.returncode}) before its console opened')
                if time.monotonic() > end:
                    raise RuntimeError(f'QEMU opened no console within {QEMU_START_S} s')
                time.sleep(0.05)
            self.conn = socket.socket(socket.AF_UNIX)
            self.conn.connect(str(self.sock))
            self.started = time.monotonic()
        except BaseException:
            self.close()
            raise

    def remaining(self, limit: float) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f'the run\'s {RUN_S // 60} min deadline passed')
        return min(limit, left)

    def receive(self, end: float) -> bytes | None:
        """What the console sends before end: None when nothing came, b'' when it closed."""
        self.conn.settimeout(max(0.01, min(0.5, end - time.monotonic())))
        try:
            data = self.conn.recv(65536)
        except socket.timeout:
            return None
        self.log.write(data)
        self.log.flush()
        self.seen += data
        return data

    def until(self, pattern: bytes, limit: float) -> bytes:
        """Read until pattern; what came before it, pattern included."""
        end = time.monotonic() + self.remaining(limit)
        while pattern not in self.buf:
            if time.monotonic() >= end:
                raise TimeoutError(f'no {pattern.decode()!r} within {limit:.0f} s')
            data = self.receive(end)
            if data is None:
                if self.qemu.poll() is not None:
                    raise RuntimeError(f'QEMU exited ({self.qemu.returncode})')
                continue
            if not data:
                raise RuntimeError('the console closed')
            self.buf += data
        i = self.buf.index(pattern) + len(pattern)
        got, self.buf = self.buf[:i], self.buf[i:]
        return got

    def login(self) -> float | None:
        """The seconds to the login prompt, logged in; None when no prompt came within LOGIN_BOUND_S."""
        try:
            self.until(b'login: ', LOGIN_BOUND_S)
        except TimeoutError:
            if time.monotonic() >= self.deadline:
                raise
            return None
        took = time.monotonic() - self.started
        self.conn.sendall(b'root\r')
        self.until(b'Password: ', 30)
        self.conn.sendall(b'root\r')
        self.until(b'# ', 30)
        # the kernel's messages stay off the console, so no line of the checks is cut; c2 reads dmesg instead
        text = self.run('dmesg -n 1 && mkdir -p /run/qs && mount -r /dev/vda /run/qs', 30)
        if TRAILER.findall(text) != ['0']:
            raise RuntimeError(f'the check disk did not mount: {text.strip()[-200:]}')
        return took

    def run(self, command: str, limit: float = COMMAND_S) -> str:
        """The output of command and its QS-DONE-<exit> trailer; its echo is never mistaken for the end marker."""
        self.conn.sendall(command.encode() + b"; echo QS-DO''NE-$?\r")
        text = self.until(b'QS-DONE-', limit) + self.until(b'\n', 10)
        return text.decode(errors='replace').replace('\r', '')

    def poweroff(self) -> tuple[bool, str]:
        """c3: poweroff, the kernel's power-down line, the console read to its end, QEMU's exit 0, all within
        POWEROFF_S. A reset is no poweroff: with -no-reboot it ends QEMU with exit 0 too."""
        self.conn.sendall(b'poweroff\r')
        end = time.monotonic() + self.remaining(POWEROFF_S)
        after = b''
        closed = False
        while time.monotonic() < end:
            data = self.receive(end)
            if data == b'':
                closed = True
                break
            after += data or b''
        if RESET in after:
            return False, f'the guest reset instead of powering off: {RESET.decode()!r}'
        if not closed:
            return False, f'the console did not close within {POWEROFF_S} s of poweroff'
        if POWER_DOWN not in after:
            return False, f'no power-down line {POWER_DOWN.decode()!r} after poweroff'
        try:
            rc = self.qemu.wait(max(0.1, end - time.monotonic()))
        except subprocess.TimeoutExpired:
            return False, f'QEMU still runs {POWEROFF_S} s after poweroff'
        if rc != 0:
            return False, f'QEMU exited {rc} after poweroff'
        return True, f'powered off: {POWER_DOWN.decode()!r}, the console read to its end, QEMU exit 0'

    def state(self) -> str:
        """QEMU's view of the guest's CPUs: whether a silent guest runs, and where."""
        return ''.join(f'== {command}\n{monitor(self.mon, command)}\n' for command in ('info cpus', 'info registers -a'))

    def close(self) -> None:
        if self.qemu is not None and self.qemu.poll() is None:
            self.qemu.kill()
            self.qemu.wait()
        if self.conn is not None:
            self.conn.close()
        self.log.close()


def boot(args, overlay: Path, dtb: Path, n: int, diag: str, modes, expected, report, deadline) -> bool:
    """One boot: log in, run its modes, read dmesg, power off; True when it powered off cleanly. A boot with no
    login fails c0, its console judged as any other; QEMU's CPU state is saved first, in qemu-N-hang.txt."""
    guest = None
    took = None
    clean = False
    hang = args.work / f'qemu-{n}-hang.txt'
    hang.unlink(missing_ok=True)
    try:
        guest = Guest(args, overlay, dtb, n, deadline)
        took = guest.login()
        if took is None:
            hang.write_text(guest.state())
            return False
        for mode in modes:
            text = guest.run(f'bash /run/qs/check.sh {mode}')
            if mode == 'rcs':
                report(*judge_rcs(diag, text, expected))
            elif mode in BITES:
                report(*judge_bite(mode, text))
            else:
                for ok, line in judge_checks(mode, text):
                    report(ok, line)
        report(*judge_dmesg(n, guest.run('dmesg')))
        clean, line = guest.poweroff()
        report(clean, f'c3 boot {n}: {line}')
    except (TimeoutError, RuntimeError, OSError) as e:
        report(False, f'boot {n}: {e}')
    finally:
        if guest is not None:
            guest.close()
        report(*judge_console(n, guest.seen.decode(errors='replace') if guest else '', took))
    return clean


def run_boots(args) -> int:
    args.work.mkdir(parents=True, exist_ok=True)
    expected = read_expected()
    t0 = time.monotonic()
    deadline = t0 + RUN_S
    counts = {'pass': 0, 'fail': 0}

    def report(ok: bool, line: str) -> None:
        counts['pass' if ok else 'fail'] += 1
        say(f'{"PASS" if ok else "FAIL"} {line}')

    raw = args.work / 'card.img'
    overlay = args.work / 'card.qcow2'
    try:
        xz, values = take_card(args.card_pin, args.cache, deadline)
        if raw.exists():
            raw.chmod(0o644)
            raw.unlink()
        before = decompress_sparse(xz, raw, deadline)
        say(f'card {values["CARD_NAME"]} {values.get("CARD_VERSION", "")}, sha256 {values["CARD_SHA256"]}, '
            'read-only')
        overlay.unlink(missing_ok=True)
        subprocess.run([args.qemu_img, 'create', '-q', '-f', 'qcow2', '-b', str(raw.resolve()), '-F', 'raw',
                        str(overlay), OVERLAY_SIZE], check=True, timeout=left(deadline))
        dtb = make_dtb(args, overlay, deadline)
        for n, (diag, modes) in enumerate(BOOTS, 1):
            if not boot(args, overlay, dtb, n, diag, modes, expected, report, deadline):
                if n < len(BOOTS):
                    report(False, f'boot {n + 1} not started: boot {n} did not power off cleanly')
                break
        after = sha256_of(raw)
        report(after == before, f'c4 the card is unchanged after the boots: sha256 {after[:16]}'
               + ('' if after == before else f', was {before[:16]}'))
    except (CardError, subprocess.SubprocessError, OSError, TimeoutError) as e:
        report(False, f'setup: {e}')
    finally:
        overlay.unlink(missing_ok=True)
        if raw.exists():
            raw.chmod(0o644)
            raw.unlink()
    took = time.monotonic() - t0
    want = expected_lines()
    if counts['fail'] or counts['pass'] != want:
        for n in (1, 2):
            hang = args.work / f'qemu-{n}-hang.txt'
            if hang.exists():
                say(f'{hang.name}, QEMU\'s CPUs when boot {n} gave no login:')
                for line in hang.read_text().splitlines():
                    if 'CPU #' in line or re.search(r'\bPC=', line):
                        print(f'  | {line.rstrip()}')
            for name, last in ((f'qemu-{n}.log', 10), (f'console-{n}.log', 60)):
                log = args.work / name
                if log.exists():
                    say(f'{name}, its last {last} lines:')
                    for line in log.read_bytes().decode(errors='replace').splitlines()[-last:]:
                        print(f'  | {line.rstrip()}')
        say(f'FAIL {counts["fail"]} lines failed, {counts["pass"]} of the {want} required passed, {took:.0f} s')
        return 1
    say(f'PASS 2 boots, {want} lines, {took:.0f} s')
    return 0


def kernel_rules(args) -> int:
    script = args.release_script.read_text()
    paths, refuse, require = release_rules(script)
    root = args.release_script.resolve().parent
    problems = fragment_problems(args.fragment.read_text(), [(root / p).read_text() for p in paths])
    for p in problems:
        print(f'qemu-smoke: FAIL {args.fragment.name}: {p}', file=sys.stderr)
    if problems:
        return 1
    print('PARTS', *paths)
    print('REFUSE', *refuse)
    print('REQUIRE', *require)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    sub = p.add_subparsers(dest='command', required=True)
    b = sub.add_parser('boot')
    b.add_argument('--kernel', type=Path, required=True)
    b.add_argument('--card-pin', type=Path, required=True)
    b.add_argument('--cache', type=Path, required=True)
    b.add_argument('--check-disk', type=Path, required=True)
    b.add_argument('--release-script', type=Path, required=True, help='build-tdm8-uac2-pb2.sh')
    b.add_argument('--work', type=Path, required=True)
    b.add_argument('--qemu', default='qemu-system-aarch64')
    b.add_argument('--qemu-img', default='qemu-img')
    k = sub.add_parser('kernel-rules')
    k.add_argument('--release-script', type=Path, required=True)
    k.add_argument('--fragment', type=Path, required=True)
    args = p.parse_args(argv)
    if args.command == 'kernel-rules':
        return kernel_rules(args)
    args.cmdline = release_cmdline(args.release_script.read_text())
    return run_boots(args)


if __name__ == '__main__':
    sys.exit(main())
