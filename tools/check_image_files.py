#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Keep the dashboard stack off the board: no Grafana, Prometheus or nginx in an image, a bundle or a release asset.

The board's telemetry exporter is served to Prometheus and Grafana on the USB host, never on the board. Grafana is
AGPL-3.0: shipped in an image, a RAUC bundle or a release asset it would oblige us to deliver its source.

The check that decides is "final": the last step of every producer, and of the receipt, on the files it wrote. Each
is read by its content, whatever its name, down to its last byte:
- a card image: its partition table, each partition's file system (FAT through mtools, ext2/3/4 through debugfs),
  and every byte outside the partitions;
- a squashfs (a RAUC bundle): its listing and each file (unsquashfs);
- tar, zip, gzip, xz, lzma, bzip2 and zstd, nested to MAX_DEPTH: every member, every stream to the input's end;
  a zip member's stream must end where its data does, and its extra fields be the small kinds writers add;
- every file, member and decoded stream of 256 kB or more: the strings each program's build carries.
Every name is looked at, in any case. Anything else is a finding: a tool that fails or says more than it should,
a damaged or truncated stream, data after a tar's end or a stream's, a format kind_of knows but this check does
not read, a bound reached. A format kind_of does not know is searched as bytes only, for the build strings.

The "tree" check of a Buildroot target and the "config" check stop a build early; "shipped" tells a publisher
whether an upload folder is the release's publication set, each file with the bytes the receipt checked.
Exit status: 0 with no finding, 1 with one, 2 on a usage error.
"""

import bz2
import collections
import gzip
import hashlib
import io
import json
import lzma
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
import zlib
from pathlib import Path

# public_receipt is beside this file: found under python3 -I too, the way to run a reader over downloaded files
sys.path.insert(0, str(Path(__file__).resolve().parent))
import public_receipt  # noqa: E402

USAGE = """usage:
  check_image_files.py final [--tools DIR] FILE...      files as they ship: cards, bundles, archives, anything
  check_image_files.py tree TARGET_DIR                  a Buildroot target, before it is packed
  check_image_files.py config DEFCONFIG...              every BR2_PACKAGE_ option set in each defconfig or .config
  check_image_files.py shipped RECEIPT DIR              DIR is the publication set, whole and alone, as checked"""

FORBIDDEN = ('grafana', 'prometheus', 'nginx')
# What each program's build holds whatever its file is named: Go embeds its module path in every binary, nginx prints
# its version banner. A legitimate mention of Prometheus (the exporter's own text) holds neither.
SIGNATURES = {b'github.com/grafana/grafana': 'grafana', b'github.com/prometheus/prometheus': 'prometheus',
              b'nginx version: nginx/': 'nginx'}
SIGNATURE_MIN_BYTES = 256 * 1024        # the smallest of these programs is several MB: shorter text is a mention
MAX_DEPTH = 8                           # containers inside containers: a card's xz, its ext4, a tar.gz in it...
MAX_MEMBERS = 1_000_000                 # names listed, in all
MAX_READ_BYTES = 64 << 30               # bytes decoded, extracted or searched, in all
MAX_SPOOL_BYTES = 8 << 30               # a nested image copied out to be opened (a card image inside its xz)
MAX_ZIP_DIRECTORY_BYTES = 64 << 20
CHUNK = 1 << 20
SECTOR = 512
PACKAGE_OPTION = re.compile(r'^(BR2_PACKAGE_\w+)=(.*)$')
TOOLS = ('debugfs', 'mcopy', 'mdir', 'unsquashfs', 'zstd')


class Unchecked(Exception):
    """Something could not be read in full: the check must not pass."""


def forbidden_in(name):
    """Return the first forbidden name that name holds, in any case, or None."""
    lower = name.lower()
    for word in FORBIDDEN:
        if word in lower:
            return word
    return None


# ---- what a file is ---------------------------------------------------------------------------

HEAD_BYTES = 64 * 1024                  # enough for every signature below (ext's is at 1080)


def is_tar_header(block):
    """A tar header of any format (v7 too): its checksum is right and it names something."""
    if len(block) < SECTOR or block[0] == 0:
        return False
    try:
        stored = int(block[148:156].split(b'\0')[0].strip() or b'-1', 8)
    except ValueError:
        return False
    computed = sum(block[:148]) + 8 * 32 + sum(block[156:SECTOR])
    return stored == computed


def is_fat(head):
    return (len(head) >= SECTOR and head[510:512] == b'\x55\xaa' and head[0] in (0xEB, 0xE9)
            and (head[54:59] == b'FAT12' or head[54:59] == b'FAT16' or head[82:87] == b'FAT32'))


def is_ext(head):
    return len(head) >= 1082 and head[1080:1082] == b'\x53\xef'


def is_mbr(head):
    """A partition table: the boot signature, and four entries that are empty or plausible."""
    if len(head) < SECTOR or head[510:512] != b'\x55\xaa' or is_fat(head):
        return False
    entries = [head[446 + 16 * i:462 + 16 * i] for i in range(4)]
    used = [e for e in entries if e[4] != 0]
    return bool(used) and all(e[0] in (0, 0x80) for e in entries)


# The dictionary sizes the lzma encoders write: xz rounds any size up to 2^n or 2^n + 2^(n-1), the LZMA SDK takes
# 2^n. Other sizes are legal but no encoder writes them, and allowing them would take executables for lzma.
LZMA_DICTIONARIES = {1 << n for n in range(12, 31)} | {3 << n for n in range(11, 30)}     # 4 KiB to 1.5 GiB
LZMA_PROPERTIES = (4 * 5 + 4) * 9 + 8           # (pb * 5 + lp) * 9 + lc, with pb and lp to 4, lc to 8


# The memory an lzma or xz stream may take to decode: the largest dictionary an encoder writes, and some.
LZMA_MEMORY = 1600 << 20
# The trial decode of a header no encoder writes: the file's first HEAD_BYTES, with the dictionary taken down to
# this. Zero input decodes to a few MiB of zeros at most (a valid header, then 64 KiB of zeros: about 2.6 MiB), so
# more zeros than LZMA_PROBE_ZEROS are compression, and so are zeros from input that is not zeros.
LZMA_PROBE_DICTIONARY = 64 << 20
LZMA_PROBE_ZEROS = 64 << 20


def is_lzma_alone(head, charge=None):
    """The old .lzma header: properties, a dictionary size, then the size or 'unknown'. Any valid properties: one
    the reader cannot decode (lc + lp over 4) is then a finding, not an ordinary file. A header no encoder writes
    is lzma too when it decodes."""
    if len(head) < 13 or head[0] > LZMA_PROPERTIES:
        return False
    dictionary = int.from_bytes(head[1:5], 'little')
    size = head[5:13]
    if dictionary in LZMA_DICTIONARIES and (size == b'\xff' * 8 or size[5:] == b'\0\0\0'):
        return True
    return decodes_as_lzma(head, charge)


def decodes_as_lzma(head, charge=None):
    """Whether head starts an lzma stream, whatever its dictionary and size fields say: lzmadec takes any. An
    ordinary file fails within its first bytes. A zero-filled file decodes to zeros and wants more: it holds
    nothing. Zeros decoded from bytes that are not zeros, or more of them than zero input ever gives, are a
    stream whose start compresses well: what follows may be anything, so it is read in full. charge(n) counts
    the trial's output against the scan's bound."""
    trial = bytearray(head)
    trial[1:5] = min(int.from_bytes(head[1:5], 'little'), LZMA_PROBE_DICTIONARY).to_bytes(4, 'little')
    decoder, data, zeros = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE), bytes(trial), 0
    try:
        while not decoder.eof:
            out = decoder.decompress(data, CHUNK)
            data = b''
            if charge is not None:
                charge(len(out))
            if out.strip(b'\0'):
                return True
            zeros += len(out)
            if zeros > LZMA_PROBE_ZEROS:
                return True
            if not out and decoder.needs_input:
                # the head decoded to zeros: compression when more input follows and the head is not zeros
                # itself; a file shorter than the head has decoded whole, to zeros, and holds nothing
                return len(head) >= HEAD_BYTES and bool(head[13:].strip(b'\0'))
    except lzma.LZMAError:
        return False
    return False                                # a whole stream of zeros only


def kind_of(head, charge=None):
    """What the first HEAD_BYTES of a file say it is, or None for an ordinary file. charge(n): see
    decodes_as_lzma."""
    checks = (
        ('gzip', head[:3] == b'\x1f\x8b\x08'),
        ('xz', head[:6] == b'\xfd7zXZ\x00'),
        ('bzip2', head[:3] == b'BZh' and head[3:4].isdigit() and head[4:10] in (b'1AY&SY', b'\x17rE8P\x90')),
        ('zstd', head[:4] == b'\x28\xb5\x2f\xfd' or (head[1:4] == b'\x2a\x4d\x18' and 0x50 <= head[0] <= 0x5f)),
        ('zip', head[:4] in (b'PK\x03\x04', b'PK\x05\x06')),
        ('squashfs', head[:4] == b'hsqs'),
        ('tar', is_tar_header(head[:SECTOR])),
        ('fat', is_fat(head)),
        ('ext', is_ext(head)),
        ('mbr', is_mbr(head)),
        # what a build could emit that this check does not read: a finding, never an ordinary file
        ('lz4 (not read)', head[:4] in (b'\x04\x22\x4d\x18', b'\x02\x21\x4c\x18')),
        ('lzop (not read)', head[:9] == b'\x89LZO\x00\r\n\x1a\n'),
        ('lzip (not read)', head[:4] == b'LZIP'),
        ('cpio (not read)', head[:6] in (b'070701', b'070702', b'070707')),
        ('7z (not read)', head[:6] == b'7z\xbc\xaf\x27\x1c'),
        ('rar (not read)', head[:6] == b'Rar!\x1a\x07'),
    )
    for kind, match in checks:
        if match:
            return kind
    # last, and only then: lzma has no magic number, and its trial decode is the dearest probe
    return 'lzma' if is_lzma_alone(head, charge) else None


ZIP_END_SPAN = 22 + 0xFFFF             # the end record and its longest comment


def zip_end_in(tail):
    """Whether tail, a file's last ZIP_END_SPAN bytes, ends with a zip's end record: its comment reaches the end
    exactly. A zip may begin with anything (a script, an executable); a mere PK constant inside a program does not
    end it like this."""
    at = tail.rfind(b'PK\x05\x06')
    while at >= 0:
        if len(tail) >= at + 22 and at + 22 + int.from_bytes(tail[at + 20:at + 22], 'little') == len(tail):
            return True
        at = tail.rfind(b'PK\x05\x06', 0, at)
    return False


def has_zip_directory(path, size):
    """Whether the file's first size bytes end with a zip's end record."""
    with open(path, 'rb') as stream:
        stream.seek(max(0, size - ZIP_END_SPAN))
        return zip_end_in(stream.read(min(size, ZIP_END_SPAN)))


ZipEnd = collections.namedtuple('ZipEnd', 'directory records_at')
ZIP64_EXTRA = 0x0001


ZipSpan = collections.namedtuple('ZipSpan', 'start data after')


def zip_member_span(raw, info):
    """Where a member's local header starts, where its data starts, and the byte after its data and its
    descriptor. A descriptor (flag bit 3) is 12 bytes, 16 with its signature, 8 more for zip64 sizes; its CRC is
    the member's. Both its extra fields, the local and the directory's, are checked."""
    raw.seek(info.header_offset)
    header = raw.read(30)
    if len(header) < 30 or header[:4] != b'PK\x03\x04':
        raise Unchecked(f'zip member {info.filename!r} has no local header')
    name_length, extra_length = struct.unpack('<HH', header[26:30])
    raw.seek(info.header_offset + 30 + name_length)
    extra = raw.read(extra_length)
    zip_extra_fields(info.filename, extra)
    zip_extra_fields(info.filename, info.extra)
    data = info.header_offset + 30 + name_length + extra_length
    after = data + info.compress_size
    if info.flag_bits & 0x08:
        raw.seek(after)
        descriptor = raw.read(24)
        signed = 4 if descriptor[:4] == b'PK\x07\x08' else 0
        if descriptor[signed:signed + 4] != info.CRC.to_bytes(4, 'little'):
            raise Unchecked(f'zip member {info.filename!r} has a descriptor that is not its own')
        after += signed + 4 + (16 if zip64_in(extra) else 8)
    return ZipSpan(info.header_offset, data, after)


# The extra fields writers add: zip64 sizes, NTFS and Unix times, Unix ids, Info-ZIP's Unicode name and comment,
# and the jar marker. No reader lists an extra field, so any other kind, a longer one, or bytes that are no whole
# field are refused: they could hold anything. The longest a writer adds is the zip64 record's 28 bytes, or a
# Unicode name, which ZIP_EXTRA_MAX limits to 59 bytes.
ZIP_EXTRAS = {ZIP64_EXTRA: 'zip64', 0x000a: 'NTFS times', 0x5455: 'Unix times', 0x7875: 'Unix ids',
              0x7075: 'Unicode name', 0x6375: 'Unicode comment', 0xcafe: 'jar marker'}
ZIP_EXTRA_MAX = 64


def zip_extra_fields(name, extra):
    """A member's extra field: whole fields of the kinds in ZIP_EXTRAS, each ZIP_EXTRA_MAX bytes at most."""
    at = 0
    while at < len(extra):
        if at + 4 > len(extra):
            raise Unchecked(f'zip member {name!r}: {len(extra) - at} bytes in its extra that are no field')
        kind, length = struct.unpack('<HH', extra[at:at + 4])
        if kind not in ZIP_EXTRAS:
            raise Unchecked(f'zip member {name!r}: an extra field of kind 0x{kind:04x}, which no writer adds')
        if length > ZIP_EXTRA_MAX:
            raise Unchecked(f'zip member {name!r}: a {ZIP_EXTRAS[kind]} extra field over {ZIP_EXTRA_MAX} bytes')
        if at + 4 + length > len(extra):
            raise Unchecked(f'zip member {name!r}: a {ZIP_EXTRAS[kind]} extra field cut short')
        at += 4 + length


