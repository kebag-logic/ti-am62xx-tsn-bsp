# SPDX-License-Identifier: Apache-2.0
"""The first boots of a new entity model beside the previous model's journal.

usage (inside run-netns-model-change.sh):
  model-change.py <milan-ctrld> <entity.conf> [<previous milan-ctrld> <its entity.conf>]

Each case starts milan-ctrld on a directory where this model's journal is
absent and the previous model's is present (with its binding log and MAAP
file), and a controller talks AECP to it:

  1. it starts, answers, and has the model's default entity_name: the previous
     settings are not carried; its log names the previous journal once, as a
     warning;
  2. SET_NAME is saved: after a restart the name is back, and nothing is
     logged about the previous journal again;
  3. the previous model's files are byte for byte as they were, so a fallback
     to the image that wrote them finds them; with that image's milan-ctrld
     given, it boots on them and has its own name back.

Cases: the previous model's journal by model name; a provisioned board's
journal-soc-<id>-<previous model>.bin, as the previous image names it; a
provisioned board's fixed journal-soc-<id>.bin, which the image before that
one wrote; the previous model's journal beside a 24-channel one that an
earlier model carried long ago and left in place (not carried again: it is
older).

A board this model's image boots first (no journal of an earlier model's):
the images before this one each get their own journal, created erased, so a
fallback to any starts on it, as a blank state, instead of finding this
model's journal in its scan (the oldest would refuse to start); this model's
settings stay. Three of them before a model of one stream port each way
(0x024B4C4250420205, 0x024B4C534B000105), two before one of four.

Whatever is on disk, milan-ctrld starts: beside a torn journal of the previous
model, a damaged 24-channel journal (carried into a model of four stream ports
each way, named and left as it is by a model of one), a fixed name that is a
symbolic link, and an orphan binding log of this model's beside no journal.
"""
import os
from pathlib import Path
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time

CTRLD, CONFIG = sys.argv[1:3]
OLD_CTRLD, OLD_CONFIG = (sys.argv[3:5] + ["", ""])[:2]
SLOT = 327680
CONTROLLER = 0x0011223344556677
READ_DESCRIPTOR, SET_NAME, GET_NAME = 0x0004, 0x0010, 0x0011
GET_AUDIO_MAP, ADD_AUDIO_MAPPINGS, REMOVE_AUDIO_MAPPINGS = 0x002B, 0x002C, 0x002D
STREAM_PORT_INPUT, STREAM_PORT_OUTPUT = 0x000E, 0x000F


def model_of(path):
    conf = dict(l.split("=", 1) for l in Path(path).read_text().splitlines() if l and not l.startswith("#"))
    return int(conf["entity_model_id"], 0)


MODEL = model_of(CONFIG)
PREVIOUS = MODEL - 1
if OLD_CONFIG:
    PREVIOUS = model_of(OLD_CONFIG)
OLDER = PREVIOUS - 1                    # the model before it
# One stream port each way (...05) carries no 24-channel journal: it names one and leaves it. Its images before it are
# three, the oldest the one that keeps a provisioned board's fixed name (...02); four ports (...04), two, the older that.
ONE_PORT = (MODEL & 0xFF) >= 5
FIXED = OLDER - 1 if ONE_PORT else OLDER
CH24 = 0x024B4C4250420101
failed = 0


def check(ok, what, detail=""):
    global failed
    print(f"[{'PASS' if ok else 'FAIL'}] {what}" + (f": {detail}" if detail else ""))
    failed += not ok
    return ok


def journal_of(model):
    # a KLJ3 container header of milan-ctrld's entity on the controller port (its entity_id from the port's MAC,
    # 02:00:00:0c:00:01) for model, over bytes that are no valid container: a journal to be recognised by
    h = struct.pack("<5IQQI", 0x334a4c4b, 0x30000, 7, 0, 44, 0x020000FFFE0C0001, model, 3)
    return (h + bytes(range(256)) * 8).ljust(2 * SLOT, b"\xff")


