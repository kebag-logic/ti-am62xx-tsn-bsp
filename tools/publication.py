#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Stage a release's upload: the publication set under its published names, each with the bytes the receipt checked.

make publication runs it last in make release, after the receipt. Each asset of the set
(public_receipt.PUBLICATION) comes from where the build wrote it, with its .sha256 beside it; the receipt beside
them is the published one, the build receipt's public facts (tools/public_receipt.py), never the build receipt,
which names the host's folders. Then check_image_files.py shipped reads the folder whole. A folder that fails, for
any reason, is removed: what is left is what may be uploaded, all of it and nothing else.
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
import public_receipt  # noqa: E402


class Refused(Exception):
    pass


def refuse_links(root, relative=''):
    """root, and each folder and file from it down to root/relative, must be no link: the bytes read through a link
    are another file's at the next look, and the receipt checked the build's own."""
    path = Path(root)
    for part in ('', *Path(relative).parts):
        path = path / part
        if path.is_symlink():
            raise Refused(f'{path} is a symbolic link: stage from the files the build wrote')


def place(source, target):
    """A hard link where the file system allows one, so a release does not hold each card twice; else a copy."""
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def stage(receipt, images, out):
    """Fill out with the publication set of the receipt's version, as the build wrote it, and the published
    receipt."""
    refuse_links(receipt)
    content = json.loads(Path(receipt).read_text())
    published = public_receipt.derive(content)
    version, _ = public_receipt.assets(content)
    for name, source in public_receipt.publication(version).items():
        refuse_links(images, source)
        place(images / source, out / name)
        digest = check_image_files.sha256(out / name)
        (out / f'{name}.sha256').write_text(check_image_files.checksum_line(digest, name))
    (out / f'receipt-{version}.json').write_bytes(published)


def staged_findings(receipt, images, out):
    """What stops the upload: an input that cannot be staged, then what shipped finds in the folder."""
    try:
        stage(receipt, images, out)
        return list(check_image_files.shipped_findings(receipt, out))
    except (OSError, ValueError, Refused, public_receipt.Malformed) as error:
        return [f'cannot stage it: {type(error).__name__}: {error}']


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
    findings = None
    try:
        findings = staged_findings(receipt, images, out)
    finally:
        # an error no finding foresaw removes the folder too, then stops with its trace
        if findings != []:
            shutil.rmtree(out)
    if findings:
        print('\n'.join(findings), file=sys.stderr)
        print(f'publication: {len(findings)} findings: {out} removed', file=sys.stderr)
        return 1
    print(out)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
