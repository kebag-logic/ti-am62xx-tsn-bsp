#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""model_update_import before milan-ctrld opens its journal (model_update.h), through journal_driver: every
other model's journal beside this model's absent one is named once and left byte for byte, none carried, the
24-channel ones included (this model has one stream port each way: it starts on its defaults); each image this
model replaces gets a blank journal of its own where it has none. Independent KLJ3/BLG1 fixtures; the test
directories are kept for inspection.

usage: journal_migration.py JOURNAL_DRIVER   (JOURNAL_TEST_DIR=DIR keeps the fixtures there)"""
import binascii
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

DRIVER = ""
ROOT = None
HERE = Path(__file__).resolve().parents[1]
NEW = int(dict(line.split("=", 1) for line in (HERE / "config/entity.conf").read_text().splitlines()
               if line and not line.startswith("#"))["entity_model_id"], 0)
# the images this model replaces on its board (model_update.c replaces[]): the three before it, the oldest
# keeping a provisioned board's fixed name
PREVIOUS = (NEW - 1, NEW - 2, NEW - 3)
# the 24-channel models whose journals an earlier model carried: frozen ...383 and ...384, then ...0101
TWENTY_FOUR = (0x001BC5BBEE031383, 0x001BC5BBEE031384, 0x024B4C4250420101)
ENTITY = 0x020000FFFE000002
SLOT = 327680
# the frozen 24-channel layout (...383), with records saved in it
GROUPS = [(0,[2]),(1,[8]),(2,[4]),(10,[2]),(18,[66]),(26,[20]*5),
          (59,[8]*5),(92,[8]*5),(125,[4]*5),(158,[64,64,32,32]),
          (190,[320]*4),(222,[64]*71)]
RECORDS = [(base+i, n) for base, sizes in GROUPS for i,n in enumerate(sizes)]
SAVED = {0:b"\0\0", 2:struct.pack(">I",48000), 10:b"\0\0",
         26:struct.pack(">BBHQQ",3,0,1,0x020000FFFE000001,0x0200C0FFEE000001),
         59:bytes.fromhex("0205022000806000"), 92:bytes.fromhex("0205022000806000"),
         126:struct.pack(">I",1234567),158:struct.pack(">4H",0,0,0,0)+b"\xff"*56,
         190:struct.pack(">4H",0,0,0,0)+b"\xff"*312,
         222:b"Saved controller name".ljust(64,b"\0"),
         292:b"Clock domain name".ljust(64,b"\0")}

def frame(i,p):
    h=struct.pack(">HBBHH",0x1722,3,0,i,len(p))
    return h+struct.pack(">H",binascii.crc_hqx(h+p,0xffff))+p

def container(saved=SAVED, entity=ENTITY, seq=7, model=TWENTY_FOUR[0]):
    area=b"".join(frame(i,saved[i]) if i in saved else b"\xff"*(10+n) for i,n in RECORDS)
    area+=b"\0"*(-len(area)%4)
    h=struct.pack("<5IQQI",0x334a4c4b,0x30000,seq,len(RECORDS),44+len(area),entity,model,3)
    blob=h+area
    return (blob+struct.pack("<I",zlib.crc32(blob))).ljust(SLOT,b"\xff")

def binding(p, model=TWENTY_FOUR[0]):
    h=struct.pack("<IIQHH",0x31474c42,11,model,0,20)+p
    return (h+struct.pack("<I",zlib.crc32(h))).ljust(64,b"\0")+b"\0"*576

BLANK = b"\xff"*2*SLOT

class Migration(unittest.TestCase):
    def setUp(self):
        self.d=Path(tempfile.mkdtemp(prefix=self._testMethodName+"-",dir=ROOT))
        self.new=self.d/f"journal-{NEW:X}.bin"
    def journal(self, model, name=None, bindings=True):
        """A valid journal of `model` (and its binding log) in the test directory: its files and their bytes."""
        path=self.d/(name or f"journal-{model:X}.bin")
        path.write_bytes(container(model=model)+b"\xff"*SLOT)
        files=[path]
        if bindings:
            log=Path(str(path)+".bindings"); log.write_bytes(binding(SAVED[26], model)); files.append(log)
        return {f: f.read_bytes() for f in files}
    def run_import(self):
        p=subprocess.run([DRIVER,str(self.new)],capture_output=True,text=True)
        (self.d/"import.log").write_text(p.stdout+p.stderr)
        return p
    def untouched(self, files):
        for f, data in files.items():
            self.assertEqual(f.read_bytes(), data, f.name)
        self.assertFalse([p.name for p in self.d.iterdir() if p.name.endswith((".migrated", ".import", ".new"))])

    def test_24_channel_journals_are_not_carried(self):
        """each 24-channel model's journal, which an earlier model carried, is another model's to this one:
        named once, left byte for byte with its binding log, and this model starts on its defaults"""
        for model in TWENTY_FOUR:
            with self.subTest(model=f"{model:X}"):
                self.setUp(); files=self.journal(model)
                p=self.run_import(); out=p.stdout+p.stderr
                self.assertEqual(p.returncode,0,out)
                self.assertIn("import=0",out)
                self.assertEqual(out.count(f"journal-{model:X}.bin is model"),1,out)
                self.assertIn("does not carry",out)
                self.assertFalse(self.new.exists())
                self.untouched(files)
    def test_every_other_model_is_named_once(self):
        """the previous models' journals and a 24-channel one together: each named once, none written"""
        files={}
        for model in (TWENTY_FOUR[2],)+PREVIOUS: files|=self.journal(model)
        p=self.run_import(); out=p.stdout+p.stderr
        self.assertEqual(p.returncode,0,out)
        for model in (TWENTY_FOUR[2],)+PREVIOUS:
            self.assertEqual(out.count(f"journal-{model:X}.bin is model"),1,out)
        self.assertNotIn("created blank",out)
        self.assertFalse(self.new.exists())
        self.untouched(files)
    def test_unreadable_other_model(self):
        """another model's journal that cannot be read in full (torn, a directory, no permission) is named
        all the same: the import does not fail, and no file is touched"""
        for kind in ("short", "directory", "unreadable"):
            with self.subTest(kind=kind):
                self.setUp()
                other=self.d/f"journal-{0x1bc5bbee031380:X}.bin"
                if kind == "directory": other.mkdir()
                else: other.write_bytes(container()[:20])
                if kind == "unreadable": other.chmod(0)
                p=self.run_import(); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
                self.assertIn(f"{other.name} is model",p.stdout)
                self.assertFalse(self.new.exists())
                if kind != "directory": other.chmod(0o600); self.assertEqual(other.read_bytes(),container()[:20])
    def provisioned(self):
        return self.d/f"journal-soc-1-{NEW:X}.bin", self.d/"journal-soc-1.bin"
    def test_fixed_name_that_is_not_a_journal_file(self):
        """a provisioned board's fixed name that is a directory, a symbolic link or unreadable: named, the
        import does not fail, and it is left as it is"""
        for kind in ("directory", "symlink", "dangling", "unreadable"):
            with self.subTest(kind=kind):
                self.setUp()
                self.new, fixed = self.provisioned()
                target=self.d/"elsewhere.bin"
                if kind == "directory": fixed.mkdir()
                elif kind == "unreadable": fixed.write_bytes(b"x"); fixed.chmod(0)
                else:
                    if kind == "symlink": target.write_bytes(b"x")
                    fixed.symlink_to(target.name)
                p=self.run_import(); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
                self.assertIn(f"{fixed.name} is an earlier image's journal",p.stdout+p.stderr)
                self.assertFalse(self.new.exists())
                if kind in ("symlink","dangling"): self.assertEqual(os.readlink(fixed),target.name)
                self.assertEqual(target.exists(),kind=="symlink")
    def test_previous_models_keep_a_journal_of_their_own(self):
        """each model this one replaces gets an erased journal of its own, created once and never touched
        after, so a fallback to its image never scans the directory and finds this one"""
        previous=[self.d/f"journal-{m:X}.bin" for m in PREVIOUS]
        p=self.run_import(); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        for f in previous: self.assertEqual(f.read_bytes(),BLANK,f.name)
        self.assertEqual(p.stdout.count("created blank"),len(PREVIOUS),p.stdout)
        previous[0].write_bytes(b"its settings"); self.new.write_bytes(b"existing")
        p=self.run_import(); self.assertEqual(p.returncode,0)
        self.assertEqual(previous[0].read_bytes(),b"its settings")
        self.assertEqual(self.new.read_bytes(),b"existing")
        previous[0].unlink(); self.run_import()  # a board whose journal an earlier image of this model made
        self.assertEqual(previous[0].read_bytes(),BLANK)
        self.assertEqual(self.new.read_bytes(),b"existing")
    def test_previous_models_when_provisioned(self):
        """on a provisioned board, the oldest image keeps the fixed name, the others their own names"""
        self.new, fixed = self.provisioned()
        self.assertEqual(self.run_import().returncode,0)
        self.assertEqual(fixed.read_bytes(),BLANK)
        for m in PREVIOUS[:-1]:
            self.assertEqual((self.d/f"journal-soc-1-{m:X}.bin").read_bytes(),BLANK)
        self.assertFalse([p.name for p in self.d.iterdir() if p.name.startswith("journal-") and
                          not p.name.startswith("journal-soc-1")])
    def test_blank_journals_are_not_named(self):
        """a blank journal, as made for a previous image, holds no settings: not named, by model name and
        as a provisioned board's fixed name; one byte written in it, and it is named"""
        for provisioned in (False, True):
            with self.subTest(provisioned=provisioned):
                self.setUp()
                blank=self.d/f"journal-{PREVIOUS[0]:X}.bin"
                if provisioned: self.new, blank = self.provisioned()
                blank.write_bytes(BLANK)
                p=self.run_import(); self.assertEqual(p.returncode,0,p.stdout+p.stderr)
                self.assertNotIn("does not carry",p.stdout)
                self.assertEqual(blank.read_bytes(),BLANK)
                for f in self.d.glob("journal-*.bin"):
                    if f != blank: f.unlink()
                blank.write_bytes(b"\0"+BLANK[1:])
                p=self.run_import(); self.assertEqual(p.returncode,0)
                self.assertIn(blank.name,p.stdout)
                self.assertIn("does not carry",p.stdout)
    def test_existing_current_is_untouched(self):
        """with this model's journal there, nothing is named and no other journal is read or written"""
        files=self.journal(TWENTY_FOUR[2]); self.new.write_bytes(b"existing")
        p=self.run_import(); self.assertEqual(p.returncode,0)
        self.assertNotIn("does not carry",p.stdout)
        self.assertEqual(self.new.read_bytes(),b"existing")
        self.untouched(files)
    def test_custom_path(self):
        """an operator's -N path: the other models' journals beside it named, nothing made at the path"""
        files=self.journal(TWENTY_FOUR[0]); self.new=self.d/"operator-chosen.bin"
        p=self.run_import(); self.assertEqual(p.returncode,0,p.stdout)
        self.assertIn("does not carry",p.stdout)
        self.assertFalse(self.new.exists())
        self.untouched(files)
    def test_orphan_current_binding_log_is_left(self):
        """this model's binding log with no journal: left for milan-ctrld's store, which opens it"""
        log=Path(str(self.new)+".bindings"); log.write_bytes(b"acknowledged")
        p=self.run_import(); self.assertEqual(p.returncode,0,p.stdout)
        self.assertEqual(log.read_bytes(),b"acknowledged")
        self.assertFalse(self.new.exists())

if __name__=="__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    DRIVER = str(Path(sys.argv.pop(1)).resolve())
    ROOT = Path(os.environ["JOURNAL_TEST_DIR"]) if "JOURNAL_TEST_DIR" in os.environ else Path(tempfile.mkdtemp(prefix="journal-test-"))
    ROOT.mkdir(parents=True, exist_ok=True)
    print("fixtures:",ROOT)
    unittest.main()
