#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise the real image input gate and post-overlay packager blocks.

Usage: python3 validation/pb2-tsn/test-built-dtb.py WORKDIR
Uses fdtput/fdtget; retains fixtures. No kernel build, signing or hardware.
"""
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

root = Path(__file__).resolve().parents[2]
work = Path(sys.argv[1]).resolve()
work.mkdir(parents=True, exist_ok=True)
builder = root / 'build-tdm8-uac2-pb2.sh'
source = builder.read_text()
definitions = source.split('case "${1:-all}" in')[0]
sk_dtbs = subprocess.run(['sh', str(root / 'tools/board-conf.sh'), 'sk', 'KERNEL_DTBS'],
                         check=True, text=True, capture_output=True).stdout.split()
node = '/bus@f0000/ethernet@8000000/mdio@f00/ethernet-phy@0'
name = 'k3-am62-pocketbeagle2-ethcap.dtb'
good = root / 'res/tdm8-pb2' / name
# the other caps' trees, which the same check wants beside it: as shipped
others = [good.with_name(f'{tree}.dtb') for tree in subprocess.run(
    ['sh', str(root / 'tools/board-conf.sh'), 'pb2', 'ETHCAP_TREES'],
    check=True, text=True, capture_output=True).stdout.split()[1:]]
failures = []
cpsw = '/bus@f0000/ethernet@8000000'
# strict TX DMA priority at probe: dropping a property or widening the channels fails
strict = ['ti,tx-dma-strict-priority', 'ti,host-port-fixed-priority', 'ti,tx-dma-channels', 'tx-dma-channels=8',
          'ti,dma-bus-priority-levels', 'ti,rx-dma-bus-priority', 'rx-dma-bus-priority=0']
# the MDC pad (docs/link-policy.md, "The MDC pad's drive strength"): back at nominal drive; given twice, slow then
# nominal (the last entry wins); the MDIO node and its pin group without the phandle that links them
mdio_pins = '/bus@f0000/pinctrl@f4000/main-mdio0-ethcap-default-pins'
mdc = ['mdc-nominal', 'mdc-twice', 'mdc-no-phandle']
variants = [None, 'eee-broken-100tx', 'eee-broken-1000t', 'compatible', 'wrong-node'] + strict
# the security accelerator enabled again: a packet DMA TX channel in class A's bin
variants += ['crypto-okay'] + mdc
# rev B's tree right, another cap's wrong: each gate must look at every cap's tree
wrong_others = {f'eee-of-{other.stem}': other for other in others}
variants += wrong_others


def phy_node(tree):
    """The one PHY node of a cap's tree."""
    nodes = subprocess.run(['fdtget', '-l', str(tree), f'{cpsw}/mdio@f00'], check=True, text=True,
                           capture_output=True).stdout.split()
    phy, = [n for n in nodes if n.startswith('ethernet-phy@')]
    return f'{cpsw}/mdio@f00/{phy}'