def zip64_in(extra):
    """Whether an extra field holds a zip64 record: the member's sizes are then 8 bytes each."""
    at = 0
    while at + 4 <= len(extra):
        kind, length = struct.unpack('<HH', extra[at:at + 4])
        if kind == ZIP64_EXTRA:
            return True
        at += 4 + length
    return False


# ---- streams ------------------------------------------------------------------------------------

class Counted:
    """A stream whose bytes count against the scan's bound as they are read; it keeps its last MiB, so a reader
    that has buffered ahead (tarfile) can be checked from where it stopped."""

    KEEP = 1 << 20

    def __init__(self, scan, raw, keep=False):
        self.scan, self.raw, self.offset, self.keep = scan, raw, 0, keep
        self.kept, self.kept_from = bytearray(), 0

    def read(self, size=CHUNK):
        data = self.raw.read(CHUNK if size is None or size < 0 else size)
        self.scan.count_bytes(len(data))
        self.offset += len(data)
        if not self.keep:
            return data
        self.kept += data
        if len(self.kept) > 2 * self.KEEP:
            drop = len(self.kept) - self.KEEP
            del self.kept[:drop]
            self.kept_from += drop
        return data

    def since(self, offset):
        """The bytes read from offset on, if they are still kept."""
        if offset < self.kept_from:
            raise Unchecked('tar end beyond what was kept to check it')
        return bytes(self.kept[offset - self.kept_from:])


