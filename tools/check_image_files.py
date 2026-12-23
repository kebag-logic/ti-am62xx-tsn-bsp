#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Keep the dashboard stack off the board: no Grafana, Prometheus or nginx in an image.

The board's telemetry exporter is served to Prometheus and Grafana on the USB host, never on the board. Grafana is
AGPL-3.0: in an image, a RAUC bundle or a release asset it would oblige us to deliver its source. This check fails
the build before that can happen.

Usage:
  check_image_files.py tree TARGET_DIR      every path of an image's target tree (post-build.sh, at each build)
  check_image_files.py config DEFCONFIG...  every BR2_PACKAGE_ option set in each defconfig (CI)

A finding is a file or folder name, or a package option, that holds one of the forbidden names in any case. Each
finding is printed as "path: names <name>"; the last line is a summary. Exit status: 0 with no finding, 1 with one,
2 on a usage error.
"""

import os
import re
import sys

FORBIDDEN = ('grafana', 'prometheus', 'nginx')
PACKAGE_OPTION = re.compile(r'^(BR2_PACKAGE_\w+)=(.*)$')


def forbidden_in(name):
    """Return the first forbidden name that name holds, in any case, or None."""
    lower = name.lower()
    for word in FORBIDDEN:
        if word in lower:
            return word
    return None


def tree_findings(target):
    """Yield (path, word) for every file, folder or link under target whose own name holds a forbidden name."""
    for folder, folders, files in os.walk(target):
        for name in sorted(folders + files):
            word = forbidden_in(name)
            if word:
                yield os.path.relpath(os.path.join(folder, name), target), word


def config_findings(defconfig):
    """Yield (path:line option, word) for every package option set in defconfig that names a forbidden package."""
    with open(defconfig, encoding='utf-8') as lines:
        for number, line in enumerate(lines, 1):
            match = PACKAGE_OPTION.match(line.strip())
            if not match or match.group(2) in ('n', ''):
                continue
            word = forbidden_in(match.group(1))
            if word:
                yield f'{defconfig}:{number} {match.group(1)}', word


def report(findings, what):
    """Print the findings and a summary line; return the exit status."""
    count = 0
    for where, word in findings:
        print(f'{where}: names {word}')
        count += 1
    verdict = 'OK' if count == 0 else 'FAIL'
    print(f'image files: {verdict} ({what}, {count} findings; forbidden: {", ".join(FORBIDDEN)})')
    return 0 if count == 0 else 1


def main(argv):
    """Run the mode argv names; return the exit status."""
    if len(argv) == 2 and argv[0] == 'tree':
        if not os.path.isdir(argv[1]):
            print(f'check_image_files: {argv[1]} is not a folder', file=sys.stderr)
            return 2
        return report(tree_findings(argv[1]), f'tree {argv[1]}')
    if len(argv) >= 2 and argv[0] == 'config':
        findings = [f for defconfig in argv[1:] for f in config_findings(defconfig)]
        return report(findings, f'{len(argv) - 1} defconfigs')
    print(__doc__.split('\n\n')[2], file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
