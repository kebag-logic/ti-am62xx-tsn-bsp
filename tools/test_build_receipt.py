#!/usr/bin/env python3
"""tools/build-receipt.py: what the receipt holds, on stand-in folders."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_receipt", ROOT / "tools" / "build-receipt.py")
receipt = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(receipt)
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
public_receipt = receipt.check_image_files.public_receipt
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def files(root, *names):
    for name in names:
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


def repository(folder):
    subprocess.run([*GIT, "init", "-q", folder], check=True)
    (Path(folder) / "tracked").write_text("x\n")
    subprocess.run([*GIT, "-C", folder, "add", "tracked"], check=True)
    subprocess.run([*GIT, "-C", folder, "commit", "-qm", "c"], check=True)


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_images_are_this_versions_outputs(self):
        files(self.dir, "bosphorus-1.0.2.raucb", "bosphorus-1.0.1.raucb", "sd/sdcard-1.0.2.img",
              "receipt-1.0.2.json", "work-1.0.2/raucb/rootfs-1.0.2.tar.gz", "sd/build-receipt.json")
        self.assertEqual(receipt.images(self.dir, "1.0.2"),
                         {"bosphorus-1.0.2.raucb": EMPTY_SHA256, "sd/sdcard-1.0.2.img": EMPTY_SHA256})

    def test_release_records_its_output_folder_and_checkouts(self):
        out = self.dir / "release" / "buildroot-x"
        out.mkdir(parents=True)
        state = {"bsp": {"head": "h", "status": []}, "buildroot": {"head": "b", "status": ["!! dl/"]}}
        (out / "kl-release-checkouts.json").write_text(json.dumps(state))
        (out / "kl-release-loaders.json").write_text(json.dumps({"pb2": {"folder": "/l/pb2", "files": {}},
                                                                 "sk": {"folder": "/l/sk", "files": {}}}))
        self.assertEqual(receipt.release(out), {"output_dir": str(out.resolve()), "checkouts": state,
                                                "loader_folders": {"pb2": "/l/pb2", "sk": "/l/sk"}})
        # a release output without what make release's checks found stops the receipt
        for name in ("kl-release-checkouts.json", "kl-release-loaders.json"):
            with self.subTest(name=name):
                kept = (out / name).read_text()
                (out / name).unlink()
                with self.assertRaises(SystemExit):
                    receipt.release(out)
                (out / name).write_text(kept)

    def test_raucb_payload_leaves_out_the_signature(self):
        bundle = self.dir / "b.raucb"
        bundle.write_bytes(b"payload" + b"SIG" + struct.pack(">Q", 3))
        self.assertEqual(receipt.raucb_payload_sha256(bundle), hashlib.sha256(b"payload").hexdigest())

    def test_loader_folders_with_one_base_name_keep_apart(self):
        files(self.dir, "pb2/loaders/tiboot3.bin", "sk/loaders/tiboot3.bin")
        pb2, sk = self.dir / "pb2" / "loaders", self.dir / "sk" / "loaders"
        self.assertEqual(sorted(receipt.loaders([pb2, sk, pb2])),
                         ["pb2/loaders/tiboot3.bin", "sk/loaders/tiboot3.bin"])
        self.assertEqual(list(receipt.loaders([pb2])), ["loaders/tiboot3.bin"])

    def release_loaders(self):
        """Each board's loader folder as make release's check found it, before the build: its pinned files."""
        out, found, pins = self.dir / "release" / "buildroot-x", {}, {}
        out.mkdir(parents=True)
        for board in ("pb2", "sk"):
            folder = self.dir / f"loaders-{board}"
            folder.mkdir()
            files = {}
            for name in ("tiboot3.bin", "tispl.bin", "u-boot.img"):
                (folder / name).write_text(f"{board} {name}")
                files[name] = hashlib.sha256(f"{board} {name}".encode()).hexdigest()
            found[board] = {"folder": str(folder.resolve()), "files": files}
            pins[f"res/sdcard/{board}-loaders.sha256"] = files
        (out / "kl-release-loaders.json").write_text(json.dumps(found))
        pinned = mock.patch.object(receipt.release_guard, "pinned", side_effect=pins.__getitem__)
        pinned.start()
        self.addCleanup(pinned.stop)
        return out, self.dir / "loaders-pb2", self.dir / "loaders-sk"

    @unittest.skipIf(os.geteuid() == 0, "SKIPPED: root lists a search-only folder")
    def test_a_release_records_each_boards_pinned_loaders_by_name(self):
        # a folder that can be searched but not listed once gave no SK loader at all; a stray file never ships
        out, pb2, sk = self.release_loaders()
        (sk / "notes.txt").write_text("not a loader")
        sk.chmod(0o111)
        try:
            found = receipt.inputs(self.dir, [pb2, sk], out)["loaders"]
        finally:
            sk.chmod(0o755)
        self.assertEqual(sorted(found), [f"{board}/{name}" for board in ("pb2", "sk")
                                         for name in ("tiboot3.bin", "tispl.bin", "u-boot.img")])
        self.assertEqual(found["sk/u-boot.img"], hashlib.sha256(b"sk u-boot.img").hexdigest())

    def test_a_release_loader_changed_or_gone_since_the_check_stops_the_receipt(self):
        out, pb2, sk = self.release_loaders()
        (sk / "tispl.bin").write_text("other")
        with self.assertRaises(SystemExit) as stop:
            receipt.inputs(self.dir, [pb2, sk], out)
        self.assertIn("SK_LOADERS: tispl.bin is not the one res/sdcard/sk-loaders.sha256 pins", str(stop.exception))
        (sk / "tispl.bin").unlink()
        with self.assertRaises(SystemExit):
            receipt.inputs(self.dir, [pb2, sk], out)

    def test_a_release_receipt_takes_only_the_loader_folders_make_release_checked(self):
        out, pb2, sk = self.release_loaders()
        other = self.dir / "other"
        other.mkdir()
        for folders in ([pb2], [pb2, other], [pb2, sk, other]):
            with self.subTest(folders=[f.name for f in folders]), self.assertRaises(SystemExit) as stop:
                receipt.inputs(self.dir, folders, out)
            self.assertIn("not the loader folders make release checked", str(stop.exception))
        (out / "kl-release-loaders.json").unlink()
        with self.assertRaises(SystemExit):
            receipt.inputs(self.dir, [pb2, sk], out)

    @unittest.skipIf(os.geteuid() == 0, "SKIPPED: root lists a search-only folder")
    def test_a_loader_folder_that_cannot_be_listed_stops_a_developer_receipt(self):
        files(self.dir, "loaders/tiboot3.bin")
        (self.dir / "loaders").chmod(0o111)
        try:
            with self.assertRaises(SystemExit) as stop:
                receipt.loaders([self.dir / "loaders"])
        finally:
            (self.dir / "loaders").chmod(0o755)
        self.assertIn("read in full", str(stop.exception))

    def test_checkout_is_none_inside_another_repository(self):
        subprocess.run(["git", "init", "-q", self.dir], check=True)
        (self.dir / "linux").mkdir()
        self.assertIsNone(receipt.checkout(self.dir / "linux"))
        self.assertIsNone(receipt.checkout(self.dir / "absent"))

    def test_a_failing_git_stops_the_receipt(self):
        subprocess.run(["git", "init", "-q", self.dir], check=True)
        with self.assertRaises(SystemExit):
            receipt.checkout(self.dir)  # no commit yet

    def test_a_tree_without_git_stops_the_receipt(self):
        files(self.dir, "images/x-1.img")
        with mock.patch.object(receipt, "ROOT", self.dir), \
                mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1"}), \
                self.assertRaises(SystemExit):
            receipt.receipt("1", self.dir / "images", self.dir, self.dir, [])

    def test_untracked_files_are_changes(self):
        repository(self.dir)
        files(self.dir, "overlay/etc/new", "images/x-1.img")
        (self.dir / ".gitignore").write_text("images/\n")
        with mock.patch.object(receipt, "ROOT", self.dir), \
                mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1"}):
            content = receipt.receipt("1", self.dir / "images", self.dir / "br", self.dir, [])
        self.assertEqual(content["bsp"]["changes"], ["?? .gitignore", "?? overlay/"])
        self.assertEqual(content["images"], {"x-1.img": EMPTY_SHA256})
        self.assertNotIn("release", content)
        # make release's: its output folder and the checkouts it found
        out = self.dir / "release-out"
        files(out, "kl-release-checkouts.json")
        (out / "kl-release-checkouts.json").write_text('{"bsp": {"head": "h"}}')
        (out / "kl-release-loaders.json").write_text("{}")
        with mock.patch.object(receipt, "ROOT", self.dir), \
                mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": "1"}):
            content = receipt.receipt("1", self.dir / "images", self.dir / "br", self.dir, [], out)
        self.assertEqual(content["release"], {"output_dir": str(out.resolve()), "checkouts": {"bsp": {"head": "h"}},
                                              "loader_folders": {}})
        # the published receipt takes each fact under the name and of the type this one writes it
        sources = public_receipt.publication("1").values()
        content["dashboard_check"]["checked"] = {source: EMPTY_SHA256 for source in sources}
        content["raucb_payloads"] = {source: EMPTY_SHA256 for source in sources if source.endswith(".raucb")}
        content["host"]["programs"] = dict.fromkeys(content["host"]["programs"], "/usr/bin/x")
        content["inputs"]["loaders"] = {f"{board}/{name}": digest for board in ("pb2", "sk")     # a release's
                                      for name, digest in receipt.release_guard.pinned(f"res/sdcard/{board}-loaders.sha256").items()}
        published = json.loads(public_receipt.derive(content))
        self.assertEqual(published["bsp"]["commit"], content["bsp"]["commit"])
        # each tool by its name and the version its real line printed on this host, or why it has none
        for part, lines in content["tools"].items():
            for name, line in lines.items():
                shown = published["tools"][part][name]
                if line == "not found" or line.startswith("exit "):
                    self.assertEqual(shown, line)
                else:
                    self.assertEqual(shown.split(" ")[0], name)
                    self.assertIn(shown.split(" ", 1)[1], line)
        self.assertFalse(published["bsp"]["clean"])

    def test_tool_version_tells_missing_from_failing(self):
        self.assertEqual(receipt.tool_version(self.dir / "absent", []), "not found")
        self.assertEqual(receipt.tool_version("false", []), "exit 1")

    def test_empty_version_or_missing_images_is_refused(self):
        common = ["--br-src", "b", "--br-host", "h"]
        with mock.patch("sys.stderr"):
            for argv in (["--version", "", "--images", str(self.dir)],
                         ["--version", "1", "--images", str(self.dir / "absent")]):
                with self.assertRaises(SystemExit):
                    receipt.main(argv + common)

    def test_written_next_to_the_images_the_same_twice(self):
        images, loaders = self.dir / "images", self.dir / "pb2-loaders"
        files(images, "bosphorus-1.raucb")
        (images / "bosphorus-1.raucb").write_bytes(b"p" + struct.pack(">Q", 0))
        files(loaders, "tiboot3.bin", "tispl.bin", "u-boot.img")
        argv = ["--version", "1", "--images", str(images), "--br-src", str(self.dir / "br"),
                "--br-host", str(self.dir / "host"), "--loaders", str(loaders)]
        written = []
        with mock.patch.dict(os.environ, {"BUILD_CONTAINER": "localhost/bsp-build:x"}):
            for _ in range(2):
                with mock.patch("sys.stdout"):
                    receipt.main(argv)
                written.append((images / "receipt-1.json").read_bytes())
        self.assertEqual(written[0], written[1])
        content = json.loads(written[0])
        self.assertEqual(list(content["images"]), ["bosphorus-1.raucb"])
        self.assertEqual(content["raucb_payloads"], {"bosphorus-1.raucb": hashlib.sha256(b"p").hexdigest()})
        self.assertEqual(sorted(content["inputs"]["loaders"]),
                         ["pb2-loaders/tiboot3.bin", "pb2-loaders/tispl.bin", "pb2-loaders/u-boot.img"])
        self.assertIsNone(content["inputs"]["buildroot_tree"])
        self.assertEqual(content["host"]["container"], "localhost/bsp-build:x")
        self.assertEqual(sorted(content["host"]["programs"]), ["passwd", "rsh", "xauth"])
        self.assertRegex(content["host"]["utc_offset"], r"^[+-]\d{4}$")
        self.assertIsInstance(content["bsp"]["source_date_epoch"], int)
        self.assertEqual(set(content["tools"]["buildroot"].values()), {"not found"})
        self.assertEqual(content["tools"]["host"]["python3"].split()[0], "Python")


if __name__ == "__main__":
    unittest.main()
