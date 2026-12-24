#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Stage a release's upload: the publication set under its published names, each with the bytes the receipt checked.

make publication runs it last in make release, after the receipt. Each asset of the set
(check_image_files.PUBLICATION) comes from where the build wrote it, with its .sha256 beside it and the receipt;
then check_image_files.py shipped reads the folder whole. A folder that fails is removed: what is left is what may
be uploaded, all of it and nothing else.
Usage: publication.py RECEIPT IMAGES OUT      (OUT must not exist yet)
Exit status: 0 with the folder staged, 1 without it, 2 on a usage error.
"""

import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_image_files  # noqa: E402


def place(source, target):
    """A hard link where the file system allows one, so a release does not hold each card twice; else a copy."""
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def stage(receipt, images, out):
    """Fill out with the publication set of the receipt's version, as the build wrote it."""
    version = json.loads(receipt.read_text())['bsp']['version']
    for name, source in check_image_files.publication(version).items():
        place(images / source, out / name)
        digest = check_image_files.sha256(out / name)
        (out / f'{name}.sha256').write_text(check_image_files.checksum_line(digest, name))
    shutil.copyfile(receipt, out / f'receipt-{version}.json')


def main(argv):
    if len(argv) != 3:
        print(__doc__.split('Usage: ', 1)[1].split('\n', 1)[0], file=sys.stderr)
        return 2
    receipt, images, out = map(Path, argv)
    try:
        out.mkdir()
    except FileExistsError:
        print(f'publication: {out} already exists: an upload is staged once, from one receipt', file=sys.stderr)
        return 1
    try:
        stage(receipt, images, out)
        findings = list(check_image_files.shipped_findings(receipt, out))
    except (OSError, KeyError, ValueError) as error:    # a missing asset, a receipt without a version
        findings = [f'cannot stage it: {type(error).__name__}: {error}']
    if findings:
        print('\n'.join(findings), file=sys.stderr)
        shutil.rmtree(out)
        print(f'publication: {len(findings)} findings: {out} removed', file=sys.stderr)
        return 1
    print(out)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
