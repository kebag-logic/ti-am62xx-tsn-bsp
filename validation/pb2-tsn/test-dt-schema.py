#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""The PHY nodes of every Ethernet Cap's tree follow the pinned kernel's own bindings.

Usage: python3 validation/pb2-tsn/test-dt-schema.py KERNEL_DIR WORKDIR
Runs the kernel's schema checker (tools/dt-schema.sh fetches it once) on the shipped blobs, with the
network bindings of KERNEL_DIR. dt-validate exits 0 even after a finding, and says nothing about a node
it has no binding for. So its lines are graded, and trees with a planted mistake must be reported.
Uses fdtput; retains the edited trees and the checker's output. No hardware.
"""
from pathlib import Path
import os
import shutil
import subprocess
import sys

root = Path(__file__).resolve().parents[2]
bindings = Path(sys.argv[1]).resolve() / 'Documentation/devicetree/bindings/net'
work = Path(sys.argv[2]).resolve()
blobs = root / 'res/tdm8-pb2'
MDIO = '/bus@f0000/ethernet@8000000/mdio@f00'
# every PHY's binding, and the RTL8211F's own. The DP83867's names no compatible string, so the checker
# never applies it: that chip's own values are checked by our table alone (check-ethcap-dtb.sh).
LIMIT = 'realtek,rtl82xx:ethernet-phy'

# (name, tree, fdtput's arguments around the file, text the checker must say about the PHY)
MISTAKES = [
    ('rtl8211f-second-string', 'k3-am62-pocketbeagle2-ethcap-revd',
     ['-t', 's'], [f'{MDIO}/ethernet-phy@1', 'compatible', 'ethernet-phy-id001c.c916', 'ethernet-phy-ieee802.3-c22'],
     'is too long'),
    ('dp83867-address', 'k3-am62-pocketbeagle2-ethcap',
     ['-t', 'u'], [f'{MDIO}/ethernet-phy@0', 'reg', '32'], 'is greater than the maximum of 31'),
]


def cap_trees():
    """Every cap's tree, by the list the build uses."""
    names = subprocess.run(['sh', str(root / 'tools/board-conf.sh'), 'pb2', 'ETHCAP_TREES'],
                           check=True, text=True, capture_output=True).stdout.split()
    return [blobs / f'{name}.dtb' for name in names]


def plant(name, tree, options, edit):
    """A copy of a tree with one mistake."""
    copy = work / f'{name}.dtb'
    shutil.copyfile(blobs / f'{tree}.dtb', copy)
    subprocess.run(['fdtput', *options, str(copy), *edit], check=True)
    return copy


def findings(trees):
    """The checker's lines about a PHY node, by tree. One run for all: reading the bindings takes most of it."""
    folder = subprocess.run(['sh', str(root / 'tools/dt-schema.sh')], check=True, text=True,
                            stdout=subprocess.PIPE).stdout.strip()
    run = subprocess.run([sys.executable, f'{folder}/bin/dt-validate', '-s', str(bindings), '-l', LIMIT, *map(str, trees)],
                         env={**os.environ, 'PYTHONPATH': folder, 'PYTHONNOUSERSITE': '1'}, text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (work / 'dt-validate.log').write_text(run.stdout)
    if run.returncode:
        sys.exit(f'FAIL dt-validate exit {run.returncode}: {run.stdout[-2000:]}')
    return {tree: [line for line in run.stdout.splitlines() if line.startswith(f'{tree}: ethernet-phy@')]
            for tree in trees}


def main():
    if not (bindings / 'ethernet-phy.yaml').is_file():
        sys.exit(f'FAIL no bindings in {bindings}')
    work.mkdir(parents=True, exist_ok=True)
    caps = cap_trees()
    planted = {plant(name, tree, options, edit): wanted for name, tree, options, edit, wanted in MISTAKES}
    found = findings([*caps, *planted])
    failed = not caps
    for tree in caps:
        failed |= bool(found[tree])
        print(f'{"FAIL" if found[tree] else "PASS"} {tree.stem}: {found[tree] or "no finding about its PHY"}')
    for tree, wanted in planted.items():
        said = any(wanted in line for line in found[tree])
        failed |= not said
        print(f'{"PASS" if said else "FAIL"} planted, {tree.stem}: '
              f'{"reported" if said else f"not reported ({wanted}): {found[tree]}"}')
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
