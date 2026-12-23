#!/usr/bin/env python3
"""Compare the per-package options and hooks two trees give Buildroot (test_hooks.py; image-proofs.md).

Usage: tools/proof/hooks.py BASE CANDIDATE BR_SRC OUT

BASE and CANDIDATE are two checkouts, BR_SRC a clean Buildroot checkout at their pin, OUT a new folder. Each tree
configures Buildroot with its own Makefile's defconfig command (make -n rootfs gives it), then Buildroot's printvars
lists every package's options, hooks and dependencies, the global hooks, and the common hooks' bodies. Paths are
replaced by names, so the two lists compare. Every variable must be equal. OUT/hooks.json holds the result, with
flexptp-gptp's lists named: the CMake recipe of the last tree, which a loop run too early would miss.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

VARS = ('%_CONF_OPTS %_HOOKS %_DEPENDENCIES PACKAGES SOURCE_DATE_EPOCH KL_LIBTOOL_NO_BUILD_RPATH '
        'KL_UTIL_LINUX_LIBS_FROM_UTIL_LINUX KL_USB_CATALOGUE_NAMES')
NAMED = 'FLEXPTP_GPTP'


def defconfig_command(tree, br_src, out):
    """The tree's own Buildroot configure call: the first line of make -n rootfs. make -n still runs the lines
    that call $(MAKE), so it runs against a stand-in Buildroot, which the real one then replaces."""
    with tempfile.TemporaryDirectory() as stand_in:
        (Path(stand_in) / 'Makefile').write_text('all:\n.DEFAULT: ;\n')
        lines = subprocess.run(['make', '-n', '-s', '--no-print-directory', 'rootfs', f'BR_SRC={stand_in}',
                                f'BR_OUT={out}', 'CPUS=1', 'BR_PER_PACKAGE=1', 'KL_DEVELOPER=0'], cwd=tree,
                               capture_output=True, text=True, check=True).stdout.splitlines()
        command = [str(br_src) if word == stand_in else word for word in shlex.split(lines[0])]
    if command[-1] != 'bb_pocketbeagle2_avb_defconfig' or str(br_src) not in command:
        raise SystemExit(f'hooks: {tree}: unexpected first rootfs line {lines[0]!r}')
    return command


def printvars(tree, br_src, out):
    command = defconfig_command(tree, br_src, out)
    subprocess.run(command, cwd=tree, check=True, capture_output=True)
    run = subprocess.run(command[:-1] + ['-s', 'printvars', f'VARS={VARS}'], cwd=tree, capture_output=True,
                         text=True)
    if run.returncode:
        raise SystemExit(f'hooks: {tree}: printvars failed: {run.stderr[-2000:]}')
    values, name = {}, None
    for line in run.stdout.splitlines():
        # a define's body goes on over several lines: those carry no NAME= of their own
        match = re.match(r'([A-Za-z0-9_.-]+)=(.*)', line)
        if match:
            name, values[match.group(1)] = match.group(1), match.group(2)
        elif name:
            values[name] += '\n' + line
    return values


def normalise(value, tree, br_src, out):
    """Paths as names: the tree's root, its external trees, Buildroot and the output folder. A script a hook runs
    is named by its content, so a moved file is the same script and an edited one is not."""
    for script in set(re.findall(r'python3 (\S+\.py)', value)):
        value = value.replace(script, f'<script {hashlib.sha256(Path(script).read_bytes()).hexdigest()[:16]}>')
    tree = str(Path(tree).resolve())
    for path, name in ((f'{tree}/br2-external/../', '<BSP>/'), (f'{tree}/common/kl-common-end', '<KL_COMMON_END>'),
                       (f'{tree}/common/kl-common', '<KL_COMMON>'), (f'{tree}/br2-external', '<KL_AM62X>'),
                       (str(out), '<O>'), (str(br_src), '<BR>'), (tree, '<BSP>')):
        value = value.replace(path, name)
    return ' '.join(value.split())


def compare(base, cand, br_src, out):
    out.mkdir()
    norm = {}
    for label, tree in (('base', base), ('candidate', cand)):
        raw = printvars(tree, br_src, out / label)
        (out / f'{label}.vars').write_text(''.join(f'{k}={v}\n' for k, v in sorted(raw.items())))
        norm[label] = {k: normalise(v, tree, br_src, out / label) for k, v in raw.items()}
    names = sorted(set(norm['base']) | set(norm['candidate']))
    differ = [n for n in names if norm['base'].get(n) != norm['candidate'].get(n)]
    packages = norm['candidate'].get('PACKAGES', '').split()
    result = {'variables': len(names), 'packages': len(packages), 'differ': differ,
              NAMED.lower(): {n: norm['candidate'][n] for n in names if n.startswith(NAMED + '_')
                              and norm['candidate'].get(n)}}
    (out / 'hooks.json').write_text(json.dumps(result, indent=1, sort_keys=True) + '\n')
    print(f'hooks: {len(names)} variables, {len(packages)} packages; {len(differ)} differ: {differ or "none"}')
    return not differ


def main(argv):
    if len(argv) != 5:
        print(__doc__, file=sys.stderr)
        return 2
    base, cand, br_src, out = (Path(a).resolve() for a in argv[1:])
    return 0 if compare(base, cand, br_src, out) else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv))
