#!/usr/bin/env python3
"""tools/check_privacy.py: the shapes, the hashed words, the product paths, the tracked-text scan, and what a
finding prints."""
import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_privacy", ROOT / "tools" / "check_privacy.py")
privacy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(privacy)
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def fixture(text):
    """The text without its | marks: they keep this file's own lines clear of the shapes."""
    return text.replace("|", "")


class ShapeTests(unittest.TestCase):
    def assertShape(self, line, name):
        self.assertEqual(privacy.shape(fixture(line)), name, line)

    def test_private_shapes(self):
        self.assertShape("see /ho|me/someone/src", "home path")
        self.assertShape("cd /Us|ers/someone", "home path")
        self.assertShape("out in /da|ta/lab/tmp/x", "scratch path")
        self.assertShape("out in /da|ta-2/x/", "scratch path")
        self.assertShape("ssh 192.|168.1.20", "private IPv4 address")
        self.assertShape("gw 172.|20.0.1.", "private IPv4 address")
        self.assertShape("ssh admin@10.|1.2.3", "private IPv4 address")
        self.assertShape("ping 10.|20.30.40", "private IPv4 address")
        self.assertShape("IEEE 802.1AS-2020 10.3.9.23 via ssh admin@10.|1.2.3", "private IPv4 address")
        self.assertShape("802.1AS 10.3.9.23 and the board, 10.|1.2.3", "private IPv4 address")
        self.assertShape("the timestamp (10.|4.13.1): a section with no standard named", "private IPv4 address")
        self.assertShape("ether 00:1b:|21:3a:4b:5c", "MAC address")
        self.assertShape("ether 00-1B-|21-3A-4B-5C", "MAC address")
        self.assertShape("see /ho|me/Alice/src", "home path")
        self.assertShape("mac 001b.|213a.4b5c", "MAC address, dotted")
        self.assertShape("ssh fe80::21b:|21ff:fe3a:4b5c%eth0", "IPv6 address from a MAC")
        self.assertShape("addr 2001:db8::21b:|21ff:fe3a:4b5c", "IPv6 address from a MAC")
        self.assertShape("ask the Copyright holder, someone@|mail.org", "e-mail address")
        self.assertShape("own_identity=001b21|fffe3a4b5c", "clock identity from a MAC")
        self.assertShape("/dev/serial/by-|id/usb-FTDI_X", "USB serial path")
        self.assertShape("mail someone@|mail.org", "e-mail address")

    def test_what_a_label_or_a_suffix_hid(self):
        self.assertShape("see /ho|me/root-user/x", "home path")
        self.assertShape("see /ho|me/1user/x", "home path")
        self.assertShape("mac:00:1b:|21:3a:4b:5c", "MAC address")
        self.assertShape("mac:001b.|213a.4b5c", "MAC address, dotted")
        self.assertShape("id:001b21|fffe3a4b5c", "clock identity from a MAC")
        self.assertShape("ip:fe80::21b:|21ff:fe3a:4b5c", "IPv6 address from a MAC")
        for line in ("iSer|ial                 3 A1B2C3D4E5F6", "E: ID_SER|IAL_SHORT=0123456789",
                     'ATTRS{ser|ial}=="ABC12345"', "strings/0x409/serial|number = 'X1234567'",
                     "      Serial Num|ber: C02XG0FDH7JY"):
            self.assertShape(line, "serial number")

    def test_public_shapes(self):
        for line in ("/ho|me/root/.profile", "/data/etc/avb/local.env", "/data/log/failed-boot",
                     "/data/pocketbeagle2-am62x-boot.raucb", "IEEE 802.1AS-2011 10.2.4.1; 10.6.2.2.3",
                     "| IEEE 802.1AS-2011 | 10.2.3; 10.2.4.1; 10.2.6; 10.2.12 |", "(IEEE 802.1AS-2020 10.3.9.23)",
                     "IEEE 802.1Q-2018 section 10.7.6.3 defines", "IEEE 1722.1-2021 7.4.1 and 10.1.2.3",
                     "192.|168.1", "MAAP 91:e0:f0:00:fe:00", "local 02:00:00:00:00:01",
                     "entity 90:e0:f0:ff:fe:01:00:01", "00:1b:21:3a:4b:5c:6d:7e",
                     "a@example.org", "b@kebag-logic.com", "t@example.invalid",
                     "# Copyright 2026 Someone <someone@|mail.org>",
                     " * SPDX-FileCopyrightText: 2026 Someone <someone@|mail.org>",
                     "Co-authored-by: x <1+x@users.noreply.github.com>", "GitHub <noreply@github.com>",
                     "release 1.2.3.4", "stream 90e0.f000.0001", "ping fe80::1",
                     "/ho|me/root", "/ho|me/root/", "eui ac:00:1b:21:3a:4b:5c", "addr 2001:db8:00:1b:21:3a:4b:5c",
                     'serial: "MODEL-0123456789ab"', "the serial number, as printed", "iSerial 3 abcdefghij",
                     "strings/0x409/serialnumber = <provisioned>"):
            # the board's /data folders are public because the BSP declares them
            self.assertIsNone(privacy.shape(fixture(line), products=privacy.load_product_paths()), line)

    def test_a_patch_keeps_upstream_addresses_only(self):
        empty = {kind: set() for kind in privacy.KINDS}
        kept = ["From: Someone <someone@|mail.org>", "Signed-off-by: Someone <someone@|mail.org>",
                "Link: https://lore.kernel.org/x/2026-1-someone@|mail.org/", " *  Someone (someone@|mail.org)",
                "-\tSomeone <someone@|mail.org>", "+Contact:\tsomeone@|mail.org"]
        flagged = ["ask someone@|mail.org about it", "+\tmail(\"someone@|mail.org\");"]
        lines = [privacy.Line(f"path 1:{n}", fixture(text), "a.patch") for n, text in enumerate(kept + flagged, 1)]
        self.assertEqual([place for place, _ in privacy.findings(lines, empty)], ["path 1:7", "path 1:8"])

    def test_patches_keep_their_authors_addresses(self):
        line = fixture("Signed-off-by: Someone <someone@|mail.org>")
        empty = {kind: set() for kind in privacy.KINDS}
        lines = [privacy.Line("path 1:3", line, "a.patch"), privacy.Line("path 2:3", line, "a.md"),
                 privacy.Line("path 3", fixture("someone@|mail.org.patch"), fixture("someone@|mail.org.patch"),
                              "name")]
        lines.append(privacy.Line("path 4:1", line, "readme.patch", "link"))
        self.assertEqual(list(privacy.findings(lines, empty)),
                         [("path 2:3", "e-mail address"), ("path 3", "e-mail address"),
                          ("path 4:1", "e-mail address")])