class Program:
    """A program's output as a stream: its exit status and stderr are checked at the end, and anything it says on
    stderr but the lines allowed is a finding."""

    def __init__(self, scan, argv, stdin=subprocess.DEVNULL, allowed=(), env=None):
        self.argv, self.allowed = argv, allowed
        self.errors = tempfile.TemporaryFile(dir=scan.tmp)
        self.run = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE, stderr=self.errors, env=env)
        self.done = False

    def read(self, size=CHUNK):
        data = self.run.stdout.read(CHUNK if size is None or size < 0 else size)
        if not data and not self.done:
            self.finish()
        return data

    def lines(self):
        for line in self.run.stdout:
            yield line.decode('utf-8', 'surrogateescape').rstrip('\n')
        self.finish()

    def finish(self):
        self.done = True
        status = self.run.wait()
        self.errors.seek(0)
        said = [line for line in self.errors.read().decode('utf-8', 'replace').splitlines()
                if line.strip() and not any(re.match(a, line) for a in self.allowed)]
        if status != 0 or said:
            raise Unchecked(f'{os.path.basename(self.argv[0])} exit {status}: {"; ".join(said)[:300]}')

    def close(self):
        if not self.done:
            self.run.kill()
            self.run.wait()
        self.run.stdout.close()
        self.errors.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class Head:
    """A stream with its first bytes read ahead, to decide what it is, and given back."""

    def __init__(self, stream):
        self.stream = stream
        self.head = b''
        while len(self.head) < HEAD_BYTES:
            data = stream.read(HEAD_BYTES - len(self.head))
            if not data:
                break
            self.head += data
        self.pending = self.head

    def read(self, size=CHUNK):
        if self.pending:
            size = len(self.pending) if size is None or size < 0 else size
            data, self.pending = self.pending[:size], self.pending[size:]
            return data
        return self.stream.read(size)


class Decoded:
    """Every stream of an xz, lzma or bzip2 input, decoded in turn to the input's last byte. Python's file readers
    stop quietly at data after a stream that does not start another: here that data is a finding, since nothing
    else would read it. Only xz allows padding: zero bytes, in fours."""

    # a dictionary over LZMA_MEMORY fails rather than take the host's memory
    DECOMPRESSORS = {'xz': lambda: lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=LZMA_MEMORY),
                     'lzma': lambda: lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=LZMA_MEMORY),
                     'bzip2': bz2.BZ2Decompressor}

    def __init__(self, source, kind):
        self.source, self.kind = source, kind
        self.decompressor, self.input, self.ended = self.DECOMPRESSORS[kind](), b'', False

    def read(self, size=CHUNK):
        size = CHUNK if size is None or size < 0 else size
        while not self.ended:
            if self.decompressor.eof:
                self.next_stream(self.decompressor.unused_data)
                continue
            if self.decompressor.needs_input and not self.input:
                self.input = self.source.read(CHUNK)
                if not self.input:
                    raise Unchecked(f'a {self.kind} stream cut short')
            # at most size bytes out per call: a small input may decode to gigabytes
            data = self.decompressor.decompress(self.input, size)
            self.input = b''
            if data:
                return data
        return b''

    def next_stream(self, rest):
        """After a stream's end: the input's end, xz's padding, or another stream, which decodes or fails."""
        padding = 0
        while True:
            if not rest:
                rest = self.source.read(CHUNK)
                if not rest:
                    if padding % 4:
                        raise Unchecked(f'{padding} bytes of padding after an xz stream, not a multiple of 4')
                    self.ended = True
                    return
            if self.kind == 'xz':
                kept = rest.lstrip(b'\0')
                padding, rest = padding + len(rest) - len(kept), kept
                if not rest:
                    continue
            if padding % 4:
                raise Unchecked(f'{padding} bytes of padding before an xz stream, not a multiple of 4')
            if self.kind == 'lzma':
                raise Unchecked('data after the end of the lzma stream')    # an .lzma file holds one stream
            self.decompressor, self.input = self.DECOMPRESSORS[self.kind](), rest
            return


