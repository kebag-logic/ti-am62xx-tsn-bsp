#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""The PHY node of every Ethernet Cap's tree follows the pinned kernel's own bindings.

Usage: python3 validation/pb2-tsn/test-dt-schema.py KERNEL_DIR WORKDIR [BSP_ROOT]
Runs the kernel's schema checker (tools/dt-schema.sh fetches it once) on the shipped blobs, with the
network bindings of KERNEL_DIR. dt-validate exits 0 even after a finding, and says nothing about a tree
without a PHY: so its lines are graded, and the node must be there.
Then the same check runs on copies of this repository's trees, each with a mistake, and must refuse
every one. With BSP_ROOT it checks that root's trees only: that is how it runs on the copies.
Uses fdtget and fdtput; retains the trees and the checker's output. No hardware.
"""
from pathlib import Path
import os
import shutil
import subprocess
import sys

OWN_ROOT = Path(__file__).resolve().parents[2]
BLOBS = 'res/tdm8-pb2'
MDIO = '/bus@f0000/ethernet@8000000/mdio@f00'
RTL8211F, C22 = 'ethernet-phy-id001c.c916', 'ethernet-phy-ieee802.3-c22'
# every PHY's binding, and the RTL8211F's own. The DP83867's names no compatible string, so the checker
# never applies it: that chip's own values are checked by our table alone (check-ethcap-dtb.sh).
LIMIT = 'realtek,rtl82xx:ethernet-phy'


def output(*command):
    return subprocess.run(command, check=True, text=True, stdout=subprocess.PIPE).stdout


def cap_trees(root):
    """The name of every cap's tree, by the list the build uses."""
    return output('sh', str(root / 'tools/board-conf.sh'), 'pb2', 'ETHCAP_TREES').split()


def phy_nodes(blob):
    return [f'{MDIO}/{name}' for name in output('fdtget', '-l', str(blob), MDIO).split() if name.startswith('ethernet-phy@')]


def check(root, bindings, work):
    """Checks every cap's tree of root; returns the number of trees refused."""
    names = cap_trees(root)
    for name in names:
        shutil.copyfile(root / BLOBS / f'{name}.dtb', work / f'{name}.dtb')
    folder = output('sh', str(OWN_ROOT / 'tools/dt-schema.sh')).strip()
    # From the trees' folder, by plain names: the checker shortens a path below the current folder.
    run = subprocess.run([sys.executable, f'{folder}/bin/dt-validate', '-s', str(bindings), '-l', LIMIT,
                          *(f'{name}.dtb' for name in names)],
                         cwd=work, env={**os.environ, 'PYTHONPATH': folder, 'PYTHONNOUSERSITE': '1'}, text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (work / 'dt-validate.log').write_text(run.stdout)
    if run.returncode or not names:
        sys.exit(f'FAIL dt-validate exit {run.returncode} on {len(names)} trees: {run.stdout[-2000:]}')
    refused = 0
    for name in names:
        found = [line for line in run.stdout.splitlines() if line.startswith(f'{name}.dtb: ethernet-phy@')]
        if not phy_nodes(work / f'{name}.dtb'):
            found.append('no PHY node')
        refused += bool(found)
        print(f'{"FAIL" if found else "PASS"} {name}: {"; ".join(found) or "no finding about its PHY"}')
    return refused


def break_phy(blob):
    """One mistake in a tree's PHY node; returns what the checker says about it."""
    node = phy_nodes(blob)[0]
    if output('fdtget', '-t', 's', str(blob), node, 'compatible').split()[0] == RTL8211F:
        output('fdtput', '-t', 's', str(blob), node, 'compatible', RTL8211F, C22)
        return 'is too long'
    output('fdtput', '-t', 'u', str(blob), node, 'reg', '32')
    return 'is greater than the maximum of 31'


def remove_phy(blob):
    for node in phy_nodes(blob):
        output('fdtput', '-r', str(blob), node)
    return 'no PHY node'


def refuses(what, mistake, kernel, work):
    """This check, started as local-ci.sh starts it, in a copy whose trees all have that mistake."""
    copy, names = work / what / 'bsp', cap_trees(OWN_ROOT)
    shutil.copytree(OWN_ROOT / 'boards', copy / 'boards')
    (copy / 'tools').mkdir()
    shutil.copy(OWN_ROOT / 'tools/board-conf.sh', copy / 'tools')
    (copy / BLOBS).mkdir(parents=True)
    wanted = {}
    for name in names:
        shutil.copy(OWN_ROOT / BLOBS / f'{name}.dtb', copy / BLOBS)
        wanted[name] = mistake(copy / BLOBS / f'{name}.dtb')
    run = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(kernel), str(work / what / 'out'), str(copy)],
                         cwd=copy, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (work / what / 'said.log').write_text(run.stdout)
    missed = [name for name, text in wanted.items()
              if not any(line.startswith(f'FAIL {name}: ') and text in line for line in run.stdout.splitlines())]
    good = run.returncode == 1 and not missed
    print(f'{"PASS" if good else "FAIL"} {what}: {"refused for every cap" if good else f"exit {run.returncode}, not refused: {missed}"}')
    return good


def main():
    kernel, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    bindings = kernel / 'Documentation/devicetree/bindings/net'
    if not (bindings / 'ethernet-phy.yaml').is_file():
        sys.exit(f'FAIL no bindings in {bindings}')
    work.mkdir(parents=True)
    if len(sys.argv) > 3:
        return int(check(Path(sys.argv[3]).resolve(), bindings, work) > 0)
    good = check(OWN_ROOT, bindings, work) == 0
    good &= refuses('a-mistake-in-each-tree', break_phy, kernel, work)
    good &= refuses('no-phy-in-each-tree', remove_phy, kernel, work)
    return int(not good)


if __name__ == '__main__':
    sys.exit(main())