class WordTests(unittest.TestCase):
    def listed(self, *entries):
        listed = {kind: set() for kind in privacy.KINDS}
        for kind, word in entries:
            listed[kind].add(privacy.digest(word if kind == "exact" else word.casefold()))
        return listed

    def test_each_kind(self):
        listed = self.listed(("word", "Bench7"), ("exact", "XQ"), ("prefix", "labhost"),
                             ("phrase", "secret test plan"))
        for line in ("ssh bench7 now", "host bench7.lan", "run on BENCH7-a", "the XQ lab",
                     "labhost12 answers", "per the Secret Test Plan, 3"):
            self.assertTrue(privacy.listed_word(line, listed), line)
        for line in ("BENCH7_HOST=1", "my_bench7", "bench7Host", "theLabhost2 up"):
            self.assertTrue(privacy.listed_word(line, listed), line)
        for line in ("bench70", "the xq lab", "labhos", "secret plan test", "bench70Host"):
            self.assertFalse(privacy.listed_word(line, listed), line)

    def test_a_listed_name_inside_a_longer_one(self):
        listed = self.listed(("word", "lab-box"), ("prefix", "rack-7"))
        for line in ("ssh lab-box.local", "lab-box", "x.lab-box_y", "LAB-BOX.lan", "a.rack-7b.lan"):
            self.assertTrue(privacy.listed_word(line, listed), line)
        for line in ("lab-boxer", "labbox", "lab box", "lab.box", "rack-6"):
            self.assertFalse(privacy.listed_word(line, listed), line)

    def test_hash_refuses_what_could_never_match(self):
        for word, kind in (("two words", "word"), ("a  b", "phrase"), ("one", "phrase"),
                           ("a b c d", "phrase"), ("ab", "prefix"), ("x/y", "exact")):
            with self.assertRaises(SystemExit, msg=(word, kind)):
                privacy.matchable(word, kind)
        self.assertEqual(privacy.matchable("Secret Test", "phrase"), "secret test")
        self.assertEqual(privacy.matchable("XQ", "exact"), "XQ")

    def test_a_bad_list_line_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "words"
            path.write_text(f"word {'0' * 64}\nwrod {'0' * 64}\n")
            with self.assertRaisesRegex(SystemExit, r"words:2: expected KIND SHA256"):
                privacy.load_words(path)

    def test_the_file_holds_hashes_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "words"
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                privacy.main(["--hash", "Bench7", "--kind", "prefix"])
            self.assertNotIn("bench7", out.getvalue().casefold())
            path.write_text("# a comment\n" + out.getvalue())
            self.assertEqual(privacy.load_words(path)["prefix"], {privacy.digest("bench7")})