# ---- the scan -----------------------------------------------------------------------------------

class Scan:
    """The findings of one run, what it read, and the bounds it has used so far."""

    def __init__(self, tools=None):
        self.findings = []
        self.reported = set()
        self.unchecked = 0
        self.members = 0
        self.read_bytes = 0
        self.opened = collections.Counter()
        self.tools = tools
        self.tmp = tempfile.mkdtemp(prefix='check-image-files-')

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def found(self, where, why):
        self.findings.append(f'{where}: {why}')

    def not_checked(self, where, why):
        self.findings.append(f'{where}: not checked: {why}')
        self.unchecked += 1

    def tool(self, name):
        found = (shutil.which(name, path=self.tools) if self.tools else None) or shutil.which(name)
        if found is None:
            raise Unchecked(f'no {name} to read it')
        return found

    def count_bytes(self, n):
        self.read_bytes += n
        if self.read_bytes > MAX_READ_BYTES:
            raise Unchecked(f'over {MAX_READ_BYTES >> 30} GiB read in all')

    def count_member(self, n=1):
        self.members += n
        if self.members > MAX_MEMBERS:
            raise Unchecked(f'over {MAX_MEMBERS} names listed in all')

    # ---- names ----

    def name(self, where, name):
        word = forbidden_in(name)
        if word:
            self.found(where, f'names {word}')

    def path_name(self, path):
        """A path given whole (a release asset's): reported at its first part that names a program."""
        self.member_name('', path)

    def member_name(self, container, path):
        """A member's whole path: an archive may list a file without its folders. Reported at the first part that
        names a program, once."""
        self.count_member()
        parts = path.strip('/').split('/')
        for i, part in enumerate(parts):
            word = forbidden_in(part)
            if word:
                where = (f'{container}!' if container else '') + '/'.join(parts[:i + 1])
                if where not in self.reported:
                    self.reported.add(where)
                    self.found(where, f'names {word}')
                return

    # ---- content ----

    def final(self, path, where):
        """A file as it ships, read to its end; any failure is a finding with its path."""
        try:
            self.path_content(where, path, 0, os.path.getsize(path), 1)
        except Unchecked as e:
            self.not_checked(where, str(e))
        except Exception as e:      # noqa: BLE001  a damaged stream, a reader's error: never a pass
            self.not_checked(where, f'cannot be read: {type(e).__name__}: {e}')

    def path_content(self, where, path, offset, size, depth):
        """What bytes [offset, offset + size) of the file at path hold."""
        with open(path, 'rb') as stream:
            stream.seek(offset)
            head = stream.read(min(size, HEAD_BYTES))
        kind = kind_of(head, self.count_bytes)
        if kind is None and offset == 0 and has_zip_directory(path, size):
            kind = 'zip'
        if kind in ('zip', 'squashfs', 'mbr', 'fat', 'ext'):
            self.signatures_in_region(where, path, offset, size, own_zip=kind == 'zip')
            self.container(where, kind, depth, path=path, offset=offset, size=size)
            return
        with open(path, 'rb') as raw:
            raw.seek(offset)
            self.stream_content(where, Head(Counted(self, Bounded(raw, size))), depth)

    def stream_content(self, where, stream, depth):
        """What a stream holds (a member, a file, decoded data): opened if it is a container, searched if not."""
        kind = kind_of(stream.head, self.count_bytes)
        if kind is None:
            self.signatures_in_stream(where, stream)
        elif kind in ('zip', 'squashfs', 'mbr', 'fat', 'ext'):
            spooled = self.spool(stream)
            try:
                size = os.path.getsize(spooled)
                self.signatures_in_region(where, spooled, 0, size, own_zip=kind == 'zip')
                self.container(where, kind, depth, path=spooled, offset=0, size=size)
            finally:
                os.unlink(spooled)
        else:
            self.container(where, kind, depth, stream=stream)

    def container(self, where, kind, depth, stream=None, path=None, offset=0, size=0):
        if depth > MAX_DEPTH:
            raise Unchecked(f'containers nested deeper than {MAX_DEPTH}')
        if kind.endswith('(not read)'):
            raise Unchecked(f'{kind[:-11]} data, which this check does not read')
        self.opened[kind] += 1
        if kind == 'tar':
            self.tar_members(where, stream, depth)
        elif kind in ('gzip', 'xz', 'lzma', 'bzip2', 'zstd'):
            self.decoded(where, kind, stream, depth)
        elif kind == 'zip':
            self.zip_region(where, path, offset, size, depth)
        elif kind == 'squashfs':
            self.squashfs_members(where, path, depth)
        elif kind == 'mbr':
            self.partitions(where, path, size, depth)
        elif kind == 'fat':
            self.fat_files(where, path, offset, depth)
        elif kind == 'ext':
            self.ext_files(where, path, offset, depth)

    def spool(self, stream):
        """Copy a stream to a temporary file, for the readers that need one."""
        handle, name = tempfile.mkstemp(dir=self.tmp)
        written = 0
        with os.fdopen(handle, 'wb') as out:
            while data := stream.read(CHUNK):
                written += len(data)
                if written > MAX_SPOOL_BYTES:
                    os.unlink(name)
                    raise Unchecked(f'a nested image over {MAX_SPOOL_BYTES >> 30} GiB')
                out.write(data)
        return name

    # ---- signatures ----

    def signatures_in_stream(self, where, stream, own_zip=False):
        """Search a stream to its end, across chunk borders; only a stream of SIGNATURE_MIN_BYTES is reported. A
        zip's end record at its end is a zip no reader opens, unless the stream is that zip's own bytes."""
        keep = max(len(s) for s in SIGNATURES) - 1
        seen, tail, end, total = set(), b'', b'', 0
        while data := stream.read(CHUNK):
            total += len(data)
            window = tail + data
            seen.update(s for s in SIGNATURES if s in window)
            tail = window[-keep:]
            end = (end + data)[-ZIP_END_SPAN:]
        if zip_end_in(end) and not own_zip:
            raise Unchecked('a zip after other data, which this check reads only as a file of its own')
        if total >= SIGNATURE_MIN_BYTES:
            for signature in sorted(seen):
                self.found(where, f'holds {signature.decode()}, a {SIGNATURES[signature]} build')

    def signatures_in_region(self, where, path, offset, size, own_zip=False):
        """A container's raw bytes too: what lies before, between or after its members. own_zip: the container is
        a zip, whose own end record ends it."""
        if size >= SIGNATURE_MIN_BYTES:
            with open(path, 'rb') as raw:
                raw.seek(offset)
                self.signatures_in_stream(where, Counted(self, Bounded(raw, size)), own_zip)

    # ---- containers ----

    def tar_members(self, where, stream, depth):
        counted = Counted(self, stream, keep=True)
        with tarfile.open(fileobj=counted, mode='r|') as tar:
            for member in tar:
                self.member_name(where, member.name)
                if member.issparse():
                    self.count_bytes(self.sparse_holes(member))
                if member.isreg():
                    with tar.extractfile(member) as data:
                        self.stream_content(f'{where}!{member.name}', Head(data), depth + 1)
            end = tar.offset
        # tarfile ends quietly at a damaged header: from the end it found, all must be zero blocks
        rest = counted.since(end)
        if len(rest) + self.zeros_to_end(counted) < SECTOR or rest.strip(b'\0'):
            raise Unchecked(f'no clean end of the tar at byte {end}')

    @staticmethod
    def sparse_holes(member):
        """The bytes of a sparse member's holes: read back as zeros, they never pass through the archive's count, so
        they are charged first. tarfile takes the size from the header, unchecked against the map: a map past it
        would make the charge a credit."""
        stored = sum(length for _, length in member.sparse)
        if stored > member.size or any(offset < 0 or length < 0 or offset + length > member.size
                                       for offset, length in member.sparse):
            raise Unchecked(f"a sparse map past its member's size, {member.size} bytes")
        return member.size - stored

    def zeros_to_end(self, stream):
        n = 0
        while data := stream.read(CHUNK):
            if data.strip(b'\0'):
                raise Unchecked('data after the end of the tar')
            n += len(data)
        return n

    def decoded(self, where, kind, stream, depth):
        """A compressed stream, every frame, decoded to its end: a damaged or cut one, or data after it, fails."""
        if kind == 'zstd':
            spooled = self.spool(stream)        # the zstd program reads a file; it decodes every frame
            try:
                with open(spooled, 'rb') as source, Program(self, [self.tool('zstd'), '-dcq'], stdin=source) as out:
                    self.stream_content(where, Head(Counted(self, out)), depth + 1)
            finally:
                os.unlink(spooled)
            return
        if kind == 'gzip':
            # GzipFile reads every member and fails on data after the last that is not one; zeros are padding
            with gzip.GzipFile(fileobj=stream) as data:
                self.stream_content(where, Head(Counted(self, data)), depth + 1)
            return
        self.stream_content(where, Head(Counted(self, Decoded(stream, kind))), depth + 1)

    def zip_region(self, where, path, offset, size, depth):
        """A zip that is a part of its file (the part before another zip) is copied out: zipfile reads whole files."""
        if offset == 0 and size == os.path.getsize(path):
            self.zip_members(where, path, size, depth)
            return
        with open(path, 'rb') as raw:
            raw.seek(offset)
            spooled = self.spool(Bounded(raw, size))
        try:
            self.zip_members(where, spooled, size, depth)
        finally:
            os.unlink(spooled)

    def zip_members(self, where, path, size, depth):
        end = self.zip_end(path, size)
        with zipfile.ZipFile(path) as archive:
            self.zip_prefix(where, path, archive, depth)
            starts = self.zip_layout(where, path, archive, end, depth)
            with open(path, 'rb') as raw:
                for info in archive.infolist():
                    self.member_name(where, info.filename)
                    data = ZipData(raw, info, starts[info.header_offset])
                    if not info.is_dir():
                        self.stream_content(f'{where}!{info.filename}', Head(Counted(self, data)), depth + 1)
                    data.check()

    def zip_prefix(self, where, path, archive, depth):
        """What comes before a zip's first member (a script, a program, another zip): its directory does not name
        it, so it is read like a file of its own."""
        start = min((info.header_offset for info in archive.infolist()), default=archive.start_dir)
        if start > 0:
            self.path_content(f'{where}!(before the zip)', path, 0, start, depth + 1)

    def zip_end(self, path, size):
        """The end records, read before zipfile reads the directory into memory: the directory's size and entry
        count, bounded, and where the end records start. The last end record must end the file, its comment
        included: bytes after it belong to no record."""
        tail_from = max(0, size - ZIP_END_SPAN)
        with open(path, 'rb') as stream:
            stream.seek(tail_from)
            tail = stream.read()
        at = tail.rfind(b'PK\x05\x06')
        if at < 0 or len(tail) < at + 22:
            raise Unchecked('a zip with no end record')
        if at + 22 + int.from_bytes(tail[at + 20:at + 22], 'little') != len(tail):
            raise Unchecked('bytes after a zip\'s end record and its comment')
        entries, directory = struct.unpack('<HI', tail[at + 10:at + 16])
        records_at = tail_from + at
        locator = at - 20
        if locator >= 0 and tail[locator:locator + 4] == b'PK\x06\x07':
            zip64_at = struct.unpack('<Q', tail[locator + 8:locator + 16])[0]
            with open(path, 'rb') as stream:
                stream.seek(zip64_at)
                record = stream.read(56)
            # 44: the record with no extensible data, which could hold anything
            if record[:4] != b'PK\x06\x06' or struct.unpack('<Q', record[4:12])[0] != 44 \
                    or zip64_at + 56 != tail_from + locator:
                raise Unchecked('a zip64 end record that is not one')
            entries, directory = struct.unpack('<QQ', record[32:48])
            records_at = zip64_at
        if directory > MAX_ZIP_DIRECTORY_BYTES:
            raise Unchecked(f'a zip directory over {MAX_ZIP_DIRECTORY_BYTES >> 20} MiB')
        if self.members + entries > MAX_MEMBERS:
            raise Unchecked(f'over {MAX_MEMBERS} names listed in all')
        return ZipEnd(directory, records_at)

    def zip_layout(self, where, path, archive, end, depth):
        """Every byte of a zip after its prefix is a record's: each member's local header and data (and its
        descriptor), then the directory, then the end records. A gap belongs to no record and no reader lists
        it, so it fails, whatever its size. The comments are read as files of their own: they may hold anything.
        Extra fields are the small kinds writers add (zip_extra_fields). Returns {header offset: data start} for
        each member, so its data is read from where its own record puts it."""
        starts = {}
        with open(path, 'rb') as raw:
            at = None
            for info in sorted(archive.infolist(), key=lambda info: info.header_offset):
                span = zip_member_span(raw, info)
                if at is not None and span.start != at:
                    raise Unchecked(f'{span.start - at} bytes between two zip members' if span.start > at
                                    else 'zip members that overlap')
                at, starts[span.start] = span.after, span.data
                self.zip_comment(f'{where}!{info.filename}(comment)', info.comment, depth)
        if at is not None and at != archive.start_dir:
            raise Unchecked(f'{archive.start_dir - at} bytes between the last zip member and the directory'
                            if at < archive.start_dir else 'a zip member that runs into the directory')
        if archive.start_dir + end.directory != end.records_at:
            raise Unchecked('bytes between a zip\'s directory and its end records')
        self.zip_comment(f'{where}!(zip comment)', archive.comment, depth)
        return starts

    def zip_comment(self, where, data, depth):
        """A member's or the zip's comment, read like a file of its own."""
        if data:
            self.stream_content(where, Head(Counted(self, io.BytesIO(data))), depth + 1)

    SQUASHFS_ENTRY = re.compile(r'^(\S)\S{9} \S+\s+(?:\d+|\d+,\s*\d+) \d{4}-\d\d-\d\d \d\d:\d\d (.*)$')

    def squashfs_members(self, where, path, depth):
        """Every entry of a squashfs (a RAUC bundle, or a root) from its long listing, and every regular file read
        (unsquashfs -cat)."""
        with open(path, 'rb') as stream:
            superblock = stream.read(96)
        inodes, major = struct.unpack('<I', superblock[4:8])[0], struct.unpack('<H', superblock[28:30])[0]
        if major != 4:
            raise Unchecked(f'squashfs version {major}')
        if self.members + inodes > MAX_MEMBERS:
            raise Unchecked(f'over {MAX_MEMBERS} names listed in all')
        unsquashfs = self.tool('unsquashfs')
        files = []
        with Program(self, [unsquashfs, '-no-progress', '-lls', '-d', '', path]) as listing:
            for line in listing.lines():
                match = self.SQUASHFS_ENTRY.match(line)
                if not match:
                    raise Unchecked(f'unsquashfs listed {line[:80]!r}')
                kind, member = match[1], match[2].lstrip('/')
                if kind == 'l':
                    member = member.split(' -> ', 1)[0]
                if member:
                    self.member_name(where, member)
                    if kind == '-':
                        files.append(member)
        for member in files:
            with Program(self, [unsquashfs, '-no-progress', '-cat', path, member]) as data:
                self.stream_content(f'{where}!{member}', Head(Counted(self, data)), depth + 1)

    def partitions(self, where, path, size, depth):
        """A card: each partition's file system, and nothing but zeros outside them past the first MiB (the table,
        the boot loader's environment)."""
        with open(path, 'rb') as stream:
            table = stream.read(SECTOR)
        spans = []
        for number in range(1, 5):
            entry = table[446 + 16 * (number - 1):462 + 16 * (number - 1)]
            kind, start, sectors = entry[4], *struct.unpack('<II', entry[8:16])
            if kind == 0:
                continue
            if kind in (0x05, 0x0F, 0x85):
                raise Unchecked(f'partition {number} is an extended partition, which this check does not read')
            if kind == 0xEE:
                raise Unchecked('a GPT card, which this check does not read')
            first, length = start * SECTOR, sectors * SECTOR
            if first + length > size:
                raise Unchecked(f'partition {number} ends past the image')
            spans.append((first, length))
            self.partition(f'{where}!p{number}', path, first, length, depth + 1)
        self.zeros_outside(where, path, size, spans)

    def partition(self, where, path, offset, size, depth):
        with open(path, 'rb') as stream:
            stream.seek(offset)
            head = stream.read(min(size, HEAD_BYTES))
        kind = kind_of(head, self.count_bytes)
        if kind in ('fat', 'ext'):
            self.container(where, kind, depth, path=path, offset=offset, size=size)
        elif kind is None and not head.strip(b'\0') and not self.has_data(path, offset, size):
            return                              # never formatted: nothing in it
        else:
            raise Unchecked(f'a partition holding {kind or "data"} that is no FAT or ext file system')

    def has_data(self, path, offset, size):
        with open(path, 'rb') as raw:
            raw.seek(offset)
            stream = Counted(self, Bounded(raw, size))
            while data := stream.read(CHUNK):
                if data.strip(b'\0'):
                    return True
        return False

    def zeros_outside(self, where, path, size, spans):
        edges = sorted((first, first + length) for first, length in spans)
        at = 1 << 20
        for first, end in edges + [(size, size)]:
            if first > at and self.has_data(path, at, first - at):
                raise Unchecked(f'data outside the partitions, between bytes {at} and {first}')
            at = max(at, end)

    def fat_files(self, where, path, offset, depth):
        """A FAT file system: every name (mdir), every file (mcopy to stdout). -a lists hidden and system
        entries too: without it mdir leaves them out, and nothing would read them."""
        image = f'{path}@@{offset}'
        # no user's or host's mtools configuration, and no geometry complaint about an image file
        env = dict(os.environ, MTOOLS_SKIP_CHECK='1', MTOOLSRC='/dev/null')
        files = []
        with Program(self, [self.tool('mdir'), '-/', '-b', '-a', '-i', image, '::'], env=env) as listing:
            # each name counts as it arrives: a listing past the bound is stopped, never held whole
            for name in listing.lines():
                if not name.strip():
                    continue
                if not name.startswith('::/'):
                    raise Unchecked(f'mdir listed {name[:80]!r}')
                self.member_name(where, name[3:])
                if not name.endswith('/'):
                    files.append(name)
        for name in files:
            with Program(self, [self.tool('mcopy'), '-n', '-i', image, name, '-'], env=env) as data:
                self.stream_content(f'{where}!{name[3:]}', Head(Counted(self, data)), depth + 1)

    EXT_ENTRY = re.compile(r'^/(\d+)/([0-7]{6})/\d+/\d+/(.*)/(\d*)/$')
    DEBUGFS_BANNER = (r'^debugfs \d',)

    def ext_files(self, where, path, offset, depth):
        """An ext2/3/4 file system: every directory listed by inode (debugfs ls -p), every regular file read
        (debugfs cat), its length compared with the listing's: debugfs exits 0 on most errors."""
        debugfs, image = self.tool('debugfs'), f'{path}?offset={offset}'
        folders = [(2, '')]
        while folders:
            inode, folder = folders.pop()
            files = []
            with Program(self, [debugfs, '-R', f'ls -p <{inode}>', image], allowed=self.DEBUGFS_BANNER) as out:
                # each name counts as it arrives: a folder listed past the bound is stopped, never held whole
                for line in out.lines():
                    if line:
                        self.ext_entry(where, folder, line, folders, files)
            for member, number, length in files:
                self.ext_file(f'{where}!{member}', debugfs, image, number, length, depth)

    def ext_entry(self, where, folder, line, folders, files):
        """One line of a folder's listing: its name counted and looked at, a folder or a file queued."""
        match = self.EXT_ENTRY.match(line)
        if not match:
            raise Unchecked(f'debugfs listed {line[:80]!r}')
        number, mode, name, length = int(match[1]), int(match[2], 8), match[3], match[4]
        if name in ('.', '..'):
            return
        member = f'{folder}/{name}' if folder else name
        self.member_name(where, member)
        if stat.S_ISDIR(mode):
            folders.append((number, member))
        elif stat.S_ISREG(mode):
            files.append((member, number, int(length or 0)))

    def ext_file(self, where, debugfs, image, inode, length, depth):
        with Program(self, [debugfs, '-R', f'cat <{inode}>', image], allowed=self.DEBUGFS_BANNER) as data:
            sized = Sized(Counted(self, data), length)
            self.stream_content(where, Head(sized), depth + 1)
            sized.check()

    # ---- trees ----

    def tree(self, top, folder=''):
        """Every entry under top, links not followed; a folder that cannot be listed is a finding."""
        path = os.path.join(top, folder)
        try:
            entries = sorted(os.scandir(path), key=lambda e: e.name)
        except OSError as e:
            self.not_checked(folder or '.', e.strerror or str(e))
            return
        for entry in entries:
            where = os.path.join(folder, entry.name)
            self.member_name('', where)
            try:
                mode = entry.stat(follow_symlinks=False)
            except OSError as e:
                self.not_checked(where, e.strerror or str(e))
                continue
            if stat.S_ISDIR(mode.st_mode):
                self.tree(top, where)
            elif stat.S_ISREG(mode.st_mode):
                self.final(entry.path, where)


