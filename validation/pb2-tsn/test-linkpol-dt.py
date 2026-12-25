#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Desk regression: /proc/device-tree is a symlink, DT booleans are empty; the PHYs it knows; the cap's MDC pad
and INT pin checks.

Usage: python3 validation/pb2-tsn/test-linkpol-dt.py WORKDIR
Fixtures are retained in WORKDIR for inspection.
"""
import os
from pathlib import Path
import struct
import subprocess
import sys

root = Path(__file__).resolve().parents[2]
work = Path(sys.argv[1]).resolve()
work.mkdir(parents=True, exist_ok=True)
phy = work / 'sys/firmware/devicetree/base/bus/ethernet/mdio/ethernet-phy@0'
phy.mkdir(parents=True)
for prop in ('eee-broken-100tx', 'eee-broken-1000t'):
    (phy / prop).touch()
(phy / 'compatible').write_bytes(b'ethernet-phy-id2000.a231\0')
(phy / 'kebag-logic,int-poll-gpios').write_bytes(struct.pack('>3I', 0x23, 13, 1))
(work / 'sys/firmware/devicetree/base/bus/gpio@601000').mkdir(parents=True)
(work / 'sys/firmware/devicetree/base/bus/gpio@601000/phandle').write_bytes(struct.pack('>I', 0x23))
(work / 'proc').mkdir()
(work / 'proc/device-tree').symlink_to('../sys/firmware/devicetree/base')
(work / 'bin').mkdir()
(work / 'usr/sbin').mkdir(parents=True)
(work / 'etc/init.d').mkdir(parents=True)
for name in ('bin/dmesg', 'usr/sbin/milan-phyreg', 'usr/sbin/avb-link.sh'):
    p = work / name
    p.write_text('#!/bin/sh\nexit 0\n')
    p.chmod(0o755)
(work / 'etc/init.d/S95avb').write_text('avb-link.sh check\n')
(work / 'link-check').write_text('avb-link: RESULT: PASS\n')
env = dict(os.environ, LINKPOL_ROOT=str(work), LINKPOL_RUN=str(work / 'link-check'),
           PATH=str(work / 'bin') + ':' + os.environ['PATH'])
for name in ('sys/firmware/devicetree/base', 'proc/device-tree'):
    result = subprocess.run(['sh', str(root / 'validation/pb2-tsn/board-linkpol-check.sh')],
                            env=dict(env, LINKPOL_DT=str(work / name)), text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    print(result.stdout, end='')
    assert result.returncode == 0, f'checker rejects valid DT through {name}'
    print('PASS valid DT:', name)

# 4. the Ethernet Cap's MDC pad: the device tree word and a read-only devmem read
check = str(root / 'validation/pb2-tsn/board-linkpol-check.sh')
dt = work / 'sys/firmware/devicetree/base'
group = dt / 'bus/pinctrl/main-mdio0-ethcap-default-pins'
group.mkdir(parents=True)
devmem = work / 'bin/devmem'
calls = work / 'devmem-calls'
devmem.write_text('#!/bin/sh\necho "$*" >> "$DEVMEM_CALLS"\n'
                  '[ -n "$DEVMEM_VALUE" ] || exit 1\necho "$DEVMEM_VALUE"\n')
devmem.chmod(0o755)


def run(mdc, value):
    """Run the board check with the cap's group giving MDC word mdc, devmem reading value ('' = it fails)."""
    pins = [0x160, mdc, 0x15c, 0x54000, 0x1b0, 0x10007] if mdc is not None else [0x15c, 0x54000, 0x1b0, 0x10007]
    (group / 'pinctrl-single,pins').write_bytes(struct.pack(f'>{len(pins)}I', *pins))
    calls.write_text('')
    result = subprocess.run(['sh', check], env=dict(env, LINKPOL_DT=str(work / 'proc/device-tree'),
                                                     DEVMEM_VALUE=value, DEVMEM_CALLS=str(calls)),
                            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    lines = [line for line in result.stdout.splitlines() if ' 4. ' in line or ' 5. ' in line]
    print('\n'.join(lines))
    reads = calls.read_text().split('\n')[:-1]
    assert all(r == '0x000f4160 32' for r in reads), f'devmem called other than as a read of the pad: {reads}'
    return result.returncode, lines, reads


rc, lines, reads = run(0x90000, '0x00090000')
assert rc == 0 and [line[:7] for line in lines] == ['PASS 4.', 'PASS 4.', 'PASS 5.'] and reads, lines
print('PASS cap: MDC slow in the device tree and in the pad register; the INT pin\'s line named')
for mdc, value, what in [(0x10000, '0x00090000', 'nominal drive in the device tree'),
                         (None, '0x00090000', 'no MDC entry in the device tree'),
                         (0x90000, '0x00010000', 'the pad register at nominal drive'),
                         (0x90000, '0x00110000', 'the pad register at fast drive'),
                         (0x90000, '', 'devmem cannot read the pad')]:
    rc, lines, reads = run(mdc, value)
    assert rc == 1 and sum(line.startswith('FAIL 4.') for line in lines) == 1, (what, lines)
    print('PASS cap rejected:', what)
for value, what in ((None, 'missing'), (struct.pack('>3I', 0x23, 14, 1), 'GPIO 14'),
                    (struct.pack('>3I', 0x23, 13, 0), 'active high'), (struct.pack('>2I', 0x23, 13), 'two cells'),
                    (struct.pack('>3I', 0, 13, 1), 'phandle 0'), (struct.pack('>3I', 0x24, 13, 1), 'another phandle')):
    (phy / 'kebag-logic,int-poll-gpios').unlink(missing_ok=True)
    if value is not None:
        (phy / 'kebag-logic,int-poll-gpios').write_bytes(value)
    rc, lines, reads = run(0x90000, '0x00090000')
    assert rc == 1 and sum(line.startswith('FAIL 5.') for line in lines) == 1, (what, lines)
    print('PASS cap rejected: kebag-logic,int-poll-gpios', what)
(phy / 'kebag-logic,int-poll-gpios').write_bytes(struct.pack('>3I', 0x23, 13, 1))
for prop, value, why in (('interrupts-extended', struct.pack('>3I', 0x23, 13, 2),
                          'the PHY would not be polled, the pin not read'),
                         ('interrupts', struct.pack('>I', 13), 'the PHY would not be polled, the pin not read'),
                         ('ti,int-pwdn-output', b'', 'a shared line, the pin not read')):
    (phy / prop).write_bytes(value)
    rc, lines, reads = run(0x90000, '0x00090000')
    (phy / prop).unlink()
    assert rc == 1 and [line for line in lines if line.startswith('FAIL')] == \
        [f'FAIL 5. /bus/ethernet/mdio/ethernet-phy@0 has {prop}: {why}'], (prop, lines)
    print('PASS cap rejected: the PHY with', prop)
gp = work / 'sys/firmware/devicetree/base/bus/gpio@601000/phandle'
gp.unlink()
rc, lines, reads = run(0x90000, '0x00090000')
gp.write_bytes(struct.pack('>I', 0x23))
assert rc == 1 and any(line.startswith('FAIL 5. no phandle for gpio@601000') for line in lines), lines
print('PASS cap rejected: no phandle for gpio@601000')
# 3 and 5 by the PHY the tree names: an RTL8211F has no INT pin to check, an unknown PHY is refused
DP83867, C22 = b'ethernet-phy-id2000.a231\0', b'ethernet-phy-ieee802.3-c22\0'
RTL8211F, RTL8211F_VD = b'ethernet-phy-id001c.c916\0', b'ethernet-phy-id001c.c878\0'
(phy / 'kebag-logic,int-poll-gpios').unlink()
for compatible, known, what in ((RTL8211F + C22, True, 'an RTL8211F'), (RTL8211F_VD + C22, False, 'an RTL8211F-VD'),
                                (C22 + RTL8211F, False, 'the RTL8211F ID second, where the kernel does not read it'),
                                (C22, False, 'no PHY ID')):
    (phy / 'compatible').write_bytes(compatible)
    rc, lines, reads = run(0x90000, '0x00090000')
    assert rc == (0 if known else 1) and lines[-1].startswith('SKIP 5. no DP83867'), (what, rc, lines)
    print('PASS', 'accepted:' if known else 'rejected:', what)
(phy / 'compatible').write_bytes(DP83867)
(phy / 'kebag-logic,int-poll-gpios').write_bytes(struct.pack('>3I', 0x23, 13, 1))
# the SK: no cap pin group, nothing read
(group / 'pinctrl-single,pins').unlink()
group.rmdir()
calls.write_text('')
result = subprocess.run(['sh', check], env=dict(env, LINKPOL_DT=str(work / 'proc/device-tree'),
                                                 DEVMEM_VALUE='0x00010000', DEVMEM_CALLS=str(calls)),
                        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
assert result.returncode == 0 and 'SKIP 4.' in result.stdout and 'SKIP 5.' in result.stdout and \
       not calls.read_text(), result.stdout
print('PASS no cap: checks 4 and 5 skipped, the pad not read')
