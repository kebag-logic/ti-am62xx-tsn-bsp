#!/usr/bin/env python3
"""Hash every artifact of one proof build and read its identity stamps (docs/developer/image-proofs.md).

Usage: tools/proof/collect.py --mode fixture|release --bsp DIR --br-out DIR --loaders DIR --sk-loaders DIR --out DIR

Writes OUT/hashes.json and keeps in OUT what a later look needs: the bundle, both root archives, both boot
scripts, the bundle manifest, the slot's two version files, the receipt and the compressed cards. The raw cards
and the build trees are only hashed.
Run it in the release container: it takes unsquashfs from the build's own host tools, and mtools from the host.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
import argparse
import configparser
import hashlib
import json
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tarfile

SK_CARD = 'sdcard-sk-am62b-p1-{v}.img'
LOADERS = ('tiboot3.bin', 'tispl.bin', 'u-boot.img')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def file_sha256(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def payload_end(bundle):
    """N: the SquashFS bytes_used (superblock offset 40) rounded up to 4 KiB. The payload is [0, N)."""
    with open(bundle, 'rb') as f:
        f.seek(40)
        used = struct.unpack('<Q', f.read(8))[0]
    return (used + 4095) // 4096 * 4096


def bundle_parts(bundle):
    data = Path(bundle).read_bytes()
    n = payload_end(bundle)
    return {'size': len(data), 'payload_end': n, 'payload_sha256': sha256(data[:n]),
            'suffix_sha256': sha256(data[n:]), 'sha256': sha256(data)}


# A merged-/usr root keeps the modules in usr/lib/modules, its lib being a link to usr/lib; a split root in
# lib/modules. A tar names each entry by one path only, so both are read.
MODULE_FOLDERS = ('lib/modules/', 'usr/lib/modules/')


def slot_members(archive):
    """The kernel, each device tree and the modules, as the slot archive ships them, and its two version files."""
    hashes, modules, texts = {}, [], {}
    with tarfile.open(archive) as tar:
        for m in sorted(tar.getmembers(), key=lambda m: m.name):
            name = m.name.removeprefix('./')
            if name.startswith(MODULE_FOLDERS):
                body = tar.extractfile(m).read() if m.isfile() else m.linkname.encode()
                modules.append(f'{sha256(body)}  {m.type.decode()} {name}\n')
            elif m.isfile() and name.startswith('boot/'):
                hashes[f'slot {name}'] = sha256(tar.extractfile(m).read())
            elif name in ('etc/os-release', 'etc/bsp-version'):
                texts[name] = tar.extractfile(m).read().decode()
    if not modules:
        # An empty list hashes alike in any two builds: the row would pass while comparing nothing.
        raise SystemExit(f'collect: {archive}: no modules in {" or ".join(MODULE_FOLDERS)}')
    hashes['slot modules'] = sha256(''.join(modules).encode())
    return hashes, texts


def fat_offset(card):
    """The byte offset of partition 1, the boot partition, from the card's MBR."""
    with open(card, 'rb') as f:
        mbr = f.read(512)
    if mbr[510:512] != b'\x55\xaa':
        raise SystemExit(f'collect: {card}: no MBR')
    return struct.unpack_from('<I', mbr, 446 + 8)[0] * 512


def boot_files(card, out, prefix):
    """The boot partition's loaders and boot script, copied out of the card with mtools."""
    offset, found = fat_offset(card), {}
    for name in LOADERS + ('boot.scr',):
        dest = out / f'{prefix}-{name}'
        subprocess.run(['mcopy', '-n', '-i', f'{card}@@{offset}', f'::/{name}', str(dest)], check=True)
        found[name] = file_sha256(dest)
    return found


def pinned(listing):
    return {name: digest for digest, name in (line.split() for line in Path(listing).read_text().splitlines())}


def os_release(text):
    return {k: v.strip('"') for k, v in (line.split('=', 1) for line in text.splitlines() if '=' in line)}


def boot_id(script, key):
    """The value the boot script puts on the command line; its comments name the key too."""
    pattern = re.compile(rb'\b' + re.escape(key.encode()) + rb'=([^\s"]+)')
    values = {match.group(1).decode()
              for line in Path(script).read_bytes().splitlines() if not line.lstrip().startswith(b'#')
              for match in pattern.finditer(line)}
    return values.pop() if len(values) == 1 else None


