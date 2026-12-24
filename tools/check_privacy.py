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

Shapes: home and scratch paths, private IPv4 addresses, unicast MAC addresses and the
clock identities and IPv6 addresses made from them, USB serial paths and labelled serial
numbers, e-mail addresses outside the project's domains. Words: tools/privacy-words.sha256
lists the sha256 of each word kept out of the tree, never the word
(docs/developer/ci.md#the-privacy-scan). tools/privacy-product-paths declares the board's own
folders, which have a scratch path's shape but are the product's.

A finding names the place and the rule, never the text, so a CI log does not publish it. A file
is named by its number, never its path, which can be what is private: path N is the Nth line of
git ls-tree -r --full-tree --name-only REV, or of git log -1 --no-renames --diff-merges=remerge
--format= --name-only COMMIT for a commit's path N.
"""

import argparse
import collections
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
WORDS = ROOT / "tools" / "privacy-words.sha256"
# beside the scanner, so a copy of both, as CI takes them from the base, still finds it
PRODUCT_PATHS = Path(__file__).resolve().with_name("privacy-product-paths")
# a declaration is a folder of the board's one data partition, with no . or .. part
PRODUCT_PATH = re.compile(r"/data(?:/(?!\.\.?/)[\w.-]+)+/")
# the path a match starts: up to a space, a quote or what a shell or a list puts after a path
PATH_TOKEN = re.compile(r"[^\s'\"`<>|;,(){}\[\]]+")
DOT_PART = re.compile(r"/\.\.?(?:/|$)")
HEX = "[0-9A-Fa-f]"
# 90:e0:f0 is the IEEE 1722 block the standards' and this tree's examples use. A colon may
# come before, as in mac:...; a longer identifier is told apart by LONGER.
EDGE, END = r"(?<![\w-])(?!90[:-]?[eE]0[:-]?[fF]0)", r"(?![\w:-])"
# the hex group and separator before a match that is the tail of a longer identifier
LONGER = re.compile(r"(?<!\w)[0-9A-Fa-f]{1,4}[:-]$")
SHAPES = {
    # root's own home on the board is excused, exactly: root-user is someone's
    "home path": re.compile(r"/home/(?!root(?![\w.-]))[\w.-]+|/Users/\w+"),
    # the board's own /data folders are declared: see PRODUCT_PATHS
    "scratch path": re.compile(r"/data(?:-\d+)?/[\w.-]+/"),
    # a 10.x section number of a named standard is excused: see cites_a_standard
    "private IPv4 address": re.compile(
        r"(?<![\d.])(?:10(?:\.\d{1,3}){3}|(?:192\.168|172\.(?:1[6-9]|2\d|3[01]))(?:\.\d{1,3}){2})(?!\.?\d)"),
    # unicast and globally administered: the second hex digit is 0, 4, 8 or C
    "MAC address": re.compile(rf"{EDGE}(?!00[:-]00[:-]00[:-]00[:-]00[:-]00)"
                              rf"{HEX}[048cC](?P<sep>[:-]){HEX}{{2}}(?:(?P=sep){HEX}{{2}}){{4}}{END}"),
    "MAC address, dotted": re.compile(
        rf"(?<![\w.-])(?!90[eE]0\.[fF]0){HEX}[048cC]{HEX}{{2}}(?:\.{HEX}{{4}}){{2}}(?![\w:-]|\.\w)"),
    "clock identity from a MAC": re.compile(
        rf"{EDGE}{HEX}[048cC](?:[:-]?{HEX}{{2}}){{2}}[:-]?[fF]{{2}}[:-]?[fF][eE](?:[:-]?{HEX}{{2}}){{3}}{END}"),
    # an interface identifier with ff:fe in its middle is a MAC (RFC 4291 appendix A)
    "IPv6 address from a MAC": re.compile(
        rf"(?<!\w)(?:{HEX}{{0,4}}:){{2,5}}{HEX}{{0,2}}[fF]{{2}}:[fF][eE]{HEX}{{2}}:{HEX}{{1,4}}(?![\w:])"),
    "USB serial path": re.compile(r"serial/by-id/usb-\w"),
    # the value after a label lsusb, udev, sysfs, configfs or a Mac writes for a device's
    # serial; the value needs a digit. A test's own serial key is not such a label.
    "serial number": re.compile(r"(?i)(?:\biSerial|\bID_SERIAL(?:_SHORT)?|\bATTRS?\{serial\}|\bserialnumber"
                                r"|\bserial number(?=\s*[:=]))(?![\w-])[\s\"'}\]]*[:=]{0,2}[\s\"']*(?:\d{1,3}\s+)?"
                                r"(?P<value>[a-z0-9][\w-]{7,})(?![\w-])"),
    "e-mail address": re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)"),
}
# github.com: the addresses GitHub writes into commits it makes and its users' noreply ones
MAIL_DOMAINS = re.compile(r"(?:^|\.)(?:kebag-logic\.com|example\.(?:com|org|net)|invalid|"
                          r"ti\.com|github\.com)$", re.I)
# copyright notices carry their authors' addresses
MAIL_LINES = re.compile(r"^[\s#/*;%-]*(?:Copyright\b|SPDX-FileCopyrightText:)", re.I)
PATCHES = (".patch", ".diff")
# In a patch, upstream's addresses sit in its mail header and trailers, and in the context and
# removed lines, which must match upstream's text for the patch to apply.
PATCH_MAIL = re.compile(r"^(?:[ -]|\+?\s*(?:From|To|Cc|Contact|Link|Message-Id|In-Reply-To|References"
                        r"|[A-Za-z-]+-by):)", re.I)
# a standard whose section numbers have a 10.x address's shape, with its year if given
STANDARD = re.compile(r"(?:\b802\.1[A-Za-z]{1,4}|\b1722(?:\.1)?|\b1588|\bIEC \d{4,5}(?:-\d+)*|\bISO \d{3,5})"
                      r"(?:-\d{4}[a-z]?)?$")
# what can stand between the standard and a section number: other numbers, separators, words
CITED_BEFORE = re.compile(r"(?:[\s,;(|§]+|\b(?:sections?|clauses?|and)|\d+(?:\.\d+)*[a-z]?)$", re.I)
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
    """The board's own folders, one per line, each under /data/, ending in / and with no other
    shape: a declaration cannot excuse another disk or a private name."""
    path = path or PRODUCT_PATHS
    try:
        text = path.read_text()
    except OSError as error:
        raise SystemExit(f"{path}: no list of product paths: {error.strerror}")
    folders = []
    for number, line in enumerate(text.splitlines(), 1):
        folder = line.split("#", 1)[0].strip()
        if folder and (not PRODUCT_PATH.fullmatch(folder) or other_shapes(folder)):
            raise SystemExit(f"{path}:{number}: expected a folder under /data/, ending in /, "
                             "with no . or .. part and no other private shape")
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
    """Each run of parts of each token, as written: a token splits at . - _ and where camelCase
    joins words, so lab-box.local gives lab, lab-box, box, box.local and so on.

    A run that goes on to the token's end comes first of its start: its prefixes are those of
    every shorter run from there."""
    for token in TOKEN.findall(line):
        starts = [0] + [cut.end() for cut in PARTS.finditer(token)]
        ends = [cut.start() for cut in PARTS.finditer(token)] + [len(token)]
        for start in starts:
            yield True, token[start:]
            for end in ends:
                if start < end < len(token):
                    yield False, token[start:end]


def listed_word(line, listed):
    """True when a token, a prefix of one, or two or three words in a row are listed."""
    for to_end, word in candidates(line):
        folded = word.casefold()
        if digest(folded) in listed["word"] or digest(word) in listed["exact"]:
            return True
        if to_end and any(digest(folded[:end]) in listed["prefix"] for end in range(3, len(folded) + 1)):
            return True
    words = TOKEN.findall(line)
    for size in (2, 3):
        for start in range(len(words) - size + 1):
            if digest(" ".join(words[start:start + size]).casefold()) in listed["phrase"]:
                return True
    return False


def excused(name, match, line, products, patch):
    """A match that is no finding: a public address, a scratch-shaped path the board declares,
    the tail of a longer hex identifier, or a serial label's word."""
    if name == "e-mail address":
        return (MAIL_DOMAINS.search(match.group(1)) or MAIL_LINES.search(line)
                or (patch and PATCH_MAIL.search(line)))
    if name == "scratch path":
        return in_product(PATH_TOKEN.match(line, match.start()).group(), products)
    if name in ("MAC address", "clock identity from a MAC"):
        return bool(LONGER.search(line[:match.start()]))
    if name == "serial number":
        return not re.search(r"\d", match.group("value"))
    if name == "private IPv4 address":
        return match.group().startswith("10.") and cites_a_standard(line[:match.start()])
    return False


def cites_a_standard(before):
    """True when the text before a number ends with a standard's name, past the section
    numbers, separators and words a citation puts between, as in 802.1AS-2020 10.2.3; 10.3.1."""
    while not STANDARD.search(before):
        shorter = CITED_BEFORE.sub("", before, count=1)
        if shorter == before:
            return False
        before = shorter
    return True


def in_product(path, products):
    """True when the path is under a declared folder and stays there: a . or .. part could
    lead out of it, so it is never excused."""
    return path.startswith(products) and not DOT_PART.search(path)


def other_shapes(text):
    """The shapes the text has besides a scratch path's."""
    return [name for name, pattern in SHAPES.items() if name != "scratch path" and pattern.search(text)]


def shape(line, products=(), patch=False):
    """The name of the first shape the line has, or None. products are the board's declared
    folders; patch says the line is a patch file's, where upstream's addresses are kept."""
    for name, pattern in SHAPES.items():
        for match in pattern.finditer(line):
            if not excused(name, match, line, products, patch):
                return name
    return None


# One scanned line. place is all a finding prints; path, which can be the private part, only
# decides which rules apply. kind is name, text, link (its target), message, person or event.
Line = collections.namedtuple("Line", "place text path kind", defaults=(None, "text"))
# One file, link or submodule of a tree or a commit, with its mode and object id.
Entry = collections.namedtuple("Entry", "mode kind oid path")


def findings(lines, listed, products=()):
    """(place, rule) for each Line with a private identifier, each pair once: a commit's file
    name is read from its list and from each diff header line that names it."""
    seen = set()
    for line in lines:
        patch = line.kind == "text" and line.path.endswith(PATCHES)
        rule = shape(line.text, products, patch) or ("listed word" if listed_word(line.text, listed) else None)
        if rule and (line.place, rule) not in seen:
            seen.add((line.place, rule))
            yield line.place, rule


# NUL starts each record of the log: no message or file line can
LOG_FORMAT = "%x00commit %H%n%x00author %an <%ae>%n%x00committer %cn <%ce>%n%B%n%x00"


# what both logs show of a commit: the same files in the same order
LOG_DIFF = ("--no-renames", "--diff-merges=remerge", "--no-abbrev")


def commit_lines(revisions):
    """Every file name, added line, message line, author and committer of every commit: a
    public branch shows each commit. A merge shows what it adds to git's own merge of its
    parents. A commit's path N is the Nth file of its diff.

    Binary files are not read: their bytes match shapes by chance."""
    changed = changed_files(revisions)
    run = subprocess.run(["git", "log", "-p", "--unified=0", *LOG_DIFF, f"--format={LOG_FORMAT}", revisions],
                         capture_output=True, text=True, errors="replace")
    if run.returncode:
        raise SystemExit(f"git log {revisions}: {run.stderr.strip()}")
    commit = section = entry = None
    number = files = 0
    for line in run.stdout.splitlines():
        if line.startswith("\0commit "):
            commit, section, number, files = line.split()[1], "message", 0, 0
            yield from name_lines(commit, changed[commit])
        elif line.startswith(("\0author ", "\0committer ")):
            role, person = line[1:].split(" ", 1)
            yield Line(f"{commit[:12]} {role}", person, kind="person")
        elif line.startswith("\0"):
            section = None
        elif section == "message":
            number += 1
            yield Line(f"{commit[:12]} message:{number}", line, kind="message")
        elif line.startswith("diff --git "):
            files += 1
            if files > len(changed[commit]):
                raise SystemExit(f"git log {revisions}: {commit[:12]} shows a file it does not list")
            section, entry = "header", changed[commit][files - 1]
            yield Line(f"{commit[:12]} path {files}", line, entry.path, "name")
        elif line.startswith("@@") and section in ("header", "hunk"):
            section, number = "hunk", int(re.search(r"\+(\d+)", line).group(1)) - 1
        elif section == "header":  # the file's mode, quoted name or merge conflict
            yield Line(f"{commit[:12]} path {files}", line, entry.path, "name")
        elif section == "hunk" and line.startswith("+"):
            number += 1
            yield Line(f"{commit[:12]} path {files}:{number}", line[1:], entry.path, content_kind(entry))


def name_lines(commit, entries):
    for number, entry in enumerate(entries, 1):
        yield Line(f"{commit[:12]} path {number}", entry.path, entry.path, "name")


def content_kind(entry):
    """A link's content is its target, which no patch rule excuses."""
    return "link" if entry.mode == "120000" else "text"


def changed_files(revisions):
    """{commit: [Entry]}, each commit's files as its diff lists them, with their new mode and
    object. -z gives every name as it is, where a diff header quotes a name with a newline in it."""
    tokens = git("log", "--raw", "-z", *LOG_DIFF, "--format=%x00%H", revisions).split(b"\0")
    changed, commit, index = {}, None, 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith((b":", b"\n:")):  # :modes object-ids status, then the path
            _old_mode, mode, _old_oid, oid, _status = token.decode().lstrip("\n:").split()
            kind = "commit" if mode == "160000" else "blob"
            changed[commit].append(Entry(mode, kind, oid, tokens[index + 1].decode(errors="replace")))
            index += 1
        elif token:
            commit = token.decode()
            changed[commit] = []
        index += 1
    return changed


def git(*args, stdin=None):
    """git's output; a failure ends the scan with git's own message."""
    run = subprocess.run(["git", *args], input=stdin, capture_output=True)
    if run.returncode:
        raise SystemExit(f"git {' '.join(args)}: {run.stderr.decode(errors='replace').strip()}")
    return run.stdout


def tree_entries(commit):
    """Each file, link and submodule at the commit, in git ls-tree's order."""
    for entry in filter(None, git("ls-tree", "-r", "-z", "--full-tree", commit).split(b"\0")):
        info, path = entry.split(b"\t", 1)
        yield Entry(*info.decode().split(), path.decode(errors="replace"))


def blob_data(oids):
    """The content of each object, in order, from one git cat-file --batch."""
    out = git("cat-file", "--batch", stdin="".join(f"{oid}\n" for oid in oids).encode())
    offset = 0
    for _ in oids:
        header_end = out.index(b"\n", offset)
        size = int(out[offset:header_end].split()[2])
        yield out[header_end + 1:header_end + 1 + size]
        offset = header_end + 2 + size  # the content, then a newline


def tree_lines(revision, binary):
    """Every path, and every line of every tracked file, at the revision; path N is the Nth
    entry of git ls-tree -r. A link's line is its target, which a clone writes as it is. A blob with a NUL byte is binary: its path goes to
    binary, its bytes are not read."""
    commit = git("rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}").decode().strip()
    entries = list(enumerate(tree_entries(commit), 1))
    for number, entry in entries:
        yield Line(f"path {number}", entry.path, entry.path, "name")
    blobs = [(number, entry) for number, entry in entries if entry.kind == "blob"]
    for (number, entry), data in zip(blobs, blob_data([entry.oid for _, entry in blobs])):
        if b"\0" in data:
            binary.append(entry.path)
            continue
        for line_number, line in enumerate(data.decode(errors="replace").splitlines(), 1):
            yield Line(f"path {number}:{line_number}", line, entry.path, content_kind(entry))


def event_lines(path):
    request = json.loads(Path(path).read_text()).get("pull_request") or {}
    for field in ("title", "body"):
        for number, line in enumerate((request.get(field) or "").splitlines(), 1):
            yield Line(f"pull request {field}:{number}", line, kind="event")
    yield Line("pull request branch", (request.get("head") or {}).get("ref") or "", kind="event")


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
    args = parser.parse_args(argv)
    if args.hash:
        print(args.kind, digest(matchable(args.hash, args.kind)))
        return 0
    binary = []
    if args.tree:
        lines = tree_lines(args.tree, binary)
    else:
        lines = commit_lines(args.commits) if args.commits else event_lines(args.event)
    found = list(findings(lines, load_words(args.words), load_product_paths(args.product_paths)))
    for place, rule in found:
        print(f"{place}: {rule}")
    # the binary files are counted, never named: a name can be what is private
    unread = f", {len(binary)} binary file(s) not read" if args.tree else ""
    print(f"check_privacy: {len(found)} finding(s){unread}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