class Ctrld:
    def __init__(self, binary, config, journal, log):
        self.log = log
        self.out = open(log, "a")
        # before milan-ctrld starts: a first announcement sent before the socket is there would be lost
        self.sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x22F0))
        self.sock.bind(("ctrl-peer", 0))
        self.proc = subprocess.Popen([binary, "-i", "controller", "-g", "none", "-N", str(journal), "-n", "-e",
                                      config, "-d", "/model-change-dp", "-m", "/model-change-media"],
                                     stdout=self.out, stderr=self.out)
        self.mac, self.entity = self.adp() or (None, None)
        self.seq = 0x1000

    def adp(self, timeout=15):
        """The first ENTITY_AVAILABLE's sender and entity. Two of them are up to 9 s apart (Milan v1.2 Table 5.50: 5 s
        and a random delay of up to 4 s), so the wait outlasts a lost one."""
        end = time.monotonic() + timeout
        while time.monotonic() < end and self.proc.poll() is None:
            if select.select([self.sock], [], [], 0.1)[0]:
                f = self.sock.recv(2048)
                if f[12:14] == b"\x22\xf0" and f[14] == 0xFA and f[15] & 0x0F == 0:
                    return f[6:12], int.from_bytes(f[18:26], "big")
        return None

    def command(self, cmd, payload, timeout=3):
        if self.mac is None:
            return None, b""
        self.seq += 1
        pdu = struct.pack(">BBHQQHH", 0xFB, 0x00, 12 + len(payload), self.entity, CONTROLLER, self.seq, cmd) + payload
        self.sock.send(self.mac + self.sock.getsockname()[4] + b"\x22\xf0" + pdu)
        end = time.monotonic() + timeout
        while time.monotonic() < end and self.proc.poll() is None:
            if select.select([self.sock], [], [], 0.1)[0]:
                f = self.sock.recv(2048)
                if (f[12:14] == b"\x22\xf0" and f[14] == 0xFB and f[15] & 0x0F == 1 and
                        int.from_bytes(f[26:34], "big") == CONTROLLER and int.from_bytes(f[34:36], "big") == self.seq):
                    return f[16] >> 3, f[38:]
        return None, b""

    def name(self):
        status, p = self.command(GET_NAME, struct.pack(">HHHH", 0, 0, 0, 0))
        return p[8:72].split(b"\0", 1)[0].decode() if status == 0 else None

    def set_name(self, text):
        status, _ = self.command(SET_NAME, struct.pack(">HHHH", 0, 0, 0, 0) + text.encode().ljust(64, b"\0"))
        return status == 0

    def map_edit(self, cmd, port_type, rows):
        status, _ = self.command(cmd, struct.pack(">HHHH", port_type, 0, len(rows), 0)
                                 + b"".join(struct.pack(">HHHH", *r) for r in rows))
        return status

    def map_page(self, port_type, index):
        """GET_AUDIO_MAP of a port's map_index: its rows, None unless SUCCESS (IEEE 1722.1-2021 7.4.44)."""
        status, p = self.command(GET_AUDIO_MAP, struct.pack(">HHHH", port_type, 0, index, 0))
        if status != 0 or len(p) < 12:
            return None
        return [struct.unpack_from(">HHHH", p, 12 + 8 * k) for k in range(struct.unpack_from(">H", p, 8)[0])]

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        self.sock.close()
        self.out.close()


def files(paths):
    return {p.name: p.read_bytes() for p in paths if p.exists()}


def run(case, d, old, new, ch24, written_by=PREVIOUS):
    print(f"--- {case}")
    log = d / "ctrld.log"
    before = None
    real = OLD_CTRLD and written_by == PREVIOUS
    if real:
        # the previous image, as it ran before the update: its own journal, its own name in it
        c = Ctrld(OLD_CTRLD, OLD_CONFIG, old, log)
        check(c.set_name("Before update"), f"{case}: the previous image saves its name")
        time.sleep(1.0)
        c.stop()
    else:
        old.write_bytes(journal_of(written_by))
        (d / f"{old.name}.bindings").write_bytes(bytes(range(256)) * 5)
        (d / f"{old.name}.maap").write_bytes(bytes(range(128)) * 10)
    if ch24:
        # a 24-channel journal the previous image carried long ago and left in place: older than its own
        (d / f"journal-{CH24:X}.bin").write_bytes(journal_of(CH24))
    previous = sorted(p for p in d.iterdir() if p.name.startswith(old.name) or p.name.startswith("journal-24B"))
    before = files(previous)
    mark = log.stat().st_size if log.exists() else 0

    c = Ctrld(CTRLD, CONFIG, new, log)
    default = c.name()
    check(default is not None, f"{case}: the new model starts and answers AECP GET_NAME", repr(default))
    check(default == FACTORY, f"{case}: on its defaults, the factory entity_name {FACTORY!r}, the previous "
          "settings not carried", repr(default))
    check(c.set_name("After update"), f"{case}: SET_NAME ENTITY")
    time.sleep(1.0)
    c.stop()
    text = log.read_text()[mark:]
    named = [l for l in text.splitlines() if old.name in l and "does not carry" in l]
    check(len(named) == 1, f"{case}: one warning naming the previous journal", named[0] if named else text[-500:])
    check(new.exists(), f"{case}: this model's own journal created")

    mark = log.stat().st_size
    c = Ctrld(CTRLD, CONFIG, new, log)
    check(c.name() == "After update", f"{case}: after a restart, the name saved")
    c.stop()
    again = [l for l in log.read_text()[mark:].splitlines() if "does not carry" in l]
    check(not again, f"{case}: the second boot says nothing of the previous journal", "; ".join(again))

    check(files(previous) == before, f"{case}: the previous model's files byte for byte as they were",
          ", ".join(sorted(before)))
    if real:
        mark = log.stat().st_size
        c = Ctrld(OLD_CTRLD, OLD_CONFIG, old, log)
        check(c.name() == "Before update", f"{case}: a fallback to the previous image: its own name back")
        c.stop()
    if failed:
        print(log.read_text()[-3000:])