def manifest_version(unsquashfs, bundle, out):
    text = subprocess.run([str(unsquashfs), '-cat', str(bundle), 'manifest.raucm'], check=True,
                          capture_output=True, text=True).stdout
    (out / 'manifest.raucm').write_text(text)
    config = configparser.ConfigParser()
    config.read_string(text)
    return config['update']['version'], config['bundle'].get('format', 'plain')


def collect(args):
    bsp, br_out, out = Path(args.bsp), Path(args.br_out), Path(args.out)
    out.mkdir()
    version = (bsp / 'VERSION').read_text().strip()
    images = bsp / 'images'
    bundle = images / f'bosphorus-{version}.raucb'
    cards = {'pb2': images / 'sd' / f'sdcard-{version}.img', 'sk': images / 'sk' / SK_CARD.format(v=version)}
    hashes = {'root archive': file_sha256(br_out / 'images/rootfs.tar.gz'),
              'slot archive': file_sha256(images / f'work-{version}/raucb/rootfs.tar.gz')}
    members, texts = slot_members(images / f'work-{version}/raucb/rootfs.tar.gz')
    hashes.update(members)
    parts = bundle_parts(bundle)
    hashes['bundle payload'] = parts['payload_sha256']
    loaders = {}
    for board, card in cards.items():
        hashes[f'{board} card'] = file_sha256(card)
        found = boot_files(card, out, board)
        hashes[f'{board} boot script'] = found.pop('boot.scr')
        loaders[board] = {'card': found, 'pinned': pinned(bsp / f'res/sdcard/{board}-loaders.sha256'),
                          'given': {n: file_sha256(Path(getattr(args, f'{board}_loaders')) / n) for n in LOADERS}}
    for xz in sorted(images.rglob('*.xz')):
        hashes[f'compressed {xz.name}'] = file_sha256(xz)
        shutil.copy2(xz, out / xz.name)
    bundle_version, parts['format'] = manifest_version(br_out / 'host/bin/unsquashfs', bundle, out)
    shutil.copy2(bundle, out / 'bundle.raucb')
    shutil.copy2(br_out / 'images/rootfs.tar.gz', out / 'root-archive.tar.gz')
    shutil.copy2(images / f'work-{version}/raucb/rootfs.tar.gz', out / 'slot-archive.tar.gz')
    for name in ('etc/os-release', 'etc/bsp-version'):
        (out / Path(name).name).write_text(texts[name])
    receipt = images / f'receipt-{version}.json'
    if receipt.exists():
        shutil.copy2(receipt, out / 'receipt.json')
    release = os_release(texts['etc/os-release'])
    stamps = {'bsp-version': texts['etc/bsp-version'].strip(), 'os-release VERSION_ID': release.get('VERSION_ID'),
              'os-release VERSION': release.get('VERSION'), 'os-release BUILD_ID': release.get('BUILD_ID'),
              'bundle version': bundle_version, 'pb2.boot': boot_id(out / 'pb2-boot.scr', 'pb2.boot'),
              'sk.boot': boot_id(out / 'sk-boot.scr', 'sk.boot')}
    commit = subprocess.run(['git', '-C', str(bsp), 'rev-parse', 'HEAD'], check=True, capture_output=True,
                            text=True).stdout.strip()
    result = {'mode': args.mode, 'commit': commit, 'version': version, 'artifacts': hashes, 'bundle': parts,
              'stamps': stamps, 'loaders': loaders,
              'kept': {p.name: file_sha256(p) for p in sorted(out.iterdir()) if p.is_file()}}
    (out / 'hashes.json').write_text(json.dumps(result, indent=1, sort_keys=True) + '\n')
    print(f'collect: {len(hashes)} artifacts of {commit[:12]} ({args.mode}) in {out}/hashes.json')


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('fixture', 'release'), required=True)
    for name in ('bsp', 'br-out', 'loaders', 'sk-loaders', 'out'):
        parser.add_argument(f'--{name}', required=True)
    args = parser.parse_args(argv[1:])
    args.pb2_loaders = args.loaders
    collect(args)


if __name__ == '__main__':
    main(sys.argv)
