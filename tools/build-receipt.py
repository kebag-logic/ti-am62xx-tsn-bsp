#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Write the build receipt next to the images: what went into them, and with which tools.

Usage: make release LOADERS=DIR SK_LOADERS=DIR, or make receipt LOADERS="DIR..."
       tools/build-receipt.py --version V --images DIR --br-src DIR --br-host DIR [--loaders DIR...]

Writes IMAGES/receipt-V.json; docs/build/container.md#the-receipt lists what it holds.
Its host and tools are those of the shell it runs in: make release runs it in the shell
that built the images. It stops when git cannot say what the tree holds.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import check_image_files  # noqa: E402  (the dashboard guard, beside this file)
import release_guard  # noqa: E402  (make release's checks: the loader pins)
# The tools the release recipe takes from PATH: the kernel's, the slot archive's, the cards'.
HOST_TOOLS = {
    "aarch64-linux-gnu-gcc": ["--version"],
    "aarch64-linux-gnu-ld": ["--version"],
    "gcc": ["--version"],
    "make": ["--version"],
    "python3": ["--version"],
    "openssl": ["version"],
    "depmod": ["--version"],
    "tar": ["--version"],
    "gzip": ["--version"],
    "xz": ["--version"],
    "fakeroot": ["--version"],
    "mke2fs": ["-V"],
    "mcopy": ["--version"],
}
# The ones it takes from Buildroot's host folder: the bundle's, the boot folder's, the card's.
BR_HOST_TOOLS = {
    "rauc": ["--version"],
    "mksquashfs": ["-version"],
    "mkimage": ["-V"],
    "dtc": ["--version"],
    "genimage": ["--version"],
}
# Programs whose paths Buildroot's target packages record (docs/build/reproducible-build.md).
RECORDED_PROGRAMS = ("rsh", "xauth", "passwd")


def checked(*command, cwd=None):
    """What the command prints, trailing space stripped; the receipt stops when it fails."""
    cwd = cwd or ROOT
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    if done.returncode:
        sys.exit(f"build-receipt: {' '.join(command)} in {cwd}: {done.stderr.strip()}")
    return done.stdout.rstrip()


def tool_version(path, args):
    """The first line the tool prints for its version; "not found" or "exit N" instead."""
    try:
        done = subprocess.run([str(path), *args], capture_output=True, text=True, check=False)
    except OSError:
        return "not found"
    if done.returncode:
        return f"exit {done.returncode}"
    return next(iter((done.stdout + done.stderr).strip().splitlines()), "")


def tool_versions(br_host):
    host = {name: tool_version(name, args) for name, args in HOST_TOOLS.items()}
    buildroot = {name: tool_version(Path(br_host) / "bin" / name, args)
                 for name, args in BR_HOST_TOOLS.items()}
    return {"host": host, "buildroot": buildroot}


def sha256(path, length=None):
    """The sha256 of the file, or of its first length bytes."""
    digest = hashlib.sha256()
    left = os.path.getsize(path) if length is None else length
    with open(path, "rb") as stream:
        while left:
            block = stream.read(min(left, 1 << 20))
            if not block:
                sys.exit(f"build-receipt: {path} is shorter than {length} bytes")
            digest.update(block)
            left -= len(block)
    return digest.hexdigest()


def raucb_payload_sha256(path):
    """The sha256 of a bundle without its signature, which carries the signing time.

    A RAUC bundle is the payload, the CMS signature, then the signature's size
    as a big-endian 64-bit number."""
    size = os.path.getsize(path)
    with open(path, "rb") as stream:
        stream.seek(size - 8)
        signature = struct.unpack(">Q", stream.read(8))[0]
    return sha256(path, size - 8 - signature)


def unreadable(error):
    sys.exit(f"build-receipt: {error.filename}: {error.strerror}: the folder must be read in full")