class RepoCase(unittest.TestCase):
    """A git repository with one empty commit and a word list that lists bench7."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        subprocess.run([*GIT, "init", "-q", self.dir], check=True)
        subprocess.run([*GIT, "-C", self.dir, "commit", "-q", "--allow-empty", "-m", "base"], check=True)
        (self.dir / "words").write_text(f"word {privacy.digest('bench7')}\n")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args, author=()):
        subprocess.run([*GIT, "-C", self.dir, *args, *author], check=True, capture_output=True)

    def commit(self, name, text, message, author=()):
        (self.dir / name).write_text(text)
        self.git("add", name)
        self.git("commit", "-q", "-m", message, author=author)

    def scan(self, *argv):
        out = io.StringIO()
        with contextlib.chdir(self.dir), contextlib.redirect_stdout(out):
            status = privacy.main([*argv, "--words", str(self.dir / "words")])
        return status, out.getvalue()


class SourceTests(RepoCase):
    def test_each_commit_and_message_and_never_the_text(self):
        self.commit("a.txt", "fine\n++ b/x on bench7\n", "add a")
        self.commit("a.txt", "fine\n", fixture("drop it; ask 192.|168.3.4"))
        status, out = self.scan("--commits", "HEAD~2..HEAD")
        self.assertEqual(status, 1)
        self.assertRegex(out, r"\w{12} path 1:2: listed word")
        self.assertRegex(out, r"\w{12} message:1: private IPv4 address")
        self.assertNotIn("bench7", out)
        self.assertNotIn(fixture("192.|168"), out)
        self.assertEqual(self.scan("--commits", "HEAD~1..HEAD~1")[0], 0)
        with self.assertRaisesRegex(SystemExit, r"^git log .*nowhere\.\.HEAD: fatal: "):
            self.scan("--commits", "nowhere..HEAD")

    def test_message_lines_that_look_like_log_structure(self):
        self.commit("a.txt", "fine\n", "subject\n\ncommit bench7\ndiff --git a/bench7 b/x\ncommit")
        status, out = self.scan("--commits", "HEAD~1..HEAD")
        self.assertEqual(out.splitlines()[:2], [f"{out[:12]} message:3: listed word",
                                                f"{out[:12]} message:4: listed word"])

    def test_a_binary_file_is_read_for_its_text(self):
        (self.dir / "blob.bin").write_bytes(b"\0" + fixture("see /ho|me/someone/x").encode())
        self.git("add", "blob.bin")
        self.git("commit", "-q", "-m", "add a binary file")
        status, out = self.scan("--commits", "HEAD~1..HEAD")
        self.assertEqual((status, out.splitlines()[0][13:]), (1, "path 1 bytes: home path"))

    def test_author_and_committer(self):
        self.commit("a.txt", "fine\n", "add a", author=(fixture("--author=x <x@|mail.org>"),))
        status, out = self.scan("--commits", "HEAD~1..HEAD")
        self.assertEqual((status, out.splitlines()[0][13:]), (1, "author: e-mail address"))

    def test_what_a_merge_adds(self):
        self.git("checkout", "-q", "-b", "side")
        self.commit("b.txt", "side\n", "side")
        self.git("checkout", "-q", "-")
        self.commit("a.txt", "main\n", "main")
        self.git("merge", "-q", "--no-commit", "side")
        self.commit("a.txt", "main\nbench7 in the merge\n", "merge side")
        status, out = self.scan("--commits", "HEAD~2..HEAD")
        self.assertEqual(out.splitlines()[0][13:], "path 1:2: listed word")
        self.assertEqual(status, 1)

    def test_a_private_name_is_numbered_in_every_finding(self):
        self.commit("bench7-notes.txt", fixture("fine\nsee /ho|me/someone/x\n"), "add notes")
        self.commit("a\nbench7", "fine\n", "add a name with a newline in it")
        status, out = self.scan("--commits", "HEAD~2..HEAD")
        found = [line[13:] for line in out.splitlines()[:-1]]
        self.assertEqual((status, sorted(found)),
                         (1, ["path 1: listed word", "path 1: listed word", "path 1:2: home path"]))
        self.assertNotIn("bench7", out)
        self.assertNotIn("notes", out)

    def test_a_link_target_is_never_patch_text(self):
        # a trailer's shape, which a patch's own text may keep
        os.symlink(fixture("Cc: someone@|mail.org"), self.dir / "readme.patch")
        self.git("add", "readme.patch")
        self.git("commit", "-q", "-m", "add link")
        status, out = self.scan("--commits", "HEAD~1..HEAD")
        self.assertEqual((status, out.splitlines()[0][13:]), (1, "path 1:1: e-mail address"))

    def test_pull_request_title_body_and_branch(self):
        event = self.dir / "event.json"
        event.write_text(json.dumps({"pull_request": {"title": "Fix", "body": "ok\nseen on Bench7",
                                                      "head": {"ref": "fix-bench7"}}}))
        status, out = self.scan("--event", str(event))
        self.assertEqual(out.splitlines()[:2], ["pull request body:2: listed word",
                                                "pull request branch: listed word"])


class ProductPathTests(unittest.TestCase):
    """The board's declared folders are public; a path near one is still a scratch path."""

    def test_a_declared_path_is_the_product(self):
        products = ("/data/etc/", "/data/log/")
        for line in ("/data/etc/avb/local.env", "/data/log/failed-boot/x"):
            self.assertIsNone(privacy.shape(line, products=products), line)

    def test_a_near_miss_is_still_flagged(self):
        products = ("/data/etc/", "/data/log/")
        for line in (fixture("/da|ta/etcx/a"), fixture("/da|ta-2/etc/a"),
                     fixture("/da|ta/logs/x/"), fixture("/da|ta/et/c/")):
            self.assertEqual(privacy.shape(line, products=products), "scratch path", line)

    def test_a_path_that_leaves_its_folder_is_flagged(self):
        products = ("/data/etc/", "/data/log/", "/data/feedback/")
        for line in (fixture("/da|ta/etc/../x/"), fixture("/da|ta/log/../lab/tmp/x"),
                     fixture("/da|ta/feedback/./../lab/x/"), fixture("cp '/da|ta/etc/./../x/y' ."),
                     fixture("/da|ta/etc/a /da|ta-2/x/y"), fixture("/da|ta/etc/a:/da|ta/../x/")):
            self.assertEqual(privacy.shape(line, products=products), "scratch path", line)

    def test_a_declared_folder_excuses_its_path_only(self):
        products = ("/data/etc/", "/data/log/")
        listed = {kind: set() for kind in privacy.KINDS} | {"word": {privacy.digest("bench7")}}
        for line, rule in (("/data/etc/bench7/x", "listed word"),
                           (fixture("/data/log/x 192.|168.1.2"), "private IPv4 address"),
                           (fixture("/data/etc/a /ho|me/someone/b"), "home path")):
            found = privacy.findings([privacy.Line("path 1:1", line, "a.txt")], listed, products)
            self.assertEqual(list(found), [("path 1:1", rule)], line)

    def test_a_bad_declaration_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "paths"
            name = path.name
            for bad in (fixture("/da|ta/"), fixture("da|ta/etc/"), fixture("/da|ta/etc"),
                        fixture("/da|ta/*/"), fixture("/da|ta-2/x/"), fixture("/da|ta/../x/"),
                        fixture("/da|ta/./x/"), fixture("/da|ta/etc/../x/"), "/srv/etc/",
                        fixture("/da|ta/192.|168.1.2/")):
                path.write_text("# c\n/data/etc/\n" + bad + "\n")
                with self.assertRaisesRegex(SystemExit, rf"{name}:3: expected"):
                    privacy.load_product_paths(path)

    def test_the_bsp_declares_its_own(self):
        self.assertEqual(privacy.PRODUCT_PATHS, ROOT / "tools" / "privacy-product-paths")
        self.assertEqual(privacy.load_product_paths(privacy.PRODUCT_PATHS),
                         ("/data/etc/", "/data/log/", "/data/feedback/"))

    def test_a_missing_list_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit):
                privacy.load_product_paths(Path(tmp) / "none")


