#!/usr/bin/env python3
"""Every archive an image downloads is hash-checked.

Usage: tools/check_package_hashes.py [--root DIR] --defconfig PATH [--exempt PACKAGE...]

The defconfig, relative to the root, must force hash checks. Every package of the root's br2-external/package that
downloads must have a .hash file with a sha256 line: without one, Buildroot only warns and uses the cached archive;
with one, an archive it does not list stops the build. The BSP names its defconfig and its exempt packages
(tools/test_package_hashes.py); --root is by default the BSP this file is in.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT

import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]  # the default --root: the BSP whose common/ holds this file
FORCE = 'BR2_DOWNLOAD_FORCE_CHECK_HASHES=y'


def downloads(mk):
    """True when the package's recipe names a site that is not a local folder."""
    prefix = mk.parent.name.upper().replace('-', '_')
    text = mk.read_text()
    if not re.search(rf'^{prefix}_SITE\s*=', text, re.M):
        return False
    return not re.search(rf'^{prefix}_SITE_METHOD\s*=\s*local\s*$', text, re.M)


def hashed(folder):
    """The sha256 lines of the package's .hash file."""
    path = folder / f'{folder.name}.hash'
    if not path.exists():
        return []
    return [line for line in path.read_text().splitlines() if re.match(r'^sha256\s+[0-9a-f]{64}\s+\S+$', line)]


def findings(root, defconfig, exempt=()):
    """(place, problem) for the defconfig and each downloading package without a hash."""
    found = []
    if FORCE not in (root / defconfig).read_text().splitlines():
        found.append((defconfig, f'no {FORCE}'))
    for mk in sorted((root / 'br2-external/package').glob('*/*.mk')):
        name = mk.parent.name
        if name not in exempt and downloads(mk) and not hashed(mk.parent):
            found.append((f'br2-external/package/{name}', f'downloads, and {name}.hash has no sha256 line'))
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--root', type=Path, default=ROOT, help='the BSP checkout (default: this one)')
    parser.add_argument('--defconfig', required=True, help='the release defconfig, relative to the root')
    parser.add_argument('--exempt', nargs='*', default=[], metavar='PACKAGE', help='packages outside the release')
    args = parser.parse_args(argv)
    found = findings(args.root.resolve(), args.defconfig, set(args.exempt))
    for place, problem in found:
        print(f'{place}: {problem}')
    print(f'package hashes: {len(found)} finding(s)')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