def images(folder, version):
    """{relative path: sha256} of this version's outputs under folder, work folders aside."""
    folder = Path(folder)
    refuse_link(folder, folder)
    found = {}
    for top, folders, files in os.walk(folder, onerror=unreadable):
        relative_top = Path(top).relative_to(folder)
        # every link, before any is set aside: a work folder's link may point at the cards, the receipt's at any
        # file, which writing the receipt would overwrite
        for name in folders + files:
            refuse_link(Path(top) / name, relative_top / name)
        # work folders, and the upload that tools/publication.py stages from this receipt
        folders[:] = sorted(f for f in folders if not f.startswith(("work-", "upload-")))
        for name in sorted(files):
            path, relative = Path(top) / name, relative_top / name
            if version in str(relative) and not name.startswith("receipt-") and path.is_file():
                found[str(relative)] = sha256(path)
    return dict(sorted(found.items()))


def refuse_link(path, relative):
    """A link stops the receipt: it would record, under the link's name, bytes that were checked, or not, under
    another, or leave a folder's files out."""
    if path.is_symlink():
        sys.exit(f"build-receipt: {relative} is a symbolic link: the receipt names the files that ship, "
                 "not links to them; replace it with what it points to")


def loader_names(folders):
    """{name: folder}: each name is the shortest tail of the folder's path no other shares."""
    paths = sorted({Path(folder).resolve() for folder in folders})
    depth = 1
    while True:
        names = ["/".join(path.parts[-depth:]) for path in paths]
        if len(set(names)) == len(names):
            return dict(zip(names, paths))
        depth += 1


def loaders(folders):
    """{folder name/file: sha256} of every file in a developer build's loader folders, each read in full."""
    found = {}
    for name, folder in loader_names(folders).items():
        for top, _, files in os.walk(folder, onerror=unreadable):
            for file in files:
                path = Path(top) / file
                if path.is_file():
                    found[f"{name}/{path.relative_to(folder)}"] = sha256(path)
    return dict(sorted(found.items()))


def release_loaders(output, folders):
    """{board/file: sha256} of a release's loaders: each file its board's pin list names, read by that name again
    now the build is over, and the same as make release's check found it before the build. Nothing else of the
    folders is read, so a stray file is never recorded, and a folder that cannot be listed loses none."""
    checked = release_file(output, "kl-release-loaders.json")
    if sorted(str(Path(f).resolve()) for f in folders) != sorted(board["folder"] for board in checked.values()):
        sys.exit("build-receipt: LOADERS are not the loader folders make release checked")
    found = {}
    for board, seen in sorted(checked.items()):
        try:
            now = release_guard.board_loaders(board, seen["folder"])
        except release_guard.Refused as e:
            sys.exit(f"build-receipt: {e}")
        names = seen["files"].keys() | now.keys()
        changed = sorted(name for name in names if seen["files"].get(name) != now.get(name))
        if changed:
            sys.exit(f"build-receipt: changed since make release checked them: {board} {', '.join(changed)}")
        found.update({f"{board}/{name}": digest for name, digest in now.items()})
    return dict(sorted(found.items()))


def checkout(folder):
    """The commit of the git checkout at folder; None when folder is not the top of one."""
    folder = Path(folder).resolve()
    if not folder.is_dir():
        return None
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=folder,
                         capture_output=True, text=True, check=False)
    if top.returncode or Path(top.stdout.strip()) != folder:
        return None
    return checked("git", "rev-parse", "HEAD", cwd=folder)


def inputs(br_src, loader_folders, release_output=None):
    kernel = checkout(ROOT / "linux")
    # The kernel script clones the tag in KVER into an empty linux/.
    tags = kernel and checked("git", "tag", "--points-at", "HEAD", cwd=ROOT / "linux").split()
    return {
        "buildroot_tree": checkout(br_src),
        "kernel_tree": kernel,
        "kernel_tag": " ".join(sorted(tags)) if tags else None,
        "loaders": release_loaders(release_output, loader_folders) if release_output else loaders(loader_folders),
    }


def epoch():
    """The date the build scripts stamp: SOURCE_DATE_EPOCH, else the commit's (res/build-date.sh)."""
    value = os.environ.get("SOURCE_DATE_EPOCH") or checked(
        sys.executable, str(ROOT / "tools" / "version.py"), "epoch")
    return int(value)


