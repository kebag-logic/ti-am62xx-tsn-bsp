#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""What a release publishes, and the receipt it publishes: the build receipt's public facts, by an allowlist.

The build receipt (tools/build-receipt.py) stays on the build host: it names the host's folders, the release's
output folder and the checkouts' places. The upload carries the receipt derived here instead, the same bytes
each time, so tools/check_image_files.py shipped derives it again and compares.

Each fact is checked for its type and each digest for its form: a receipt of another shape, or with a null
digest, is refused, never read around. The text is then checked by tools/check_privacy.py: a receipt that
would publish a home or scratch path, an address or a listed word is never staged.
"""

import json
import os
import re

import check_privacy
import release_guard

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
# tools/release.sh's fixed PATH: under make release, the programs the receipt records are found there or nowhere.
RELEASE_PATH = tuple(release_guard.PATH.split(':'))
PATTERN_NAMES = {SHA256: 'sha256', COMMIT: 'commit', UTC_OFFSET: 'UTC offset', LOADER: 'board/file loader name'}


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


def loaders(receipt):
    """{board/file: sha256} of a release's loaders, each name as the release's check gave it."""
    return {matching(LOADER, name, f'inputs.loaders {name}'): matching(SHA256, digest, f'inputs.loaders {name}')
            for name, digest in take(receipt, 'inputs.loaders', dict).items()}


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
    """{program: path or None}: a path outside the release PATH is a host's own folder."""
    found = {}
    for name, path in take(receipt, 'host.programs', dict).items():
        if path is not None and (not isinstance(path, str) or os.path.dirname(path) not in RELEASE_PATH):
            raise Malformed(f'host.programs.{name}: not in the release PATH, {":".join(RELEASE_PATH)}')
        found[name] = path
    return found


def versions(receipt, part):
    """{tool: its version line}, each a string."""
    found = take(receipt, f'tools.{part}', dict)
    for name, line in found.items():
        if not isinstance(line, str):
            raise Malformed(f'tools.{part} {name}: {type(line).__name__}, not str')
    return dict(found)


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
        'host': {'container': take(receipt, 'host.container', str, type(None)),
                 'utc_offset': matching(UTC_OFFSET, take(receipt, 'host.utc_offset', str), 'host.utc_offset'),
                 'programs': programs(receipt)},
        'inputs': {'buildroot_tree': matching(COMMIT, take(receipt, 'inputs.buildroot_tree', str, type(None)),
                                              'inputs.buildroot_tree', empty=True),
                   'kernel_tree': matching(COMMIT, take(receipt, 'inputs.kernel_tree', str, type(None)),
                                           'inputs.kernel_tree', empty=True),
                   'kernel_tag': take(receipt, 'inputs.kernel_tag', str, type(None)),
                   # a developer receipt names its loaders by their folders, which stay on the host
                   'loaders': loaders(receipt) if release else None},
        'tools': {'host': versions(receipt, 'host'), 'buildroot': versions(receipt, 'buildroot')},
        'assets': published,
        'raucb_payloads': {name: matching(SHA256, bundles.get(source), f'raucb_payloads {source}')
                           for name, source in publication(version).items() if name.endswith('.raucb')},
        'dashboard_check': {'tool': take(receipt, 'dashboard_check.tool', str),
                            'read': take(receipt, 'dashboard_check.read', str)},
    }


def derive(receipt):
    """The bytes of the published receipt; Malformed when a fact is missing, of another form, or private."""
    if not isinstance(receipt, dict):
        raise Malformed(f'a {type(receipt).__name__}, not a receipt')
    text = json.dumps(facts(receipt), indent=2, sort_keys=True) + '\n'
    lines = ((f'receipt:{number}', line) for number, line in enumerate(text.splitlines(), 1))
    for place, rule in check_privacy.findings(lines, check_privacy.load_words()):
        raise Malformed(f'the published receipt would hold a {rule}, at line {place.split(":")[1]}')
    return text.encode()
