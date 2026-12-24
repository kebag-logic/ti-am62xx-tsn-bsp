#!/usr/bin/env python3
"""The identity fixture of proof 1 (docs/developer/image-proofs.md): one version, build ID and date for two trees.

Usage: tools/proof/fixture.py apply CHECKOUT
       tools/proof/fixture.py check CHECKOUT

Two commits never build the same bytes as they stand: the build ID holds the commit, and every date is the
commit's. Proof 1 asks only whether a change alters what the tree builds, so it stamps both trees alike first.

apply writes the fixture version into the literal VERSION file (res/sdcard/build-sdcard.py reads that file, and
names the card's file systems after it), and makes the version tool give the fixture's three answers: version,
build ID, epoch. Every other reader of the identity goes through the version tool. check proves the answers.

The fixture is not a product: a patched tree is not clean, so make release refuses it (tools/test_proof.py).
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
from pathlib import Path
import re
import subprocess
import sys

VERSION = '9.9.99'
BUILD_ID = VERSION + '+000000000000'
EPOCH = '1797984000'  # 2026-12-23 00:00:00 UTC
ANSWERS = {'version': VERSION, 'build-id': BUILD_ID, 'epoch': EPOCH}

MARK = '# proof-1 identity fixture (tools/proof/fixture.py): this tree is not a product build'
# Appended before the tool's entry point: the functions it calls are looked up when they run, so these win.
# Any argument is accepted, as the tool's own functions take an optional root.
OVERRIDE = f'''
{MARK}
def version(*_args, **_kwargs):
    return {VERSION!r}


def build_id(*_args, **_kwargs):
    return {BUILD_ID!r}


def epoch(*_args, **_kwargs):
    return {EPOCH!r}


'''
ENTRY = re.compile(r"^if __name__ == ['\"]__main__['\"]:$", re.M)


class FixtureError(Exception):
    pass


def version_tools(checkout):
    """The files that define the version tool's answers. Exactly one: the fixture cannot silently miss one."""
    found = []
    tracked = subprocess.run(['git', '-C', str(checkout), 'ls-files', '-z', '--', '*version.py'],
                             capture_output=True, text=True, check=True).stdout.split('\0')
    for path in (checkout / name for name in sorted(filter(None, tracked))):
        text = path.read_text()
        if all(re.search(rf'^def {name}\(', text, re.M) for name in ('version', 'build_id', 'epoch')):
            found.append(path)
    if len(found) != 1:
        raise FixtureError(f'{checkout}: expected one version tool, found {[str(p) for p in found]}')
    return found[0]


def apply(checkout):
    tool = version_tools(checkout)
    text = tool.read_text()
    if MARK in text:
        raise FixtureError(f'{tool}: the fixture is applied already')
    entries = ENTRY.findall(text)
    if len(entries) != 1:
        raise FixtureError(f'{tool}: expected one entry point, found {len(entries)}')
    tool.write_text(ENTRY.sub(lambda m: OVERRIDE.lstrip('\n') + m.group(0), text))
    (checkout / 'VERSION').write_text(VERSION + '\n')
    check(checkout)


def check(checkout):
    """The version tool, run in the checkout as the build runs it, gives the fixture's answers."""
    for action, want in ANSWERS.items():
        got = subprocess.run([sys.executable, 'tools/version.py', action], cwd=checkout, capture_output=True,
                             text=True)
        if got.returncode or got.stdout.strip() != want:
            raise FixtureError(f'{checkout}: version.py {action} gives {got.stdout.strip()!r} '
                               f'({got.stderr.strip()}), not {want!r}')
    if (checkout / 'VERSION').read_text() != VERSION + '\n':
        raise FixtureError(f'{checkout}: VERSION is not the fixture version')


def main(argv):
    if len(argv) != 3 or argv[1] not in ('apply', 'check'):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        (apply if argv[1] == 'apply' else check)(Path(argv[2]).resolve())
    except FixtureError as e:
        print(f'fixture: {e}', file=sys.stderr)
        return 1
    print(f'fixture: {argv[2]} answers {VERSION}, {BUILD_ID}, epoch {EPOCH}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
