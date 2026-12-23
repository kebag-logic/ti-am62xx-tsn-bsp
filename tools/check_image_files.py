#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Keep the dashboard stack off the board: no Grafana, Prometheus or nginx in an image, a bundle or a release asset.

The board's telemetry exporter is served to Prometheus and Grafana on the USB host, never on the board. Grafana is
AGPL-3.0: shipped in an image, a RAUC bundle or a release asset it would oblige us to deliver its source. The build
runs this check at each stage that can add a file (docs/integrator/image-build.md).

What is looked at, in a tree, an archive or a release folder:
- every name, in any case: a file, folder or link named after one of the forbidden programs;
- every archive by its content, not its name (tar, plain or gzip, bzip2, xz or zstd; zip), and the archives inside
  it, four deep at most: the names of their members, and what those members hold in turn;
- every regular file of 256 kB or more for the strings each program's build carries (its Go module path, nginx's
  version banner): a renamed binary still holds them;
- in a release folder, each RAUC bundle's file list and the archives it carries (unsquashfs).

A finding is printed as "path: <why>"; the last line is a summary. What could not be read in full (a folder or a file
that is not readable, a damaged archive, a bound reached) is a finding too: an incomplete check never passes.
Exit status: 0 with no finding, 1 with one, 2 on a usage error.
"""

import io
import mmap
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile

USAGE = """usage:
  check_image_files.py tree TARGET_DIR                  an image's tree: Buildroot's target, a slot before packing
  check_image_files.py archive FILE...                  archives: a slot's rootfs.tar.gz
  check_image_files.py assets DIR [--unsquashfs BIN]    every file of a release's images folder, bundles opened
  check_image_files.py config DEFCONFIG...              every BR2_PACKAGE_ option set in each defconfig or .config"""

FORBIDDEN = ('grafana', 'prometheus', 'nginx')
# What each program's build holds whatever its file is named: Go embeds its module path in every binary, nginx prints
# its version banner. A legitimate mention of Prometheus (the exporter's own text) holds neither.
SIGNATURES = {b'github.com/grafana/grafana': 'grafana', b'github.com/prometheus/prometheus': 'prometheus',
              b'nginx version: nginx/': 'nginx'}
SIGNATURE_MIN_BYTES = 256 * 1024        # the smallest of these programs is several MB
MAX_DEPTH = 4                           # archives inside archives
MAX_MEMBERS = 1_000_000                 # members of all archives together
MAX_EXPANDED_BYTES = 16 << 30           # bytes read out of archives in all
MAX_NESTED_BYTES = 512 << 20            # an archive inside an archive is read into memory up to this size
CHUNK = 1 << 20
PACKAGE_OPTION = re.compile(r'^(BR2_PACKAGE_\w+)=(.*)$')


class Unchecked(Exception):
    """Something could not be read in full: the check must not pass."""


def forbidden_in(name):
    """Return the first forbidden name that name holds, in any case, or None."""
    lower = name.lower()
    for word in FORBIDDEN:
        if word in lower:
            return word
    return None


def archive_kind(head):
    """What the first 512 bytes of a file say it is: 'tar', 'tar-compressed', 'zstd', 'zip', 'squashfs' or None."""
    if len(head) >= 262 and head[257:262] == b'ustar':
        return 'tar'
    if head[:2] == b'\x1f\x8b' or head[:6] == b'\xfd7zXZ\x00' or (head[:3] == b'BZh' and head[3:4].isdigit()):
        return 'tar-compressed'         # if it holds a tar: a compressed file alone is an ordinary file
    if head[:4] == b'\x28\xb5\x2f\xfd':
        return 'zstd'
    if head[:4] in (b'PK\x03\x04', b'PK\x05\x06'):
        return 'zip'
    if head[:4] == b'hsqs':
        return 'squashfs'
    return None


class Scan:
    """The findings of one run, and the bounds it has used so far."""

    def __init__(self, unsquashfs=None):
        self.findings = []
        self.reported = set()           # archive paths already reported: one finding for a folder and its files
        self.unchecked = 0
        self.members = 0
        self.expanded = 0
        self.unsquashfs = unsquashfs

    def found(self, where, why):
        self.findings.append(f'{where}: {why}')

    def not_checked(self, where, why):
        self.findings.append(f'{where}: not checked: {why}')
        self.unchecked += 1

    def name(self, where, name):
        word = forbidden_in(name)
        if word:
            self.found(where, f'names {word}')

    def path_name(self, path):
        """A path given whole (a release asset's): reported at its first part that names a program."""
        self.member_name('', path)

    def member_name(self, archive, path):
        """A member's whole path: an archive may list a file without its folders. Reported at the first part that
        names a program, once."""
        parts = path.strip('/').split('/')
        for i, part in enumerate(parts):
            word = forbidden_in(part)
            if word:
                where = (f'{archive}!' if archive else '') + '/'.join(parts[:i + 1])
                if where not in self.reported:
                    self.reported.add(where)
                    self.found(where, f'names {word}')
                return

    # ---- content ----------------------------------------------------------------------

    def signatures_in(self, where, data):
        for signature, word in SIGNATURES.items():
            if data.find(signature) >= 0:
                self.found(where, f'holds {signature.decode()}, a {word} build')

    def signatures_in_stream(self, where, stream, first):
        """Search a stream for the signatures, chunk by chunk, across chunk borders; first is what was read."""
        keep = max(len(s) for s in SIGNATURES) - 1
        seen, tail, data = set(), b'', first
        while data:
            window = tail + data
            for signature, word in SIGNATURES.items():
                if signature not in seen and window.find(signature) >= 0:
                    seen.add(signature)
                    self.found(where, f'holds {signature.decode()}, a {word} build')
            tail = window[-keep:]
            data = stream.read(CHUNK)

    def count_bytes(self, n):
        self.expanded += n
        if self.expanded > MAX_EXPANDED_BYTES:
            raise Unchecked(f'over {MAX_EXPANDED_BYTES >> 30} GiB read out of archives')

    def count_member(self):
        self.members += 1
        if self.members > MAX_MEMBERS:
            raise Unchecked(f'over {MAX_MEMBERS} archive members')

    # ---- archives ---------------------------------------------------------------------

    def archive(self, where, opener, kind, depth, path=None):
        """Check an archive's members; opener() gives a fresh binary stream of it, path its file if it has one."""
        if depth > MAX_DEPTH:
            self.not_checked(where, f'archives nested deeper than {MAX_DEPTH}')
            return
        try:
            if kind == 'zip':
                self.zip_members(where, opener, depth)
            elif kind == 'zstd':
                self.zstd_tar(where, opener, depth)
            elif kind == 'squashfs':
                self.squashfs(where, path, depth)
            else:
                self.tar_members(where, opener, kind, depth)
        except Unchecked as e:
            self.not_checked(where, str(e))
        except (tarfile.TarError, zipfile.BadZipFile, EOFError, OSError, ValueError) as e:
            self.not_checked(where, f'damaged archive ({e})')

    def tar_members(self, where, opener, kind, depth, stream=None):
        source = stream if stream is not None else opener()
        try:
            try:
                tar = tarfile.open(fileobj=source, mode='r|*')
            except tarfile.ReadError:
                if kind == 'tar-compressed':
                    return              # a compressed file, not a tar: an ordinary file
                raise
            with tar:
                for member in tar:
                    self.member(where, member.name, member.isreg(), member.size,
                                lambda m=member: tar.extractfile(m), depth)
        finally:
            if stream is None:
                source.close()

    def zip_members(self, where, opener, depth):
        with opener() as raw, zipfile.ZipFile(raw) as archive:
            for info in archive.infolist():
                self.member(where, info.filename, not info.is_dir(), info.file_size,
                            lambda i=info: archive.open(i), depth)

    def zstd_tar(self, where, opener, depth):
        """A zstd file: a tar inside is checked through the zstd program; without it, the file is not checked."""
        zstd = shutil.which('zstd')
        if zstd is None:
            raise Unchecked('zstd data and no zstd program to read it')
        with opener() as raw:
            run = subprocess.Popen([zstd, '-dcq'], stdin=raw, stdout=subprocess.PIPE)
            try:
                head = run.stdout.peek(512)[:512]
                if archive_kind(head) == 'tar':
                    self.tar_members(where, None, 'tar', depth, stream=run.stdout)
            finally:
                run.stdout.close()
                run.wait()

    def squashfs(self, where, path, depth):
        """A squashfs file (a RAUC bundle): its names, and the archives it carries."""
        if self.unsquashfs is None or path is None:
            raise Unchecked('squashfs and no unsquashfs given to read it')
        listing = subprocess.run([self.unsquashfs, '-lc', '-d', '', path], capture_output=True, text=True)
        if listing.returncode != 0:
            raise Unchecked(f'unsquashfs -lc: {listing.stderr.strip()}')
        for line in listing.stdout.splitlines():
            member = line.lstrip('/')
            if not member:
                continue
            self.count_member()
            self.member_name(where, member)
            run = subprocess.Popen([self.unsquashfs, '-cat', path, member], stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL)
            try:
                head = run.stdout.peek(512)[:512]
                kind = archive_kind(head)
                if kind in ('tar', 'tar-compressed'):
                    self.tar_members(f'{where}!{member}', None, kind, depth + 1, stream=run.stdout)
                elif kind is not None:
                    self.not_checked(f'{where}!{member}', f'a {kind} inside a bundle')
            finally:
                run.stdout.close()
                run.wait()

    def member(self, archive, name, regular, size, open_member, depth):
        """One archive member: its path, then its content if it is a file. Its size counts whole against the
        bound, read or not, so an archive cannot hide a bomb in what is skipped."""
        self.count_member()
        self.member_name(archive, name)
        if not regular:
            return
        self.count_bytes(size)
        where = f'{archive}!{name}'
        with open_member() as stream:
            head = stream.read(512)
            kind = archive_kind(head)
            if kind is not None and kind != 'squashfs':
                if size > MAX_NESTED_BYTES:
                    raise Unchecked(f'{name}: an archive over {MAX_NESTED_BYTES >> 20} MiB inside an archive')
                data = head + stream.read()
                self.archive(where, lambda: io.BytesIO(data), kind, depth + 1)
            elif size >= SIGNATURE_MIN_BYTES:
                self.signatures_in_stream(where, stream, head)

    # ---- trees ------------------------------------------------------------------------

    def file(self, path, where, size):
        """A regular file of a tree or a release folder: an archive, or a file whose content may name its build."""
        try:
            with open(path, 'rb') as stream:
                kind = archive_kind(stream.read(512))
        except OSError as e:
            self.not_checked(where, e.strerror or str(e))
            return
        if kind is not None:
            # an archive's members are what it holds: they are looked at, not its packed bytes
            self.archive(where, lambda: open(path, 'rb'), kind, 1, path=path)
        elif size >= SIGNATURE_MIN_BYTES:
            try:
                with open(path, 'rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
                    self.signatures_in(where, data)
            except (OSError, ValueError) as e:
                self.not_checked(where, str(e))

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
            self.name(where, entry.name)
            try:
                mode = entry.stat(follow_symlinks=False)
            except OSError as e:
                self.not_checked(where, e.strerror or str(e))
                continue
            if stat.S_ISDIR(mode.st_mode):
                self.tree(top, where)
            elif stat.S_ISREG(mode.st_mode):
                self.file(entry.path, where, mode.st_size)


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


def report(findings, unchecked, what):
    """Print the findings and a summary line; return the exit status."""
    for finding in findings:
        print(finding)
    verdict = 'OK' if not findings else 'FAIL'
    print(f'image files: {verdict} ({what}, {len(findings) - unchecked} findings, {unchecked} not checked; '
          f'forbidden: {", ".join(FORBIDDEN)})')
    return 0 if not findings else 1


def main(argv):
    """Run the mode argv names; return the exit status."""
    mode, args = (argv[0], argv[1:]) if argv else ('', [])
    if mode == 'tree' and len(args) == 1 and os.path.isdir(args[0]):
        scan = Scan()
        scan.tree(args[0])
        return report(scan.findings, scan.unchecked, f'tree {args[0]}')
    if mode == 'archive' and args and all(os.path.isfile(a) for a in args):
        scan = Scan()
        for path in args:
            scan.file(path, path, os.path.getsize(path))
        return report(scan.findings, scan.unchecked, f'{len(args)} archives')
    if mode == 'assets' and len(args) in (1, 3) and os.path.isdir(args[0]) and args[1:2] in ([], ['--unsquashfs']):
        scan = Scan(unsquashfs=args[2] if len(args) == 3 else shutil.which('unsquashfs'))
        scan.tree(args[0])
        return report(scan.findings, scan.unchecked, f'assets {args[0]}')
    if mode == 'config' and args:
        findings = [f'{where}: {why}' for defconfig in args for where, why in config_findings(defconfig)]
        return report(findings, 0, f'{len(args)} configurations')
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
