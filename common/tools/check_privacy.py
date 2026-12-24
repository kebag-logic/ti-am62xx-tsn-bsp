#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Refuse private identifiers in what a pull request publishes.

Usage: tools/check_privacy.py --commits BASE..HEAD  each commit's added lines, message,
                                                    author and committer (git in this folder)
       tools/check_privacy.py --tree REV            every path and every line of every tracked text
                                                    file at REV, and each link's target
       tools/check_privacy.py --event FILE          a pull request's title, body and branch
                                                    (GitHub event JSON)
       tools/check_privacy.py --hash WORD [--kind word|exact|prefix|phrase]
                                                    the line that lists WORD, without WORD
       --words FILE                                 another word list
       --product-paths FILE                         another list of the board's own folders
       --root DIR                                   the repository --commits and --tree read
                                                    (default: this folder)

Shapes: home and scratch paths, private IPv4 addresses, unicast MAC addresses and the
clock identities and IPv6 addresses made from them, USB serial paths, e-mail addresses
outside the project's domains. Words: privacy-words.sha256, beside this file, lists the sha256
of each word kept out of the tree, never the word (docs/developer/ci.md#the-privacy-scan).
A BSP's privacy-product-paths (--product-paths; by default beside this file) declares the
board's own folders, which have a scratch path's shape but are the product's.

A finding names the place and the rule, never the text, so a CI log does not publish it.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

# beside the scanner, so a copy of all three, as CI takes them from the base, still finds them
WORDS = Path(__file__).resolve().with_name("privacy-words.sha256")
PRODUCT_PATHS = Path(__file__).resolve().with_name("privacy-product-paths")
PRODUCT_PATH = re.compile(r"(?:/[\w.-]+){2,}/")
HEX = "[0-9A-Fa-f]"
# 90:e0:f0 is the IEEE 1722 block the standards' and this tree's examples use
EDGE, END = r"(?<![\w:-])(?!90[:-]?[eE]0[:-]?[fF]0)", r"(?![\w:-])"
SHAPES = {
    "home path": re.compile(r"/home/(?!root\b)[A-Za-z_][\w.-]*|/Users/\w+"),
    # the board's own /data folders are declared: see PRODUCT_PATHS
    "scratch path": re.compile(r"/data(?:-\d+)?/[\w.-]+/"),
    # 10.x is left out: IEEE 802.1AS clause numbers have its shape
    "private IPv4 address": re.compile(
        r"(?<![\d.])(?:192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2}(?!\.?\d)"),
    # unicast and globally administered: the second hex digit is 0, 4, 8 or C
    "MAC address": re.compile(rf"{EDGE}(?!00[:-]00[:-]00[:-]00[:-]00[:-]00)"
                              rf"{HEX}[048cC](?P<sep>[:-]){HEX}{{2}}(?:(?P=sep){HEX}{{2}}){{4}}{END}"),
    "MAC address, dotted": re.compile(
        rf"(?<![\w.:-])(?!90[eE]0\.[fF]0){HEX}[048cC]{HEX}{{2}}(?:\.{HEX}{{4}}){{2}}(?![\w:-]|\.\w)"),
    "clock identity from a MAC": re.compile(
        rf"{EDGE}{HEX}[048cC](?:[:-]?{HEX}{{2}}){{2}}[:-]?[fF]{{2}}[:-]?[fF][eE](?:[:-]?{HEX}{{2}}){{3}}{END}"),
    # an interface identifier with ff:fe in its middle is a MAC (RFC 4291 appendix A)
    "IPv6 address from a MAC": re.compile(
        rf"(?<![\w:])(?:{HEX}{{0,4}}:){{2,5}}{HEX}{{0,2}}[fF]{{2}}:[fF][eE]{HEX}{{2}}:{HEX}{{1,4}}(?![\w:])"),
    "USB serial path": re.compile(r"serial/by-id/usb-\w"),
    "e-mail address": re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)"),
}
# github.com: the addresses GitHub writes into commits it makes and its users' noreply ones
MAIL_DOMAINS = re.compile(r"(?:^|\.)(?:kebag-logic\.com|example\.(?:com|org|net)|invalid|"
                          r"ti\.com|github\.com)$", re.I)