class Bounded:
    """At most size bytes of a stream."""

    def __init__(self, raw, size):
        self.raw, self.left = raw, size

    def read(self, size=CHUNK):
        data = self.raw.read(min(self.left, CHUNK if size is None or size < 0 else size))
        self.left -= len(data)
        return data


class Sized:
    """A stream that must hold exactly length bytes."""

    def __init__(self, stream, length):
        self.stream, self.length, self.seen = stream, length, 0

    def read(self, size=CHUNK):
        data = self.stream.read(size)
        self.seen += len(data)
        return data

    def check(self):
        while self.read(CHUNK):
            pass
        if self.seen != self.length:
            raise Unchecked(f'{self.seen} bytes read of {self.length}')


class Inflate:
    """zlib's raw deflate decoder, with bz2's: needs_input, eof, unused_data."""

    def __init__(self):
        self.decoder = zlib.decompressobj(-15)

    def decompress(self, data, size):
        return self.decoder.decompress(self.decoder.unconsumed_tail + data, size)

    @property
    def needs_input(self):
        return not self.decoder.unconsumed_tail

    @property
    def eof(self):
        return self.decoder.eof

    @property
    def unused_data(self):
        return self.decoder.unused_data


class ZipData:
    """A zip member's data, decoded from the span its directory gives it, not up to where a reader stops: its
    stream must end at the span's last byte, give the member's size and match its CRC. Readers stop at a deflate
    stream's end or at a stored member's size, so bytes past it are read by none: only a method whose stream
    marks its own end can be held to this. check() reads what is left and says what is wrong."""

    DECODERS = {zipfile.ZIP_DEFLATED: Inflate, zipfile.ZIP_BZIP2: bz2.BZ2Decompressor}

    def __init__(self, raw, info, start):
        self.info, self.size, self.crc = info, 0, 0
        if info.flag_bits & 0x01:
            raise Unchecked(f'zip member {info.filename!r} is encrypted')
        if info.is_dir() and info.file_size:
            raise Unchecked(f'zip member {info.filename!r}: a folder entry that holds data')
        if info.compress_type == zipfile.ZIP_STORED:
            if info.compress_size != info.file_size:
                raise Unchecked(f'zip member {info.filename!r}: a stored member whose data is '
                                f'{info.compress_size} bytes, its size {info.file_size}')
            self.decoder = None
        elif info.compress_type in self.DECODERS:
            self.decoder = self.DECODERS[info.compress_type]()
        else:
            raise Unchecked(f'zip member {info.filename!r}: zip method {info.compress_type}, whose stream end '
                            'this check cannot hold to its data')
        raw.seek(start)
        self.source = Bounded(raw, info.compress_size)

    def read(self, size=CHUNK):
        size = CHUNK if size is None or size < 0 else size
        data = self.source.read(size) if self.decoder is None else self.decoded(size)
        self.size += len(data)
        self.crc = zlib.crc32(data, self.crc)
        return data

    def decoded(self, size):
        """At most size bytes out: a small member may decode to gigabytes."""
        data = b''
        while not data and not self.decoder.eof:
            more = b''
            if self.decoder.needs_input:
                more = self.source.read(CHUNK)
                if not more:
                    # zlib may have taken every byte and still hold output: what it gives now is the last; with
                    # none and no end, the data ends before the stream, and check() says so
                    return self.decoder.decompress(b'', size)
            data = self.decoder.decompress(more, size)
        return data

    def check(self):
        while self.read(CHUNK):
            pass
        name = self.info.filename
        if self.decoder is not None:
            if not self.decoder.eof:
                raise Unchecked(f'zip member {name!r}: its stream does not end in its data')
            if self.decoder.unused_data or self.source.left:
                raise Unchecked(f'zip member {name!r}: bytes in its data after its stream')
        if self.size != self.info.file_size:
            raise Unchecked(f'zip member {name!r}: {self.size} bytes decoded, its size {self.info.file_size}')
        if self.crc != self.info.CRC:
            raise Unchecked(f'zip member {name!r}: its data is not the CRC its directory gives')