class TreeTests(RepoCase):
    """--tree reads a revision's paths, text, link targets and binary files' readable text, and holds
    its binary files and submodules to the asset list."""

    def setUp(self):
        super().setUp()
        self.assets = self.dir / "assets"
        self.assets.write_text("# none yet\n")

    def tree(self):
        return self.scan("--tree", "HEAD", "--assets", str(self.assets))

    def add_bytes(self, name, data):
        (self.dir / name).write_bytes(data)
        self.git("add", name)
        self.git("commit", "-q", "-m", f"add {name}")

    @staticmethod
    def summary(found, binaries=0, submodules=0):
        return (f"check_privacy: {found} finding(s); {binaries} binary file(s) byte-scanned, "
                f"{submodules} submodule(s)")

    def test_every_tracked_line_and_never_the_text(self):
        self.commit("a.txt", "fine\n" + fixture("see /ho|me/someone/x\n"), "add a")
        self.commit("b.txt", "bench7 here\n", "add b")
        status, out = self.tree()
        lines = out.splitlines()
        self.assertEqual(status, 1)
        self.assertIn("path 1:2: home path", lines)
        self.assertIn("path 2:1: listed word", lines)
        self.assertNotIn("someone", out)
        self.assertNotIn("bench7", out)
        self.assertEqual(lines[-1], self.summary(2))

    def test_a_name_is_read_and_never_printed(self):
        self.commit("bench7-notes.txt", "fine\n", "add notes")
        status, out = self.tree()
        self.assertEqual((status, out.splitlines()[0]), (1, "path 1: listed word"))
        self.assertNotIn("bench7", out)

    def test_a_private_name_is_numbered_in_its_lines_too(self):
        self.commit("a.txt", "fine\n", "add a")
        self.commit("bench7-notes.txt", fixture("fine\nsee /ho|me/someone/x\n"), "add notes")
        self.commit("c\nbench7", "fine\n", "add a name with a newline in it")
        status, out = self.tree()
        self.assertEqual(out.splitlines(), ["path 2: listed word", "path 3: listed word", "path 2:2: home path",
                                            self.summary(3)])
        self.assertNotIn("bench7", out)
        self.assertNotIn("notes", out)

    def test_a_link_target_is_read(self):
        os.symlink(fixture("/ho|me/someone/build"), self.dir / "out")
        self.git("add", "out")
        self.git("commit", "-q", "-m", "add link")
        status, out = self.tree()
        self.assertEqual(status, 1)
        self.assertIn("path 1:1: home path", out.splitlines())

    def test_a_link_target_is_never_patch_text(self):
        # a trailer's shape, which a patch's own text may keep
        os.symlink(fixture("Cc: someone@|mail.org"), self.dir / "readme.patch")
        self.commit("b.patch", fixture("Signed-off-by: x <someone@|mail.org>\n"), "add a patch")
        self.git("add", "readme.patch")
        self.git("commit", "-q", "-m", "add link")
        status, out = self.tree()
        self.assertEqual(out.splitlines()[:-1], ["path 2:1: e-mail address"])

    def test_a_binary_file_is_read_for_its_text(self):
        home = fixture("see /ho|me/someone/x")
        self.add_bytes("a.bin", b"\0" + home.encode())
        self.add_bytes("b.bin", home.encode("utf-16-le") + b"\0\0" + home.encode("utf-16-be"))
        self.add_bytes("c.gz", gzip.compress(home.encode(), mtime=0))
        self.add_bytes("d.bin", b"\0" + fixture("someone@|mail.org").encode())  # compiled upstream mail
        status, out = self.tree()
        self.assertEqual(out.splitlines(), ["path 1 bytes: home path", "path 2 bytes: home path",
                                            "path 3 bytes: home path", "path 1: unlisted binary",
                                            "path 2: unlisted binary", "path 3: unlisted binary",
                                            "path 4: unlisted binary",
                                            self.summary(7, binaries=4)])

    def test_a_listed_binary_and_a_changed_one(self):
        self.add_bytes("a.bin", b"\0first")
        self.add_bytes("b.bin", b"\0first")
        digest = hashlib.sha256(b"\0first").hexdigest()
        self.assets.write_text(f"# reviewed\nbinary {digest} a.bin\nbinary {digest} c.bin\n")
        self.assertEqual(self.tree()[1].splitlines()[0], "path 2: unlisted binary")
        self.add_bytes("a.bin", b"\0second")
        self.assertEqual(self.tree()[1].splitlines()[:2], ["path 1: unlisted binary", "path 2: unlisted binary"])

    def test_a_gzip_file_that_does_not_inflate_is_a_finding(self):
        whole = gzip.compress(b"fine text", mtime=0)
        self.add_bytes("a.gz", whole[:-12] + b"\0")
        self.assertEqual(self.tree()[1].splitlines()[0], "path 1: binary not read in full")

    def test_a_submodule_is_named_and_listed(self):
        pin = subprocess.run([*GIT, "-C", self.dir, "rev-parse", "HEAD"], capture_output=True,
                             text=True).stdout.strip()
        self.git("update-index", "--add", "--cacheinfo", f"160000,{pin},bench7-sub")
        self.git("update-index", "--add", "--cacheinfo", f"160000,{pin},lib")
        self.git("commit", "-q", "-m", "add two submodules")
        self.assets.write_text(f"submodule {pin} lib\nsubmodule {pin} other\nsubmodule {'0' * 40} bench7-sub\n")
        status, out = self.tree()
        self.assertEqual(out.splitlines(), ["path 1: listed word", "path 1: unlisted submodule",
                                            self.summary(2, submodules=2)])

    def test_a_missing_or_bad_asset_list_fails_closed(self):
        self.assets.unlink()
        with self.assertRaisesRegex(SystemExit, "no list of assets"):
            self.tree()
        for bad in ("binary 1234 a.bin", f"binary {'0' * 64}", f"blob {'0' * 64} a.bin",
                    f"submodule {'0' * 64}x a"):
            self.assets.write_text(bad + "\n")
            with self.assertRaisesRegex(SystemExit, "assets:1: expected"):
                self.tree()

    def test_the_bsp_lists_its_assets_beside_the_scanner(self):
        self.assertEqual(privacy.ASSETS, ROOT / "tools" / "privacy-assets")
        kinds = sorted(kind for kind, _id, _path in privacy.load_assets())
        self.assertEqual((kinds.count("binary"), kinds.count("submodule")), (18, 1))

    def test_the_revision_not_the_checkout(self):
        self.commit("a.txt", "fine\n", "add a")
        (self.dir / "a.txt").write_text(fixture("/ho|me/someone/x\n"))
        self.assertEqual(self.tree()[0], 0)
        with self.assertRaises(SystemExit):
            self.scan("--tree", "nowhere")

    def test_the_given_paths_replace_the_bsp_list(self):
        # the test grants a folder of its own and leaves out /data/log/, one of the BSP's
        self.commit("c.txt", fixture("/da|ta/tst/avb/x\n/data/log/x\n"), "add c")
        (self.dir / "paths").write_text(fixture("/da|ta/tst/\n"))
        status, out = self.scan("--tree", "HEAD", "--assets", str(self.assets),
                                "--product-paths", str(self.dir / "paths"))
        self.assertEqual((status, out.splitlines()[0]), (1, "path 1:2: scratch path"))
        self.assertEqual(self.tree()[1].splitlines()[0], "path 1:1: scratch path")


