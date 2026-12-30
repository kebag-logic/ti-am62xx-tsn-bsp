#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Tests of check_image_files.py, and that every producer runs its final check on what it wrote.

The final check reads real file systems with real tools: a test that needs one this host lacks (mtools, mke2fs,
sfdisk, mksquashfs, zstd) says SKIPPED with its name. In CI it fails instead: a skip there would read as a pass.
The release container has them all."""
from pathlib import Path
import bz2
import contextlib
import functools
import gzip
import hashlib
import importlib.util
import io
import json
import lzma
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools/check_image_files.py'
FINAL = ROOT / 'tools/final-check.sh'
PUBLISH = ROOT / 'tools/publication.py'
HOOK = 'board/common/check-image-files.sh'
DEFCONFIGS = sorted((ROOT / 'br2-external/configs').glob('*_defconfig'))
sys.path.insert(0, str(ROOT / 'tools'))
import check_image_files  # noqa: E402
import check_privacy  # noqa: E402
import public_receipt  # noqa: E402
import release_guard  # noqa: E402

SPEC = importlib.util.spec_from_file_location('build_receipt', ROOT / 'tools/build-receipt.py')
build_receipt = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_receipt)

BIG = 300 * 1024        # over the 256 kB from which content is searched
GRAFANA = b'github.com/grafana/grafana'


def require(case, *tools):
    """Skip this test if the host lacks one of the tools; in CI, fail it."""
    missing = [t for t in tools if shutil.which(t) is None]
    if missing and os.environ.get('CI') == 'true':
        case.fail(f'not run in CI: no {", ".join(missing)} here')
    if missing:
        case.skipTest(f'SKIPPED: no {", ".join(missing)} here')


def needs(*tools):
    def mark(test):
        @functools.wraps(test)
        def checked(self):
            require(self, *tools)
            test(self)
        return checked
    return mark


def run(*args, env=None):
    """Run the tool; return (exit status, output)."""
    done = subprocess.run([sys.executable, str(TOOL), *map(str, args)], capture_output=True, text=True, env=env)
    return done.returncode, done.stdout + done.stderr


def binary(signature=b''):
    """A file over 256 kB, the signature in its middle: a stand-in for a program's build."""
    return b'\x7fELF' + b'\1' * (BIG // 2) + signature + b'\1' * (BIG // 2)


def tar_bytes(members, mode='w'):
    """A tar in memory: {member name: bytes}, without folder entries."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode) as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def v7_tar(name, data):
    """An old-style tar: no 'ustar' magic, which Python cannot write."""
    raw = bytearray(tar_bytes({name: data}, mode='w'))
    raw[257:265] = b'\0' * 8
    raw[148:156] = b' ' * 8
    raw[148:156] = b'%06o\0 ' % sum(raw[:512])
    return bytes(raw)


def zip_bytes(members, method=zipfile.ZIP_DEFLATED):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', method) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return out.getvalue()


def odd_lzma(data, dictionary=5 << 20):
    """An lzma-alone stream whose dictionary field no encoder writes: lzmadec still decodes it."""
    raw = bytearray(lzma.compress(data, format=lzma.FORMAT_ALONE))
    raw[1:5] = dictionary.to_bytes(4, 'little')
    return bytes(raw)


def zip_with_bytes_at(zipped, at, extra):
    """The zip with extra bytes put in at offset at, and every offset its records hold past it moved: zipfile
    still reads it, as other readers do. The bytes belong to no record."""
    end = zipped.rfind(b'PK\x05\x06')
    entries, size, directory = struct.unpack('<HII', zipped[end + 10:end + 20])
    out = bytearray(zipped[:at] + extra + zipped[at:])
    moved = len(extra) if at <= directory else 0
    record = directory + moved
    for _ in range(entries):
        offset = struct.unpack('<I', out[record + 42:record + 46])[0]
        if offset >= at:
            out[record + 42:record + 46] = struct.pack('<I', offset + len(extra))
        lengths = struct.unpack('<HHH', out[record + 28:record + 34])
        record += 46 + sum(lengths)
    end += len(extra)
    out[end + 16:end + 20] = struct.pack('<I', directory + moved)
    return bytes(out)


def zip_with_member_data(zipped, change):
    """A zip of one member whose data is change(data), its compressed size and the directory's place moved to
    match in every record: the records still tile the file."""
    names, extras, size = struct.unpack('<HH', zipped[26:30]) + struct.unpack('<I', zipped[18:22])
    start = 30 + names + extras
    data = change(zipped[start:start + size])
    out = bytearray(zipped[:start] + data + zipped[start + size:])
    central, end = out.find(b'PK\x01\x02'), out.rfind(b'PK\x05\x06')
    out[18:22] = out[central + 20:central + 24] = struct.pack('<I', len(data))
    out[end + 16:end + 20] = struct.pack('<I', central)
    return bytes(out)


def zip_with_member_data_after(zipped, extra):
    """extra after the member's stream, counted in its data: zipfile reads the member and checks its CRC
    without reaching extra."""
    return zip_with_member_data(zipped, lambda data: data + extra)


class Unseekable(io.RawIOBase):
    """A stream zipfile cannot seek in: it then writes each member's sizes in a descriptor after its data."""

    def __init__(self):
        self.data = bytearray()

    def writable(self):
        return True

    def write(self, data):
        self.data += data
        return len(data)


def zstd_bytes(data):
    return subprocess.run(['zstd', '-q', '-c'], input=data, capture_output=True, check=True).stdout


def fat_head(size=4096):
    """A FAT boot sector alone: what the probe takes for a FAT file system."""
    boot = bytearray(size)
    boot[0], boot[54:59], boot[510:512] = 0xEB, b'FAT16', b'\x55\xaa'
    return bytes(boot)


def fake_squashfs(inodes=4):
    """A squashfs superblock alone: enough for the stub unsquashfs tests."""
    return b'hsqs' + inodes.to_bytes(4, 'little') + b'\0' * 20 + b'\4\0' + b'\0' * 66


class Folder(unittest.TestCase):
    """A temporary folder per test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def put(self, name, data):
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def tree(self, names, top='root'):
        """Make each name under top: a folder when it ends with '/', else a file of its value."""
        root = self.tmp / top
        for name, data in names.items():
            path = root / name
            if name.endswith('/'):
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        root.mkdir(exist_ok=True)
        return root

    def final(self, *names, env=None):
        return run('final', *[self.tmp / n for n in names], env=env)

    def assertFails(self, name, *words):
        rc, out = self.final(name)
        self.assertEqual(rc, 1, out)
        for word in words:
            self.assertIn(word, out)
        return out

    def assertPasses(self, name):
        rc, out = self.final(name)
        self.assertEqual(rc, 0, out)
        return out

    def stub(self, name, script):
        """A stand-in for a reader, in a tools folder of its own."""
        tools = self.tmp / 'stub-tools'
        tools.mkdir(exist_ok=True)
        path = tools / name
        path.write_text('#!/bin/sh\nLINE="-rw-r--r-- root/root 9 2026-01-01 00:00 /rootfs.tar.gz"\n' + script)
        path.chmod(0o755)
        return tools

    # ---- real file systems ----

    def ext4(self, name, root, size_mb=8):
        image = self.tmp / name
        subprocess.run(['mke2fs', '-q', '-F', '-t', 'ext4', '-d', str(root), str(image), f'{size_mb}M'],
                       check=True, capture_output=True)
        return image

    def fat(self, name, files, size_kb=4096, attributes=None):
        """A FAT image holding files; attributes maps a member or folder to mattrib's flags, such as '+h'."""
        image = self.tmp / name
        subprocess.run(['mkfs.vfat', '-C', str(image), str(size_kb)], check=True, capture_output=True)
        env = dict(os.environ, MTOOLS_SKIP_CHECK='1')
        for member, data in files.items():
            folder = os.path.dirname(member)
            if folder:
                subprocess.run(['mmd', '-D', 's', '-i', str(image), f'::/{folder}'], capture_output=True, env=env)
            if not member.endswith('/'):    # a name ending in '/' is an empty folder
                source = self.put(f'fat-src/{member}', data)
                subprocess.run(['mcopy', '-o', '-i', str(image), str(source), f'::/{member}'], check=True, env=env)
        for member, flags in (attributes or {}).items():
            subprocess.run(['mattrib', '-i', str(image), *flags.split(), f'::/{member}'], check=True, env=env)
        return image

    def card(self, name, boot, root, gap=b'', after=b''):
        """An MBR card as the factory card is laid out: p1 FAT, p2 ext4, p3 never formatted; gap is written
        between p1 and p2, after past p3."""
        image = self.tmp / name
        with open(image, 'wb') as out:
            out.truncate(32 << 20)
        subprocess.run(['sfdisk', '-q', str(image)], input=(
            'label: dos\nstart=2048, size=8192, type=c, bootable\nstart=12288, size=16384, type=83\n'
            'start=30720, size=8192, type=83\n'), text=True, check=True)
        with open(image, 'r+b') as out:
            out.seek(2048 * 512)
            out.write(boot.read_bytes())
            out.seek(12288 * 512)
            out.write(root.read_bytes())
            if gap:
                out.seek(10240 * 512)
                out.write(gap)
            if after:
                out.seek(38912 * 512)
                out.write(after)
        return image


# ---- what passes ---------------------------------------------------------------------------------

class CleanTests(Folder):
    def test_clean_files_and_archives_pass(self):
        files = {'blob': binary(), 'text': b'milan\n', 'root.tar': tar_bytes({'usr/bin/x': binary()}),
                 'root.tar.gz': tar_bytes({'usr/bin/x': binary()}, 'w:gz'),
                 'root.tar.xz': tar_bytes({'usr/bin/x': binary()}, 'w:xz'),
                 'root.tar.bz2': tar_bytes({'usr/bin/x': binary()}, 'w:bz2'),
                 'Image.gz': gzip.compress(binary()), 'mod.ko.xz': lzma.compress(binary()),
                 'old.lzma': lzma.compress(tar_bytes({'a': b'1'}), format=lzma.FORMAT_ALONE),
                 'web.zip': zip_bytes({'index.html': b'<p>'}),
                 'outer.tar.gz': tar_bytes({'inner.tar.gz': tar_bytes({'etc/x': b'1'}, 'w:gz')}, 'w:gz')}
        for name, data in files.items():
            with self.subTest(name=name):
                self.put(name, data)
                self.assertPasses(name)

    @needs('zstd')
    def test_a_clean_zstd_tar_passes(self):
        self.put('root.tar.zst', zstd_bytes(tar_bytes({'usr/bin/x': binary()})))
        self.assertIn('1 zstd', self.assertPasses('root.tar.zst'))

    def test_a_mention_of_prometheus_is_no_finding(self):
        self.put('README', b'scraped by Prometheus, see ' + b'github.com/prometheus/prometheus\n')
        self.assertPasses('README')

    @needs('mke2fs', 'debugfs', 'sfdisk', 'mkfs.vfat', 'mcopy', 'mdir')
    def test_a_clean_card_passes_and_every_partition_is_read(self):
        boot = self.fat('boot.vfat', {'tiboot3.bin': b'r5', 'dtb/x.dtb': b'd'})
        root = self.ext4('root.ext4', self.tree({'usr/sbin/milan-ctrld': binary(), 'etc/hostname': b'pb2'}))
        self.card('card.img', boot, root)
        out = self.assertPasses('card.img')
        self.assertIn('1 ext', out)
        self.assertIn('1 fat', out)
        self.assertIn('1 mbr', out)


# ---- what the reviewers smuggled through round 2 ---------------------------------------------------

class StreamTests(Folder):
    def test_a_tar_cut_into_two_gzip_members(self):
        tar = tar_bytes({'opt/nginx': b'x'})
        self.put('opt-data', gzip.compress(tar[:256]) + gzip.compress(tar[256:]))
        self.assertFails('opt-data', 'opt/nginx: names nginx')

    def test_an_old_style_tar(self):
        self.put('old.tar', v7_tar('nginx', b'x'))
        self.assertFails('old.tar', 'nginx: names nginx')

    def test_a_zip_behind_a_script(self):
        self.put('setup.sh', b'#!/bin/sh\nexit 0\n' + zip_bytes({'nginx/conf': b'x'}))
        self.assertFails('setup.sh', 'nginx: names nginx')

    def test_a_zip_behind_a_script_inside_a_tar(self):
        self.put('a.tar', tar_bytes({'setup.sh': b'#!/bin/sh\n' + zip_bytes({'x': b'1'})}))
        self.assertFails('a.tar', 'a zip after other data')

    def test_zips_below_and_above_the_search_size(self):
        # from 256 KiB a zip's own bytes are searched too: its own end record is no appended zip
        noise = os.urandom(BIG)                 # incompressible: the zip stays over 256 KiB
        for name, members, finding in (('small.zip', {'a': b'1'}, None), ('large.zip', {'a': noise}, None),
                                       ('small-dirty.zip', {'nginx/conf': b'1'}, 'nginx: names nginx'),
                                       ('large-dirty.zip', {'a': noise, 'lib/x': binary(GRAFANA)}, 'a grafana build')):
            with self.subTest(name=name):
                self.put(name, zip_bytes(members))
                if finding:
                    self.assertFails(name, finding)
                else:
                    self.assertPasses(name)
        self.put('large.tar', tar_bytes({'pkg.zip': zip_bytes({'a': noise})}))
        self.assertPasses('large.tar')

    def test_what_comes_before_a_zips_first_member_is_read(self):
        # the zip's directory does not name it: a script passes, an archive or another zip in front is read
        clean = zip_bytes({'a': b'1'})
        for name, prefix, finding in (('script.zip', b'#!/bin/sh\nexit 0\n', None),
                                      # read as a gzip with data after it: refused either way
                                      ('tgz.zip', tar_bytes({'opt/nginx': b'x'}, 'w:gz'), 'not checked'),
                                      ('two.zip', zip_bytes({'nginx/conf': b'1'}), 'before the zip)!nginx: names')):
            with self.subTest(name=name):
                self.put(name, prefix + clean)
                if finding:
                    self.assertFails(name, finding)
                else:
                    self.assertPasses(name)

    def test_a_zip_after_another_containers_bytes_still_fails(self):
        # a card's, a bundle's or a file system's raw bytes ending in a zip: that zip is read by no one
        path = self.put('appended.vfat', fat_head() + os.urandom(BIG) + zip_bytes({'x': b'1'}))
        scan = check_image_files.Scan()
        self.addCleanup(scan.close)
        with self.assertRaisesRegex(check_image_files.Unchecked, 'a zip after other data'):
            scan.signatures_in_region('appended.vfat', str(path), 0, path.stat().st_size)

    def test_bytes_no_zip_record_holds_fail(self):
        # a gzip'd tar between the last member and the directory, small or over 256 KiB, once passed unread
        clean = zip_bytes({'a': b'1', 'b': b'2'})
        small = tar_bytes({'opt/nginx': b'x'}, 'w:gz')
        large = tar_bytes({'opt/support': os.urandom(3 << 20) + GRAFANA}, 'w:gz')
        directory = struct.unpack('<I', clean[clean.rfind(b'PK\x05\x06') + 16:][:4])[0]
        second = clean.find(b'PK\x03\x04', 4)
        for name, data, finding in (
                ('small-gap.zip', zip_with_bytes_at(clean, directory, small), 'between the last zip member'),
                ('large-gap.zip', zip_with_bytes_at(clean, directory, large), 'between the last zip member'),
                ('between.zip', zip_with_bytes_at(clean, second, small), 'between two zip members'),
                ('after.zip', clean + small, 'after a zip\'s end record')):
            with self.subTest(name=name):
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    self.assertEqual(archive.read('a'), b'1')       # a reader still takes it for a clean zip
                self.put(name, data)
                self.assertFails(name, finding)

    def test_zip_comments_are_read(self):
        # a comment may hold anything: an archive in it is read, text passes
        listing = tar_bytes({'opt/nginx': b'x'}, 'w:gz')
        for name, comment, entry_comment, finding in (
                ('commented.zip', b'built by the release script', b'', None),
                ('archive-comment.zip', listing, b'', '(zip comment)!opt/nginx: names nginx'),
                ('entry-comment.zip', b'', listing, 'a(comment)!opt/nginx: names nginx')):
            with self.subTest(name=name):
                out = io.BytesIO()
                with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
                    info = zipfile.ZipInfo('a')
                    info.comment = entry_comment
                    archive.writestr(info, b'1')
                    archive.comment = comment
                self.put(name, out.getvalue())
                if finding:
                    self.assertFails(name, finding)
                else:
                    self.assertPasses(name)

    def test_zips_with_descriptors_or_zip64_records_pass(self):
        # every record a writer may add is accounted for: a member's descriptor, the zip64 extra and end records
        streamed = Unseekable()
        with zipfile.ZipFile(streamed, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name in ('a', 'b'):
                with archive.open(name, 'w') as member:
                    member.write(b'1' * 1000)
        with mock.patch.object(zipfile, 'ZIP64_LIMIT', 10):
            big = zip_bytes({'a': b'1' * 100, 'b': b'2' * 100})
        for name, data in (('streamed.zip', bytes(streamed.data)), ('zip64.zip', big)):
            with self.subTest(name=name):
                self.assertIn(b'PK\x07\x08' if name == 'streamed.zip' else b'PK\x06\x06', data)
                self.put(name, data)
                self.assertPasses(name)

    def test_a_member_whose_last_output_zlib_still_holds_passes(self):
        # zlib can take every byte of a member's data and still hold output it has not returned: 1,114,113 zeros
        # at the default level did, and that clean zip failed as "its stream does not end in its data"
        for size in (1114112, 1114113, 1114114):
            with self.subTest(size=size):
                self.put(f'zeros-{size}.zip', zip_bytes({'m.bin': b'\0' * size}))
                self.assertPasses(f'zeros-{size}.zip')

    def test_bytes_in_a_members_data_its_stream_never_takes_fail(self):
        # its directory counts them in the member's data, so the records tile the file, yet no reader takes them:
        # after a deflate stream's end, past a stored member's size, in a folder entry
        small = tar_bytes({'opt/nginx': b'x'}, 'w:gz')
        large = tar_bytes({'opt/support': os.urandom(3 << 20) + GRAFANA}, 'w:gz')
        deflated, stored = zip_bytes({'a': b'1'}), zip_bytes({'a': b'1'}, zipfile.ZIP_STORED)
        for name, data, finding in (
                ('after-deflate.zip', zip_with_member_data_after(deflated, small), 'bytes in its data after'),
                ('after-deflate-large.zip', zip_with_member_data_after(deflated, large), 'bytes in its data after'),
                ('past-stored.zip', zip_with_member_data_after(stored, small), 'a stored member whose data is'),
                ('folder.zip', zip_bytes({'files/': large}), 'a folder entry that holds data')):
            with self.subTest(name=name):
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    archive.testzip()               # a reader still takes it for a clean zip, its CRCs right
                self.put(name, data)
                self.assertFails(name, finding)

    def test_a_members_stream_must_end_its_data_with_its_size_and_crc(self):
        deflated = zip_bytes({'a': b'1' * 1000})
        at = deflated.find(b'PK\x01\x02')
        cut = zip_with_member_data(deflated, lambda data: data[:-1])
        wrong_crc = bytearray(deflated)
        wrong_crc[at + 16:at + 20] = b'\0\0\0\0'
        for name, data, finding in (('cut.zip', cut, 'its stream does not end in its data'),
                                    ('crc.zip', bytes(wrong_crc), 'not the CRC'),
                                    ('lzma.zip', zip_bytes({'a': b'1'}, zipfile.ZIP_LZMA), 'zip method 14')):
            with self.subTest(name=name):
                self.put(name, data)
                self.assertFails(name, finding)

    def test_extra_fields_of_a_kind_no_writer_puts_in_fail(self):
        # no reader lists an extra field, so its bytes may hold anything: only the kinds writers add, small
        payload = tar_bytes({'opt/nginx': b'x'}, 'w:gz')
        unix_times = struct.pack('<HHBI', 0x5455, 5, 1, 1767225600)
        for name, extra, finding in (
                ('times.zip', unix_times, None),
                ('unknown.zip', struct.pack('<HH', 0x7777, len(payload)) + payload, 'of kind 0x7777'),
                ('large.zip', struct.pack('<HH', 0x000a, 100) + bytes(100), 'over 64 bytes'),
                ('partial.zip', unix_times + b'\x55\x54\x01', '3 bytes in its extra that are no field')):
            with self.subTest(name=name):
                out = io.BytesIO()
                with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
                    info = zipfile.ZipInfo('a')
                    info.extra = extra
                    archive.writestr(info, b'1')
                self.put(name, out.getvalue())
                if finding:
                    self.assertFails(name, finding)
                else:
                    self.assertPasses(name)

    def test_empty_members_and_folders_pass(self):
        # a deflated empty stream is two bytes: decoded, it is empty, as its directory says
        self.put('empty.zip', zip_bytes({'d/': b'', 'e': b'', 'f': b'1'}))
        self.put('stored-empty.zip', zip_bytes({'d/': b'', 'e': b''}, zipfile.ZIP_STORED))
        self.assertPasses('empty.zip')
        self.assertPasses('stored-empty.zip')

    def test_a_zip_inside_gzip(self):
        self.put('blob.gz', gzip.compress(zip_bytes({'usr/share/grafana/x': b'1'})))
        self.assertFails('blob.gz', 'usr/share/grafana: names grafana')

    @needs('zstd')
    def test_a_zstd_tar_behind_a_skippable_frame(self):
        skippable = b'\x50\x2a\x4d\x18' + (4).to_bytes(4, 'little') + b'skip'
        self.put('root.zst', skippable + zstd_bytes(tar_bytes({'usr/sbin/nginx': b'x'})))
        self.assertFails('root.zst', 'usr/sbin/nginx: names nginx')

    def test_a_renamed_build_inside_each_compressor(self):
        build = binary(GRAFANA)
        for name, data in (('a.gz', gzip.compress(build)), ('a.xz', lzma.compress(build)),
                           ('a.bz2', bz2.compress(build)),
                           ('a.lzma', lzma.compress(build, format=lzma.FORMAT_ALONE)),
                           ('twice.gz', gzip.compress(gzip.compress(build))),
                           ('member.tar', tar_bytes({'usr/lib/blob': gzip.compress(build)}))):
            with self.subTest(name=name):
                self.put(name, data)
                self.assertFails(name, 'a grafana build')

    @needs('zstd')
    def test_a_renamed_build_inside_zstd(self):
        self.put('a.zst', zstd_bytes(binary(GRAFANA)))
        self.assertFails('a.zst', 'a grafana build')

    def test_a_compressed_tar_compressed_again(self):
        self.put('x.gz', gzip.compress(tar_bytes({'usr/share/grafana/conf': b'1'}, 'w:gz')))
        self.assertFails('x.gz', 'names grafana')

    def test_magic_bytes_in_front_of_a_build(self):
        for name, magic in (('gz-magic', b'\x1f\x8b\x08'), ('gz-two', b'\x1f\x8b'), ('zstd-magic', b'\x28\xb5\x2f\xfd'),
                            ('xz-magic', b'\xfd7zXZ\x00')):
            with self.subTest(name=name):
                self.put(name, magic + binary(GRAFANA))
                rc, out = self.final(name)
                self.assertEqual(rc, 1, out)

    def test_cut_and_truncated_streams(self):
        tar, noise = tar_bytes({'usr/bin/x': binary()}), os.urandom(BIG)    # noise: a stream long enough to cut
        for name, data in (('cut.tar.gz', gzip.compress(tar)[:40]), ('cut.tar.xz', lzma.compress(tar)[:30]),
                           ('short.gz', gzip.compress(noise)[:-100]), ('short.xz', lzma.compress(noise)[:-100]),
                           ('short.bz2', bz2.compress(noise)[:-100])):
            with self.subTest(name=name):
                self.put(name, data)
                self.assertFails(name, 'not checked')

    @needs('zstd')
    def test_a_truncated_zstd(self):
        self.put('short.zst', zstd_bytes(os.urandom(BIG))[:-100])
        self.assertFails('short.zst', 'not checked', 'zstd exit')

    def test_a_tar_with_a_damaged_second_header(self):
        tar = bytearray(tar_bytes({'a': b'1', 'b': b'2'}))
        tar[1024 + 148:1024 + 156] = b'garbage!'
        self.put('damaged.tar', bytes(tar))
        self.assertFails('damaged.tar', 'no clean end of the tar')

    def test_a_tar_cut_at_a_member_end(self):
        self.put('cut.tar', tar_bytes({'a': b'1' * 512})[:1024])
        self.assertFails('cut.tar', 'no clean end of the tar')

    def test_data_after_a_tar(self):
        self.put('tail.tar', tar_bytes({'a': b'1'}) + b'nginx')
        self.assertFails('tail.tar', 'not checked')

    def test_formats_this_check_does_not_read(self):
        for name, data in (('a.lz4', b'\x04\x22\x4d\x18' + b'\0' * 64), ('a.cpio', b'070701' + b'0' * 200),
                           ('a.lzo', b'\x89LZO\x00\r\n\x1a\n' + b'\0' * 64), ('a.lz', b'LZIP\x01' + b'\0' * 64)):
            with self.subTest(name=name):
                self.put(name, data)
                self.assertFails(name, 'which this check does not read')

    # ---- every encoder setting, every stream to the input's end ----

    def test_lzma_with_other_properties_is_read(self):
        # lc 2, a 3 MiB dictionary: what xz --format=lzma --lzma1=lc=2,dict=3MiB writes
        for settings in ({'lc': 2, 'dict_size': 3 << 20}, {'lc': 0, 'lp': 2, 'pb': 0}, {'pb': 4, 'dict_size': 1 << 16}):
            with self.subTest(settings=settings):
                data = lzma.compress(tar_bytes({'opt/nginx': b'x'}), format=lzma.FORMAT_ALONE,
                                     filters=[{'id': lzma.FILTER_LZMA1, **settings}])
                self.put('root.lzma', data)
                self.assertFails('root.lzma', 'opt/nginx: names nginx')
                self.put('root.tar.gz', tar_bytes({'rootfs.lzma': data}, 'w:gz'))
                self.assertFails('root.tar.gz', 'rootfs.lzma!opt/nginx: names nginx')

    def test_lzma_with_a_dictionary_no_encoder_writes_is_read(self):
        # lzmadec decodes any dictionary size: 5 MiB, 4097 bytes, none at all; with the size unknown or given
        tar = tar_bytes({'opt/nginx': b'x'})
        for dictionary in (5 << 20, 4097, 0, 0x30001000):
            for unknown_size in (True, False):
                with self.subTest(dictionary=dictionary, unknown_size=unknown_size):
                    data = bytearray(lzma.compress(tar, format=lzma.FORMAT_ALONE))
                    data[1:5] = dictionary.to_bytes(4, 'little')
                    if not unknown_size:
                        data[5:13] = len(tar).to_bytes(8, 'little')
                    self.put('support.lzma', bytes(data))
                    self.assertFails('support.lzma', 'opt/nginx: names nginx')
                    self.put('boot.tar.gz', tar_bytes({'support.lzma': bytes(data)}, 'w:gz'))
                    self.assertFails('boot.tar.gz', 'support.lzma!opt/nginx: names nginx')

    def test_lzma_with_a_dictionary_over_the_bound_fails(self):
        # a 3 GiB dictionary: decodable by a decoder given the memory, never left unread
        data = bytearray(lzma.compress(tar_bytes({'opt/clean': b'x'}), format=lzma.FORMAT_ALONE))
        data[1:5] = (3 << 30).to_bytes(4, 'little')
        self.put('huge.lzma', bytes(data))
        self.assertFails('huge.lzma', 'not checked')

    def test_no_receipt_for_lzma_with_an_odd_dictionary(self):
        data = bytearray(lzma.compress(tar_bytes({'opt/nginx': b'x'}), format=lzma.FORMAT_ALONE))
        data[1:5] = (5 << 20).to_bytes(4, 'little')
        self.put('images/sd/sdcard-4.1.0.img.xz', lzma.compress(tar_bytes({'support.lzma': bytes(data)})))
        hashes = build_receipt.images(self.tmp / 'images', '4.1.0')
        with self.assertRaises(SystemExit) as stop, contextlib.redirect_stderr(io.StringIO()):
            build_receipt.dashboard_check(self.tmp / 'images', hashes, self.tmp)
        self.assertIn('no receipt written', str(stop.exception))

    def test_lzma_with_an_odd_dictionary_and_a_long_start_of_zeros_is_read(self):
        # zeros compress to almost nothing: a stream whose start decodes to more zeros than the trial takes was
        # read as bytes, what follows the zeros unread
        for name, data, finding in (
                ('zeros-66.lzma', odd_lzma(b'\0' * (66 << 20) + binary(GRAFANA)), 'a grafana build'),
                ('zeros-70.lzma', odd_lzma(b'\0' * (70 << 20) + binary(b'nginx version: nginx/')), 'a nginx build'),
                ('nested.tar.gz', tar_bytes({'support.lzma': odd_lzma(b'\0' * (66 << 20) + binary(GRAFANA))}, 'w:gz'),
                 'support.lzma: holds github.com/grafana/grafana'),
                ('cut.lzma', odd_lzma(b'\0' * (66 << 20) + binary(GRAFANA))[:-64], 'not checked')):
            with self.subTest(name=name):
                self.put(name, data)
                self.assertFails(name, finding)

    def test_zero_filled_files_are_not_lzma(self):
        # zero input decodes as lzma to a few MiB of zeros: it holds nothing, so it stays an ordinary file
        header = bytes([0x5d]) + (5 << 20).to_bytes(4, 'little') + b'\xff' * 8
        for name, data in (('zeros.bin', b'\0' * (2 << 20)), ('header-then-zeros.bin', header + b'\0' * (2 << 20))):
            with self.subTest(name=name):
                self.put(name, data)
                self.assertNotIn('lzma', self.assertPasses(name).split('read ')[-1])

    def test_the_lzma_trial_counts_against_the_read_bound(self):
        head = odd_lzma(b'\0' * (66 << 20) + b'x')[:check_image_files.HEAD_BYTES]
        counted = []
        self.assertEqual(check_image_files.kind_of(head, counted.append), 'lzma')
        self.assertGreater(sum(counted), check_image_files.LZMA_PROBE_ZEROS)

    def test_files_that_only_look_like_lzma_are_ordinary(self):
        # an executable's header parses as lzma properties; a zero-filled start is an empty lzma stream: neither
        # decodes to anything, so each is searched as bytes and passes
        for name, data in (('prog', binary()), ('bios.bin', b'\0' * 4096 + os.urandom(4096)),
                           ('text.h', b'// <forward_list> -*- C++ -*-\n' * 100)):
            with self.subTest(name=name):
                self.put(name, data)
                self.assertPasses(name)

    def test_lzma_with_properties_the_reader_lacks_fails(self):
        # lc 8: a valid header that liblzma does not decode (lc + lp over 4): a finding, never an ordinary file
        header = bytes([(2 * 5 + 0) * 9 + 8]) + (1 << 23).to_bytes(4, 'little') + b'\xff' * 8
        self.put('odd.lzma', header + os.urandom(64))
        self.assertFails('odd.lzma', 'not checked')

    def test_data_after_the_last_stream_fails(self):
        clean = tar_bytes({'opt/clean': b'x'})
        streams = [('gz', gzip.compress), ('xz', lzma.compress), ('bz2', bz2.compress),
                   ('lzma', lambda d: lzma.compress(d, format=lzma.FORMAT_ALONE))]
        if shutil.which('zstd'):
            streams.append(('zst', zstd_bytes))
        for suffix, compress in streams:
            for tail in (b'garbage!', binary(GRAFANA)):
                with self.subTest(suffix=suffix, tail=len(tail)):
                    self.put(f'tail.{suffix}', compress(clean) + tail)
                    self.assertFails(f'tail.{suffix}', 'not checked')

    def test_concatenated_streams_are_each_read(self):
        clean, dirty = tar_bytes({'opt/clean': b'x'}), tar_bytes({'opt/nginx': b'x'})
        streams = [('gz', gzip.compress), ('xz', lzma.compress), ('bz2', bz2.compress)]
        if shutil.which('zstd'):
            streams.append(('zst', zstd_bytes))
        for suffix, compress in streams:
            with self.subTest(suffix=suffix):
                # two streams of one tar pass; a second stream with its own tar is read too
                tar = tar_bytes({'opt/a': b'1' * 600, 'opt/b': b'2'})
                self.put(f'two.{suffix}', compress(tar[:1024]) + compress(tar[1024:]))
                self.assertPasses(f'two.{suffix}')
                # the first stream a clean member, the second the forbidden one and the tar's end
                self.put(f'dirty.{suffix}', compress(clean[:1024]) + compress(dirty))
                self.assertFails(f'dirty.{suffix}', 'names nginx')

    def test_xz_stream_padding_passes(self):
        self.put('padded.xz', lzma.compress(tar_bytes({'opt/clean': b'x'})) + b'\0' * 8)
        self.assertPasses('padded.xz')


class SquashfsTests(Folder):
    @needs('mksquashfs', 'unsquashfs')
    def test_a_real_bundle_like_squashfs(self):
        content = self.tree({'manifest.raucm': b'[update]\n', 'hook.sh': b'#!/bin/sh\n'}, top='content')
        (content / 'rootfs.tar.gz').write_bytes(tar_bytes({'usr/sbin/milan-ctrld': binary()}, 'w:gz'))
        clean = self.tmp / 'clean.raucb'
        subprocess.run(['mksquashfs', str(content), str(clean), '-quiet', '-no-progress'], check=True)
        self.assertIn('1 squashfs', self.assertPasses('clean.raucb'))
        (content / 'rootfs.tar.gz').write_bytes(tar_bytes({'usr/share/grafana/x': b'1'}, 'w:gz'))
        (content / 'grafana-empty').mkdir()
        dirty = self.tmp / 'dirty.raucb'
        subprocess.run(['mksquashfs', str(content), str(dirty), '-quiet', '-no-progress'], check=True)
        out = self.assertFails('dirty.raucb', 'rootfs.tar.gz!usr/share/grafana: names grafana')
        self.assertIn('dirty.raucb!grafana-empty: names grafana', out)

    @needs('mksquashfs', 'unsquashfs')
    def test_a_squashfs_inside_a_tar_and_a_build_as_a_bundle_member(self):
        content = self.tree({'usr/sbin/nginx': b'x', 'blob': binary(GRAFANA)}, top='content')
        image = self.tmp / 'fs.squashfs'
        subprocess.run(['mksquashfs', str(content), str(image), '-quiet', '-no-progress'], check=True)
        self.put('a.tar', tar_bytes({'fs.img': image.read_bytes()}))
        out = self.assertFails('a.tar', 'usr/sbin/nginx: names nginx')
        self.assertIn('a grafana build', out)

    def test_an_unsquashfs_that_fails_on_cat(self):
        tools = self.stub('unsquashfs', 'case "$*" in *-cat*) exit 1;; *) echo "$LINE";; esac\n')
        self.put('b.raucb', fake_squashfs())
        rc, out = run('final', '--tools', tools, self.tmp / 'b.raucb')
        self.assertEqual(rc, 1, out)
        self.assertIn('unsquashfs exit 1', out)

    def test_an_unsquashfs_that_complains_but_exits_zero(self):
        tools = self.stub('unsquashfs', 'echo "$LINE"; echo "read error" >&2; exit 0\n')
        self.put('b.raucb', fake_squashfs())
        rc, out = run('final', '--tools', tools, self.tmp / 'b.raucb')
        self.assertEqual(rc, 1, out)
        self.assertIn('read error', out)


class CardTests(Folder):
    def setUp(self):
        super().setUp()
        require(self, 'mke2fs', 'debugfs', 'sfdisk', 'mkfs.vfat', 'mcopy', 'mdir')
        self.boot = self.fat('boot.vfat', {'tiboot3.bin': b'r5'})
        self.root = self.ext4('root.ext4', self.tree({'usr/sbin/milan-ctrld': b'x'}))

    def test_a_file_added_to_the_boot_partition(self):
        boot = self.fat('dirty.vfat', {'tiboot3.bin': b'r5', 'nginx': b'x'})
        self.card('card.img', boot, self.root)
        self.assertFails('card.img', 'card.img!p1!nginx: names nginx')

    # Round 3: mdir without -a lists neither hidden nor system entries, and nothing reads what it does not list
    HIDDEN = {'hidden file': ({'tiboot3.bin': b'r5', 'nginx': b'x'}, {'nginx': '+h'}, 'p1!nginx: names nginx'),
              'system file': ({'tiboot3.bin': b'r5', 'nginx': b'x'}, {'nginx': '+s'}, 'p1!nginx: names nginx'),
              'hidden folder': ({'tiboot3.bin': b'r5', 'grafana/': None}, {'grafana': '+h'}, 'p1!grafana'),
              'build in a hidden file': ({'tiboot3.bin': b'r5', 'uEnv.txt': binary(GRAFANA)}, {'uEnv.txt': '+h'},
                                         'p1!uEnv.txt: holds github.com/grafana/grafana')}

    def hidden_cards(self, case):
        """The card of case, raw and as .xz."""
        files, attributes, _ = self.HIDDEN[case]
        tag = case.replace(' ', '-')
        card = self.card(f'{tag}.img', self.fat(f'{tag}.vfat', files, attributes=attributes), self.root)
        packed = self.put(f'{tag}.img.xz', lzma.compress(card.read_bytes(), preset=0))
        return card, packed

    def test_hidden_and_system_entries_on_the_boot_partition(self):
        for case, (_, _, finding) in self.HIDDEN.items():
            for card in self.hidden_cards(case):
                with self.subTest(case=case, card=card.name):
                    self.assertFails(card.name, f'{card.name}!{finding}')

    def test_a_producer_removes_a_card_with_a_hidden_entry(self):
        env = {k: v for k, v in os.environ.items() if k != 'BR_HOST'}
        for case in self.HIDDEN:
            with self.subTest(case=case):
                cards = self.hidden_cards(case)
                done = subprocess.run(['sh', str(FINAL), *map(str, cards)], capture_output=True, text=True, env=env)
                self.assertEqual(done.returncode, 1, done.stdout)
                for card in cards:
                    self.assertFalse(card.exists(), card.name)

    def test_no_receipt_for_a_card_with_a_hidden_entry(self):
        for case in self.HIDDEN:
            with self.subTest(case=case):
                images = self.tmp / case.replace(' ', '-') / 'images'
                for card in self.hidden_cards(case):
                    images.mkdir(parents=True, exist_ok=True)
                    card.rename(images / f'sdcard-4.1.0{"".join(card.suffixes[1:])}')
                hashes = build_receipt.images(images, '4.1.0')
                self.assertEqual(len(hashes), 2, hashes)
                with self.assertRaises(SystemExit) as stop, contextlib.redirect_stderr(io.StringIO()):
                    build_receipt.dashboard_check(images, hashes, self.tmp)
                self.assertIn('no receipt written', str(stop.exception))

    def test_a_clean_hidden_file_is_listed_read_and_passes(self):
        plain = self.card('plain.img', self.fat('plain.vfat', {'tiboot3.bin': b'r5', 'uEnv.txt': b'k=v'}), self.root)
        hidden = self.card('hidden.img', self.fat('hidden.vfat', {'tiboot3.bin': b'r5', 'uEnv.txt': b'k=v'},
                                                  attributes={'uEnv.txt': '+h +s'}), self.root)
        names = [re.search(r'(\d+) names', self.assertPasses(card.name))[1] for card in (plain, hidden)]
        self.assertEqual(names[0], names[1], 'the hidden file was not listed')

    def test_a_renamed_build_as_boot_scr(self):
        boot = self.fat('dirty.vfat', {'boot.scr': binary(GRAFANA)})
        self.card('card.img', boot, self.root)
        self.assertFails('card.img', 'p1!boot.scr: holds github.com/grafana/grafana')

    def test_a_name_in_the_root_partition_even_a_fifo(self):
        root = self.tree({'etc/x': b'1'}, top='dirty')
        os.mkfifo(root / 'etc/nginx.fifo')
        self.card('card.img', self.boot, self.ext4('dirty.ext4', root))
        self.assertFails('card.img', 'card.img!p2!etc/nginx.fifo: names nginx')

    def test_a_compressed_card(self):
        root = self.ext4('dirty.ext4', self.tree({'usr/share/grafana/x': b'1'}, top='dirty'))
        card = self.card('card.img', self.boot, root)
        self.put('card.img.xz', lzma.compress(card.read_bytes(), preset=0))
        self.assertFails('card.img.xz', 'usr/share/grafana: names grafana')

    def test_data_outside_the_partitions(self):
        self.card('gap.img', self.boot, self.root, gap=b'hidden')
        self.assertFails('gap.img', 'data outside the partitions')
        self.card('end.img', self.boot, self.root, after=binary(GRAFANA))
        out = self.assertFails('end.img', 'a grafana build')
        self.assertIn('data outside the partitions', out)

    def test_a_gpt_card_and_an_extended_partition(self):
        for word, table in (('GPT', 'label: gpt\nstart=2048, size=4096\n'),
                            ('extended', 'label: dos\nstart=2048, size=8192, type=5\n')):
            with self.subTest(word=word):
                image = self.tmp / f'{word}.img'
                with open(image, 'wb') as out:
                    out.truncate(16 << 20)
                subprocess.run(['sfdisk', '-q', str(image)], input=table, text=True, check=True)
                self.assertFails(image.name, word)

    def test_a_debugfs_that_is_missing(self):
        self.card('card.img', self.boot, self.root)
        empty = self.tmp / 'empty-path'
        empty.mkdir()
        for tool in ('mdir', 'mcopy'):
            (empty / tool).symlink_to(shutil.which(tool))
        rc, out = run('final', '--tools', empty, self.tmp / 'card.img', env=dict(os.environ, PATH=str(empty)))
        self.assertEqual(rc, 1, out)
        self.assertIn('no debugfs', out)


class BoundTests(Folder):
    """The bounds are counted while reading, for every reader: reaching one fails."""

    def scan(self, name, tools=None):
        scan = check_image_files.Scan(tools=tools)
        self.addCleanup(scan.close)
        scan.final(str(self.tmp / name), name)
        return scan

    def test_bytes_count_while_reading(self):
        self.put('big.gz', gzip.compress(b'\1' * (2 << 20)))
        self.assertGreaterEqual(self.scan('big.gz').read_bytes, 2 << 20)
        self.put('a.zip', zip_bytes({'member': binary()}))
        with mock.patch.object(check_image_files, 'MAX_READ_BYTES', 1024):
            self.assertIn('over 0 GiB read in all', '\n'.join(self.scan('a.zip').findings))

    def test_depth(self):
        self.put('two.tar.gz', tar_bytes({'inner.tar': tar_bytes({'x': b'1'})}, 'w:gz'))
        with mock.patch.object(check_image_files, 'MAX_DEPTH', 2):
            self.assertIn('nested deeper than 2', '\n'.join(self.scan('two.tar.gz').findings))

    def test_a_zip_directory_is_bounded_before_it_is_read(self):
        self.put('many.zip', zip_bytes({f'f{i}': b'' for i in range(50)}))
        with mock.patch.object(check_image_files, 'MAX_MEMBERS', 10), \
                mock.patch.object(zipfile.ZipFile, '__init__', side_effect=AssertionError('read')):
            self.assertIn('over 10 names', '\n'.join(self.scan('many.zip').findings))

    def test_a_squashfs_is_bounded_before_it_is_listed(self):
        tools = self.stub('unsquashfs', 'echo listed >&2; exit 1\n')
        self.put('b.raucb', fake_squashfs(inodes=50))
        with mock.patch.object(check_image_files, 'MAX_MEMBERS', 10):
            findings = '\n'.join(self.scan('b.raucb', tools=str(tools)).findings)
        self.assertIn('over 10 names', findings)

    @needs('tar')
    def test_a_sparse_tar_member_counts_its_holes(self):
        # 4 MiB of which 8 KiB are stored: the holes are read back as zeros, so they count too
        folder = self.tmp / 'sparse'
        folder.mkdir()
        with open(folder / 'disk.img', 'wb') as out:
            out.write(b'x' * 4096)
            out.seek((4 << 20) - 4096)
            out.write(b'y' * 4096)
        subprocess.run(['tar', '--sparse', '-cf', str(self.tmp / 'sparse.tar'), '-C', str(folder), 'disk.img'],
                       check=True)
        self.assertLess((self.tmp / 'sparse.tar').stat().st_size, 1 << 20)
        self.assertEqual(self.scan('sparse.tar').findings, [])
        with mock.patch.object(check_image_files, 'MAX_READ_BYTES', 1 << 20):
            self.assertIn('over 0 GiB read in all', '\n'.join(self.scan('sparse.tar').findings))

    @needs('tar')
    def test_a_sparse_map_past_its_members_size_is_not_read(self):
        # tarfile takes a sparse member's size from its header, unchecked against its map: a map over that size
        # once made the charge negative, a credit later members could spend past the read bound
        folder = self.tmp / 'sparse'
        folder.mkdir()
        with open(folder / 'disk.img', 'wb') as out:
            out.write(b'x' * 4096)
            out.seek((4 << 20) - 4096)
            out.write(b'y' * 4096)
        subprocess.run(['tar', '--sparse', '--format=gnu', '-cf', str(self.tmp / 'sparse.tar'), '-C', str(folder),
                        'disk.img'], check=True)
        good = (self.tmp / 'sparse.tar').read_bytes()
        self.assertEqual(good[156:157], b'S')
        # the map: 4 KiB at 0 and 4 KiB at 4 MiB - 4 KiB; a size of 0 is under its total, 8 KiB under its end
        for size in (0, 8192):
            with self.subTest(size=size):
                header = bytearray(good[:512])
                header[483:495] = b'%011o\0' % size
                header[148:156] = b' ' * 8
                header[148:156] = b'%06o\0 ' % sum(header)
                self.put('bad.tar', bytes(header) + good[512:])
                scan = self.scan('bad.tar')
                self.assertIn('a sparse map past its member', '\n'.join(scan.findings))
                self.assertGreaterEqual(scan.read_bytes, 0)

    def endless_listing(self, reader, line):
        """A stand-in reader whose listing runs long, then marks that it was read to its end."""
        return self.stub(reader, 'i=0\nwhile [ $i -lt 50000 ]; do echo "' + line + '"; i=$((i + 1)); done\n'
                                 'touch "$0.done"\n')

    def test_a_fat_listing_is_bounded_while_it_is_read(self):
        boot = bytearray(4096)
        boot[0], boot[54:59], boot[510:512] = 0xEB, b'FAT16', b'\x55\xaa'
        self.put('boot.vfat', bytes(boot))
        tools = self.endless_listing('mdir', '::/f$i')
        with mock.patch.object(check_image_files, 'MAX_MEMBERS', 10):
            findings = '\n'.join(self.scan('boot.vfat', tools=str(tools)).findings)
        self.assertIn('over 10 names', findings)
        self.assertFalse((tools / 'mdir.done').exists(), 'the listing was read whole before the bound')

    def test_an_ext_listing_is_bounded_while_it_is_read(self):
        root = bytearray(4096)
        root[1080:1082] = b'\x53\xef'
        self.put('root.ext4', bytes(root))
        tools = self.endless_listing('debugfs', '/12/100644/0/0/f$i/1/')
        with mock.patch.object(check_image_files, 'MAX_MEMBERS', 10):
            findings = '\n'.join(self.scan('root.ext4', tools=str(tools)).findings)
        self.assertIn('over 10 names', findings)
        self.assertFalse((tools / 'debugfs.done').exists(), 'the listing was read whole before the bound')

    def test_a_squashfs_member_counts(self):
        tools = self.stub('unsquashfs', 'case "$*" in *-cat*) head -c 2097152 /dev/zero;; *) echo "$LINE";; esac\n')
        self.put('b.raucb', fake_squashfs())
        scan = self.scan('b.raucb', tools=str(tools))
        self.assertEqual(scan.findings, [])
        self.assertGreaterEqual(scan.read_bytes, 2 << 20)


# ---- the early checks: Buildroot's target, its configuration -------------------------------------

class TreeTests(Folder):
    def test_a_board_tree_passes(self):
        root = self.tree({'usr/sbin/milan-ctrld': binary(), 'etc/init.d/S98telemetry': b'#!/bin/sh\n'})
        rc, out = run('tree', root)
        self.assertEqual(rc, 0, out)

    def test_each_forbidden_name_fails_in_any_case_and_place(self):
        for name in ('usr/share/grafana/', 'usr/bin/Prometheus', 'etc/NGINX.conf', 'lib/x/nginx-mod.so'):
            with self.subTest(name=name):
                root = self.tree({name: b''}, top=name.replace('/', '_'))
                rc, out = run('tree', root)
                self.assertEqual(rc, 1, out)

    def test_a_renamed_build_and_an_archive_in_a_tree(self):
        root = self.tree({'usr/lib/libx.so': binary(GRAFANA), 'opt/data': tar_bytes({'nginx': b''}, 'w:gz')})
        rc, out = run('tree', root)
        self.assertEqual(rc, 1, out)
        self.assertIn('usr/lib/libx.so: holds', out)
        self.assertIn('opt/data!nginx: names nginx', out)

    def test_a_link_is_not_followed(self):
        root = self.tree({'etc/x': b'1'})
        (root / 'etc/y').symlink_to('/usr/share/grafana/conf/defaults.ini')
        rc, out = run('tree', root)
        self.assertEqual(rc, 0, out)

    @unittest.skipIf(os.geteuid() == 0, 'SKIPPED: root reads a mode-000 folder')
    def test_a_mode_000_folder_fails(self):
        root = self.tree({'etc/secret/x': b'1'})
        (root / 'etc/secret').chmod(0)
        self.addCleanup((root / 'etc/secret').chmod, 0o755)
        rc, out = run('tree', root)
        self.assertEqual(rc, 1, out)
        self.assertIn('etc/secret: not checked', out)


class ConfigTests(Folder):
    def check(self, text):
        return run('config', self.put('x_defconfig', text.encode()))

    def test_a_forbidden_package_set_fails(self):
        for line in ('BR2_PACKAGE_NGINX=y', 'BR2_PACKAGE_PROMETHEUS_NODE_EXPORTER=y', 'BR2_PACKAGE_GRAFANA="x"'):
            with self.subTest(line=line):
                rc, out = self.check(f'BR2_PACKAGE_BUSYBOX=y\n{line}\n')
                self.assertEqual(rc, 1, out)

    def test_unset_and_other_options_pass(self):
        rc, out = self.check('# BR2_PACKAGE_NGINX is not set\nBR2_PACKAGE_NGINX=n\n'
                             'BR2_TARGET_GENERIC_HOSTNAME="nginx"\n')
        self.assertEqual(rc, 0, out)

    def test_the_tree_defconfigs_pass(self):
        rc, out = run('config', *DEFCONFIGS)
        self.assertEqual(rc, 0, out)

    def test_make_rootfs_checks_the_resolved_configuration_before_building(self):
        recipe = (ROOT / 'Makefile').read_text().split('\nrootfs:\n', 1)[1].split('\n\n', 1)[0]
        check = recipe.index('tools/check_image_files.py config $(BR_OUT)/.config')
        self.assertLess(recipe.index('olddefconfig'), check)
        self.assertLess(check, recipe.index('BR2_JLEVEL'))


# ---- the receipt, and what may be shipped ---------------------------------------------------------

class ReceiptTests(Folder):
    def test_the_receipt_is_not_written_for_a_dirty_release(self):
        self.put('images/sd/sdcard-4.1.0.img', b'card')
        self.put('images/nginx-4.1.0.zip', zip_bytes({'x': b'1'}))
        hashes = build_receipt.images(self.tmp / 'images', '4.1.0')
        with self.assertRaises(SystemExit) as stop, contextlib.redirect_stderr(io.StringIO()):
            build_receipt.dashboard_check(self.tmp / 'images', hashes, self.tmp)
        self.assertIn('no receipt written', str(stop.exception))

    def test_the_receipt_records_each_asset_as_checked(self):
        self.put('images/bosphorus-4.1.0.raucb.txt', b'clean')
        hashes = build_receipt.images(self.tmp / 'images', '4.1.0')
        guard = build_receipt.dashboard_check(self.tmp / 'images', hashes, self.tmp)
        self.assertEqual(guard['checked'], {'bosphorus-4.1.0.raucb.txt': hashlib.sha256(b'clean').hexdigest()})

    @unittest.skipIf(os.geteuid() == 0, 'SKIPPED: root reads a mode-000 folder')
    def test_a_folder_the_receipt_cannot_read_stops_it(self):
        self.put('images/sd/nginx-4.1.0.zip', b'x')
        (self.tmp / 'images/sd').chmod(0)
        self.addCleanup((self.tmp / 'images/sd').chmod, 0o755)
        with self.assertRaises(SystemExit) as stop:
            build_receipt.images(self.tmp / 'images', '4.1.0')
        self.assertIn('must be read in full', str(stop.exception))

    def test_the_receipt_runs_the_check_before_writing(self):
        body = (ROOT / 'tools/build-receipt.py').read_text().split('def receipt(', 1)[1]
        self.assertLess(body.index('dashboard_check('), body.index('return {'))
        self.assertIn('"dashboard_check": guard', body)

    def test_a_versioned_symlink_stops_the_receipt(self):
        # a link names other bytes than its own: the receipt would record a card nobody checked under its name
        card = self.put('images/sk/sdcard-sk-am62b-p1-4.1.0.img', b'card')
        # a folder's link, versioned or not, hides its files from the walk
        # and so does a link the walk would leave out: a work or upload folder's, the receipt's own, any file's
        unrelated = self.put('scratch/notes.txt', b'kept')
        links = {'images/sk/sdcard-sk-am62b-p1-4.1.0.img.xz': card, 'images/sk-4.1.0': card.parent,
                 'images/cards': card.parent, 'images/work-4.1.0': card.parent, 'images/upload-4.1.0': card.parent,
                 'images/receipt-4.1.0.json': unrelated, 'images/notes.txt': unrelated}
        for link, target in links.items():
            with self.subTest(link=link):
                (self.tmp / link).symlink_to(target)
                with self.assertRaises(SystemExit) as stop:
                    build_receipt.images(self.tmp / 'images', '4.1.0')
                self.assertIn('is a symbolic link', str(stop.exception))
                (self.tmp / link).unlink()

    def test_a_linked_images_folder_stops_the_receipt(self):
        self.put('real/bosphorus-4.1.0.raucb', b'bundle')
        (self.tmp / 'images').symlink_to(self.tmp / 'real')
        with self.assertRaises(SystemExit) as stop:
            build_receipt.images(self.tmp / 'images', '4.1.0')
        self.assertIn('is a symbolic link', str(stop.exception))

    def test_the_receipt_replaces_a_file_never_writes_through_a_link(self):
        unrelated = self.put('scratch/notes.txt', b'kept')
        target = self.tmp / 'images/receipt-4.1.0.json'
        target.parent.mkdir()
        target.symlink_to(unrelated)
        with self.assertRaises(SystemExit) as stop:
            build_receipt.write_receipt(target, '{}\n')
        self.assertIn('is a symbolic link', str(stop.exception))
        self.assertEqual(unrelated.read_bytes(), b'kept')
        target.unlink()
        build_receipt.write_receipt(target, '{"a": 1}\n')
        build_receipt.write_receipt(target, '{"a": 2}\n')
        self.assertEqual(target.read_text(), '{"a": 2}\n')
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ['receipt-4.1.0.json'])

    def test_the_receipt_leaves_out_the_upload_folder(self):
        self.put('images/bosphorus-4.1.0.raucb', b'bundle')
        self.put('images/upload-4.1.0/bosphorus-4.1.0.raucb', b'bundle')
        self.assertEqual(list(build_receipt.images(self.tmp / 'images', '4.1.0')), ['bosphorus-4.1.0.raucb'])


# ---- what may be uploaded: the publication set, whole and alone -----------------------------------

# where the build writes each published asset, under the images folder
SOURCES = {'bosphorus-4.1.0.raucb': 'bosphorus-4.1.0.raucb', 'sdcard-4.1.0.img.xz': 'sd/sdcard-4.1.0.img.xz',
           'sdcard-sk-am62b-p1-4.1.0.img.xz': 'sk/sdcard-sk-am62b-p1-4.1.0.img.xz'}
# a release's loaders: both boards' pin lists, board/file
PINNED_LOADERS = {f'{board}/{name}': digest for board in ('pb2', 'sk')
                  for name, digest in release_guard.pinned(f'res/sdcard/{board}-loaders.sha256').items()}
# a build host's own folder, split so that this file holds no such path
HOST_FOLDER = '/ho|me/someone/work'.replace('|', '')
# the parts a published receipt holds, and no other
PUBLIC_PARTS = {'assets', 'bsp', 'dashboard_check', 'host', 'inputs', 'raucb_payloads', 'release', 'tools'}


def build_receipt_of(checked):
    """A build receipt as make release writes it, with the host's own paths in the parts that stay on the host."""
    loaders = dict(PINNED_LOADERS)                   # a release's, as its check before the build carries them
    return {
        'release': {'output_dir': f'{HOST_FOLDER}/release/buildroot-x',
                    'checkouts': {'bsp': {'path': f'{HOST_FOLDER}/bsp', 'head': 'a' * 40, 'status': []}},
                    'loaders': {'pb2': {'folder': f'{HOST_FOLDER}/pb2'}, 'sk': {'folder': f'{HOST_FOLDER}/sk'}}},
        'bsp': {'version': '4.1.0', 'commit': 'a' * 40, 'changes': [], 'source_date_epoch': 1767225600},
        'host': {'container': 'localhost/bsp-build:0123456789ab', 'utc_offset': '+0000',
                 'programs': {'rsh': None, 'xauth': '/usr/bin/xauth', 'passwd': '/usr/bin/passwd'}},
        'inputs': {'buildroot_tree': 'b' * 40, 'kernel_tree': 'c' * 40, 'kernel_tag': 'v7.3', 'loaders': loaders},
        'tools': {'host': {'gcc': 'gcc (GCC) 14.2.0', 'xz': 'xz (XZ Utils) 5.6.4'},
                  'buildroot': {'rauc': 'rauc 1.13', 'genimage': 'genimage 18'}},
        'images': {**checked, 'sd/sdcard-4.1.0.img': hashlib.sha256(b'raw card').hexdigest()},
        'dashboard_check': {'tool': 'tools/check_image_files.py final', 'read': 'read 2 xz, 9 names, 1 MiB',
                            'checked': dict(checked)},
        'raucb_payloads': {'bosphorus-4.1.0.raucb': hashlib.sha256(b'payload').hexdigest()},
    }


class PublicationTests(Folder):
    def setUp(self):
        super().setUp()
        checked = {}
        for name, source in SOURCES.items():
            data = f'{name} as built'.encode()
            self.put(f'images/{source}', data)
            checked[source] = hashlib.sha256(data).hexdigest()
        self.content = build_receipt_of(checked)
        self.receipt = self.put('images/receipt-4.1.0.json', json.dumps(self.content).encode())
        self.upload = self.tmp / 'upload'

    def publish(self, receipt=None, images=None, upload=None):
        return subprocess.run([sys.executable, str(PUBLISH), receipt or self.receipt, images or self.tmp / 'images',
                               upload or self.upload], capture_output=True, text=True)

    def stage(self):
        """The upload as make publication stages it, each file then a copy of its own, not a link to the build's."""
        done = self.publish()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for path in self.upload.iterdir():
            data = path.read_bytes()
            path.unlink()
            path.write_bytes(data)

    def rewrite(self, change):
        """The build receipt, changed by change(content)."""
        content = json.loads(self.receipt.read_text())
        change(content)
        self.receipt.write_text(json.dumps(content))

    def assertRefused(self, *words, receipt=None, upload=None):
        rc, out = run('shipped', receipt or self.receipt, upload or self.upload)
        self.assertEqual(rc, 1, out)
        for word in words:
            self.assertIn(word, out)

    def assertNotStaged(self, *words, **where):
        done = self.publish(**where)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Traceback', done.stderr)
        for word in words:
            self.assertIn(word, done.stderr)
        self.assertFalse(os.path.lexists(where.get('upload', self.upload)))

    def test_the_whole_set_passes(self):
        self.stage()
        rc, out = run('shipped', self.receipt, self.upload)
        self.assertEqual(rc, 0, out)
        self.assertIn('7 files to ship', out)

    def test_a_missing_asset_fails(self):
        self.stage()
        for name in ('sdcard-sk-am62b-p1-4.1.0.img.xz', 'sdcard-4.1.0.img.xz.sha256', 'receipt-4.1.0.json'):
            with self.subTest(name=name):
                kept = (self.upload / name).read_bytes()
                (self.upload / name).unlink()
                self.assertRefused(f'{name}: missing')
                (self.upload / name).write_bytes(kept)

    def test_an_extra_file_fails(self):
        self.stage()
        (self.upload / 'notes.txt').write_bytes(b'x')
        self.assertRefused('notes.txt: not in the publication set of 4.1.0')

    def test_a_renamed_checked_asset_fails(self):
        # the bytes the receipt checked, under a name it did not: digests alone would let it through
        self.stage()
        (self.upload / 'sdcard-4.1.0.img.xz').rename(self.upload / 'nginx-4.1.0.img')
        self.assertRefused('nginx-4.1.0.img: not in the publication set', 'sdcard-4.1.0.img.xz: missing')

    def test_a_checked_asset_under_another_published_name_fails(self):
        self.stage()
        shutil.copy(self.upload / 'sdcard-4.1.0.img.xz', self.upload / 'sdcard-sk-am62b-p1-4.1.0.img.xz')
        self.assertRefused('sdcard-sk-am62b-p1-4.1.0.img.xz: not the bytes the receipt checked')

    def test_a_changed_asset_fails(self):
        self.stage()
        for name in ('bosphorus-4.1.0.raucb', 'sdcard-4.1.0.img.xz.sha256', 'receipt-4.1.0.json'):
            with self.subTest(name=name):
                kept = (self.upload / name).read_bytes()
                (self.upload / name).write_bytes(kept + b'\n')
                self.assertRefused(f'{name}: not the bytes the receipt checked')
                (self.upload / name).write_bytes(kept)

    def test_a_link_or_folder_in_the_upload_fails(self):
        self.stage()
        target = self.upload / 'bosphorus-4.1.0.raucb'
        kept = self.tmp / 'kept.raucb'
        target.rename(kept)
        target.symlink_to(kept)
        self.assertRefused('bosphorus-4.1.0.raucb: not a regular file')
        target.unlink()
        target.mkdir()
        self.assertRefused('bosphorus-4.1.0.raucb: not a regular file')

    def test_an_asset_the_receipt_never_checked_fails(self):
        # the SK card's .xz was made after the receipt: it names the raw card only
        self.stage()
        self.rewrite(lambda c: c['dashboard_check']['checked'].pop('sk/sdcard-sk-am62b-p1-4.1.0.img.xz'))
        self.assertRefused('checked no sk/sdcard-sk-am62b-p1-4.1.0.img.xz')
        shutil.rmtree(self.upload)
        self.assertNotStaged('checked no sk/sdcard-sk-am62b-p1-4.1.0.img.xz')

    def test_a_digest_that_is_null_or_no_sha256_fails_both_steps(self):
        # a null once skipped both comparisons: the SK card's bytes, and its .sha256, went unchecked
        self.stage()
        source = 'sk/sdcard-sk-am62b-p1-4.1.0.img.xz'
        for value in (None, 'unrelated text', 'A' * 64, 'a' * 63, 12, {'sha256': 'a' * 64}):
            with self.subTest(value=value):
                self.rewrite(lambda c: c['dashboard_check']['checked'].__setitem__(source, value))
                self.assertRefused(f'dashboard_check.checked {source}: not a sha256')
                self.assertNotStaged('not a sha256', upload=self.tmp / 'upload-again')

    def test_a_receipt_of_another_shape_stages_nothing_and_says_why(self):
        self.stage()
        for part, value in (('bsp', 'x'), ('bsp', []), ('dashboard_check', None), ('host', {'programs': 1})):
            with self.subTest(part=part, value=value):
                self.receipt.write_text(json.dumps({**self.content, part: value}))
                self.assertNotStaged('cannot stage it', upload=self.tmp / 'upload-again')
                self.assertRefused(f'{self.receipt}:')

    def test_an_error_nobody_foresaw_still_removes_the_folder(self):
        import publication
        with mock.patch.object(check_image_files, 'shipped_findings', side_effect=AttributeError('unforeseen')), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(AttributeError):
            publication.main([str(self.receipt), str(self.tmp / 'images'), str(self.upload)])
        self.assertFalse(self.upload.exists())

    def test_the_published_receipt_holds_no_fact_of_the_build_host(self):
        # the build receipt keeps the host's paths; the upload's is its public part, by an allowlist
        self.stage()
        text = (self.upload / 'receipt-4.1.0.json').read_text()
        published = json.loads(text)
        self.assertEqual(set(published), PUBLIC_PARTS)
        self.assertNotIn(HOST_FOLDER.split('/')[2], text)
        self.assertNotIn('output_dir', text)
        lines = ((f'receipt:{n}', line) for n, line in enumerate(text.splitlines(), 1))
        self.assertEqual(list(check_privacy.findings(lines, check_privacy.load_words())), [])
        self.assertEqual(published['assets'], {name: self.content['dashboard_check']['checked'][source]
                                               for name, source in SOURCES.items()})
        self.assertEqual(published['inputs']['loaders'], self.content['inputs']['loaders'])
        self.assertEqual(published['raucb_payloads'],
                         {'bosphorus-4.1.0.raucb': hashlib.sha256(b'payload').hexdigest()})
        self.assertTrue(published['release'])
        self.assertTrue(published['bsp']['clean'])

    def test_the_published_receipt_is_the_same_bytes_each_time(self):
        self.stage()
        again = self.tmp / 'upload-again'
        self.assertEqual(self.publish(upload=again).returncode, 0)
        self.assertEqual((again / 'receipt-4.1.0.json').read_bytes(), (self.upload / 'receipt-4.1.0.json').read_bytes())

    def test_the_build_receipt_itself_is_never_shipped(self):
        self.stage()
        shutil.copy(self.receipt, self.upload / 'receipt-4.1.0.json')
        self.assertRefused('receipt-4.1.0.json: not the bytes the receipt checked')

    def test_a_receipt_that_would_publish_a_private_fact_stages_nothing(self):
        cases = {'a scratch path as the container': lambda c: c['host'].__setitem__(
                     'container', '/da|ta-2/someone/'.replace('|', '') + 'image'),
                 'a program outside the release PATH': lambda c: c['host']['programs'].__setitem__(
                     'xauth', '/opt/x11/xauth'),
                 'a loader named by its folder': lambda c: c['inputs']['loaders'].__setitem__(
                     'someones-loaders/tiboot3.bin', 'f' * 64)}
        for case, change in cases.items():
            with self.subTest(case=case):
                kept = self.receipt.read_text()
                self.rewrite(change)
                self.assertNotStaged('cannot stage it')
                self.receipt.write_text(kept)

    def test_free_text_holds_no_folder_and_every_name_is_a_recorded_one(self):
        # a container's or a tool's free text once published whatever the host gave it
        cases = {'host.container: not a bsp-build image tag':
                 lambda c: c['host'].__setitem__('container', '/srv/private/builds/test'),
                 'inputs.kernel_tag: not one line without a folder':
                 lambda c: c['inputs'].__setitem__('kernel_tag', '/mnt/kernels/v7.3'),
                 'dashboard_check.read: not one line without a folder':
                 lambda c: c['dashboard_check'].__setitem__('read', 'read 2 xz from /opt/release'),
                 'tools.buildroot.rauc: a path in its version line':
                 lambda c: c['tools']['buildroot'].__setitem__('rauc', 'rauc 1.13 prefix=/usr'),
                 'tools.host.gcc: not one line':
                 lambda c: c['tools']['host'].__setitem__('gcc', 'gcc 14\nbuilt elsewhere'),
                 'tools.host.cc: not a tool the receipt records':
                 lambda c: c['tools']['host'].__setitem__('cc', 'cc 14'),
                 'host.programs.ssh: not a program the receipt records':
                 lambda c: c['host']['programs'].__setitem__('ssh', None)}
        for words, change in cases.items():
            with self.subTest(case=words):
                kept = self.receipt.read_text()
                self.rewrite(change)
                self.assertNotStaged('cannot stage it', words)
                self.receipt.write_text(kept)

    def test_a_tool_that_prints_its_own_path_publishes_its_name(self):
        self.rewrite(lambda c: c['tools']['buildroot'].__setitem__(
            'rauc', '/var/lib/ci/someone/release/buildroot-ab12/host/bin/rauc: rauc 1.13'))
        self.rewrite(lambda c: c['tools']['host'].__setitem__('gcc', f'{HOST_FOLDER}/gcc 14'))
        self.rewrite(lambda c: c['host'].__setitem__('container', None))
        self.stage()
        text = (self.upload / 'receipt-4.1.0.json').read_text()
        published = json.loads(text)
        self.assertEqual(published['tools']['buildroot']['rauc'], 'rauc 1.13')
        self.assertEqual(published['tools']['host']['gcc'], 'gcc 14')
        self.assertNotIn(HOST_FOLDER.split('/')[2], text)
        self.assertIsNone(published['host']['container'])

    def test_each_tool_publishes_its_name_and_version_only(self):
        # the lines the pinned tools print, the tool's own folder in front, a date, the receipt's own words
        lines = {'aarch64-linux-gnu-gcc': ('aarch64-linux-gnu-gcc (GCC) 14.2.0', 'aarch64-linux-gnu-gcc 14.2.0'),
                 'openssl': ('OpenSSL 3.4.0 22 Oct 2024 (Library: OpenSSL 3.4.0 22 Oct 2024)', 'openssl 3.4.0'),
                 'depmod': ('kmod version 33', 'depmod 33'),
                 'mke2fs': ('mke2fs 1.47.2 (1-Jan-2025)', 'mke2fs 1.47.2'),
                 'xz': ('/usr/bin/xz: xz (XZ Utils) 5.6.3', 'xz 5.6.3'),
                 'tar': ('not found', 'not found'),
                 'gzip': ('exit 2', 'exit 2')}
        mksquashfs = ('mksquashfs version 4.6.1 (2023/03/25)', 'mksquashfs 4.6.1')
        for name, (line, _) in lines.items():
            self.rewrite(lambda c, name=name, line=line: c['tools']['host'].__setitem__(name, line))
        self.rewrite(lambda c: c['tools']['buildroot'].__setitem__('mksquashfs', mksquashfs[0]))
        self.stage()
        published = json.loads((self.upload / 'receipt-4.1.0.json').read_text())['tools']
        self.assertEqual({name: published['host'][name] for name in lines},
                         {name: out for name, (_, out) in lines.items()})
        self.assertEqual(published['buildroot']['mksquashfs'], mksquashfs[1])

    def test_a_path_left_in_a_tool_line_stops_the_receipt(self):
        # options joined to their path, a folder name after the last slash, a relative or home path
        for line in ('rauc 1.2 -I/srv/private/builds/test', 'rauc 1.2 -L/var/lib/ci/runner/output/lib',
                     'rauc 1.12 built in /srv/someone/ today', 'rauc 1.12 ../someone-private/build',
                     'rauc 1.12 ~someone/build', 'rauc 1.12 ~someone', 'rauc (no version)'):
            with self.subTest(line=line):
                kept = self.receipt.read_text()
                self.rewrite(lambda c, line=line: c['tools']['buildroot'].__setitem__('rauc', line))
                self.assertNotStaged('cannot stage it', 'tools.buildroot.rauc: ')
                self.receipt.write_text(kept)
                shutil.rmtree(self.upload, ignore_errors=True)      # a line that staged would hide the next

    def test_a_release_publishes_exactly_the_pinned_loaders(self):
        # a receipt that dropped the SK's loaders, or held others, once published as a release
        pins = PINNED_LOADERS
        cases = {'no SK loaders': {k: v for k, v in pins.items() if not k.startswith('sk/')},
                 'none': {},
                 'one more': {**pins, 'sk/private-local-note': 'f' * 64},
                 'another digest': {**pins, 'pb2/tiboot3.bin': 'f' * 64}}
        self.stage()
        for case, given in cases.items():
            with self.subTest(case=case):
                kept = self.receipt.read_text()
                self.rewrite(lambda c: c['inputs'].__setitem__('loaders', given))
                self.assertNotStaged('not the pinned loaders', upload=self.tmp / 'upload-again')
                self.assertRefused('not the pinned loaders')
                self.receipt.write_text(kept)

    def test_decoded_values_are_checked_before_they_are_escaped(self):
        # JSON escapes the accented letter: the escaped text no longer has a scratch path's shape
        private = '/da|ta/\u00e9quipe/build'.replace('|', '')
        with mock.patch.object(public_receipt, 'facts', return_value={'tools': {'host': {'gcc': private}}}):
            with self.assertRaisesRegex(public_receipt.Malformed, 'scratch path, at tools.host.gcc'):
                public_receipt.derive({})

    def test_links_are_refused_when_staging_and_shipping(self):
        # a link names other bytes than the ones read through it, at the next look
        card = self.tmp / 'images/sd/sdcard-4.1.0.img.xz'
        elsewhere = self.put('elsewhere/sdcard-4.1.0.img.xz', card.read_bytes())
        card.unlink()
        card.symlink_to(elsewhere)
        self.assertNotStaged('symbolic link')
        card.unlink()
        card.write_bytes(elsewhere.read_bytes())
        (self.tmp / 'images/sk').rename(self.tmp / 'sk-real')
        (self.tmp / 'images/sk').symlink_to(self.tmp / 'sk-real')
        self.assertNotStaged('symbolic link')
        (self.tmp / 'images/sk').unlink()
        (self.tmp / 'sk-real').rename(self.tmp / 'images/sk')
        linked_receipt = self.tmp / 'linked-receipt.json'
        linked_receipt.symlink_to(self.receipt)
        self.assertNotStaged('symbolic link', receipt=linked_receipt)
        self.stage()
        linked_upload = self.tmp / 'linked-upload'
        linked_upload.symlink_to(self.upload)
        self.assertRefused('symbolic link', upload=linked_upload)
        self.assertRefused('symbolic link', receipt=linked_receipt)

    def test_staging_makes_the_whole_set(self):
        done = self.publish()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(sorted(p.name for p in self.upload.iterdir()),
                         sorted([*SOURCES, *(f'{n}.sha256' for n in SOURCES), 'receipt-4.1.0.json']))
        checked = subprocess.run(['sha256sum', '-c', '--strict', *(f'{n}.sha256' for n in SOURCES)],
                                 cwd=self.upload, capture_output=True, text=True)
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def test_staging_without_a_checked_asset_leaves_no_upload(self):
        for broken in ('missing', 'changed'):
            with self.subTest(broken=broken):
                card = self.tmp / 'images/sk/sdcard-sk-am62b-p1-4.1.0.img.xz'
                kept = card.read_bytes()
                card.unlink() if broken == 'missing' else card.write_bytes(kept + b'x')
                self.assertNotStaged()
                card.write_bytes(kept)

    def test_staging_never_reuses_an_upload_folder(self):
        self.upload.mkdir()
        done = self.publish()
        self.assertEqual(done.returncode, 1)
        self.assertIn('already exists', done.stderr)
        self.assertTrue(self.upload.is_dir())


# ---- every producer checks what it wrote, last --------------------------------------------------

def code(path):
    """A script's lines without its comments: an order test must not match a comment."""
    return '\n'.join(line for line in (ROOT / path).read_text().splitlines() if not line.lstrip().startswith('#'))


def recipe(target):
    """A Makefile target's recipe lines."""
    return code('Makefile').split(f'\n{target}:\n', 1)[1].split('\n\n', 1)[0]


SAYS = ('echo ', 'print(', 'sed -n', 'sfdisk -l', 'rm -rf "$w"', 'trap - EXIT', 'if __name__', 'main()')


def post_build_scripts(defconfig):
    """The defconfig's post-build hooks, in the order Buildroot runs them."""
    line = re.search(r'^BR2_ROOTFS_POST_BUILD_SCRIPT="([^"]*)"', defconfig.read_text(), re.M).group(1)
    return line.split()


class WiringTests(Folder):
    def test_the_check_runs_isolated(self):
        # python3 -I: neither the current folder nor PYTHONPATH is searched, the safe way to read downloaded files
        clean = self.put('clean.txt', b'x')
        done = subprocess.run([sys.executable, '-I', str(TOOL), 'final', str(clean)], capture_output=True,
                              text=True, cwd=self.tmp)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_every_defconfig_runs_the_check_hook_last(self):
        for defconfig in DEFCONFIGS:
            with self.subTest(defconfig=defconfig.name):
                hooks = post_build_scripts(defconfig)
                self.assertTrue(hooks[-1].endswith(HOOK), hooks)
                self.assertEqual(sum(h.endswith(HOOK) for h in hooks), 1, hooks)

    def test_the_hook_stops_the_build_on_a_finding(self):
        hook = ROOT / 'br2-external' / HOOK
        clean = subprocess.run(['sh', str(hook), str(self.tree({'usr/sbin/milan-ctrld': b''}))], capture_output=True)
        self.assertEqual(clean.returncode, 0, clean.stdout)
        dirty = subprocess.run(['sh', str(hook), str(self.tree({'usr/share/grafana/x': b''}, top='d'))],
                               capture_output=True, text=True)
        self.assertEqual(dirty.returncode, 1)
        self.assertIn('usr/share/grafana: names grafana', dirty.stdout)

    def test_final_check_keeps_a_clean_file_and_removes_a_dirty_one(self):
        clean = self.put('clean.raucb.txt', b'x')
        dirty = self.put('dirty.tar', tar_bytes({'usr/sbin/nginx': b''}))
        unread = self.put('unread.lz4', b'\x04\x22\x4d\x18' + b'\0' * 64)
        env = {k: v for k, v in os.environ.items() if k != 'BR_HOST'}
        self.assertEqual(subprocess.run(['sh', str(FINAL), str(clean)], capture_output=True, env=env).returncode, 0)
        self.assertTrue(clean.exists())
        for path in (dirty, unread):
            with self.subTest(path=path.name):
                done = subprocess.run(['sh', str(FINAL), str(path)], capture_output=True, env=env)
                self.assertEqual(done.returncode, 1)
                self.assertFalse(path.exists())

    def test_every_producer_checks_its_output_after_its_last_write(self):
        pb2 = code('build-tdm8-uac2-pb2.sh')
        cases = [(code('build-spare-sd.sh'), 'sudo losetup -d "$LOOP"', 'final-check.sh" "$OUT"'),
                 (code('build-spare-sd-ab.sh'), 'sudo losetup -d "$LOOP"', 'final-check.sh" "$OUT"'),
                 (code('build-rauc-bundle.sh'), '"$RAUC" bundle', 'final-check.sh" "$OUT"'),
                 (code('res/sdcard/build-sdcard.py'), 'run(args.genimage', 'final_check(out / args.name'),
                 (recipe('sd'), 'xz -T8 -2 -k $(IMAGES)/sd/sdcard', 'final-check.sh $(IMAGES)/sd/sdcard'),
                 (recipe('sd-sk'), 'xz -T8 -2 -k $(IMAGES)/sk/sdcard', 'final-check.sh $(IMAGES)/sk/sdcard')]
        for action, last in (('bundle', 'rauc bundle'), ('bootbundle', 'rauc bundle'), ('abcard', 'dd if="$w/$part"')):
            cases.append((pb2.split(f'\n{action}() {{', 1)[1].split('\n}\n', 1)[0], last, 'final-check.sh" "$out"'))
        for text, write, check in cases:
            with self.subTest(write=write):
                self.assertLess(text.index(write), text.index(check))
                # what follows the check: messages and clean-up only
                rest = [line.strip() for line in text[text.index(check):].splitlines()[1:]]
                rest = '\n'.join(line for line in rest if not line.startswith(SAYS))
                for writer in ('cp ', 'mv ', 'tar ', 'dd ', 'mcopy', 'rauc bundle', 'version.py stamp', 'write_'):
                    self.assertNotIn(writer, rest, writer)

    def test_the_sk_card_is_compressed_and_checked_before_the_receipt(self):
        # the SK download is the .xz (docs/start-here.md): the receipt must have read those bytes
        sk = recipe('sd-sk')
        self.assertIn('xz -T8 -2 -k $(IMAGES)/sk/sdcard-sk-am62b-p1-$(BSP_VERSION).img', sk)
        self.assertIn('final-check.sh $(IMAGES)/sk/sdcard-sk-am62b-p1-$(BSP_VERSION).img.xz', sk)
        release = code('tools/release.sh')
        self.assertLess(release.index(' sd-sk '), release.index(' receipt '))

    def test_a_release_makes_the_sk_card_and_stages_the_upload_last(self):
        release = code('tools/release.sh')
        self.assertIn('${SK_LOADERS:?', release)
        self.assertNotIn('[ -z "${SK_LOADERS:-}" ] ||', release)
        self.assertLess(release.index(' receipt '), release.index(' publication'))
        self.assertTrue(release.rstrip().endswith('publication'), release.rstrip()[-80:])
        self.assertIn('python3 tools/publication.py $(IMAGES)/receipt-$(BSP_VERSION).json $(IMAGES) '
                      '$(IMAGES)/upload-$(BSP_VERSION)', recipe('publication'))

    def test_local_ci_checks_the_defconfigs_directly(self):
        self.assertIn('python3 tools/check_image_files.py config br2-external/configs/*_defconfig',
                      (ROOT / 'tools/local-ci.sh').read_text())


if __name__ == '__main__':
    unittest.main()