def fresh(case, d, new, previous, *older):
    print(f"--- {case}")
    log = d / "ctrld.log"
    c = Ctrld(CTRLD, CONFIG, new, log)
    check(c.name() is not None, f"{case}: the new model starts and answers AECP GET_NAME")
    check(c.set_name("After update"), f"{case}: SET_NAME ENTITY")
    time.sleep(1.0)
    c.stop()
    blank = previous.exists() and previous.read_bytes() == b"\xff" * 2 * SLOT
    check(blank, f"{case}: an erased journal for the previous image, {previous.name}")
    for earlier in older:
        blank = earlier.exists() and earlier.read_bytes() == b"\xff" * 2 * SLOT
        check(blank, f"{case}: and one for an image before it, {earlier.name}")
    if OLD_CTRLD:
        mark = log.stat().st_size
        c = Ctrld(OLD_CTRLD, OLD_CONFIG, previous, log)
        name = c.name()
        c.stop()
        check(name is not None, f"{case}: a fallback to the previous image starts on it", log.read_text()[mark:][-800:])
    c = Ctrld(CTRLD, CONFIG, new, log)
    check(c.name() == "After update", f"{case}: back on this image, its name saved")
    c.stop()
    if failed:
        print(log.read_text()[-3000:])


def starts(case, d, new, files_kept, said):
    print(f"--- {case}")
    log = d / "ctrld.log"
    before = {p: (os.readlink(p) if p.is_symlink() else p.read_bytes()) for p in files_kept}
    c = Ctrld(CTRLD, CONFIG, new, log)
    name = c.name()
    c.stop()
    text = log.read_text()
    check(name is not None, f"{case}: milan-ctrld starts and answers AECP GET_NAME", text[-800:])
    if said:
        check(said in text, f"{case}: its log says {said!r}")
    after = {p: (os.readlink(p) if p.is_symlink() else p.read_bytes()) for p in files_kept}
    check(after == before, f"{case}: left as they were", ", ".join(p.name for p in files_kept))


def torn(d):
    previous, ch24 = d / f"journal-{PREVIOUS:X}.bin", d / f"journal-{CH24:X}.bin"
    previous.write_bytes(journal_of(PREVIOUS)[:100])
    ch24.write_bytes(journal_of(CH24))
    return [previous, ch24]


def damaged_24(d):
    # a 24-channel journal with no valid container: the carry fails, and the old file stays for its image
    ch24 = d / f"journal-{CH24:X}.bin"
    ch24.write_bytes(journal_of(CH24))
    return [ch24]


def symlink(d):
    fixed = d / "journal-soc-0a1b2c3d4e5f.bin"
    fixed.symlink_to("elsewhere.bin")
    return [fixed]


def orphan(case, d):
    # an orphan binding log of this model's, beside no journal: the daemon starts on its defaults, warns of nothing,
    # and the log stays its own, all zeros, no binding in it
    print(f"--- {case}")
    bindings = d / f"journal-{MODEL:X}.bin.bindings"
    bindings.write_bytes(b"\0" * 640)
    log = d / "ctrld.log"
    c = Ctrld(CTRLD, CONFIG, d / f"journal-{MODEL:X}.bin", log)
    name = c.name()
    c.stop()
    text = log.read_text()
    check(name == FACTORY, f"{case}: milan-ctrld starts on its defaults, the factory entity_name", repr(name))
    warned = [l for l in text.splitlines() if bindings.name in l or "does not carry" in l]
    check(not warned, f"{case}: nothing logged of that file or of another model's journal", "; ".join(warned))
    data = bindings.read_bytes() if bindings.exists() else None
    check(data is not None and len(data) > 0 and data == b"\0" * len(data),
          f"{case}: the binding log kept as this model's, all zeros, no binding in it",
          "missing" if data is None else f"{len(data)} bytes, {sum(1 for x in data if x)} not zero")
    if failed:
        print(text[-3000:])