class WorkflowStepTests(unittest.TestCase):
    """The privacy workflow's copy step, run as the runner runs it, against bases of each kind."""

    STEP = "- name: The scanner and its lists from the base"
    FILES = ("check_privacy.py", "privacy-words.sha256", "privacy-product-paths", "privacy-assets")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir, self.temp = Path(self.tmp.name) / "repo", Path(self.tmp.name) / "runner"
        self.temp.mkdir()
        subprocess.run([*GIT, "init", "-q", self.dir], check=True)

    def tearDown(self):
        self.tmp.cleanup()

    def step_script(self):
        """The step's run: | block, as the workflow file holds it."""
        lines = (ROOT / ".github" / "workflows" / "privacy.yml").read_text().splitlines()
        start = next(n for n, line in enumerate(lines) if line.strip().startswith(self.STEP))
        run = next(n for n in range(start, len(lines)) if lines[n].strip() == "run: |")
        indent = len(lines[run + 1]) - len(lines[run + 1].lstrip())
        body = []
        for line in lines[run + 1:]:
            if line.strip() and len(line) - len(line.lstrip()) < indent:
                break
            body.append(line[indent:])
        return "\n".join(body) + "\n"

    def commit(self, files):
        """A commit whose tools/ holds files {name: text}, and nothing else; its object id."""
        tools = self.dir / "tools"
        tools.mkdir(exist_ok=True)
        for old in tools.iterdir():
            old.unlink()
        for name, text in files.items():
            (tools / name).write_text(text)
        subprocess.run([*GIT, "-C", self.dir, "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", self.dir, "commit", "-q", "--allow-empty", "-m", "tools"], check=True)
        return subprocess.run([*GIT, "-C", self.dir, "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()

    def run_step(self, base):
        env = dict(os.environ, BASE=base, RUNNER_TEMP=str(self.temp))
        return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", self.step_script()],
                              cwd=self.dir, env=env, capture_output=True, text=True).returncode

    def copied(self):
        return {path.name: path.read_text() for path in self.temp.iterdir()}

    def test_a_base_from_before_the_lists(self):
        base = self.commit({"check_privacy.py": "base scanner", "privacy-words.sha256": "base words"})
        self.commit({name: "head" for name in self.FILES})
        self.assertEqual(self.run_step(base), 0)
        self.assertEqual(self.copied(), {"check_privacy.py": "base scanner", "privacy-words.sha256": "base words"})

    def test_a_complete_base_and_a_head_that_differs(self):
        base = self.commit({name: f"base {name}" for name in self.FILES})
        self.commit({name: "head" for name in self.FILES})
        self.assertEqual(self.run_step(base), 0)
        self.assertEqual(self.copied(), {name: f"base {name}" for name in self.FILES})

    def test_a_base_without_its_words_fails(self):
        base = self.commit({"check_privacy.py": "base scanner"})
        self.commit({name: "head" for name in self.FILES})
        self.assertNotEqual(self.run_step(base), 0)
        self.assertNotIn("head", self.copied().values())

    def test_an_unavailable_base_fails(self):
        self.commit({name: "head" for name in self.FILES})
        self.assertNotEqual(self.run_step("0" * 40), 0)
        self.assertEqual(self.copied(), {})

    def test_a_scanner_without_the_list_it_reads_fails_the_scan(self):
        scanner = (ROOT / "tools" / "check_privacy.py").read_text()
        base = self.commit({"check_privacy.py": scanner, "privacy-words.sha256": "# none\n"})
        head = self.commit({name: "head" for name in self.FILES})
        self.assertEqual(self.run_step(base), 0)
        scan = subprocess.run([sys.executable, self.temp / "check_privacy.py", "--words",
                               self.temp / "privacy-words.sha256", "--commits", f"{base}..{head}"],
                              cwd=self.dir, capture_output=True, text=True)
        self.assertNotEqual(scan.returncode, 0)
        self.assertIn("no list of product paths", scan.stderr)


if __name__ == "__main__":
    unittest.main()