def host(stamp):
    """The host facts that change bytes, and the container that was the host."""
    return {
        "container": os.environ.get("BUILD_CONTAINER"),
        "utc_offset": time.strftime("%z", time.localtime(stamp)),
        "programs": {name: shutil.which(name) for name in RECORDED_PROGRAMS},
    }


def release_file(output, name):
    """A file tools/release.sh wrote into its output folder before the build: what its checks found."""
    path = Path(output) / name
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as e:
        sys.exit(f"build-receipt: {path}: {e}")


def release(output):
    """make release's own output folder, the checkouts and the loader folders as its checks found them before the
    build. These name the host's folders: the published receipt leaves them out (tools/public_receipt.py)."""
    loaders_checked = release_file(output, "kl-release-loaders.json")
    loader_folders = {board: entry["folder"] for board, entry in loaders_checked.items()}
    return {"output_dir": str(Path(output).resolve()), "checkouts": release_file(output, "kl-release-checkouts.json"),
            "loader_folders": loader_folders}


def dashboard_check(images_dir, hashes, br_host):
    """check_image_files.py final over every asset about to be recorded, read to its last byte with the build's
    own tools: the receipt of a release that carries Grafana, Prometheus or nginx, or of one the check could not
    read in full, is never written. Returns what the receipt records: each asset's sha256 as checked."""
    scan = check_image_files.Scan(tools=str(Path(br_host) / "bin"))
    try:
        for name in hashes:
            scan.path_name(name)
            scan.final(str(Path(images_dir) / name), name)
        read = check_image_files.summary(scan)
    finally:
        scan.close()
    if scan.findings:
        print("\n".join(scan.findings), file=sys.stderr)
        sys.exit(f"build-receipt: {len(scan.findings)} release assets fail the dashboard check: no receipt written")
    # the bytes recorded are the bytes checked
    changed = [name for name, digest in hashes.items() if sha256(Path(images_dir) / name) != digest]
    if changed:
        sys.exit(f"build-receipt: changed while they were checked: {', '.join(changed)}")
    return {"tool": "tools/check_image_files.py final", "read": read, "checked": dict(hashes)}


def receipt(version, images_dir, br_src, br_host, loader_folders, release_output=None):
    stamp = epoch()
    hashes = images(images_dir, version)
    guard = dashboard_check(images_dir, hashes, br_host)
    extra = {"release": release(release_output)} if release_output else {}
    return {
        **extra,
        "bsp": {
            "version": version,
            "commit": checked("git", "rev-parse", "HEAD"),
            # the kernel tree carries the build's patches: inputs record its commit
            "changes": checked("git", "status", "--porcelain", "--untracked-files=normal",
                               "--ignore-submodules=all").splitlines(),
            "source_date_epoch": stamp,
        },
        "host": host(stamp),
        "inputs": inputs(br_src, loader_folders, release_output),
        "tools": tool_versions(br_host),
        "images": hashes,
        "dashboard_check": guard,
        "raucb_payloads": {name: raucb_payload_sha256(Path(images_dir) / name)
                           for name in hashes if name.endswith(".raucb")},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", required=True)
    parser.add_argument("--images", required=True, type=Path)
    parser.add_argument("--br-src", required=True)
    parser.add_argument("--br-host", required=True)
    parser.add_argument("--loaders", nargs="*", default=[])
    parser.add_argument("--release-output", help="make release's output folder (tools/release.sh)")
    args = parser.parse_args(argv)
    if not args.version:
        parser.error("empty --version: tools/version.py version failed")
    if not args.images.is_dir():
        parser.error(f"no images folder {args.images}")
    content = receipt(args.version, args.images, args.br_src, args.br_host, args.loaders, args.release_output)
    target = args.images / f"receipt-{args.version}.json"
    write_receipt(target, json.dumps(content, indent=2, sort_keys=True) + "\n")
    print(target)
    return 0


def write_receipt(target, text):
    """Write the receipt to a new file beside target, then put it in target's place: never through a link at
    target, and never half written."""
    refuse_link(target, target.name)
    with tempfile.NamedTemporaryFile("w", dir=target.parent, prefix=".receipt-", delete=False) as out:
        out.write(text)
    os.chmod(out.name, 0o644)
    os.replace(out.name, target)


if __name__ == "__main__":
    sys.exit(main())