def factory_name():
    """The entity_name this model has on a board with no journal at all. No milan-mediad runs here, as at boot
    before milan-bridge.sh starts it: a controller's map edits are taken all the same (Milan v1.2 5.3.9.1, 5.3.10.1),
    and kept across a restart."""
    d = Path(tempfile.mkdtemp(prefix="model-change-"))
    journal = d / f"journal-{MODEL:X}.bin"
    try:
        c = Ctrld(CTRLD, CONFIG, journal, d / "ctrld.log")
        name = c.name()
        row = (0, 7, 7, 0)
        took = [c.map_edit(REMOVE_AUDIO_MAPPINGS, t, [row]) for t in (STREAM_PORT_INPUT, STREAM_PORT_OUTPUT)]
        time.sleep(1.0)
        c.stop()
        check(took == [0, 0], "before any milan-mediad: REMOVE_AUDIO_MAPPINGS on STREAM_PORT_INPUT 0 and "
              "STREAM_PORT_OUTPUT 0 SUCCESS", str(took))
        c = Ctrld(CTRLD, CONFIG, journal, d / "ctrld.log")
        pages = [c.map_page(t, 0) for t in (STREAM_PORT_INPUT, STREAM_PORT_OUTPUT)]
        back = [c.map_edit(ADD_AUDIO_MAPPINGS, t, [row]) for t in (STREAM_PORT_INPUT, STREAM_PORT_OUTPUT)]
        c.stop()
        check(all(p is not None and row not in p and (0, 6, 6, 0) in p for p in pages) and back == [0, 0],
              "after a restart, still no milan-mediad: both edits kept, and taken back (ADD_AUDIO_MAPPINGS SUCCESS)",
              f"{pages} {back}")
        # an earlier model's factory name, set by a controller, is that controller's name: kept as set
        former = "PocketBeagle 2 bridge"
        c = Ctrld(CTRLD, CONFIG, journal, d / "ctrld.log")
        set_ok = c.set_name(former)
        time.sleep(1.0)
        c.stop()
        c = Ctrld(CTRLD, CONFIG, journal, d / "ctrld.log")
        again = c.name()
        c.stop()
        check(set_ok and again == former, f"a controller's entity_name {former!r}, an earlier model's factory name, "
              "kept across a restart", repr(again))
        return name
    finally:
        shutil.rmtree(d, ignore_errors=True)


def scratch(run_case, *args):
    d = Path(tempfile.mkdtemp(prefix="model-change-"))
    try:
        run_case(d, *args)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def case(name, old_name, new_name, ch24=False, written_by=PREVIOUS):
    d = Path(tempfile.mkdtemp(prefix="model-change-"))
    try:
        run(name, d, d / old_name, d / new_name, ch24, written_by)
    finally:
        shutil.rmtree(d, ignore_errors=True)


FACTORY = factory_name()
check(FACTORY is not None and FACTORY != "Before update", "the factory entity_name, read on an empty directory",
      repr(FACTORY))
case("by model name", f"journal-{PREVIOUS:X}.bin", f"journal-{MODEL:X}.bin")
case("provisioned", f"journal-soc-0a1b2c3d4e5f-{PREVIOUS:X}.bin", f"journal-soc-0a1b2c3d4e5f-{MODEL:X}.bin")
case("provisioned, the fixed name of an image before", "journal-soc-0a1b2c3d4e5f.bin",
     f"journal-soc-0a1b2c3d4e5f-{MODEL:X}.bin", written_by=FIXED)
case("the journal of the model before the previous one", f"journal-{OLDER:X}.bin", f"journal-{MODEL:X}.bin",
     written_by=OLDER)
case("beside an older 24-channel journal", f"journal-{PREVIOUS:X}.bin", f"journal-{MODEL:X}.bin", ch24=True)
scratch(lambda d: fresh("fresh board", d, d / f"journal-{MODEL:X}.bin", d / f"journal-{PREVIOUS:X}.bin",
                        *[d / f"journal-{m:X}.bin" for m in range(FIXED, PREVIOUS)]))
scratch(lambda d: fresh("fresh provisioned board", d, d / f"journal-soc-0a1b2c3d4e5f-{MODEL:X}.bin",
                        d / f"journal-soc-0a1b2c3d4e5f-{PREVIOUS:X}.bin",
                        *[d / f"journal-soc-0a1b2c3d4e5f-{m:X}.bin" for m in range(FIXED + 1, PREVIOUS)],
                        d / "journal-soc-0a1b2c3d4e5f.bin"))
scratch(lambda d: starts("a torn previous journal beside a 24-channel one", d, d / f"journal-{MODEL:X}.bin",
                         torn(d), "does not carry"))
scratch(lambda d: starts("a damaged 24-channel journal alone", d, d / f"journal-{MODEL:X}.bin", damaged_24(d),
                         "does not carry" if ONE_PORT else "import into"))
scratch(lambda d: starts("a fixed name that is a symbolic link", d, d / f"journal-soc-0a1b2c3d4e5f-{MODEL:X}.bin",
                         symlink(d), "earlier image's journal"))
scratch(lambda d: orphan("an orphan binding log", d))
print(f"model-change: {'PASS' if failed == 0 else 'FAIL'} ({failed} failed)")
sys.exit(1 if failed else 0)
