#!/usr/bin/env python3
"""What a release root file system may hold, by package: the control behind the image guard.

check_image_files.py reads what ships, byte by byte, and catches the dashboard stack by its names and builds. This
reads the build that made it, from Buildroot's own records, and catches any package or file that should not ship:

- no package that tools/release-packages.txt forbids is selected in BR_OUT/.config, or owns a file;
- every file and link of BR_OUT/images/rootfs.tar.gz (what the bundle and both cards take) is a package's
  (BR_OUT/build/packages-file-list.txt), an overlay's (BR2_ROOTFS_OVERLAY), one a "made" line names exactly, or a
  kernel module the "modules" line's staged kernel holds;
- no file of it holds the bytes of a tracked file of a "host" folder: the USB host's side, never the board's.

A path is compared as written, spaces included: "etc/hostname " is not etc/hostname. Folders, device nodes and
fifos hold no bytes and are not checked. Usage: release_packages.py BR_OUT, or through
release_guard.py packages BR_OUT. Exit status: 0 when the image passes, 1 when it does not, 2 on a usage error.
"""
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
import collections
import hashlib
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / 'tools/release-packages.txt'
# The one variable an overlay path of the BSP's defconfigs holds: Buildroot sets it to br2-external.
EXTERNAL = '$(BR2_EXTERNAL_KL_AM62X_PATH)'
SHOWN = 10                              # problems listed in full; the rest are counted

Policy = collections.namedtuple('Policy', 'forbidden made host modules')
# a made line names one path: a pattern would give every file below a folder to a hook that writes a few
PATTERN = re.compile(r'[*?\[]')
# what install-kernel-modules.sh removes from each release it copies: links into the build computer's kernel tree
NOT_COPIED = {'build', 'source'}


class Refused(Exception):
    pass


def read_policy(path=POLICY):
    """The forbidden packages, the made paths, the host folders and the staged kernels of the list; a line of
    another shape is refused."""
    forbidden, made, host, modules = set(), set(), [], []
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        words = line.split()
        if not words or words[0].startswith('#'):
            continue
        relative = len(words) >= 3 and not words[1].startswith('/')
        if words[0] == 'forbid' and len(words) == 2:
            forbidden.add(words[1])
        elif words[0] == 'made' and relative and not PATTERN.search(words[1]):
            made.add(words[1])
        elif words[0] == 'modules' and relative:
            modules.append(words[1])
        elif words[0] == 'host' and len(words) == 2:
            host.append(words[1])
        else:
            raise Refused(f'{path}:{number}: not a forbid, made, modules or host line: {line.strip()}')
    return Policy(forbidden, made, host, modules)


def option(package):
    """The Buildroot option that selects a package: BR2_PACKAGE_ and its name, upper case, - and . as _."""
    return 'BR2_PACKAGE_' + re.sub(r'[-.+]', '_', package.upper())


def config_values(dot_config):
    """{option: value} of a .config's set lines; strings keep their quotes off."""
    values = {}
    for line in Path(dot_config).read_text().splitlines():
        if line.startswith('BR2_') and '=' in line:
            key, value = line.split('=', 1)
            values[key] = value[1:-1] if value.startswith('"') and value.endswith('"') else value
    return values


def selected_forbidden(values, forbidden):
    """The forbidden packages the configuration selects."""
    return sorted(name for name in forbidden if values.get(option(name), 'n') not in ('n', ''))


def owners(file_list):
    """{path: {package}} of packages-file-list.txt, paths from the root without ./ (a file may have two owners)."""
    owned = collections.defaultdict(set)
    # one record a line: splitlines() would also cut a name at a form feed or a vertical tab
    for line in Path(file_list).read_text().split('\n'):
        package, sep, path = line.partition(',')
        if sep:
            owned[normal(path)].add(package)
    return owned


def normal(path):
    """A path from the root of the image, as the tar and the file list write it: no ./ and no leading /. Nothing
    else is taken off: a trailing space makes another name, which must be accounted for on its own."""
    while path.startswith('./'):
        path = path[2:]
    return path.lstrip('/')


def overlay_folders(values, external=ROOT / 'br2-external'):
    """The folders BR2_ROOTFS_OVERLAY names, its one variable expanded; any other variable is refused."""
    folders = []
    for word in shlex.split(values.get('BR2_ROOTFS_OVERLAY', '')):
        word = word.replace(EXTERNAL, str(external))
        if '$' in word:
            raise Refused(f'BR2_ROOTFS_OVERLAY names {word}, with a variable this check cannot expand')
        folders.append(Path(word))
    return folders