# ---- the other modes ----------------------------------------------------------------------------

def config_findings(defconfig):
    """Yield (path:line option, word) for every package option set in defconfig that names a forbidden package."""
    with open(defconfig, encoding='utf-8') as lines:
        for number, line in enumerate(lines, 1):
            match = PACKAGE_OPTION.match(line.strip())
            if not match or match.group(2) in ('n', ''):
                continue
            word = forbidden_in(match.group(1))
            if word:
                yield f'{defconfig}:{number} {match.group(1)}', f'names {word}'


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        while data := stream.read(CHUNK):
            digest.update(data)
    return digest.hexdigest()


# What a release publishes, and the receipt it publishes, are public_receipt's: PUBLICATION, publication().
PUBLICATION, publication = public_receipt.PUBLICATION, public_receipt.publication


def checksum_line(digest, name):
    """The one line of an asset's .sha256, as sha256sum writes it, so that sha256sum -c checks the download."""
    return f'{digest}  {name}\n'


def upload_digests(version, assets, published_receipt):
    """{name: sha256} of every file the upload must hold: each asset as the receipt checked it, its .sha256, and
    the published receipt."""
    digests = {f'receipt-{version}.json': hashlib.sha256(published_receipt).hexdigest()}
    for name, digest in assets.items():
        digests[name] = digest
        digests[f'{name}.sha256'] = hashlib.sha256(checksum_line(digest, name).encode()).hexdigest()
    return digests


