#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""What a release publishes, and the receipt it publishes: the build receipt's public facts, by an allowlist.

The build receipt (tools/build-receipt.py) stays on the build host: it names the host's folders, the release's
output folder and the checkouts' places. The upload carries the receipt derived here instead, the same bytes
each time, so tools/check_image_files.py shipped derives it again and compares.

Each fact is checked for its type and each digest for its form: a receipt of another shape, or with a null
digest, is refused, never read around. Free text is one line with no folder in it, and a tool or program is
one the build receipt records. A tool is published as its name and version only, and a version line that holds
a path besides the tool's own is refused. Each key and value, then the text, is checked by tools/check_privacy.py: a
receipt that would publish a home or scratch path, an address or a listed word is never staged. A release's
loaders are exactly the pinned ones.
"""

import json
import os
import re

import check_privacy
import release_guard

# What the build receipt records of the host (tools/build-receipt.py): the tools the release recipe takes from
# PATH (the kernel's, the slot archive's, the cards'), the ones it takes from Buildroot's host folder (the
# bundle's, the boot folder's, the card's), each with the arguments that print its version, and the programs
# whose paths Buildroot's target packages record (docs/build/reproducible-build.md). The published receipt
# takes no other name.
HOST_TOOLS = {
    'aarch64-linux-gnu-gcc': ['--version'],
    'aarch64-linux-gnu-ld': ['--version'],
    'gcc': ['--version'],
    'make': ['--version'],
    'python3': ['--version'],
    'openssl': ['version'],
    'depmod': ['--version'],
    'tar': ['--version'],
    'gzip': ['--version'],
    'xz': ['--version'],
    'fakeroot': ['--version'],
    'mke2fs': ['-V'],
    'mcopy': ['--version'],
}
BR_HOST_TOOLS = {
    'rauc': ['--version'],
    'mksquashfs': ['-version'],
    'mkimage': ['-V'],
    'dtc': ['--version'],
    'genimage': ['--version'],
}
RECORDED_PROGRAMS = ('rsh', 'xauth', 'passwd')

# What a release publishes (docs/start-here.md), by its published name, and where under the images folder the
# build writes it. A published name is matched to its own source: the bytes of one checked asset under another
# name, or under no published name, are never shipped.
PUBLICATION = {'bosphorus-{v}.raucb': 'bosphorus-{v}.raucb',
               'sdcard-{v}.img.xz': 'sd/sdcard-{v}.img.xz',
               'sdcard-sk-am62b-p1-{v}.img.xz': 'sk/sdcard-sk-am62b-p1-{v}.img.xz'}
SHA256 = re.compile('[0-9a-f]{64}')
COMMIT = re.compile('[0-9a-f]{40}(?:[0-9a-f]{24})?')       # a SHA-1 or a SHA-256 repository's
UTC_OFFSET = re.compile('[+-][0-9]{4}')
# A release's loaders, as tools/release_guard.py loaders names them: the board, then the pin list's file name.
LOADER = re.compile(r'(?:pb2|sk)/[\w.+-]+')
CONTAINER = re.compile(r'localhost/bsp-build:[0-9a-f]{12}')     # tools/in-container.sh's image tag
# A folder in free text: a slash at the start or after a space or punctuation, then a name. A date's slashes
# (2023/03/25) follow a digit, not this.
FOLDER = re.compile(r"""(?:^|[\s:;=(\[{,"'])/[^\s/]""")
# A date a version line may hold (mksquashfs: 2023/03/25): its slashes are no folder's.
DATE = re.compile(r'(?<![\w/])\d{1,4}/\d{1,2}/\d{1,4}(?![\w/])')
# A version, as a whole word: digits and dots, and a suffix (1.47.2, 2024.10, 14.2.1+r1). The tool's name is
# not taken for one: aarch64 is no word on its own.
VERSION = re.compile(r'(?<![\w./~-])\d+(?:\.\d+)*(?:[-+~][0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?(?![\w./-])')
# What build-receipt.py records for a tool it could not run: published as it is.
NO_VERSION = re.compile(r'not found|exit \d+')
# tools/release.sh's fixed PATH: under make release, the programs the receipt records are found there or nowhere.
RELEASE_PATH = tuple(release_guard.PATH.split(':'))
PATTERN_NAMES = {SHA256: 'sha256', COMMIT: 'commit', UTC_OFFSET: 'UTC offset', LOADER: 'board/file loader name',
                 CONTAINER: 'bsp-build image tag'}


class Malformed(Exception):
    """The build receipt lacks a fact the published one needs, holds one of another form, or would publish a
    private one."""


def publication(version):
    """{published name: its path under the images folder} for one version."""
    return {name.format(v=version): source.format(v=version) for name, source in PUBLICATION.items()}


def take(receipt, path, *kinds):
    """The fact at path of the build receipt, its keys joined by dots; it must be of one of kinds."""
    value = receipt
    for key in path.split('.'):
        if not isinstance(value, dict) or key not in value:
            raise Malformed(f'{path}: missing')
        value = value[key]
    # JSON's true and false are Python ints too
    if not isinstance(value, kinds) or (isinstance(value, bool) and bool not in kinds):
        raise Malformed(f'{path}: {type(value).__name__}, not {" or ".join(k.__name__ for k in kinds)}')
    return value


def matching(pattern, value, where, empty=False):
    """value, when it is a string pattern matches whole (or None, when empty allows it)."""
    if value is None and empty:
        return None
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Malformed(f'{where}: not a {PATTERN_NAMES[pattern]}')
    return value


def text(value, where, empty=False):
    """A free-text fact: one line with no folder in it (a host's own), or None when empty allows it."""
    if value is None and empty:
        return None
    if not isinstance(value, str) or '\n' in value or FOLDER.search(value):
        raise Malformed(f'{where}: not one line without a folder')
    return value


def pinned_loaders():
    """{board/file: sha256} of both boards' pin lists in this checkout (res/sdcard/*-loaders.sha256): the
    release's own, as make publication runs from the release's checkout."""
    return {f'{board}/{name}': digest for board in release_guard.LOADER_VARIABLES
            for name, digest in release_guard.pinned(f'res/sdcard/{board}-loaders.sha256').items()}


def loaders(receipt):
    """{board/file: sha256} of a release's loaders: exactly the pinned ones, none missing, none more."""
    found = {matching(LOADER, name, f'inputs.loaders {name}'): matching(SHA256, digest, f'inputs.loaders {name}')
             for name, digest in take(receipt, 'inputs.loaders', dict).items()}
    pins = pinned_loaders()
    wrong = sorted((set(found) ^ set(pins)) | {name for name in set(found) & set(pins) if found[name] != pins[name]})
    if wrong:
        raise Malformed(f'inputs.loaders: not the pinned loaders: {", ".join(wrong)}')
    return found


def assets(receipt):
    """(version, {published name: the sha256 the receipt checked}): the publication set, every asset in it."""
    version = take(receipt, 'bsp.version', str)
    checked = take(receipt, 'dashboard_check.checked', dict)
    found = {}
    for name, source in publication(version).items():
        if source not in checked:
            raise Malformed(f'checked no {source}, so {name} cannot be shipped')
        found[name] = matching(SHA256, checked[source], f'dashboard_check.checked {source}')
    return version, found


def programs(receipt):
    """{program: path or None}, each a program the build receipt records: a path outside the release PATH is a
    host's own folder."""
    found = {}
    for name, path in take(receipt, 'host.programs', dict).items():
        if name not in RECORDED_PROGRAMS:
            raise Malformed(f'host.programs.{name}: not a program the receipt records')
        if path is not None and (not isinstance(path, str) or os.path.dirname(path) not in RELEASE_PATH):
            raise Malformed(f'host.programs.{name}: not in the release PATH, {":".join(RELEASE_PATH)}')
        found[name] = path
    return found


def tool_version(name, line, where):
    """'name version' of a tool's version line. A tool may print its own path first (/usr/bin/xz: ...): that
    goes. Any other path, joined to an option (-I/srv/x) or not, relative or under a home (~user), is a fact of
    the host and refuses the receipt: the line is never published, so nothing of it can leak by a shape this
    check did not foresee."""
    if not isinstance(line, str):
        raise Malformed(f'{where}: {type(line).__name__}, not str')
    line = line.strip()
    if '\n' in line:
        raise Malformed(f'{where}: not one line')
    if NO_VERSION.fullmatch(line):
        return line
    rest = DATE.sub('', re.sub(rf'^\S*/{re.escape(name)}:?(?=\s|$)', '', line))
    if '/' in rest or re.search(r'(?:^|\s)~', rest):
        raise Malformed(f'{where}: a path in its version line')
    version = VERSION.search(rest)
    if not version:
        raise Malformed(f'{where}: no version in its version line')
    return f'{name} {version.group()}'


def versions(receipt, part, known):
    """{tool: 'name version'}, each tool one of known (tool_version)."""
    found = {}
    for name, line in take(receipt, f'tools.{part}', dict).items():
        if name not in known:
            raise Malformed(f'tools.{part}.{name}: not a tool the receipt records')
        found[name] = tool_version(name, line, f'tools.{part}.{name}')
    return found


def facts(receipt):
    """The published receipt's content: the allowlist, each fact checked."""
    version, published = assets(receipt)
    bundles = take(receipt, 'raucb_payloads', dict)
    release = 'release' in receipt
    return {
        'release': release,
        'bsp': {'version': version,
                'commit': matching(COMMIT, take(receipt, 'bsp.commit', str), 'bsp.commit'),
                'source_date_epoch': take(receipt, 'bsp.source_date_epoch', int),
                # the changes' names stay on the host: make release builds from a clean clone only
                'clean': not take(receipt, 'bsp.changes', list)},
        'host': {'container': matching(CONTAINER, take(receipt, 'host.container', str, type(None)), 'host.container',
                                       empty=True),
                 'utc_offset': matching(UTC_OFFSET, take(receipt, 'host.utc_offset', str), 'host.utc_offset'),
                 'programs': programs(receipt)},
        'inputs': {'buildroot_tree': matching(COMMIT, take(receipt, 'inputs.buildroot_tree', str, type(None)),
                                              'inputs.buildroot_tree', empty=True),
                   'kernel_tree': matching(COMMIT, take(receipt, 'inputs.kernel_tree', str, type(None)),
                                           'inputs.kernel_tree', empty=True),
                   'kernel_tag': text(take(receipt, 'inputs.kernel_tag', str, type(None)), 'inputs.kernel_tag',
                                      empty=True),
                   # a developer receipt names its loaders by their folders, which stay on the host
                   'loaders': loaders(receipt) if release else None},
        'tools': {'host': versions(receipt, 'host', HOST_TOOLS),
                  'buildroot': versions(receipt, 'buildroot', BR_HOST_TOOLS)},
        'assets': published,
        'raucb_payloads': {name: matching(SHA256, bundles.get(source), f'raucb_payloads {source}')
                           for name, source in publication(version).items() if name.endswith('.raucb')},
        'dashboard_check': {'tool': text(take(receipt, 'dashboard_check.tool', str), 'dashboard_check.tool'),
                            'read': text(take(receipt, 'dashboard_check.read', str), 'dashboard_check.read')},
    }


def strings(value, where=''):
    """(place, text) for each key and string value of the published facts, as decoded: JSON escapes a character
    that is not ASCII, and the escaped text may no longer have the shape a check looks for."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield f'{where}{key} (key)', key
            yield from strings(item, f'{where}{key}.')
    elif isinstance(value, str):
        yield where.rstrip('.'), value


def derive(receipt):
    """The bytes of the published receipt; Malformed when a fact is missing, of another form, or private."""
    if not isinstance(receipt, dict):
        raise Malformed(f'a {type(receipt).__name__}, not a receipt')
    published = facts(receipt)
    listed = check_privacy.load_words()
    for place, rule in check_privacy.findings(strings(published), listed):
        raise Malformed(f'the published receipt would hold a {rule}, at {place}')
    serialized = json.dumps(published, indent=2, sort_keys=True) + '\n'
    lines = ((f'receipt:{number}', line) for number, line in enumerate(serialized.splitlines(), 1))
    for place, rule in check_privacy.findings(lines, listed):
        raise Malformed(f'the published receipt would hold a {rule}, at line {place.split(":")[1]}')
    return serialized.encode()