for missing in variants:
    case = work / (missing or 'good').replace(',', '-')
    case.mkdir()
    dtb = case / name
    shutil.copyfile(good, dtb)
    for other in others:
        shutil.copyfile(other, case / other.name)
    wrong = wrong_others.get(missing)
    if wrong:
        subprocess.run(['fdtput', '-d', str(case / wrong.name), phy_node(wrong), 'eee-broken-100tx'], check=True)
    elif missing == 'wrong-node':
        subprocess.run(['fdtput', '-d', str(dtb), node, 'eee-broken-100tx'], check=True)
        subprocess.run(['fdtput', str(dtb), '/', 'eee-broken-100tx'], check=True)
    elif missing == 'mdc-nominal':
        subprocess.run(['fdtput', '-t', 'x', str(dtb), mdio_pins, 'pinctrl-single,pins',
                        '160', '10000', '15c', '54000', '1b0', '10007'], check=True)
    elif missing == 'mdc-twice':
        subprocess.run(['fdtput', '-t', 'x', str(dtb), mdio_pins, 'pinctrl-single,pins',
                        '160', '90000', '15c', '54000', '160', '10000', '1b0', '10007'], check=True)
    elif missing == 'mdc-no-phandle':
        subprocess.run(['fdtput', '-d', str(dtb), cpsw + '/mdio@f00', 'pinctrl-0'], check=True)
        subprocess.run(['fdtput', '-d', str(dtb), mdio_pins, 'phandle'], check=True)
    elif missing == 'crypto-okay':
        subprocess.run(['fdtput', '-t', 's', str(dtb), '/bus@f0000/crypto@40900000', 'status', 'okay'], check=True)
    elif missing == 'rx-dma-bus-priority=0':
        subprocess.run(['fdtput', '-t', 'u', str(dtb), cpsw, 'ti,rx-dma-bus-priority', '0'], check=True)
    elif missing == 'tx-dma-channels=8':
        subprocess.run(['fdtput', '-t', 'u', str(dtb), cpsw, 'ti,tx-dma-channels', '8'], check=True)
    elif missing in strict:
        subprocess.run(['fdtput', '-d', str(dtb), cpsw, missing], check=True)
    elif missing:
        subprocess.run(['fdtput', '-d', str(dtb), node, missing], check=True)
    # Run ab_inputs from the actual builder, with only kernelrelease stubbed.
    (case / 'kernel/arch/arm64/boot').mkdir(parents=True)
    (case / 'kernel/arch/arm64/boot/Image.gz').write_bytes(b'fixture')
    (case / 'modules/lib/modules/test').mkdir(parents=True)
    (case / 'rootfs.tar.gz').write_bytes(b'fixture')
    # the SK-AM62B-P1's trees, which ab_inputs also requires: stand-ins here
    (case / 'sk').mkdir()
    for sk in sk_dtbs:
        (case / 'sk' / f'{sk}.dtb').write_bytes(b'fixture')
    q = shlex.quote
    script = definitions + f'''
SK_OUTDIR={q(str(case / 'sk'))}
KSRC={q(str(case / 'kernel'))}
STAGE={q(str(case / 'modules'))}
OUTDIR={q(str(case))}
KERNEL_DTBS=${{DTB_ETHCAP_NAME}}
M() {{ echo test; }}
ab_inputs {q(str(case / 'rootfs.tar.gz'))}
'''
    # $0 is the builder, so the HERE it derives is the BSP wherever this runs.
    result = subprocess.run(['bash', '-c', script, str(builder)], text=True, capture_output=True)
    print('ab_inputs', missing or 'good', 'rc', result.returncode, result.stderr.strip())
    if (result.returncode == 0) != (missing is None):
        failures.append(f'ab_inputs accepted {missing}' if missing else 'good DTB rejected')
    if wrong and f'{wrong.name}: ' not in result.stderr:
        failures.append(f'ab_inputs does not name {wrong.name}')
    # Execute each real fakeroot body: a valid slot then an overlay replacing
    # its DTB. Stub ownership/image writers only; policy and copy are real.
    for action, overlay_arg in [('bundle', 4), ('abcard', 5)]:
        body = source.split(f'\n{action}() {{', 1)[1].split("fakeroot -- bash -c '\n", 1)[1]
        body = body.split("\n\t' _", 1)[0].replace("'\"'\"'", "'")
        dst = case / action
        (dst / 'slot/boot').mkdir(parents=True)
        (dst / 'content').mkdir()
        (dst / 'overlay/boot').mkdir(parents=True)
        shutil.copyfile(dtb, dst / 'overlay/boot' / name)
        if wrong:
            shutil.copyfile(case / wrong.name, dst / 'overlay/boot' / wrong.name)
        packaged = dst / 'packaged'
        # tools/slot-finish.sh, a script of its own, takes chown from PATH
        stubs = dst / 'stubs'
        stubs.mkdir()
        (stubs / 'chown').write_text('#!/bin/sh\n')
        (stubs / 'chown').chmod(0o755)
        shim = f'''
PATH={q(str(stubs))}:$PATH
HERE={q(str(root))}
ab_slot_tree() {{ cp {shlex.join(map(str, [good, *others]))} "$1/boot/"; }}
chown() {{ :; }}
tar() {{ touch {q(str(packaged))}; }}
mke2fs() {{ touch {q(str(packaged))}; }}
'''
        args = [str(dst), 'test', 'unused']
        if overlay_arg == 5:
            args.append('1')
        args.append(str(dst / 'overlay'))
        result = subprocess.run(['bash', '-c', shim + body, str(builder), *args],
                                text=True, capture_output=True)
        print(action, 'overlay', missing or 'good', 'rc', result.returncode, result.stderr.strip())
        if packaged.exists() != (missing is None) or (missing is None and result.returncode):
            failures.append(f'{action} overlay: {missing or "good"}')
        if wrong and f'{wrong.name}: ' not in result.stderr:
            failures.append(f'{action} overlay does not name {wrong.name}')
assert not failures, failures
print('PASS compiled DTB properties of every cap, PHY identity, strict TX DMA properties, DMA bus levels, security accelerator disabled, MDC pad at slow drive, input and final overlay gates')