# copyright notices carry their authors' addresses, and so does upstream code in patches
MAIL_LINES = re.compile(r"^[\s#/*;%-]*(?:Copyright\b|SPDX-FileCopyrightText:)", re.I)
PATCHES = (".patch", ".diff")
TOKEN = re.compile(r"\w+(?:[.-]\w+)*")
PARTS = re.compile(r"[._-]|(?<=[a-z0-9])(?=[A-Z])")
KINDS = ("word", "exact", "prefix", "phrase")


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def load_words(path=None):
    """{kind: {sha256}} from lines "KIND SHA256"; # starts a comment."""
    path = path or WORDS
    listed = {kind: set() for kind in KINDS}
    for number, line in enumerate(path.read_text().splitlines(), 1):
        fields = line.split("#", 1)[0].split()
        if not fields:
            continue
        if len(fields) != 2 or fields[0] not in KINDS or not re.fullmatch("[0-9a-f]{64}", fields[1]):
            raise SystemExit(f"{path}:{number}: expected KIND SHA256, KIND one of {', '.join(KINDS)}")
        listed[fields[0]].add(fields[1])
    return listed


def load_product_paths(path=None):
    """The board's own folders, one per line, each absolute, two names deep and ending in /."""
    path = path or PRODUCT_PATHS
    try:
        text = path.read_text()
    except OSError as error:
        raise SystemExit(f"{path}: no list of product paths: {error.strerror}")
    folders = []
    for number, line in enumerate(text.splitlines(), 1):
        folder = line.split("#", 1)[0].strip()
        if folder and not PRODUCT_PATH.fullmatch(folder):
            raise SystemExit(f"{path}:{number}: expected an absolute folder, two names deep, ending in /")
        if folder:
            folders.append(folder)
    return tuple(folders)


def matchable(word, kind):
    """The text --hash lists for WORD, or an error when no line could ever match it."""
    if kind == "phrase":
        words = TOKEN.findall(word)
        if not 2 <= len(words) <= 3 or " ".join(words) != word:
            raise SystemExit("a phrase is two or three words with one space between them")
    elif not TOKEN.fullmatch(word) or (kind == "prefix" and len(word) < 3):
        raise SystemExit(f"a {kind} is one word" + (" of 3 letters or more" if kind == "prefix" else ""))
    return word if kind == "exact" else word.casefold()


def candidates(line):
    """Each token of the line, and its parts split at . - _ and where camelCase joins words."""
    for token in TOKEN.findall(line):
        yield token
        parts = [part for part in PARTS.split(token) if part]
        if len(parts) > 1:
            yield from parts


def listed_word(line, listed):
    """True when a token, a prefix of one, or two or three words in a row are listed."""
    for word in candidates(line):
        folded = word.casefold()
        if digest(folded) in listed["word"] or digest(word) in listed["exact"]:
            return True
        if any(digest(folded[:end]) in listed["prefix"] for end in range(3, len(folded) + 1)):
            return True
    words = TOKEN.findall(line)
    for size in (2, 3):
        for start in range(len(words) - size + 1):
            if digest(" ".join(words[start:start + size]).casefold()) in listed["phrase"]:
                return True
    return False


def excused(name, match, line, mail, products):
    """A match that is no finding: a public address, or a scratch-shaped path the board declares."""
    if name == "e-mail address":
        return not mail or MAIL_DOMAINS.search(match.group(1)) or MAIL_LINES.search(line)
    if name == "scratch path":
        return line.startswith(products, match.start())
    return False


def shape(line, mail=True, products=()):
    """The name of the first shape the line has, or None; mail=False skips e-mail addresses,
    products are the declared folders of the board."""
    for name, pattern in SHAPES.items():
        for match in pattern.finditer(line):
            if not excused(name, match, line, mail, products):
                return name
    return None


def findings(lines, listed, products=()):
    """(place, rule) for each line with a private identifier; lines are (place, text)."""
    for place, text in lines:
        mail = not place.rsplit(":", 1)[0].endswith(PATCHES)
        rule = shape(text, mail, products) or ("listed word" if listed_word(text, listed) else None)
        if rule:
            yield place, rule


# NUL starts each record of the log: no message or file line can
LOG_FORMAT = "%x00commit %H%n%x00author %an <%ae>%n%x00committer %cn <%ce>%n%B%n%x00"