def overlay_files(folders):
    """Every file and link of the overlays, as a path from the root of the image."""
    files = set()
    for folder in folders:
        if not folder.is_dir():
            raise Refused(f'the overlay {folder} is not a folder')
        files |= tree_files(folder)
    return files


def host_digests(folders, root=ROOT):
    """{size: {sha256: tracked path}} of every non-empty file git tracks under the host folders."""
    listed = subprocess.run(['git', '-C', str(root), 'ls-files', '-z', '--', *folders], capture_output=True,
                            check=True).stdout.decode().split('\0')
    digests = collections.defaultdict(dict)
    for name in filter(None, listed):
        path = root / name
        if path.is_file() and not path.is_symlink() and path.stat().st_size:
            digests[path.stat().st_size][hashlib.sha256(path.read_bytes()).hexdigest()] = name
    return digests


def member_digest(tar, member):
    digest = hashlib.sha256()
    with tar.extractfile(member) as data:
        while block := data.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def tree_files(folder):
    """Every file and link below a folder, as a path from it; a link to a folder is not followed."""
    files = set()
    for top, dirs, names in os.walk(folder):
        for name in names + [d for d in dirs if os.path.islink(os.path.join(top, d))]:
            files.add(os.path.relpath(os.path.join(top, name), folder).replace(os.sep, '/'))
    return files


def module_files(values, stages, root=ROOT):
    """The files and links install-kernel-modules.sh writes: each kernel release the stage holds in lib/modules,
    without its build and source links, under lib/modules of the image, which merged usr makes usr/lib/modules."""
    prefix = 'usr/lib/modules' if values.get('BR2_ROOTFS_MERGED_USR') == 'y' else 'lib/modules'
    files = set()
    for stage in stages:
        staged = root / stage / 'lib/modules'
        # the installer copies every folder there, once one of them has a modules.order
        releases = sorted(p for p in staged.iterdir() if p.is_dir()) if staged.is_dir() else []
        if not any((p / 'modules.order').is_file() for p in releases):
            raise Refused(f'no staged kernel modules in {stage}/lib/modules: make kernel first')
        for release in releases:
            files |= {f'{prefix}/{release.name}/{name}' for name in tree_files(release)
                      if name.split('/', 1)[0] not in NOT_COPIED}
    return files


def rootfs_problems(rootfs, owned, known, policy, host):
    """What is wrong with each file and link of the root file system tar."""
    problems = []
    with tarfile.open(rootfs) as tar:
        for member in tar:
            if not (member.isfile() or member.issym() or member.islnk()):
                continue
            path = normal(member.name)
            packages = owned.get(path, set())
            if packages & policy.forbidden:
                problems.append(f'/{path}: a file of {", ".join(sorted(packages & policy.forbidden))}, '
                                'which a release does not select')
            elif not packages and path not in known and path not in policy.made:
                problems.append(f'/{path}: no package lists it, no overlay holds it, no made line names it')
            if member.isfile() and member.size in host:
                tracked = host[member.size].get(member_digest(tar, member))
                if tracked:
                    problems.append(f'/{path}: the bytes of {tracked}, a file of the USB host\'s kit')
    return problems


def check(br_out, policy_path=POLICY, root=ROOT):
    """Refused, naming what is wrong, unless the release's root file system holds only what may ship."""
    out = Path(br_out)
    policy = read_policy(policy_path)
    values = config_values(out / '.config')
    problems = [f'{option(name)} is set: {name} never ships in a release'
                for name in selected_forbidden(values, policy.forbidden)]
    owned = owners(out / 'build/packages-file-list.txt')
    overlay = overlay_files(overlay_folders(values, root / 'br2-external'))
    modules = module_files(values, policy.modules, root)
    problems += rootfs_problems(out / 'images/rootfs.tar.gz', owned, overlay | modules, policy,
                                host_digests(policy.host, root))
    if problems:
        more = f' and {len(problems) - SHOWN} more' if len(problems) > SHOWN else ''
        raise Refused(f'the root file system holds what a release may not ({Path(policy_path).name}): '
                      + '; '.join(problems[:SHOWN]) + more)
    print(f'release packages: OK ({len(owned)} listed files, {len(overlay)} overlay files, {len(modules)} module '
          f'files, {len(policy.made)} made paths, {len(policy.forbidden)} forbidden packages)')


def main(argv):
    if len(argv) != 2 or not os.path.isdir(argv[1]):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        check(argv[1])
    except (Refused, OSError, tarfile.TarError, subprocess.CalledProcessError) as e:
        print(f'make release: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