def shipped_findings(receipt, folder):
    """The upload folder must be the publication set, whole and alone, beside the receipt derived from the build
    receipt: a missing, extra, renamed or changed file is a finding, and so is an asset the receipt never checked
    or a receipt that cannot be published."""
    for path in (receipt, folder):
        if os.path.islink(path):
            yield f'{path}: a symbolic link: the upload and its receipt are read where they are, not through one'
            return
    with open(receipt, 'rb') as stream:
        raw = stream.read()
    try:
        content = json.loads(raw)
        published = public_receipt.derive(content)
        version, assets = public_receipt.assets(content)
    except (ValueError, public_receipt.Malformed) as error:
        yield f'{receipt}: {error}'
        return
    wanted = upload_digests(version, assets, published)
    present = {entry.name: entry for entry in os.scandir(folder)}
    for name in sorted(present.keys() - wanted.keys()):
        yield f'{name}: not in the publication set of {version}'
    for name, digest in sorted(wanted.items()):
        entry = present.get(name)
        if entry is None:
            yield f'{name}: missing: the publication set of {version} holds it'
        elif not entry.is_file(follow_symlinks=False):
            yield f'{name}: not a regular file'
        elif sha256(entry.path) != digest:
            yield f'{name}: not the bytes the receipt checked'