def commit_lines(revisions, root=Path(".")):
    """Every added line, message line, author and committer of every commit: a public branch
    shows each commit. A merge shows what it adds to git's own merge of its parents.

    Binary files are not read: their bytes match shapes by chance."""
    run = subprocess.run(["git", "-C", str(root), "log", "-p", "--unified=0", "--no-renames", "--diff-merges=remerge",
                          f"--format={LOG_FORMAT}", revisions],
                         capture_output=True, text=True, errors="replace")
    if run.returncode:
        raise SystemExit(f"git log {revisions}: {run.stderr.strip()}")
    commit = name = None
    number = 0
    for line in run.stdout.splitlines():
        if line.startswith("\0commit "):
            commit, name, number = line.split()[1][:12], "message", 0
        elif line.startswith(("\0author ", "\0committer ")):
            role, person = line[1:].split(" ", 1)
            yield f"{commit} {role}", person
        elif line.startswith("\0"):
            name = None
        elif name == "message":
            number += 1
            yield f"{commit} message:{number}", line
        elif line.startswith("diff --git "):
            name, number = line.split(" b/", 1)[-1], 0
        elif name != "message" and line.startswith("@@"):
            number = int(re.search(r"\+(\d+)", line).group(1)) - 1
        elif name and line.startswith("+"):  # file headers too: fail closed
            number += 1
            yield f"{commit} {name}:{number}", line[1:]


def git(root, *args, stdin=None):
    """git's output in the repository at root; a failure ends the scan with git's own message."""
    run = subprocess.run(["git", "-C", str(root), *args], input=stdin, capture_output=True)
    if run.returncode:
        raise SystemExit(f"git {' '.join(args)}: {run.stderr.decode(errors='replace').strip()}")
    return run.stdout


def tracked_blobs(root, commit):
    """(object id, path) of each file and link at the commit; submodules are other repositories,
    which their own scan reads."""
    for entry in filter(None, git(root, "ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0")):
        info, path = entry.split(b"\t", 1)
        _mode, kind, oid = info.split()
        if kind == b"blob":
            yield oid.decode(), path.decode(errors="replace")


def blob_data(root, oids):
    """The content of each object, in order, from one git cat-file --batch."""
    out = git(root, "cat-file", "--batch", stdin="".join(f"{oid}\n" for oid in oids).encode())
    offset = 0
    for _ in oids:
        header_end = out.index(b"\n", offset)
        size = int(out[offset:header_end].split()[2])
        yield out[header_end + 1:header_end + 1 + size]
        offset = header_end + 2 + size  # the content, then a newline


def tree_lines(revision, binary, root=Path(".")):
    """Every path, and every line of every tracked file, at the revision. A link's line is its
    target, which a clone writes as it is. A blob with a NUL byte is binary: its path goes to
    binary, its bytes are not read."""
    commit = git(root, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").decode().strip()
    blobs = list(tracked_blobs(root, commit))
    for number, (_oid, path) in enumerate(blobs, 1):
        yield f"path {number}", path  # by number: a finding must not print the private name
    for (_oid, path), data in zip(blobs, blob_data(root, [oid for oid, _ in blobs])):
        if b"\0" in data:
            binary.append(path)
            continue
        for number, line in enumerate(data.decode(errors="replace").splitlines(), 1):
            yield f"{path}:{number}", line


def event_lines(path):
    request = json.loads(Path(path).read_text()).get("pull_request") or {}
    for field in ("title", "body"):
        for number, line in enumerate((request.get(field) or "").splitlines(), 1):
            yield f"pull request {field}:{number}", line
    yield "pull request branch", (request.get("head") or {}).get("ref") or ""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--commits", metavar="BASE..HEAD")
    source.add_argument("--tree", metavar="REV")
    source.add_argument("--event", metavar="FILE")
    source.add_argument("--hash", metavar="WORD")
    parser.add_argument("--kind", choices=KINDS, default="word")
    parser.add_argument("--words", type=Path, metavar="FILE")
    parser.add_argument("--product-paths", type=Path, metavar="FILE")
    parser.add_argument("--root", type=Path, default=Path("."), metavar="DIR")
    args = parser.parse_args(argv)
    if args.hash:
        print(args.kind, digest(matchable(args.hash, args.kind)))
        return 0
    binary = []
    if args.tree:
        lines = tree_lines(args.tree, binary, args.root)
    else:
        lines = commit_lines(args.commits, args.root) if args.commits else event_lines(args.event)
    found = list(findings(lines, load_words(args.words), load_product_paths(args.product_paths)))
    for place, rule in found:
        print(f"{place}: {rule}")
    # the binary files are counted, never named: a name can be what is private
    unread = f", {len(binary)} binary file(s) not read" if args.tree else ""
    print(f"check_privacy: {len(found)} finding(s){unread}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
