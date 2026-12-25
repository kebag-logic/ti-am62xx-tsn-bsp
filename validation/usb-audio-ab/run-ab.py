#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""run-ab.py: one image's pass through the USB audio A/B run on a bridge and its partner, as journaled transitions.

    run-ab.py BENCH LABEL [PLAN]       a run, its evidence in OUT/LABEL (refused when that exists), its plan in
                                       OUT/LABEL.plan.json, the PLAN grade.py grades it with
    run-ab.py --restore BENCH LABEL    both boards back as OUT/LABEL found them, from its journal
    run-ab.py --guard PID BENCH LABEL  (the guard unit) --restore once PID is gone, if it did not restore

A run exits with grade.py's verdict once both boards are restored: 0 CLEAN, 4 DEFECT, 5 INCOMPLETE. It exits 1
when it stopped or the boards are not as found, 2 when the bench refused it, 3 when it changed nothing.
--restore exits 0 once both boards are as found, 1 when they are not, 2 when it may not restore.

BENCH is a file of KEY=VALUE lines (bench.env.example). PLAN is a JSON file with toggle_secs and phases, as the
journal's plan record (EVIDENCE.md); without it the plan is PLAN below. README.md says what each state does.

The reservation check (LOCK_CHECK: an executable that exits 0 and names both boards' entity IDs) runs before
every board command. One rule decides every move (transition): the intent with the undo that reverses it, the
change, its read back and the reservation after it; it goes on only when all three answer yes. A probe answers
yes, no or unknown. Every stop restores: each intent's undo, newest first, then both boards checked against
what SNAPSHOT found. The run and every command it starts live in one host scope, which the guard ends before
it restores.
"""
import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import select
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time

H = os.path.dirname(os.path.abspath(__file__))
STATES = ("RESERVED", "SNAPSHOT", "STAGED", "STACK", "SIM", "FORMAT", "BOUND", "CAPTURE")
YES, NO, UNKNOWN = "yes", "no", "unknown"
COUNTERS = ("playout_underruns", "playout_placements", "playout_jumps", "usb_in_missed", "usb_out_missed",
            "listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked")
LOADS = ("none", "full", "quiet")
BRIDGE_INPUT = 1                   # the bridge's input the partner feeds; its counters are listener1's
U = "usb-audio-ab"                 # host units: U-RUN-NAME; the guard U-guard-RUN; the run's scope U-scope-RUN
RUN_UNITS = ("cap", "arecord", "aplay", "sampler", "sshcycle", "aecp", "iperf-ncm", "iperf-relay")
PROBE_EVERY = 5                    # probe 0 of a phase before a + 5, probe n >= 1 in its second a + 5 n (V11)
ENTRY = 4.0                        # a phase's load, playback and bursts read back within this much of its start
POLLERS = {"sshcycle": (10, 25), "aecp": (2, 10)}   # each load poller's period and the age its last call may have
ANCHOR_WIDTH = 0.4                 # the widest anchor (EVIDENCE.md)
KILL_WAIT = 40                     # seconds a killed command's processes may take to go (sudo's: their timeout)
QUIESCE_SECS = 120                 # seconds the guard waits for the dead runner's scope to empty
with open(os.path.join(H, "usbiso-ramp.c"), "rb") as _src:  # the reader's source hash, as its build puts it in
    READER = hashlib.sha256(_src.read()).hexdigest()[:16]    # the header (README: building)
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def phase(name, secs, play="held", load="full", bursts=0, dose_us=0, toggles=0):
    return {"name": name, "secs": secs, "play": play, "load": load, "bursts": bursts, "dose_us": dose_us,
            "toggles": toggles}


# The ladder: bursts of 0 to 1.0 ms once a second on the bridge's CPU 1 under the load; T-ALT, 60 opens and
# closes of the playback under the load; the quiet step, the same load without usb0's traffic.
PLAN = {"toggle_secs": 5, "phases": [
    phase("control", 20, load="none"),
    phase("load-start", 40),
    phase("B0", 900),
    phase("B0.3", 250, bursts=240, dose_us=300),
    phase("B0.6", 250, bursts=240, dose_us=600),
    phase("B1.0", 610, bursts=600, dose_us=1000),
    phase("playback-stop", 20, play="none"),
    phase("talt", 600, play="toggles", toggles=60),
    phase("quiet-start", 20, load="quiet"),
    phase("quiet-B1.0", 250, load="quiet", bursts=240, dose_us=1000),
]}
BENCH_KEYS = {                     # the bench file's keys: None is required
    "HOST_IF": None, "BRIDGE_LL": None, "PARTNER_LL": None, "BRIDGE_USB_SERIAL": None, "BRIDGE_EID": None,
    "PARTNER_EID": None, "FMT": None, "BRIDGE_SSH": None, "PARTNER_SSH": None, "CPU_CAP": None,
    "CPUS_AUDIO": None, "CPUS_GEN": None, "LOCK_CHECK": None,
    "HOST_LL": "", "CONTROLLER_ID": "", "CHANGE_LOG": "", "STATUS_FILE": "", "OUT": os.path.join(H, "out"),
    "SSH": "ssh", "IPERF3": "iperf3", "SYSFS": "/sys", "USBMON": "/dev/usbmon", "NCM_MBPS": "40",
    "RELAY_MBPS": "5", "CMD_SECS": "60", "STACK_SECS": "240", "SETTLE_SECS": "15", "SIM_SECS": "5",
    "BIND_SECS": "5", "LEAD_SECS": "30",
}


class Stop(Exception):
    """The run stops here and restores."""


class Lapsed(Stop):
    """The reservation check did not answer yes: no board may be contacted."""


class Refused(Exception):
    """The run does not start, or the restore does not run: nothing was changed."""


def accept(*answers):
    """The one rule for answers: yes only when every one is yes; no when one is no; else unknown."""
    return YES if all(a == YES for a in answers) else NO if NO in answers else UNKNOWN


def mac_of(eid):
    """The MAC address an EUI-64 entity ID derives from (ff fe in bytes 3 and 4), as board.sh's id shows it."""
    return ":".join(eid[i:i + 2] for i in (0, 2, 4, 10, 12, 14))


def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def read_bench(path):
    """KEY=VALUE lines, a value optionally in single or double quotes, no expansion; # starts a comment."""
    got = {}
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.fullmatch(r"([A-Z_][A-Z0-9_]*)=(.*)", line)
            if not m or m.group(1) not in BENCH_KEYS:
                raise Refused(f"{path}:{n}: not a bench key: {line[:60]}")
            v = m.group(2)
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            got[m.group(1)] = v
    for k, default in BENCH_KEYS.items():
        if default is None and not got.get(k):
            raise Refused(f"{path}: {k} is empty")
        if not got.get(k):
            got[k] = default
    for k in ("BRIDGE_EID", "PARTNER_EID", "FMT"):
        if not re.fullmatch(r"[0-9a-f]{16}", got[k]):
            raise Refused(f"{path}: {k} is not 16 hex digits")
    for k in ("BRIDGE_EID", "PARTNER_EID"):
        if got[k][6:10] != "fffe":
            raise Refused(f"{path}: {k} is not MAC-derived (no fffe in bytes 3 and 4)")
    for a, b in (("BRIDGE_EID", "PARTNER_EID"), ("BRIDGE_SSH", "PARTNER_SSH"), ("BRIDGE_LL", "PARTNER_LL")):
        if got[a] == got[b]:
            raise Refused(f"{path}: {a} and {b} are the same: one reservation would cover two boards")
    return got


def check_plan(plan):
    """The plan holds together as the grader reads it, and each phase fits what the runner does in it."""
    ts, names = plan.get("toggle_secs"), [p.get("name") for p in plan.get("phases", [])]
    if set(plan) != {"toggle_secs", "phases"} or type(ts) is not int or ts < 0 or not names:
        raise Refused("the plan: toggle_secs and phases, nothing else")
    if len(set(names)) != len(names) or set(names) & set(STATES + ("START", "END", "RESTORED")):
        raise Refused("the plan: phase names repeat or are state names")
    loaded = False
    for p in plan["phases"]:
        if set(p) != set(phase("x", 1)) or any(type(p[k]) is not int or p[k] < 0
                                                for k in ("secs", "bursts", "dose_us", "toggles")):
            raise Refused(f"the plan: phase {p['name']} has other keys or a value not an integer >= 0")
        if p["play"] not in ("held", "none", "toggles") or p["load"] not in LOADS:
            raise Refused(f"the plan: phase {p['name']}: play or load not known")
        if (p["toggles"] > 0) != (p["play"] == "toggles") or (not p["bursts"]) != (not p["dose_us"]):
            raise Refused(f"the plan: phase {p['name']}: toggles without toggles play, or bursts without a dose")
        if p["secs"] < 2 or p["bursts"] and not p["bursts"] + 4 <= p["secs"] or p["dose_us"] > 5000:
            raise Refused(f"the plan: phase {p['name']}: bursts need 4 s more than their count, <= 5 ms each")
        if p["toggles"] and p["secs"] < p["toggles"] * (ts + 2):
            raise Refused(f"the plan: phase {p['name']}: each toggle needs toggle_secs + 2 s")
        if loaded and p["load"] == "none":
            raise Refused(f"the plan: phase {p['name']}: no load after a load (its stop would end the sampler)")
        loaded = loaded or p["load"] != "none"
    if (ts > 0) != any(p["toggles"] for p in plan["phases"]):
        raise Refused("the plan: toggle_secs > 0 exactly when a phase has toggles")
    return plan


class Clock:
    """The host's time."""

    def now(self):
        return time.time()

    def sleep(self, secs):
        time.sleep(max(0.0, secs))

    def until(self, t):
        while (left := t - self.now()) > 0:
            self.sleep(min(left, 0.05))

    def idle(self):
        """This process waits without keeping time (the guard before it restores)."""

    def took(self, kind):
        """A command of KIND ended: "board" (one that reaches a board), "host", or a number (a read on an open
        session: its time on the desk's clock). On the host's clock, its time has passed by itself."""

    def child(self):
        """What a process this one starts and that keeps time (a toggle's playback) runs first, or None."""
        return None


class VirtualClock(Clock):
    """The desk tests' clock (USB_AB_CLOCK=DIR, test/fake.py): DIR/now holds the time. It moves only in this
    process's sleep, once every other process of the fake bench that keeps time waits; DIR/p.PID holds "busy"
    or the time that process waits for. A command takes DIR/cmd_secs on it, however long the host takes: its
    two numbers, one for a board's command, one for a host's."""

    def took(self, kind):
        if type(kind) is str:
            with open(os.path.join(self.d, "cmd_secs"), encoding="utf-8") as f:
                kind = dict(zip(("board", "host"), map(float, f.read().split())))[kind]
        self.sleep(kind)

    def child(self):
        def busy():                                # busy from its start: the clock waits for it to wait
            with open(os.path.join(self.d, f"p.{os.getpid()}"), "w", encoding="utf-8") as f:
                f.write("busy")
        return busy

    def __init__(self, d):
        self.d = d

    def now(self):
        with open(os.path.join(self.d, "now"), encoding="utf-8") as f:
            return float(f.read())

    def sleep(self, secs):
        target = self.now() + max(0.0, secs)
        give_up = time.monotonic() + 60
        while (now := self.now()) < target:
            waits = self.waits(now)
            if waits is None:
                if time.monotonic() > give_up:
                    raise RuntimeError("the fake clock: a process of the fake bench neither waits nor ends")
                time.sleep(0.001)
                continue
            tmp = os.path.join(self.d, f"now.{os.getpid()}")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(repr(min([target] + waits)))
            os.replace(tmp, os.path.join(self.d, "now"))

    def waits(self, now):
        """The times the other live processes wait for, or None while one is busy or has not seen NOW yet."""
        got = []
        for name in os.listdir(self.d):
            if not re.fullmatch(r"p\.\d+", name) or name == f"p.{os.getpid()}" or not alive(int(name[2:])):
                continue
            try:
                with open(os.path.join(self.d, name), encoding="utf-8") as f:
                    w = float(f.read())
            except (OSError, ValueError):
                return None                           # "busy", or just removed
            if w <= now:
                return None
            got.append(w)
        return got

    def idle(self):
        tmp = os.path.join(self.d, f"p.{os.getpid()}.new")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("inf")
        os.replace(tmp, os.path.join(self.d, f"p.{os.getpid()}"))


def alive(pid):
    """PID runs and is not a zombie."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as f:
            return f.read().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
    except (OSError, IndexError):
        return False


def group_gone(pg, wait):
    """Process group PG has no process left within WAIT s (one we may not signal, as sudo's, still counts)."""
    until = time.monotonic() + wait
    while True:
        try:
            os.killpg(pg, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        if time.monotonic() >= until:
            return False
        time.sleep(0.05)


def run(argv, timeout, stdin=None, env=None):
    """(exit status, stdout); status None when it did not end in TIMEOUT s. Its own process group ends with
    it: killed, then waited for, so nothing it started is still in flight when this returns."""
    p = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True, env=env)
    try:
        out, _ = p.communicate(stdin, timeout)
        return p.returncode, out.decode(errors="replace")
    except BaseException as e:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.communicate()
        if not group_gone(p.pid, KILL_WAIT):
            raise Stop(f"{argv[0]}: its processes outlived its kill by {KILL_WAIT} s") from None
        if isinstance(e, subprocess.TimeoutExpired):
            return None, ""
        raise


def kv(text):
    """Lines 'KEY VALUE' as a dict, the first word the key."""
    return dict(line.split(" ", 1) if " " in line else (line, "") for line in text.splitlines() if line)


def write_atomic(path, data):
    tmp = path + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    fd = os.open(os.path.dirname(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Journal:
    """journal.jsonl: each record appended, flushed and synced, its write checked by the file's size."""

    def __init__(self, path, recs=()):
        self.path, self.recs = path, list(recs)     # recs: what was written, for a restore that cannot read it
        self.seq = len(self.recs)
        self.size = os.path.getsize(path) if os.path.exists(path) else 0

    def add(self, rec, **keys):
        r = {"seq": self.seq, "rec": rec, **keys}
        line = (json.dumps(r, separators=(",", ":")) + "\n").encode()
        try:
            with open(self.path, "ab") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
            if os.path.getsize(self.path) != self.size + len(line):
                raise OSError("its size is not what was written")
        except OSError as e:
            raise Stop(f"the journal not written ({e}): {rec} {keys.get('to', '')}") from None
        self.size += len(line)
        self.seq += 1
        self.recs.append(r)

    def head(self):
        """The hash of the journal's first line, the plan: run.json binds the journal to its run by it."""
        with open(self.path, "rb") as f:
            return hashlib.sha256(f.readline()).hexdigest()


def read_journal(path):
    """The journal's complete records, each a JSON object; a cut last line is not one."""
    recs = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.endswith("\n"):
                r = json.loads(line)
                if not isinstance(r, dict):
                    raise ValueError("a journal line is not an object")
                recs.append(r)
    return recs


def completed(recs):
    """The journal says the restore finished: RESTORED's result, the reservation and the read back both yes."""
    return any(r.get("rec") == "result" and r.get("to") == "RESTORED" and r.get("guard") == r.get("readback") == YES
               for r in recs)


def journal_problem(recs):
    """Why the journal cannot drive a restore, or None: records in sequence, the plan first, each intent from
    the one before, and STAGED's intent (the recovery note is written in STAGED)."""
    if [r.get("seq") for r in recs] != list(range(len(recs))) or not recs or recs[0].get("rec") != "plan":
        return "its records are not in sequence from the plan"
    intents = [r for r in recs if r.get("rec") == "intent"]
    if any(type(r.get("to")) is not str or type(r.get("undo")) is not str for r in intents):
        return "an intent without its state or undo"
    if [r.get("from") for r in intents] != ["START"] + [r["to"] for r in intents[:-1]]:
        return "its intents do not follow each other"
    if "STAGED" not in [r["to"] for r in intents]:
        return "it has no STAGED intent, yet a recovery note"
    return None


class Runner:
    def __init__(self, bench_path, label):
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", label):
            raise Refused("LABEL: letters, digits, '.', '_' and '-' only")
        self.bench_path = os.path.realpath(bench_path)
        self.b = read_bench(self.bench_path)
        self.label = label
        self.o = os.path.join(os.path.realpath(self.b["OUT"]), label)
        self.secs = int(self.b["CMD_SECS"])
        self.clock = VirtualClock(os.environ["USB_AB_CLOCK"]) if os.environ.get("USB_AB_CLOCK") else Clock()
        self.state = "START"
        self.journal = None
        self.found = {}
        self.binding = {}
        self.uptimes, self.uptimes_buf = None, b""   # the bridge's uptime session (anchors)
        self.playing = None                          # a toggle's playback: (phase, n, opened, process, [its end])
        self.toggle_free = 0                         # the next toggle opens from here: the second after the last
        self.held = False                            # the held playback open
        self.play_change = None                      # its open or close, journaled after its transition's result
        self.intent_time = None                      # the last transition's intent time
        self.load = "none"
        self.ncm = False
        self.log_failed = False                      # the restore could not log a change: it is not restored
        with open(os.path.join(H, "board.sh"), "rb") as f:
            self.board_sh = f.read()

    # ---- logs ----
    def say(self, text):
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {text}"
        print(line, flush=True)
        try:
            with open(os.path.join(self.o, "run.log"), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def post(self, text):
        if self.b["STATUS_FILE"]:
            try:
                with open(self.b["STATUS_FILE"], "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%H:%M')} AB {self.label} {text[:400]}\n")
            except OSError as e:
                self.say(f"the status file not written: {e}")
        self.say(f"posted: {text}")

    def change(self, text):
        """Each change logged before it is made: the bench's change log, or the run's. A run stops when it
        cannot log; a restore logs to the run's own log or stdout instead, goes on, and is not restored."""
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {text} (usb-audio-ab {self.label})\n"
        paths = [self.b["CHANGE_LOG"] or os.path.join(self.o, "changes.log")]
        if self.state == "restore":
            paths.append(os.path.join(self.o, "changes.log"))
        for n, path in enumerate(paths):
            try:
                with open(path, "a", encoding="utf-8") as f:
                    f.write(line)
                if n == 0:
                    return
                break
            except OSError as e:
                if self.state != "restore":
                    raise Stop(f"the change log {path} is not writable ({e}): not made: {text}") from None
        self.log_failed = True
        print(f"change log not written: {line}", end="", flush=True)

    # ---- the bench's commands; each child sees the state it runs in (USB_AB_STATE) ----
    def env(self):
        return dict(os.environ, USB_AB_STATE=self.state, USB_AB_RUN=self.o,
                    USBISO_RAMP=os.path.join(H, "build/usbiso-ramp"))

    def cmd(self, argv, timeout=None, stdin=None):
        got = run(argv, timeout or self.secs, stdin, self.env())
        reaches = argv[0] == self.b["SSH"] or os.path.join(H, "aecp-ctl.py") in argv   # ssh to a board, or AECP
        self.clock.took("board" if reaches else "host")
        return got

    def lock_check(self):
        """The reservation: LOCK_CHECK exits 0 and names both boards' entity IDs as words."""
        path = self.b["LOCK_CHECK"]
        if not os.path.isabs(path) or not os.access(path, os.X_OK):
            return UNKNOWN
        rc, out = self.cmd([path])
        if rc is None:
            return UNKNOWN
        if rc != 0:
            return NO
        words = out.split()
        return YES if self.b["BRIDGE_EID"] in words and self.b["PARTNER_EID"] in words else UNKNOWN

    def gate(self):
        """Before each board command: the reservation must answer yes, else no board is contacted (Lapsed)."""
        answer = self.lock_check()
        if answer != YES:
            raise Lapsed(f"the reservation check answered {answer}")

    def board(self, who, *args, timeout=None):
        """board.sh ARGS on the bridge or the partner: (status, stdout)."""
        self.gate()
        host = self.b["BRIDGE_SSH"] if who == "bridge" else self.b["PARTNER_SSH"]
        return self.cmd([self.b["SSH"], "-T", host, "sh", "-s", "--", *map(str, args)], timeout, self.board_sh)

    def line(self, who, *args, timeout=None):
        """board.sh ARGS's last line, or None when it failed or said nothing."""
        rc, out = self.board(who, *args, timeout=timeout)
        lines = out.strip().splitlines()
        return lines[-1] if rc == 0 and lines else None

    def ctl(self, *args):
        """aecp-ctl.py ARGS: (exit status, its JSON object or None)."""
        self.gate()
        rc, out = self.cmd(["sudo", "-n", "timeout", "30", "python3", "-I", os.path.join(H, "aecp-ctl.py"),
                            "--controller", self.cid, self.b["HOST_IF"], os.path.join(self.o, "aecp"), *map(str, args)])
        try:
            r = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return rc, None
        return rc, r if isinstance(r, dict) and type(r.get("st")) is int else None

    def getfmt(self, i):
        """Input I's stream format, or None without a whole answer."""
        rc, r = self.ctl("getfmt", self.b["BRIDGE_EID"], "in", i)
        ok = rc == 0 and r and r["st"] == 0 and type(r.get("fmt")) is str and re.fullmatch(r"[0-9a-f]{16}", r["fmt"])
        return r["fmt"] if ok else None

    def rx(self, i):
        """Input I's binding (talker, its output), or None without a whole answer."""
        rc, r = self.ctl("rx", self.b["BRIDGE_EID"], i)
        ok = (rc == 0 and r and r["st"] == 0 and type(r.get("tk")) is str and re.fullmatch(r"[0-9a-f]{16}", r["tk"])
              and type(r.get("tu")) is int)
        return (r["tk"], r["tu"]) if ok else None

    def put(self, src, dest):
        """SRC copied to the bridge, its hash read back."""
        with open(src, "rb") as f:
            data = f.read()
        self.gate()
        rc, out = self.cmd([self.b["SSH"], "-T", self.b["BRIDGE_SSH"],
                            f"cat > {dest} && chmod 755 {dest} && sha256sum {dest}"], None, data)
        if rc is None or not out.strip():
            return UNKNOWN
        return YES if rc == 0 and out.split()[0] == hashlib.sha256(data).hexdigest() else NO

    def board_state(self, who):
        """board.sh state as a dict, when it answered whole: its build, a boot ID and the board's MAC."""
        rc, out = self.board(who, "state")
        st = kv(out)
        if rc != 0 or not re.fullmatch(UUID, st.get("boot", "")) or not st.get("build") or "id" not in st:
            return None, out
        return st, out

    # ---- host units ----
    def unit_name(self, name):
        return f"{U}-guard-{self.run_id}" if name == "guard" else f"{U}-{self.run_id}-{name}"

    def unit(self, name, cpus, argv):
        """A host user unit of this run; it ends on its own at the run's longest life (the guard an hour later)."""
        self.change(f"host: unit {self.unit_name(name)}: {shlex.join(argv)[:300]}")
        life = self.unit_max + (3600 if name == "guard" else 0)
        rc, _ = self.cmd(["systemd-run", "--user", "-q", "--collect", "--unit", self.unit_name(name),
                          "-p", f"CPUAffinity={cpus}", "-p", f"RuntimeMaxSec={life}", *argv])
        if rc != 0:
            raise Stop(f"the unit {name} not started")

    def unit_state(self, unit):
        """UNIT's state: "active" (running), "gone" (inactive or failed, no process left in its cgroup) or
        unknown (any other state, such as deactivating, or no whole answer)."""
        rc, out = self.cmd(["systemctl", "--user", "show", "-p", "ActiveState", "-p", "SubState", "-p",
                            "ControlGroup", unit])
        props = dict(x.split("=", 1) for x in out.splitlines() if "=" in x)
        if rc != 0 or set(props) != {"ActiveState", "SubState", "ControlGroup"}:
            return UNKNOWN
        if props["ActiveState"] == "active" and props["SubState"] == "running":
            return "active"
        if props["ActiveState"] in ("inactive", "failed"):
            procs = os.path.join(self.b["SYSFS"], "fs/cgroup", props["ControlGroup"].lstrip("/"), "cgroup.procs")
            try:
                with open(procs, encoding="utf-8") as f:
                    left = f.read().split()
            except FileNotFoundError:
                left = []                             # no cgroup: nothing in it
            except OSError:
                return UNKNOWN
            if not props["ControlGroup"] or not left:
                return "gone"
        return UNKNOWN

    def active(self, name):
        """Unit NAME of this run: yes running, no gone, else unknown."""
        st = self.unit_state(self.unit_name(name) + ".service")
        return YES if st == "active" else NO if st == "gone" else UNKNOWN

    def units_gone(self, names):
        """yes when every unit of NAMES is gone, no when one runs, else unknown."""
        st = [self.unit_state(self.unit_name(n) + ".service") for n in names]
        return accept(*(YES if s == "gone" else NO if s == "active" else UNKNOWN for s in st))

    def unit_stop(self, *names):
        """Stop the units NAMES: yes once each is gone (a unit never started is gone; its stop fails)."""
        self.cmd(["systemctl", "--user", "stop", *(self.unit_name(n) + ".service" for n in names)])
        return self.units_gone(names)

    # ---- transitions ----
    def transition(self, to, undo, do, check, at=None):
        """The one rule for every move: the reservation, the intent with its undo, the change, its read back,
        the reservation again and the result. It goes on only when the change, its read back and the
        reservation after it all answer yes; a change that failed is not read back."""
        self.gate()
        if at is not None:
            self.clock.until(at)
        now = self.clock.now()
        at = math.floor(now) if at is None else at
        if not at <= now < at + 1:
            raise Stop(f"{to} due in second {at}, too late at {now:.3f}")
        self.change(f"{to}: {undo}")
        self.intent_time = round(now, 6)
        self.journal.add("intent", **{"from": self.state, "to": to, "at": at, "time": self.intent_time, "undo": undo})
        self.state, why = to, ""
        try:
            made = do()
            answer = check() if made == YES else made
        except Stop as e:
            answer, why = UNKNOWN, str(e)
        guard = self.lock_check()
        self.journal.add("result", to=to, guard=guard, readback=answer)
        if self.play_change:                          # V14: the playback's change, after its transition's result
            where, action, t = self.play_change
            self.journal.add("playback", phase=where, action=action, time=t)
            self.play_change = None
        if accept(answer, guard) != YES:
            raise Stop(f"{to}: read back {answer}, reservation {guard}{': ' + why if why else ''}")
        self.say(f"{to}: done, read back yes")

    def steps(self):
        """The transitions before the phases, in order: (state, its undo, the change, its read back). Each undo
        is written when its step comes, from what the steps before found."""
        yield "RESERVED", "none", lambda: YES, self.reserved
        yield "SNAPSHOT", "none", self.snapshot, self.snapshot_ok
        yield "STAGED", "unstage", self.stage, self.staged
        yield "STACK", "stack", self.stack, self.stack_up
        yield "SIM", shlex.join(["sim", *self.found["partner_args"]]), self.sim, self.sim_on
        yield "FORMAT", f"format {BRIDGE_INPUT} {self.found['fmt'][BRIDGE_INPUT]}", self.set_format, self.format_ok
        yield "BOUND", f"unbind {BRIDGE_INPUT}", self.bind, self.bound
        yield "CAPTURE", "capture", self.capture, self.capturing

    def run_all(self, plan):
        self.journal.add("plan", schema=3, toggle_secs=plan["toggle_secs"], phases=plan["phases"])
        for to, undo, do, check in self.steps():
            self.transition(to, undo, do, check)
        self.phases(plan)
        self.end()

    # ---- RESERVED: the bench is this run's, and each host is the board its entity ID names ----
    def reserved(self):
        answers = []
        for who, eid in (("bridge", self.b["BRIDGE_EID"]), ("partner", self.b["PARTNER_EID"])):
            st, _ = self.board_state(who)
            answers.append(UNKNOWN if st is None else YES if st["id"] == mac_of(eid) else NO)
            if st is not None and st["id"] != mac_of(eid):
                self.say(f"RESERVED: the {who}'s host is {st['id']}, its entity ID names {mac_of(eid)}")
        return accept(*answers)

    # ---- SNAPSHOT: both boards, the bridge's inputs and the host as found; nothing changed yet ----
    def snapshot(self):
        f = self.found
        for who in ("bridge", "partner"):
            st, f[who] = self.board_state(who)
            f[f"{who}_ok"] = st is not None
        f["partner_args"] = shlex.split(self.line("partner", "mediad-args") or "")
        f["fmt"] = [self.getfmt(i) for i in range(4)]
        f["rx"] = [self.rx(i) for i in range(4)]
        f["host"] = self.host_device()
        write_atomic(os.path.join(self.o, "found.json"), json.dumps(f, indent=1))
        return YES if f["bridge_ok"] and f["partner_ok"] and None not in f["fmt"] + f["rx"] else UNKNOWN

    def snapshot_ok(self):
        f, why = self.found, []
        if not f["partner_args"] or f["host"] is None:
            return UNKNOWN
        br, pa = kv(f["bridge"]), kv(f["partner"])
        if br.get("staged") != "none" or pa.get("staged") != "none":
            why.append("a board holds another run's directory")
        if br.get("run_processes") != "0" or pa.get("run_processes") != "0":
            why.append("processes of another run are running")
        if any(v == "none" for k, v in br.items() if k.endswith(":")):
            why.append("a media daemon of the bridge is not running")
        args = f["partner_args"]
        if "-S" in args or "-i" not in args:
            why.append(f"the partner's milan-mediad: {shlex.join(args)[:100]}")
        if f["rx"][BRIDGE_INPUT][0] != "0" * 16:
            why.append(f"the bridge's input {BRIDGE_INPUT} already bound")
        units = self.units_gone(RUN_UNITS)
        if units != YES:
            why.append(f"units of this run not all gone: {units}")
        if why:
            self.say("SNAPSHOT: " + "; ".join(why))
        return UNKNOWN if units == UNKNOWN else NO if why else YES

    def host_device(self):
        """The bridge's USB device by its serial, its bus, device number and sound card; None if missing."""
        sysfs, serial = self.b["SYSFS"], self.b["BRIDGE_USB_SERIAL"]
        base = os.path.join(sysfs, "bus/usb/devices")
        for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
            p = os.path.join(base, d)
            try:
                if open(os.path.join(p, "serial")).read().strip() != serial:
                    continue
                bus, dev = (int(open(os.path.join(p, k)).read()) for k in ("busnum", "devnum"))
            except (OSError, ValueError):
                continue
            card = None
            snd = os.path.join(sysfs, "class/sound")
            for c in sorted(os.listdir(snd)) if os.path.isdir(snd) else []:
                if c.startswith("card") and os.path.realpath(os.path.join(snd, c, "device")).startswith(
                        os.path.realpath(p) + "/"):
                    card = open(os.path.join(snd, c, "id")).read().strip()
            if card and os.path.exists(f"{self.b['USBMON']}{bus}"):
                return {"bus": bus, "dev": dev, "card": card}
        return None

    # ---- STAGED: the run bound to its bench and boards, the recovery note and the guard; the bridge's directory ----
    def stage(self):
        self.binding = {"run_id": self.run_id, "pt": self.pt, "cid": self.cid, "unit_max": self.unit_max,
                        "scope": self.scope, "bench_sha256": sha256_file(self.bench_path),
                        "journal_head": self.journal.head(),
                        "boards": {w: {k: kv(self.found[w])[k] for k in ("id", "boot")} for w in ("bridge", "partner")}}
        write_atomic(os.path.join(self.o, "run.json"), json.dumps(self.binding, indent=1))
        write_atomic(os.path.join(self.o, "RECOVERY"),
                     "A usb-audio-ab run changed the boards and has not restored them, or its restore did not\n"
                     "match the found state. Its journal and found state are in this directory. To restore:\n"
                     f"  {os.path.join(H, 'run-ab.py')} --restore {self.bench_path} {self.label}\n")
        self.unit("guard", self.b["CPUS_GEN"], ["python3", "-I", os.path.join(H, "run-ab.py"), "--guard",
                                                str(os.getpid()), self.bench_path, self.label])
        self.change(f"the bridge: stage {self.pt} (avb.env with AVB_SRP_DOMAIN=none, board.sh, fifo-burst)")
        staged = self.line("bridge", "stage", self.pt)
        if staged != "1":
            return UNKNOWN if staged is None else NO
        return accept(*(self.put(src, f"{self.pt}/{dest}") for src, dest in (
            (os.path.join(H, "board.sh"), "board.sh"), (os.path.join(H, "build/fifo-burst-arm64"), "fifo-burst"))))

    def staged(self):
        st, _ = self.board_state("bridge")
        if st is None or "staged" not in st:
            return UNKNOWN
        return accept(self.active("guard"), YES if st["staged"] == f"{self.pt} none" else NO)

    # ---- STACK: the bridge's stack restarted on the run's avb.env (direct-link mode); the gadget untouched ----
    def stack(self):
        rc, _ = self.board("bridge", "stack", f"{self.pt}/avb.env", timeout=int(self.b["STACK_SECS"]))
        if rc != 0:
            return UNKNOWN if rc is None else NO
        self.clock.sleep(int(self.b["SETTLE_SECS"]))
        return YES

    def stack_up(self):
        rc, media = self.board("bridge", "media")
        if rc != 0 or not media.strip():
            return UNKNOWN
        loops = " -Z " in kv(self.found["bridge"]).get("milan-mediad:", "") + " "
        if loops and (" -Z " not in media.splitlines()[0] + " " or "loops-refused" in media
                      or not re.search(r"mode=loops|listener loop:", media)):
            self.say(f"STACK: the loops did not start: {media[:300]}")
            return NO
        for _ in range(30):                        # gPTP locked or master within 60 s; only "not yet" retries
            rc, g = self.board("bridge", "gptp")
            if rc != 0 or not re.search(r"^port_state=\S+$", g, re.M):
                return UNKNOWN
            if re.search(r"^(locked=1|port_state=MASTER)$", g, re.M):
                return YES
            self.clock.sleep(2)
        return NO

    # ---- SIM: the partner's milan-mediad as found plus -S 0, a counting ramp locked to gPTP ----
    def sim(self):
        halted = self.line("partner", "mediad-halt")
        if halted != "stopped":
            return UNKNOWN if halted is None else NO
        rc, _ = self.board("partner", "mediad-start", *self.found["partner_args"], "-S", "0")
        if rc != 0:
            return UNKNOWN if rc is None else NO
        self.clock.sleep(int(self.b["SIM_SECS"]))
        return YES

    def sim_on(self):
        args = self.line("partner", "mediad-args")
        if args is None:
            return UNKNOWN
        return YES if shlex.split(args) == self.found["partner_args"] + ["-S", "0"] else NO

    # ---- FORMAT, BOUND: the stream format set and read back, then each bind right after a set and a read ----
    def set_format(self):
        """SET_STREAM_FORMAT of FMT: yes when it succeeded and its own read back is FMT."""
        rc, r = self.ctl("setfmt", self.b["BRIDGE_EID"], "in", BRIDGE_INPUT, self.b["FMT"])
        if r is None:
            return UNKNOWN
        return YES if rc == 0 and r["st"] == 0 and r.get("ok") is True and r.get("readback") == self.b["FMT"] else NO

    def format_ok(self):
        """A separate GET_STREAM_FORMAT reads FMT."""
        fmt = self.getfmt(BRIDGE_INPUT)
        return UNKNOWN if fmt is None else YES if fmt == self.b["FMT"] else NO

    def bind(self):
        """Up to three binds, each right after a SET and a GET that both read FMT; only a bind that the board
        says did not lock is tried again."""
        for attempt in (1, 2, 3):
            fmt = accept(self.set_format(), self.format_ok())
            if fmt != YES:
                self.say(f"BOUND: the input {BRIDGE_INPUT} did not take {self.b['FMT']} and read it back: no bind")
                return fmt
            self.ctl("bind", self.b["PARTNER_EID"], 0, self.b["BRIDGE_EID"], BRIDGE_INPUT)
            self.clock.sleep(int(self.b["BIND_SECS"]))
            answer = self.bound()
            if answer != NO:
                return answer
            self.say(f"BOUND: the input {BRIDGE_INPUT} not bound and locked after bind {attempt}")
        return NO

    def bound(self):
        rx = self.rx(BRIDGE_INPUT)
        rc, lis = self.board("bridge", "listener", BRIDGE_INPUT)
        m = re.search(rf"^listener{BRIDGE_INPUT}_locked=([01])$", lis, re.M)
        if rx is None or rc != 0 or not m:
            return UNKNOWN
        return YES if rx == (self.b["PARTNER_EID"], 0) and m.group(1) == "1" else NO

    # ---- CAPTURE: usbiso-ramp from t0 on, the card held open, the bridge's counters once a second ----
    def capture(self):
        h, b = self.found["host"], self.b
        self.t0 = math.floor(self.clock.now()) + int(b["LEAD_SECS"])
        self.unit("cap", b["CPU_CAP"], ["sudo", "-n", "chrt", "-f", "50", "taskset", "-c", b["CPU_CAP"],
                                        os.path.join(H, "build/usbiso-ramp"), "--live", str(h["bus"]),
                                        "--dev", str(h["dev"]), "--ep", "0x82", "--ep-out", "0x01",
                                        "--ramp-bits", "3", "--t0", str(self.t0), "--seconds", str(self.capture_secs),
                                        "--out", self.o, "--ring-mb", "128", "--evidence-mb", str(self.evidence_mb)])
        self.unit("arecord", b["CPUS_AUDIO"], ["sudo", "-n", "chrt", "-f", "60", "taskset", "-c", b["CPUS_AUDIO"],
                                               "arecord", "-q", *self.alsa(), "/dev/null"])
        if self.plan["phases"][0]["play"] == "held":
            self.play("CAPTURE")
        # the long-running parts run the staged board.sh: their stdin stays theirs
        self.gate()
        self.unit("sampler", b["CPUS_GEN"], ["bash", "-c", f"exec {shlex.quote(b['SSH'])} -T "
                                             f"{shlex.quote(b['BRIDGE_SSH'])} sh {self.pt}/board.sh sample "
                                             f"< /dev/null > {shlex.quote(os.path.join(self.o, 'board-raw.txt'))}"])
        return YES

    def alsa(self):
        return ["-D", f"hw:CARD={self.found['host']['card']},DEV=0", "-t", "raw", "-c", "32", "-f", "S32_LE",
                "-r", "48000", "--buffer-time=200000"]

    def play(self, where):
        """The held playback opened in WHERE (CAPTURE or a phase), its time journaled after the transition."""
        b = self.b
        self.play_change = (where, "open", round(self.clock.now(), 6))
        self.unit("aplay", b["CPUS_AUDIO"], ["sudo", "-n", "chrt", "-f", "60", "taskset", "-c", b["CPUS_AUDIO"],
                                             "aplay", "-q", *self.alsa(), "/dev/zero"])
        self.held = True

    def unplay(self, where):
        """The held playback closed in the phase WHERE: yes once aplay is gone, its time after that."""
        self.change("host: aplay closed")
        got = self.unit_stop("aplay")
        self.play_change = (where, "close", round(self.clock.now(), 6))
        self.held = False
        return got

    def header(self):
        return {"rec": "header", "schema": 3, "t0": self.t0, "dev": self.found["host"]["dev"], "ramp_bits": 3,
                "ppu_in": 8, "ppu_out": 8, "reader": READER}

    def capturing(self):
        """The capture's header for t0, the units up, two counter samples, all before t0 - 3."""
        until = self.t0 - 3
        while self.clock.now() < until:
            try:
                with open(os.path.join(self.o, "sec.jsonl"), encoding="utf-8") as f:
                    header = json.loads(f.readline()) == self.header()
            except (OSError, ValueError):
                header = False
            if header and len(self.samples()) >= 2:
                held = ("aplay",) if self.plan["phases"][0]["play"] == "held" else ()
                return accept(*(self.active(u) for u in ("cap", "arecord", "sampler") + held))
            self.clock.sleep(0.5)
        self.say("CAPTURE: no header or no counter samples before t0 - 3")
        return UNKNOWN

    # ---- anchors and the counter samples ----
    def uptimes_open(self):
        self.gate()
        b = self.b
        self.uptimes = subprocess.Popen([b["SSH"], "-T", b["BRIDGE_SSH"], "sh", f"{self.pt}/board.sh", "uptimes"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        env=self.env(), start_new_session=True, bufsize=0)
        os.set_blocking(self.uptimes.stdout.fileno(), False)
        self.uptimes_buf = b""

    def uptimes_close(self):
        if self.uptimes:
            try:
                os.killpg(self.uptimes.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.uptimes.wait()
            group_gone(self.uptimes.pid, KILL_WAIT)
        self.uptimes = None

    def uptime_line(self, wait):
        """The session's next whole line within WAIT s, or None."""
        fd, until = self.uptimes.stdout.fileno(), time.monotonic() + wait
        while b"\n" not in self.uptimes_buf:
            left = until - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                return None
            try:
                chunk = os.read(fd, 256)
            except BlockingIOError:
                continue
            if not chunk:
                return None
            self.uptimes_buf += chunk
        line, _, self.uptimes_buf = self.uptimes_buf.partition(b"\n")
        return line.decode(errors="replace")

    def anchor(self):
        """The bridge's uptime between two host times, the narrowest of five, journaled. A late, partial or
        garbled answer ends the session; the next try opens a new one, so no answer pairs with another try."""
        best = None
        for _ in range(5):
            if self.uptimes is None or self.uptimes.poll() is not None:
                self.uptimes_open()
            else:
                self.gate()
            a = self.clock.now()
            try:
                self.uptimes.stdin.write(b"\n")
                self.uptimes.stdin.flush()
                text = self.uptime_line(2)
            except (OSError, ValueError):
                text = None
            self.clock.took(0.002)                 # a line on the open session: a link's round trip
            z = self.clock.now()
            words = (text or "").split()
            if len(words) != 2 or not re.fullmatch(r"\d+\.\d+", words[0]) or not re.fullmatch(UUID, words[1]):
                self.uptimes_close()
                continue
            if best is None or z - a < best["host_after"] - best["host_before"]:
                best = {"host_before": round(a, 6), "uptime": float(words[0]), "host_after": round(z, 6),
                        "boot_id": words[1]}
        if best is None:
            raise Stop("no anchor: the bridge's uptime session did not answer")
        self.journal.add("anchor", **best)
        self.anchors.append(best)
        if best["host_after"] - best["host_before"] > ANCHOR_WIDTH:
            raise Stop(f"the anchor is {best['host_after'] - best['host_before']:.3f} s wide")

    def samples(self):
        """board-raw.txt's complete lines as samples; a line that does not parse keeps what it has, so it
        fails the grader's schema instead of vanishing."""
        try:
            with open(os.path.join(self.o, "board-raw.txt"), encoding="utf-8", errors="replace") as f:
                lines = [x for x in f.read().split("\n")[:-1] if x]
        except OSError:
            return []
        got = []
        for x in lines:
            w = x.split()
            s = {"uptime": None, "boot_id": None, **dict.fromkeys(COUNTERS)}
            if len(w) >= 2 and re.fullmatch(r"\d+\.\d+", w[0]):
                s["uptime"], s["boot_id"] = float(w[0]), w[1]
            for kvp in w[2:]:
                k, _, v = kvp.partition("=")
                if k in COUNTERS and v.isdigit():
                    s[k] = int(v)
            got.append(s)
        return got

    def write_board(self, end=None):
        """board.jsonl from the samples: from the last before the first phase to the first after END (end
        given) or the newest, by the anchors' worst offsets, renumbered; replaced whole."""
        s = self.samples()
        hi = max(x["host_after"] - x["uptime"] for x in self.anchors)
        lo = min(x["host_before"] - x["uptime"] for x in self.anchors)
        up = [x["uptime"] if type(x["uptime"]) is float else math.inf for x in s]
        first = max((i for i, u in enumerate(up) if u + hi <= self.t0), default=0)
        last = len(s) - 1
        if end is not None:
            last = min((i for i, u in enumerate(up) if i >= first and u + lo >= end), default=last)
        write_atomic(os.path.join(self.o, "board.jsonl"), "".join(
            json.dumps({"seq": n, **x}, separators=(",", ":")) + "\n" for n, x in enumerate(s[first:last + 1])))

    # ---- the phases: each at its whole second, probed in its slots, its bursts and toggles journaled ----
    def phases(self, plan):
        ph, at = plan["phases"], self.t0
        self.clock.until(self.t0 - 1.5)
        self.anchor()
        for p in ph:
            if p["load"] != "none" and self.load == "none":
                undo = "load"                      # the load, on both boards
            elif p["bursts"]:
                undo = "stop"                      # fifo-burst, on the bridge
            else:
                undo = "none"
            closes = self.held and p["play"] != "held"
            self.transition(p["name"], undo, lambda: self.enter(p), lambda: self.entered(p, at), at)
            self.hold(p, plan, at, at + p["secs"], closes)
            at += p["secs"]
        self.end_at = at

    def enter(self, p):
        """The phase's changes; yes when each command answered as it should."""
        b, got = self.b, []
        if p["play"] == "held" and not self.held:
            self.play(p["name"])
        elif p["play"] != "held" and self.held:
            got.append(self.unplay(p["name"]))
        if p["load"] != "none" and self.load == "none":
            secs = str(self.unit_max)
            self.change(f"the bridge: load for <= {secs} s in the bulk cgroup (README); iperf3 -s; the partner: "
                        f"{self.pt} with a transient iperf3 -s; the host: ssh every 10 s, AECP reads every 2 s")
            got.append(YES if self.board("bridge", "start-load", self.pt, secs)[0] == 0 else UNKNOWN)
            got.append(YES if self.line("partner", "stage", self.pt) == "1" else UNKNOWN)
            got.append(YES if self.line("partner", "iperf3-server", self.pt) == "iperf3 -s running" else UNKNOWN)
            ssh = shlex.join(["timeout", "30", b["SSH"], "-n", "-T", b["BRIDGE_SSH"], "cat", "/proc/loadavg"])
            aecp = shlex.join(["sudo", "-n", "timeout", "10", "python3", "-I", os.path.join(H, "aecp-ctl.py"),
                               "--controller", self.cid, b["HOST_IF"], os.path.join(self.o, "aecp-poll")])
            q = f"{b['BRIDGE_EID']} in {BRIDGE_INPUT}"
            self.poller("sshcycle", ssh)
            self.poller("aecp", f"{aecp} getfmt {q} && {aecp} cnt {q}")
            self.load = "quiet"
        if p["load"] == "full" and not self.ncm:
            self.change(f"the bridge: iperf3 -s -1; the host: iperf3 {b['NCM_MBPS']} Mb/s TCP each way over usb0, "
                        f"{b['RELAY_MBPS']} Mb/s UDP to the partner through the bridge's relay")
            got.append(YES if self.line("bridge", "iperf3-server", self.pt, "-1") == "iperf3 -s running" else UNKNOWN)
            ip = [b["IPERF3"], "-t", str(self.unit_max), "-i", "10", "--timestamps=%s", "--forceflush"]
            self.unit("iperf-ncm", b["CPUS_GEN"], [*ip, "-c", f"{b['BRIDGE_LL']}%{b['HOST_IF']}", "--bidir", "-b",
                                                   f"{b['NCM_MBPS']}M", "--logfile",
                                                   os.path.join(self.o, "iperf-ncm.txt")])
            self.unit("iperf-relay", b["CPUS_GEN"], [*ip, "-c", f"{b['PARTNER_LL']}%{b['HOST_IF']}", "-u", "-b",
                                                     f"{b['RELAY_MBPS']}M", "-l", "1200", "--logfile",
                                                     os.path.join(self.o, "iperf-relay.txt")])
            self.ncm = True
        if p["load"] != "full" and self.ncm:
            self.change("host: the iperf3 clients stopped (usb0's traffic and the relay's)")
            got.append(self.unit_stop("iperf-ncm", "iperf-relay"))
            self.ncm = False
        self.load = p["load"]
        if p["bursts"]:
            ms = f"{p['dose_us'] / 1000:.3f}"
            self.change(f"the bridge: {self.pt}/fifo-burst {ms} {p['bursts']} 1 65 (CPU 1 SCHED_FIFO 65, "
                        f"{ms} ms once a second, {p['bursts']} times; phase {p['name']})")
            got.append(YES if self.board("bridge", "burst", self.pt, p["name"], ms, p["bursts"])[0] == 0 else UNKNOWN)
        return accept(*got)

    def poller(self, name, command):
        """A host unit that makes COMMAND every period while the reservation check names both boards, and
        logs the time of each success in OUT/poll-NAME.log; it ends at the first answer that is not yes."""
        every = POLLERS[name][0]
        log = shlex.quote(os.path.join(self.o, f"poll-{name}.log"))
        script = (f"set -f; reserved() {{ o=$(timeout 30 {shlex.quote(self.b['LOCK_CHECK'])}) || return 1; "
                  f"o=\" $(echo $o) \"; [[ $o == *\" {self.b['BRIDGE_EID']} \"* && $o == *\" {self.b['PARTNER_EID']} "
                  f"\"* ]]; }}; while reserved; do if {command} > /dev/null 2>&1; then echo \"$(date +%s) ok\" >> "
                  f"{log}; fi; sleep {every}; done")
        self.unit(name, self.b["CPUS_GEN"], ["bash", "-c", script])

    def polled(self, name):
        """yes when poller NAME's last success is no older than its limit, no when older or none yet, else
        unknown."""
        try:
            with open(os.path.join(self.o, f"poll-{name}.log"), encoding="utf-8") as f:
                lines = f.read().splitlines()
        except FileNotFoundError:
            return NO
        except OSError:
            return UNKNOWN
        m = re.fullmatch(r"(\d+) ok", lines[-1]) if lines else None
        if lines and not m:
            return UNKNOWN
        return YES if m and self.clock.now() - int(m.group(1)) <= POLLERS[name][1] else NO

    def entered(self, p, at):
        """The phase's load and playback, and its bursts running, read back in its first second. Only an
        answer that names another state is read again: an unknown one stops."""
        while True:
            load = self.probe_load()
            if load == p["load"] or load == UNKNOWN or self.clock.now() >= at + ENTRY:
                break
            self.clock.sleep(0.1)
        if load != p["load"]:
            return UNKNOWN if load == UNKNOWN else NO
        play = self.active("aplay")
        if play != (YES if p["play"] == "held" else NO):
            return UNKNOWN if play == UNKNOWN else NO
        if p["bursts"]:
            st = self.line("bridge", "burst-state", self.pt, p["name"])
            if st != "running":
                return NO if st in ("none", "ended") else UNKNOWN
        return YES

    def probe_load(self):
        """none, full or quiet when every part of the load answers as one of them: the bridge's workers and
        iperf3 server, the host's clients, both pollers running with a fresh success, and the relay's rate.
        no when they all answer but make none of them; unknown when a part does not answer."""
        m = re.fullmatch(r"load (\d)/7 iperf3 ([01])/1", self.line("bridge", "load-check", self.pt) or "")
        units = {u: self.active(u) for u in ("iperf-ncm", "iperf-relay", "sshcycle", "aecp")}
        if not m or UNKNOWN in units.values():
            return UNKNOWN
        workers, server = m.groups()
        clients = units["iperf-ncm"] if units["iperf-ncm"] == units["iperf-relay"] else NO
        polling = accept(units["sshcycle"], units["aecp"], self.polled("sshcycle"), self.polled("aecp"))
        if polling == UNKNOWN:
            return UNKNOWN
        if workers == "0" and server == "0" and clients == NO and units["sshcycle"] == units["aecp"] == NO:
            return "none"
        if workers == "7" and server == "0" and clients == NO and polling == YES:
            return "quiet"
        if workers == "7" and server == "1" and clients == YES and polling == YES:
            rate = self.relay_rate()
            return "full" if rate == YES else rate
        return NO

    def relay_rate(self):
        """yes when the partner's iperf3 server logged an interval in the last 5 s at >= 1 Mb/s and < 25 s
        old; no when it answered without one yet or with a lower rate; else unknown."""
        r = (self.line("partner", "iperf3-rate", self.pt) or "").split()
        if len(r) == 1 and r[0].isdigit():
            return NO                              # no interval logged yet
        if len(r) != 3 or not r[0].isdigit() or not re.fullmatch(r"[0-9]+(\.[0-9]+)?", r[1]) or r[2] not in (
                "bits/sec", "Kbits/sec", "Mbits/sec", "Gbits/sec"):
            return UNKNOWN
        mbps = float(r[1]) * {"b": 1e-6, "K": 1e-3, "M": 1, "G": 1e3}[r[2][0]]
        return YES if int(r[0]) < 5 and mbps >= 1 else NO

    def hold(self, p, plan, at, end, closes):
        """The phase from AT to END: probe 0 at once, before AT + 5 and END, probe n >= 1 in the second AT + 5 n;
        the reservation each second, the toggles at their times (from AT + 1 when the phase CLOSES the held
        playback: its first record holds the close), the dose before the end."""
        slots = [(at, min(at + PROBE_EVERY, end))] + [(at + PROBE_EVERY * n, at + PROBE_EVERY * n + 1)
                                                      for n in range(1, math.ceil(p["secs"] / PROBE_EVERY))]
        first = at + 1 if closes else at
        period = (end - first) / p["toggles"] if p["toggles"] else 0
        toggles = [first + n * period + 0.25 for n in range(p["toggles"])]
        dose = bool(p["bursts"])
        checked = self.clock.now()
        while True:
            now = self.clock.now()
            if self.playing and self.playing[4]:
                self.toggle_closed()
            elif self.playing and now > self.playing[2] + plan["toggle_secs"] + 10:
                self.toggle_closed(killed=True)
            elif slots and now >= slots[0][0]:
                if now >= slots[0][1]:
                    raise Stop(f"{p['name']}: the probe due from {slots[0][0] - at:.0f} s not made before "
                               f"{slots[0][1] - at:.0f} s")
                self.probe(p)
                slots.pop(0)
            elif toggles and now >= max(toggles[0], self.toggle_free) and not self.playing:
                self.toggle_open(p, plan, p["toggles"] - len(toggles))
                toggles.pop(0)
            elif dose and now >= end - 2.5:
                dose = not self.dose(p, last=now >= end - 1.2)
            elif now >= end - 0.8 and not (slots or toggles or self.playing or dose):
                return
            elif now - checked >= 1:
                self.gate()
                checked = now
            else:
                self.clock.sleep(0.1)

    def probe(self, p):
        made = self.clock.now()
        load = self.probe_load()
        self.journal.add("probe", phase=p["name"], time=round(made, 6), load=load if load in LOADS else UNKNOWN)
        if load != p["load"]:
            raise Stop(f"{p['name']}: the load probe answered {load}, the plan {p['load']}")
        self.write_board()
        for u in ("cap", "arecord", "sampler") + (("aplay",) if p["play"] == "held" else ()):
            a = self.active(u)
            if a != YES:
                raise Stop(f"{p['name']}: the unit {u} active: {a}")
        rc, out = self.cmd(["python3", "-I", os.path.join(H, "grade.py"), "live", self.o, self.plan_path,
                            repr(self.clock.now())], 60)
        if rc != 0:
            raise Stop(f"{p['name']}: the live check: {out.strip()[:300] or rc}")

    def toggle_open(self, p, plan, n):
        self.change(f"host: aplay opened for {plan['toggle_secs']} s and closed (T-ALT {n + 1}/{p['toggles']})")
        b = self.b
        argv = ["sudo", "-n", "chrt", "-f", "60", "taskset", "-c", b["CPUS_AUDIO"], "aplay", "-q", *self.alsa(),
                "-d", str(plan["toggle_secs"]), "/dev/zero"]
        opened = self.clock.now()
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env=self.env(), start_new_session=True, preexec_fn=self.clock.child())
        ended = []                                 # its close, stamped as it exits, whatever the runner is doing

        def reap():
            proc.wait()
            ended.append(self.clock.now())
        threading.Thread(target=reap, daemon=True).start()
        self.playing = (p, n, opened, proc, ended)

    def toggle_closed(self, killed=False):
        p, n, opened, proc, ended = self.playing
        if killed:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        rc = proc.wait()
        closed = ended[0] if ended else self.clock.now()
        self.playing, self.toggle_free = None, math.floor(closed) + 1   # V13: the next opens in a later second
        if not group_gone(proc.pid, KILL_WAIT):
            raise Stop(f"{p['name']}: T-ALT {n + 1}: aplay's processes outlived it")
        self.journal.add("toggle", phase=p["name"], n=n, open=round(opened, 6), close=round(closed, 6),
                         rc=255 if killed or rc < 0 else rc)
        if killed or rc != 0:
            raise Stop(f"{p['name']}: T-ALT {n + 1}: aplay exited {'late, killed' if killed else rc}")

    def dose(self, p, last):
        """The bursts done and their length, from fifo-burst's own lines, journaled: True once read. LAST: the
        last chance, a stop when they cannot be read."""
        got = (self.line("bridge", "burst-result", self.pt, p["name"]) or "").split()
        if len(got) != 2 or not all(x.isdigit() for x in got):
            if last:
                raise Stop(f"{p['name']}: fifo-burst's end line not read")
            self.clock.sleep(0.5)
            return False
        self.journal.add("dose", phase=p["name"], bursts=int(got[0]), dose_us=int(got[1]))
        if [int(x) for x in got] != [p["bursts"], p["dose_us"]]:
            raise Stop(f"{p['name']}: fifo-burst did {got[0]} bursts of {got[1]} us, the plan "
                       f"{p['bursts']} of {p['dose_us']}")
        return True

    # ---- END: the capture closed in END's second, the last anchor, the counter samples past END ----
    def end(self):
        """END, the last anchor, and the samples to the first surely after END's intent (V9)."""
        self.transition("END", "none", self.close_capture, self.closed, self.end_at)
        ended = self.intent_time
        self.anchor()
        until = self.clock.now() + 5
        lo = min(x["host_before"] - x["uptime"] for x in self.anchors)
        while self.clock.now() < until and not any(type(s["uptime"]) is float and s["uptime"] + lo >= ended
                                                   for s in self.samples()):
            self.clock.sleep(0.2)
        self.write_board(ended)
        self.unit_stop("sampler", "arecord", "aplay")

    def close_capture(self):
        """TERM to the reader in END's second: END is the plan's last second; the reader then reads its tail."""
        self.change("host: usbiso-ramp ended (TERM)")
        rc, _ = self.cmd(["systemctl", "--user", "kill", "-s", "TERM", self.unit_name("cap") + ".service"])
        until = self.clock.now() + 15
        while self.clock.now() < until and self.footer() is None:
            self.clock.sleep(0.2)
        return YES if rc == 0 else UNKNOWN

    def footer(self):
        try:
            with open(os.path.join(self.o, "sec.jsonl"), encoding="utf-8") as f:
                last = f.read().split("\n")[-2]
            r = json.loads(last)
        except (OSError, ValueError, IndexError):
            return None
        return r if isinstance(r, dict) and r.get("rec") == "footer" else None

    def closed(self):
        f = self.footer()
        if f is None:
            return UNKNOWN
        return YES if f.get("end") == self.end_at and f.get("rc") == 0 else NO

    # ---- the restore: each intent's undo, newest first, then both boards against the found state ----
    def undos(self):
        """Each undo's first word: what makes it. Each answers yes, no or unknown, and every answer counts."""
        return {"none": lambda: YES, "load": self.undo_load, "stop": lambda: self.left("bridge"),
                "capture": lambda: self.units_gone(("cap", "arecord", "aplay", "sampler")),
                "unbind": self.undo_unbind, "format": self.undo_format, "sim": self.undo_sim,
                "stack": self.undo_stack, "unstage": self.undo_unstage}

    def undo_load(self):
        """The load's processes on both boards stopped, then the partner's directory removed."""
        bridge, partner = self.left("bridge"), self.left("partner")
        if partner != YES:
            return accept(bridge, partner)
        return accept(bridge, YES if self.line("partner", "unstage", self.pt) == "unstaged" else UNKNOWN)

    def undo_unbind(self, i):
        rc, r = self.ctl("unbind", self.b["PARTNER_EID"], 0, self.b["BRIDGE_EID"], int(i))
        return UNKNOWN if r is None else YES if rc == 0 and r["st"] == 0 else NO

    def undo_format(self, i, fmt):
        rc, r = self.ctl("setfmt", self.b["BRIDGE_EID"], "in", int(i), fmt)
        return UNKNOWN if r is None else YES if rc == 0 and r.get("ok") is True and r.get("readback") == fmt else NO

    def undo_sim(self, *args):
        """The partner's milan-mediad back on its found arguments."""
        halted = self.line("partner", "mediad-halt")
        if halted != "stopped":
            return UNKNOWN if halted is None else NO
        if self.board("partner", "mediad-start", *args)[0] != 0:
            return UNKNOWN
        now = self.line("partner", "mediad-args")
        return UNKNOWN if now is None else YES if shlex.split(now) == list(args) else NO

    def undo_stack(self):
        """The bridge's stack restarted on its own avb.env, its media daemon as found."""
        if self.board("bridge", "stack", timeout=int(self.b["STACK_SECS"]))[0] != 0:
            return UNKNOWN
        self.clock.sleep(int(self.b["SETTLE_SECS"]))
        rc, media = self.board("bridge", "media")
        was = kv(self.found["bridge"]).get("milan-mediad:", "").replace("/usr/sbin/milan-mediad", "").split()
        if rc != 0 or not media.strip():
            return UNKNOWN
        return YES if media.splitlines()[0].split()[1:] == was else NO

    def undo_unstage(self):
        """The bridge's directory removed, only once no process of the run is left there."""
        left = self.left("bridge")
        if left != YES:
            return left
        return YES if self.line("bridge", "unstage", self.pt) == "unstaged" else UNKNOWN

    def undo(self, what):
        w = shlex.split(what)
        make = self.undos().get(w[0]) if w else None
        try:
            return make(*w[1:]) if make else UNKNOWN
        except TypeError:
            return UNKNOWN                          # an undo with the wrong words

    def left(self, who):
        """The run's processes on a board stopped: yes when none is left."""
        last = self.line(who, "stop", self.pt)
        return YES if last == "left 0" else UNKNOWN if last is None else NO

    def identity(self):
        """Before any undo: each board is the one found, in the same boot (a reboot ends what the journal
        changed; its undos would act on a later session)."""
        answers = []
        for who in ("bridge", "partner"):
            st, _ = self.board_state(who)
            was = self.binding["boards"][who]
            answers.append(UNKNOWN if st is None else YES if (st["id"], st["boot"]) == (was["id"], was["boot"]) else NO)
            if st is not None and (st["id"], st["boot"]) != (was["id"], was["boot"]):
                self.say(f"restore: the {who} is not the board and boot the run found: {st['id']} {st['boot']}")
        return accept(*answers)

    def verify(self):
        """yes when both boards, the bridge's input formats and bindings are as found and no unit is left."""
        answers = {}
        for who in ("bridge", "partner"):
            st, out = self.board_state(who)
            if st is None:
                answers[who] = UNKNOWN
                continue
            answers[who] = YES if out.splitlines() == self.found[who].splitlines() else NO
        for i in range(4):
            fmt, rx = self.getfmt(i), self.rx(i)
            was = (self.found["fmt"][i], tuple(self.found["rx"][i]))
            answers[f"input {i}"] = UNKNOWN if fmt is None or rx is None else YES if (fmt, rx) == was else NO
        answers["host units"] = self.units_gone(RUN_UNITS)
        self.restore_log({"verify": answers, "t": round(self.clock.now(), 3)})
        bad = {k: v for k, v in answers.items() if v != YES}
        if bad:
            self.say(f"NOT RESTORED: {bad}")
        return accept(*answers.values())

    def restore_log(self, rec):
        try:
            with open(os.path.join(self.o, "restore.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        except OSError as e:
            self.log_failed = True
            print(f"restore.jsonl not written ({e}): {json.dumps(rec)}", flush=True)

    def quiesce(self):
        """Nothing of the run still in flight: no toggle or uptime session of its own, and, for the guard or a
        --restore, the runner's scope killed and empty."""
        if self.playing:
            try:
                os.killpg(self.playing[3].pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.playing[3].wait()
            group_gone(self.playing[3].pid, KILL_WAIT)
            self.playing = None
        self.uptimes_close()
        scope = self.binding.get("scope", "")
        if not scope or scope == os.environ.get("USB_AB_SCOPE"):
            return YES                             # the runner itself: run() waits for each command
        self.cmd(["systemctl", "--user", "kill", "-s", "KILL", scope + ".scope"])
        until = self.clock.now() + QUIESCE_SECS
        while (st := self.unit_state(scope + ".scope")) != "gone" and self.clock.now() < until:
            self.clock.sleep(0.5)
        if st != "gone":
            self.say(f"restore: the runner's scope {scope} did not end")
        return YES if st == "gone" else UNKNOWN

    def restore(self):
        """Undo what the journal says changed: "restored" only when every undo answered yes, the boards
        verify as found, the reservation still answers yes and every journal and log write succeeded; else
        "not restored", the recovery note kept. "refused": a board is not the one or the boot found."""
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)
        self.state = "restore"
        recs = self.journal.recs if self.journal else read_journal(os.path.join(self.o, "journal.jsonl"))
        intents = [r for r in recs if r.get("rec") == "intent"]
        if all(r["to"] in ("RESERVED", "SNAPSHOT") for r in intents):
            self.say("restore: nothing was changed")
            return "restored"
        with open(os.path.join(self.o, "found.json"), encoding="utf-8") as f:
            self.found = json.load(f)
        answers = [self.quiesce()]
        self.change("restore: the host's units of the run stopped")
        answers.append(self.unit_stop(*RUN_UNITS))     # the host's own traffic first: no board contact
        at_end = (recs[-1].get("rec") in ("result", "anchor") and self.state_of(recs) == "END"
                  and not any(r["to"] == "RESTORED" for r in intents))
        journal = Journal(os.path.join(self.o, "journal.jsonl"), recs) if at_end else None
        if journal:
            try:
                journal.add("intent", **{"from": "END", "to": "RESTORED", "at": math.floor(self.clock.now()),
                                         "time": round(self.clock.now(), 6), "undo": "none"})
            except Stop as e:
                self.say(f"restore: {e}")
                journal = None
                answers.append(UNKNOWN)            # the undos still run; the run is then not restored
        refused = False
        try:
            who = self.identity()
            refused = who == NO
            answers.append(who)
            for r in reversed(intents) if who == YES else ():
                self.change(f"restore: {r['undo']} ({r['to']})")
                try:
                    answer = self.undo(r["undo"])
                except Lapsed:
                    raise
                except Stop as e:
                    answer = UNKNOWN
                    self.say(f"restore: {r['undo']}: {e}")
                self.restore_log({"undo": r["undo"], "of": r["to"], "answer": answer})
                answers.append(answer)
            if who == YES:
                answers.append(self.verify())
        except Lapsed as e:
            answers.append(UNKNOWN)
            self.say(f"restore: stopped, no board contacted from here on: {e}")
        except Stop as e:
            answers.append(UNKNOWN)
            self.say(f"restore: {e}")
        guard = self.lock_check()
        answer = accept(*answers)
        if journal:
            try:
                journal.add("result", to="RESTORED", guard=guard, readback=answer)
            except Stop as e:
                self.say(f"restore: {e}")
                answer = UNKNOWN
        answer = accept(answer, guard, NO if self.log_failed else YES)
        if answer == YES:
            try:
                os.remove(os.path.join(self.o, "RECOVERY"))
            except OSError as e:
                self.say(f"restore: the recovery note not removed: {e}")
                answer = UNKNOWN
        if answer == YES:
            self.say("restored: both boards, the bridge's input formats and bindings as found; no unit left")
            return "restored"
        self.post(f"NOT RESTORED ({answer}{', refused: not the boards or boot found' if refused else ''}): "
                  f"{self.o}/RECOVERY")
        return "refused" if refused else "not restored"

    @staticmethod
    def state_of(recs):
        """The last state a transition reached: its result says yes twice."""
        done = [r["to"] for r in recs if r.get("rec") == "result" and r.get("readback") == r.get("guard") == YES]
        return done[-1] if done else "START"


def lock(o, wait):
    """The run directory's lock: held by its run, its restore and its guard, one at a time."""
    fd = os.open(os.path.join(o, "lock"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    until = time.time() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.time() >= until:
                raise Refused(f"{o}: another run or restore holds it") from None
            time.sleep(1)


def in_scope():
    """Run this runner inside its own host scope unit (the run's every command with it): the guard ends the
    scope, so nothing the run started outlives it. Returns the scope's name, once inside."""
    if os.environ.get("USB_AB_SCOPE"):
        return os.environ["USB_AB_SCOPE"]
    scope = f"{U}-scope-{time.strftime('%Y%m%d%H%M%S')}-{os.getpid()}"
    os.environ["USB_AB_SCOPE"] = scope
    try:
        os.execvp("systemd-run", ["systemd-run", "--user", "-q", "--scope", "--collect", "--unit", scope,
                                  sys.executable, "-I", os.path.abspath(__file__), *sys.argv[1:]])
    except OSError as e:
        raise Refused(f"systemd-run --scope: {e}") from None


def start(bench, label, plan_path):
    scope = in_scope()
    r = Runner(bench, label)
    plan = PLAN
    if plan_path:
        with open(plan_path, encoding="utf-8") as f:
            plan = json.load(f)
    r.plan = check_plan(plan)
    os.makedirs(os.path.dirname(r.o), exist_ok=True)
    try:
        os.mkdir(r.o)
    except FileExistsError:
        raise Refused(f"{r.o} exists: take a new LABEL (a run directory holds one attempt)") from None
    lock(r.o, 0)
    r.plan_path = r.o + ".plan.json"                 # PLAN, outside the run directory (EVIDENCE.md)
    write_atomic(r.plan_path, json.dumps({"toggle_secs": plan["toggle_secs"], "phases": plan["phases"]}, indent=1))
    for c in ("aplay", "arecord", r.b["IPERF3"], "systemd-run", "systemctl", "python3", "sudo", r.b["SSH"]):
        if not any(os.access(os.path.join(d, c), os.X_OK) for d in os.environ.get("PATH", "").split(":")):
            raise Refused(f"{c} not found")
    for f in ("build/usbiso-ramp", "build/fifo-burst-arm64", "board.sh", "aecp-ctl.py", "grade.py"):
        if not os.path.isfile(os.path.join(H, f)):
            raise Refused(f"{H}/{f} missing (README: building)")
    if run(["sudo", "-n", "true"], 10)[0] != 0:
        raise Refused("sudo -n asks for a password (README: the bench)")
    if r.b["HOST_LL"]:
        rc, out = run(["ip", "-6", "addr", "show", "dev", r.b["HOST_IF"]], 10)
        if rc != 0 or r.b["HOST_LL"] not in out:
            raise Refused(f"the host's {r.b['HOST_LL']} is not on {r.b['HOST_IF']} (README: the host's link)")
    r.scope, r.run_id = scope, scope.removeprefix(f"{U}-scope-")
    r.pt = f"/tmp/usb-audio-ab-{r.run_id}"
    r.cid = r.b["CONTROLLER_ID"] or f"{(secrets.randbits(8) & 0xfc) | 2:02x}{secrets.token_hex(7)}"
    total = sum(p["secs"] for p in plan["phases"])
    r.unit_max = int(r.b["LEAD_SECS"]) + total + 900
    r.capture_secs = int(r.b["LEAD_SECS"]) + total + 60
    r.evidence_mb = 14 * r.capture_secs + 64         # about 13 MB a second with playback (EVIDENCE.md)
    if shutil.disk_usage(r.o).free < r.evidence_mb << 20:
        raise Refused(f"{r.o}: less than {r.evidence_mb} MB free for the capture's evidence")
    r.anchors = []
    write_atomic(os.path.join(r.o, "run.json"), json.dumps({"run_id": r.run_id, "scope": scope}))
    r.journal = Journal(os.path.join(r.o, "journal.jsonl"))
    stopped = None

    def on_signal(sig, _frame):
        raise Stop(f"signal {signal.Signals(sig).name}")

    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, on_signal)
    r.say(f"start {label} (run {r.run_id}, controller {r.cid}): {len(plan['phases'])} phases, {total} s")
    try:
        r.run_all(plan)
    except Stop as e:
        stopped = str(e)
        r.post(f"STOP in {r.state}: {stopped}")
    except Exception as e:                         # a fault of the runner's own stops and restores the same
        stopped = f"the runner failed: {e!r}"
        r.post(f"STOP in {r.state}: {stopped}")
    restored = r.restore() == "restored"
    with open(os.path.join(r.o, "restore.end"), "w"):
        pass
    changed = any(x["rec"] == "intent" and x["to"] not in ("RESERVED", "SNAPSHOT") for x in r.journal.recs)
    if not changed:
        return 3
    rc, out = run(["python3", "-I", os.path.join(H, "grade.py"), "run", r.o, r.plan_path], 3600, env=r.env())
    with open(os.path.join(r.o, "grade.txt"), "w", encoding="utf-8") as f:
        f.write(out)
    verdict = (out.strip().splitlines() or ["RUN INCOMPLETE: the grader said nothing"])[-1]
    r.post(verdict)
    if stopped is not None or not restored:
        return 1
    return rc if rc in (0, 4, 5) else 5


def restore_only(bench, label, guard_pid=None):
    r = Runner(bench, label)
    if not os.path.isdir(r.o):
        raise Refused(f"{r.o}: no such run")
    if guard_pid is not None:
        r.clock.idle()
        while alive(guard_pid):
            time.sleep(0.5)
        if not os.path.exists(os.path.join(r.o, "RECOVERY")) or os.path.exists(os.path.join(r.o, "restore.end")):
            return 0
    lock(r.o, 900)
    if not os.path.exists(os.path.join(r.o, "RECOVERY")):
        print(f"{r.o}: restored already, or never changed: nothing to restore")
        return 0
    try:
        with open(os.path.join(r.o, "run.json"), encoding="utf-8") as f:
            r.binding = json.load(f)
        recs = read_journal(os.path.join(r.o, "journal.jsonl"))
    except (OSError, ValueError) as e:
        raise Refused(f"{r.o}: run.json or the journal not read: {e}") from None
    keys = ("run_id", "pt", "cid", "unit_max", "scope", "bench_sha256", "journal_head", "boards")
    if not isinstance(r.binding, dict) or any(k not in r.binding for k in keys):
        raise Refused(f"{r.o}/run.json does not bind the run: RECOVERY says how to restore by hand")
    if sha256_file(r.bench_path) != r.binding["bench_sha256"]:
        raise Refused(f"{bench} is not the bench file of the run in {r.o}")
    if completed(recs):
        os.remove(os.path.join(r.o, "RECOVERY"))
        print(f"{r.o}: its journal says restored: no board contacted, the recovery note removed")
        return 0
    with open(os.path.join(r.o, "journal.jsonl"), "rb") as f:
        head = hashlib.sha256(f.readline()).hexdigest()
    why = "it is not the run's journal" if head != r.binding["journal_head"] else journal_problem(recs)
    if why:
        raise Refused(f"{r.o}/journal.jsonl: {why}: RECOVERY says how to restore by hand")
    r.run_id, r.pt, r.cid, r.unit_max = (r.binding[k] for k in ("run_id", "pt", "cid", "unit_max"))
    r.say("restore requested" + (" by the guard" if guard_pid else ""))
    got = r.restore()
    with open(os.path.join(r.o, "restore.end"), "w"):
        pass
    return {"restored": 0, "not restored": 1, "refused": 2}[got]


def main():
    a = sys.argv[1:]
    try:
        if a[:1] == ["--restore"] and len(a) == 3:
            return restore_only(a[1], a[2])
        if a[:1] == ["--guard"] and len(a) == 4 and a[1].isdigit():
            return restore_only(a[2], a[3], int(a[1]))
        if len(a) in (2, 3) and not a[0].startswith("-"):
            return start(a[0], a[1], a[2] if len(a) == 3 else None)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