def summary(scan):
    opened = ', '.join(f'{n} {kind}' for kind, n in sorted(scan.opened.items())) or 'no container'
    return f'read {opened}, {scan.members} names, {scan.read_bytes >> 20} MiB'


def report(findings, unchecked, what):
    """Print the findings and a summary line; return the exit status."""
    for finding in findings:
        print(finding)
    verdict = 'OK' if not findings else 'FAIL'
    print(f'image files: {verdict} ({what}, {len(findings) - unchecked} findings, {unchecked} not checked; '
          f'forbidden: {", ".join(FORBIDDEN)})')
    return 0 if not findings else 1


def final_mode(args):
    tools = None
    if args[:1] == ['--tools']:
        tools, args = args[1], args[2:]
    if not args or not all(os.path.isfile(a) for a in args):
        return None
    scan = Scan(tools=tools)
    try:
        for path in args:
            scan.path_name(os.path.basename(path))
            scan.final(path, path)
        return report(scan.findings, scan.unchecked, f'{len(args)} files as shipped, {summary(scan)}')
    finally:
        scan.close()


def main(argv):
    """Run the mode argv names; return the exit status."""
    mode, args = (argv[0], argv[1:]) if argv else ('', [])
    status = None
    if mode == 'final':
        status = final_mode(args)
    elif mode == 'tree' and len(args) == 1 and os.path.isdir(args[0]):
        scan = Scan()
        try:
            scan.tree(args[0])
            status = report(scan.findings, scan.unchecked, f'tree {args[0]}, {summary(scan)}')
        finally:
            scan.close()
    elif mode == 'config' and args:
        findings = [f'{where}: {why}' for defconfig in args for where, why in config_findings(defconfig)]
        status = report(findings, 0, f'{len(args)} configurations')
    elif mode == 'shipped' and len(args) == 2 and os.path.isfile(args[0]) and os.path.isdir(args[1]):
        status = report(list(shipped_findings(args[0], args[1])), 0, f'{len(os.listdir(args[1]))} files to ship')
    if status is None:
        print(USAGE, file=sys.stderr)
        return 2
    return status


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
