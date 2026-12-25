#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""run-ab.py: one image's pass through the USB audio A/B run on a bridge and its partner, as journaled transitions.

    run-ab.py BENCH LABEL [PLAN]       a run, its evidence in OUT/LABEL (refused when that exists)
    run-ab.py --restore BENCH LABEL    both boards back as OUT/LABEL found them, from its journal
    run-ab.py --guard PID BENCH LABEL  (the guard unit) --restore once PID is gone, if it did not restore

A run exits with grade.py's verdict once both boards are restored: 0 CLEAN, 4 DEFECT, 5 INCOMPLETE. It exits 1
when it stopped or the boards are not as found, 2 when the bench refused it, 3 when it changed nothing.
--restore exits 0 once both boards are as found, 1 when they are not, 2 when it may not restore.

BENCH is a file of KEY=VALUE lines (bench.env.example). PLAN is a JSON file with toggle_secs and phases, as the
journal's plan record (EVIDENCE.md); without it the plan is PLAN below. README.md says what each state does.

Every transition runs the reservation check (LOCK_CHECK, an executable that must exit 0 and name both boards'
entity IDs), appends its intent with the undo that reverses it, makes the change, reads it back and appends the
result. A probe answers yes, no or unknown; only yes goes on. Every stop restores: each intent's undo, newest
first, then both boards checked against what SNAPSHOT found.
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
import signal
import subprocess
import sys
import time

H = os.path.dirname(os.path.abspath(__file__))
STATES = ("RESERVED", "SNAPSHOT", "STAGED", "STACK", "SIM", "FORMAT", "BOUND", "CAPTURE")
YES, NO, UNKNOWN = "yes", "no", "unknown"
COUNTERS = ("playout_underruns", "playout_placements", "playout_jumps", "usb_in_missed", "usb_out_missed",
            "listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked")
LOADS = ("none", "full", "quiet")
BRIDGE_INPUT = 1                   # the bridge's input the partner feeds; its counters are listener1's
U = "usb-audio-ab"                 # host user units: U-RUN-NAME, the guard U-guard-RUN
PROBE_EVERY = 5                    # seconds between load probes (the grader wants one per 10 s)
ANCHOR_WIDTH = 0.4                 # the widest anchor (EVIDENCE.md)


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


class Refused(Exception):
    """The run does not start: nothing was changed."""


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
    return got


def check_plan(plan):
    """The plan holds together as the grader reads it, and each phase fits what the runner does in it."""
    ts, names = plan.get("toggle_secs"), [p.get("name") for p in plan.get("phases", [])]
    if set(plan) != {"toggle_secs", "phases"} or type(ts) is not int or ts < 1 or not names:
        raise Refused("the plan: toggle_secs and phases, nothing else")
    if len(set(names)) != len(names) or set(names) & set(STATES + ("START", "END", "RESTORED")):
        raise Refused("the plan: phase names repeat or are state names")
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
    return plan


def run(argv, timeout, stdin=None, env=None):
    """(exit status, stdout); status None when it did not end in TIMEOUT s. Its whole session ends with it."""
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
        if isinstance(e, subprocess.TimeoutExpired):
            return None, ""
        raise


def kv(text):
    """Lines 'KEY VALUE' as a dict, the first word the key."""
    return dict(line.split(" ", 1) if " " in line else (line, "") for line in text.splitlines() if line)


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


def read_journal(path):
    """The journal's complete records; a cut last line is not one."""
    recs = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.endswith("\n"):
                recs.append(json.loads(line))
    return recs


class Runner:
    def __init__(self, bench_path, label):
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", label):
            raise Refused("LABEL: letters, digits, '.', '_' and '-' only")
        self.bench_path = os.path.realpath(bench_path)
        self.b = read_bench(self.bench_path)
        self.label = label
        self.o = os.path.join(os.path.realpath(self.b["OUT"]), label)
        self.secs = int(self.b["CMD_SECS"])
        self.state = "START"
        self.journal = None
        self.found = {}
        self.uptimes = None                        # the bridge's uptime session (anchors)
        self.load = "none"
        self.ncm = False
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
            with open(self.b["STATUS_FILE"], "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M')} AB {self.label} {text[:400]}\n")
        self.say(f"posted: {text}")

    def change(self, text):
        """Each change logged before it is made (the bench's change log, or the run's)."""
        path = self.b["CHANGE_LOG"] or os.path.join(self.o, "changes.log")
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {text} (usb-audio-ab {self.label})\n")
        except OSError as e:
            raise Stop(f"the change log {path} is not writable ({e}): not made: {text}") from None

    # ---- the bench's commands; each child sees the state it runs in (USB_AB_STATE) ----
    def env(self):
        return dict(os.environ, USB_AB_STATE=self.state, USB_AB_RUN=self.o)

    def cmd(self, argv, timeout=None, stdin=None):
        return run(argv, timeout or self.secs, stdin, self.env())

    def board(self, who, *args, timeout=None):
        """board.sh ARGS on the bridge or the partner: (status, stdout)."""
        host = self.b["BRIDGE_SSH"] if who == "bridge" else self.b["PARTNER_SSH"]
        return self.cmd([self.b["SSH"], "-T", host, "sh", "-s", "--", *map(str, args)], timeout, self.board_sh)

    def line(self, who, *args, timeout=None):
        """board.sh ARGS's last line, or None when it failed or said nothing."""
        rc, out = self.board(who, *args, timeout=timeout)
        lines = out.strip().splitlines()
        return lines[-1] if rc == 0 and lines else None

    def ctl(self, *args):
        """aecp-ctl.py ARGS: its JSON object, or None without an answer."""
        rc, out = self.cmd(["sudo", "-n", "timeout", "30", "python3", "-I", os.path.join(H, "aecp-ctl.py"),
                            "--controller", self.cid, self.b["HOST_IF"], os.path.join(self.o, "aecp"), *map(str, args)])
        try:
            r = json.loads(out.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None
        return r if isinstance(r, dict) and type(r.get("st")) is int else None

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

    def active(self, name):
        rc, out = self.cmd(["systemctl", "--user", "is-active", self.unit_name(name)])
        out = out.strip()
        if rc == 0 and out == "active":
            return YES
        return NO if rc is not None and rc != 0 and out in ("inactive", "failed") else UNKNOWN

    def unit_stop(self, *names):
        self.cmd(["systemctl", "--user", "stop", *map(self.unit_name, names)])

    def units_left(self):
        """yes when no unit of this run is active (the guard is not one: its name differs), no when one is,
        unknown without an answer."""
        rc, out = self.cmd(["systemctl", "--user", "list-units", "--no-legend", "--plain", "--state=active",
                            f"{U}-{self.run_id}-*"])
        if rc != 0:
            return UNKNOWN
        return NO if out.strip() else YES

    def lock_check(self):
        """The reservation: LOCK_CHECK exits 0 and names both boards' entity IDs."""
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

    # ---- transitions ----
    def transition(self, to, undo, do, readback, at=None):
        """The guard, the intent, the change, its readback and the result; a stop unless both say yes."""
        guard = self.lock_check()
        if guard != YES:
            raise Stop(f"the reservation check answered {guard} before {to}")
        while at is not None and (wait := at - time.time()) > 0:
            time.sleep(min(0.05, wait))
        now = time.time()
        at = math.floor(now) if at is None else at
        if not at <= now < at + 1:
            raise Stop(f"{to} due in second {at}, too late at {now:.3f}")
        self.change(f"{to}: {undo}")
        self.journal.add("intent", **{"from": self.state, "to": to, "at": at, "time": round(now, 6), "undo": undo})
        self.state, why = to, ""
        try:
            do()
            answer = readback()
        except Stop as e:
            answer, why = UNKNOWN, str(e)
        guard = self.lock_check()
        self.journal.add("result", to=to, guard=guard, readback=answer)
        if answer != YES or guard != YES:
            raise Stop(f"{to}: read back {answer}, reservation {guard}{': ' + why if why else ''}")
        self.say(f"{to}: done, read back yes")

    def run_all(self, plan):
        self.journal.add("plan", schema=1, label=self.label, toggle_secs=plan["toggle_secs"], phases=plan["phases"])
        self.transition("RESERVED", "none", lambda: None, self.reserved)
        self.transition("SNAPSHOT", "none", self.snapshot, self.snapshot_ok)
        self.transition("STAGED", "unstage", self.stage, self.staged)
        self.transition("STACK", "stack", self.stack, self.stack_up)
        self.transition("SIM", shlex.join(["sim", *self.found["partner_args"]]), self.sim, self.sim_on)
        fmt = self.found["fmt"][BRIDGE_INPUT]
        self.transition("FORMAT", f"format {BRIDGE_INPUT} {fmt}", self.set_format, self.format_ok)
        self.transition("BOUND", f"unbind {BRIDGE_INPUT}", self.bind, self.bound)
        self.transition("CAPTURE", "capture", lambda: self.capture(plan), self.capturing)
        self.phases(plan)
        self.end(plan)

    # ---- RESERVED: the bench is this run's, and both boards answer ----
    def reserved(self):
        up = [self.line(who, "uptime") for who in ("bridge", "partner")]
        if not all(u and re.fullmatch(r"\d+\.\d+", u) for u in up):
            return UNKNOWN
        return self.lock_check()

    # ---- SNAPSHOT: both boards, the bridge's inputs and the host as found; nothing changed yet ----
    def snapshot(self):
        f = self.found
        f["bridge"] = self.board("bridge", "state")
        f["partner"] = self.board("partner", "state")
        f["partner_args"] = shlex.split(self.line("partner", "mediad-args") or "")
        f["fmt_raw"] = [self.ctl("getfmt", self.b["BRIDGE_EID"], "in", i) for i in range(4)]
        f["rx_raw"] = [self.ctl("rx", self.b["BRIDGE_EID"], i) for i in range(4)]
        f["fmt"] = [r and r.get("fmt") for r in f["fmt_raw"]]
        f["host"] = self.host_device()
        with open(os.path.join(self.o, "found.json"), "w", encoding="utf-8") as fh:
            json.dump(f, fh, indent=1)

    def snapshot_ok(self):
        f, why = self.found, []
        rcs = [f["bridge"][0], f["partner"][0]] + [r is not None for r in f["fmt_raw"] + f["rx_raw"]]
        if rcs[:2] != [0, 0] or not all(rcs[2:]) or not f["partner_args"] or f["host"] is None:
            raise Stop("the found state not all read")
        br, pa = kv(f["bridge"][1]), kv(f["partner"][1])
        if not {"build", "boot", "id"} <= set(br) or not {"boot", "id"} <= set(pa):
            raise Stop("a board's found state is not board.sh's")
        if br.get("staged") != "none" or pa.get("staged") != "none":
            why.append("a board holds another run's directory")
        if br.get("run_processes") != "0" or pa.get("run_processes") != "0":
            why.append("processes of another run are running")
        if any(v == "none" for k, v in br.items() if k.endswith(":")):
            why.append("a media daemon of the bridge is not running")
        args = f["partner_args"]
        if "-S" in args or "-i" not in args:
            why.append(f"the partner's milan-mediad: {shlex.join(args)[:100]}")
        if any(r["st"] != 0 for r in f["fmt_raw"] + f["rx_raw"]) or not all(
                type(x) is str and re.fullmatch(r"[0-9a-f]{16}", x) for x in f["fmt"]):
            why.append(f"the bridge's input formats and bindings not all read: {f['fmt']}")
        if f["rx_raw"][BRIDGE_INPUT].get("tk") != "0" * 16:
            why.append(f"the bridge's input {BRIDGE_INPUT} already bound")
        if self.units_left() != YES:
            why.append("units of this run already active")
        if why:
            self.say("SNAPSHOT: " + "; ".join(why))
            return NO
        return YES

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

    # ---- STAGED: the recovery note and the guard unit on the host; the run's directory on the bridge ----
    def stage(self):
        with open(os.path.join(self.o, "RECOVERY"), "w", encoding="utf-8") as f:
            f.write("A usb-audio-ab run changed the boards and has not restored them, or its restore did not\n"
                    "match the found state. Its journal and found state are in this directory. To restore:\n"
                    f"  {os.path.join(H, 'run-ab.py')} --restore {self.bench_path} {self.label}\n")
        self.unit("guard", self.b["CPUS_GEN"], ["python3", "-I", os.path.join(H, "run-ab.py"), "--guard",
                                                str(os.getpid()), self.bench_path, self.label])
        self.change(f"the bridge: stage {self.pt} (avb.env with AVB_SRP_DOMAIN=none, board.sh, fifo-burst)")
        if self.line("bridge", "stage", self.pt) != "1":
            raise Stop(f"{self.pt} not staged")
        for src, dest in ((os.path.join(H, "board.sh"), "board.sh"),
                          (os.path.join(H, "build/fifo-burst-arm64"), "fifo-burst")):
            if self.put(src, f"{self.pt}/{dest}") != YES:
                raise Stop(f"{dest} not staged")

    def put(self, src, dest):
        """SRC copied to the bridge, its hash read back."""
        with open(src, "rb") as f:
            data = f.read()
        rc, out = self.cmd([self.b["SSH"], "-T", self.b["BRIDGE_SSH"],
                            f"cat > {dest} && chmod 755 {dest} && sha256sum {dest}"], None, data)
        if rc is None or not out.strip():
            return UNKNOWN
        return YES if rc == 0 and out.split()[0] == hashlib.sha256(data).hexdigest() else NO

    def staged(self):
        if self.active("guard") != YES:
            return UNKNOWN
        st = self.board("bridge", "state")
        if st[0] != 0 or "staged" not in kv(st[1]):
            return UNKNOWN
        return YES if kv(st[1])["staged"] == f"{self.pt} none" else NO

    # ---- STACK: the bridge's stack restarted on the run's avb.env (direct-link mode); the gadget untouched ----
    def stack(self):
        self.board("bridge", "stack", f"{self.pt}/avb.env", timeout=int(self.b["STACK_SECS"]))
        time.sleep(int(self.b["SETTLE_SECS"]))

    def stack_up(self):
        rc, media = self.board("bridge", "media")
        if rc != 0 or not media.strip():
            return UNKNOWN
        loops = " -Z " in kv(self.found["bridge"][1]).get("milan-mediad:", "") + " "
        if loops and (" -Z " not in media.splitlines()[0] + " " or "loops-refused" in media
                      or not re.search(r"mode=loops|listener loop:", media)):
            self.say(f"STACK: the loops did not start: {media[:300]}")
            return NO
        for _ in range(30):                        # gPTP locked or master within 60 s
            rc, g = self.board("bridge", "gptp")
            if rc == 0 and re.search(r"^(locked=1|port_state=MASTER)$", g, re.M):
                return YES
            time.sleep(2)
        return NO if rc == 0 else UNKNOWN

    # ---- SIM: the partner's milan-mediad as found plus -S 0, a counting ramp locked to gPTP ----
    def sim(self):
        if self.line("partner", "mediad-halt") != "stopped":
            raise Stop("the partner's milan-mediad did not stop")
        self.board("partner", "mediad-start", *self.found["partner_args"], "-S", "0")
        time.sleep(int(self.b["SIM_SECS"]))

    def sim_on(self):
        args = self.line("partner", "mediad-args")
        if args is None:
            return UNKNOWN
        return YES if shlex.split(args) == self.found["partner_args"] + ["-S", "0"] else NO

    # ---- FORMAT, BOUND: the stream format set and read back, then each bind right after a set and a read ----
    def set_format(self):
        self.setfmt_answer = self.ctl("setfmt", self.b["BRIDGE_EID"], "in", BRIDGE_INPUT, self.b["FMT"])

    def format_ok(self):
        r = self.ctl("getfmt", self.b["BRIDGE_EID"], "in", BRIDGE_INPUT)
        if r is None or self.setfmt_answer is None:
            return UNKNOWN
        return YES if r["st"] == 0 and self.setfmt_answer["st"] == 0 and r.get("fmt") == self.b["FMT"] else NO

    def bind(self):
        for attempt in (1, 2, 3):
            self.set_format()
            if self.format_ok() != YES:
                raise Stop(f"the input {BRIDGE_INPUT} did not take {self.b['FMT']} and read it back: no bind")
            self.ctl("bind", self.b["PARTNER_EID"], 0, self.b["BRIDGE_EID"], BRIDGE_INPUT)
            time.sleep(int(self.b["BIND_SECS"]))
            if self.bound() == YES:
                return
            self.say(f"BOUND: the input {BRIDGE_INPUT} not bound and locked after bind {attempt}")

    def bound(self):
        rx = self.ctl("rx", self.b["BRIDGE_EID"], BRIDGE_INPUT)
        rc, lis = self.board("bridge", "listener", BRIDGE_INPUT)
        if rx is None or rc != 0 or not lis.strip():
            return UNKNOWN
        ok = (rx["st"] == 0 and rx.get("tk") == self.b["PARTNER_EID"] and rx.get("tu") == 0
              and f"listener{BRIDGE_INPUT}_locked=1" in lis.split())
        return YES if ok else NO

    # ---- CAPTURE: usbiso-ramp from t0 on, the card held open, the bridge's counters once a second ----
    def capture(self, plan):
        h, b = self.found["host"], self.b
        self.t0 = math.floor(time.time()) + int(b["LEAD_SECS"])
        total = sum(p["secs"] for p in plan["phases"])
        self.unit("cap", b["CPU_CAP"], ["sudo", "-n", "chrt", "-f", "50", "taskset", "-c", b["CPU_CAP"],
                                        os.path.join(H, "build/usbiso-ramp"), "--live", str(h["bus"]),
                                        "--dev", str(h["dev"]), "--ep", "0x82", "--ep-out", "0x01",
                                        "--ramp-bits", "3", "--t0", str(self.t0), "--seconds",
                                        str(int(b["LEAD_SECS"]) + total + 60), "--out", self.o,
                                        "--ring-mb", "128", "--evidence-mb", "256"])
        self.unit("arecord", b["CPUS_AUDIO"], ["sudo", "-n", "chrt", "-f", "60", "taskset", "-c", b["CPUS_AUDIO"],
                                               "arecord", "-q", *self.alsa(), "/dev/null"])
        if plan["phases"][0]["play"] == "held":
            self.play()
        # the long-running parts run the staged board.sh: their stdin stays theirs
        self.unit("sampler", b["CPUS_GEN"], ["bash", "-c", f"exec {shlex.quote(b['SSH'])} -T "
                                             f"{shlex.quote(b['BRIDGE_SSH'])} sh {self.pt}/board.sh sample "
                                             f"< /dev/null > {shlex.quote(os.path.join(self.o, 'board-raw.txt'))}"])
        self.uptimes = subprocess.Popen([b["SSH"], "-T", b["BRIDGE_SSH"], "sh", f"{self.pt}/board.sh", "uptimes"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        env=self.env(), start_new_session=True, bufsize=0)

    def alsa(self):
        return ["-D", f"hw:CARD={self.found['host']['card']},DEV=0", "-t", "raw", "-c", "32", "-f", "S32_LE",
                "-r", "48000", "--buffer-time=200000"]

    def play(self):
        b = self.b
        self.unit("aplay", b["CPUS_AUDIO"], ["sudo", "-n", "chrt", "-f", "60", "taskset", "-c", b["CPUS_AUDIO"],
                                             "aplay", "-q", *self.alsa(), "/dev/zero"])

    def capturing(self):
        """The capture's header at t0 and a ramp on the IN endpoint, the units up, two counter samples."""
        until = self.t0 - 3
        while time.time() < until:
            ramp = header = False
            try:
                with open(os.path.join(self.o, "events.jsonl"), encoding="utf-8") as f:
                    ramp = any('"ev":"ramp_start"' in line for line in f)
                with open(os.path.join(self.o, "sec.jsonl"), encoding="utf-8") as f:
                    header = json.loads(f.readline()) == {"rec": "header", "schema": 1, "t0": self.t0}
            except (OSError, ValueError):
                pass
            if ramp and header and len(self.samples()) >= 2:
                units = [self.active(u) for u in ("cap", "arecord", "sampler")]
                return YES if units == [YES] * 3 else NO if NO in units else UNKNOWN
            time.sleep(0.5)
        self.say("CAPTURE: no ramp, no header or no counter samples before t0")
        return UNKNOWN

    # ---- anchors and the counter samples ----
    def anchor(self):
        """The bridge's uptime between two host times, the narrowest of five, journaled."""
        best = None
        for _ in range(5):
            a = time.time()
            try:
                self.uptimes.stdin.write(b"\n")
                self.uptimes.stdin.flush()
                ready, _, _ = select.select([self.uptimes.stdout], [], [], 2)
                words = self.uptimes.stdout.readline().decode().split() if ready else []
            except (OSError, ValueError):
                words = []
            z = time.time()
            if len(words) != 2 or not re.fullmatch(r"\d+\.\d+", words[0]):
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
        tmp = os.path.join(self.o, "board.jsonl.new")
        with open(tmp, "w", encoding="utf-8") as f:
            for n, x in enumerate(s[first:last + 1]):
                f.write(json.dumps({"seq": n, **x}, separators=(",", ":")) + "\n")
        os.replace(tmp, os.path.join(self.o, "board.jsonl"))

    # ---- the phases: each at its whole second, probed, its bursts and toggles journaled ----
    def phases(self, plan):
        ph, at = plan["phases"], self.t0
        while time.time() < self.t0 - 1.5:
            time.sleep(0.1)
        self.anchor()
        for i, p in enumerate(ph):
            nxt = ph[i + 1] if i + 1 < len(ph) else None
            if p["load"] != "none" and self.load == "none":
                undo = "load"                      # the load, on both boards
            elif p["bursts"]:
                undo = "stop"                      # fifo-burst, on the bridge
            else:
                undo = "none"
            self.transition(p["name"], undo, lambda: self.enter(p, at), lambda: self.entered(p), at)
            self.hold(p, plan, at, at + p["secs"], nxt)
            at += p["secs"]
        self.end_at = at

    def enter(self, p, at):
        b = self.b
        if p["play"] != "held":
            self.change("host: aplay closed")
            self.unit_stop("aplay")
        if p["load"] != "none" and self.load == "none":
            secs = str(self.unit_max)
            self.change(f"the bridge: load for <= {secs} s in the bulk cgroup (README); iperf3 -s; the partner: "
                        f"{self.pt} with a transient iperf3 -s; the host: ssh every 10 s, AECP reads every 2 s")
            self.board("bridge", "start-load", self.pt, secs)
            self.board("partner", "stage", self.pt)
            self.board("partner", "iperf3-server", self.pt)
            ssh = f"timeout 30 {shlex.quote(b['SSH'])} -n -T {shlex.quote(b['BRIDGE_SSH'])} cat /proc/loadavg"
            self.unit("sshcycle", b["CPUS_GEN"], ["bash", "-c", f"while :; do {ssh} > /dev/null 2>&1; sleep 10; done"])
            aecp = shlex.join(["sudo", "-n", "timeout", "10", "python3", "-I", os.path.join(H, "aecp-ctl.py"),
                               "--controller", self.cid, b["HOST_IF"], os.path.join(self.o, "aecp-poll")])
            q = f"{b['BRIDGE_EID']} in {BRIDGE_INPUT}"
            self.unit("aecp", b["CPUS_GEN"], ["bash", "-c", f"while :; do {aecp} getfmt {q} > /dev/null 2>&1; "
                                              f"{aecp} cnt {q} > /dev/null 2>&1; sleep 2; done"])
            self.load = "quiet"
        if p["load"] == "full" and not self.ncm:
            self.change(f"the bridge: iperf3 -s -1; the host: iperf3 {b['NCM_MBPS']} Mb/s TCP each way over usb0, "
                        f"{b['RELAY_MBPS']} Mb/s UDP to the partner through the bridge's relay")
            self.board("bridge", "iperf3-server", self.pt, "-1")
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
            self.unit_stop("iperf-ncm", "iperf-relay")
            self.ncm = False
        if p["load"] == "none" and self.load != "none":
            self.change("the bridge and the partner: the load stopped")
            self.unit_stop("sshcycle", "aecp")
            self.board("bridge", "stop", self.pt)
            self.board("partner", "stop", self.pt)
        self.load = p["load"]
        if p["bursts"]:
            ms = f"{p['dose_us'] / 1000:.3f}"
            self.change(f"the bridge: {self.pt}/fifo-burst {ms} {p['bursts']} 1 65 (CPU 1 SCHED_FIFO 65, "
                        f"{ms} ms once a second, {p['bursts']} times; phase {p['name']})")
            self.board("bridge", "burst", self.pt, p["name"], ms, p["bursts"])

    def entered(self, p):
        """The phase's load (retried for 5 s: a quiet step's iperf3 -s -1 ends on its own), its playback, its
        bursts running."""
        for _ in range(10):
            load = self.probe_load()
            if load == p["load"]:
                break
            time.sleep(0.5)
        if load != p["load"]:
            return UNKNOWN if load == UNKNOWN else NO
        play = self.active("aplay")
        if play != (YES if p["play"] == "held" else NO):
            return UNKNOWN if play == UNKNOWN else NO
        if p["bursts"]:
            st = self.line("bridge", "burst-state", self.pt, p["name"])
            if st != "running":
                return UNKNOWN if st is None or st not in ("none", "ended") else NO
        return YES

    def probe_load(self):
        """none, full or quiet when every part of the load answers as one of them; else unknown."""
        m = re.fullmatch(r"load (\d)/7 iperf3 ([01])/1", self.line("bridge", "load-check", self.pt) or "")
        ncm, relay = self.active("iperf-ncm"), self.active("iperf-relay")
        if not m or UNKNOWN in (ncm, relay):
            return UNKNOWN
        workers, server = m.groups()
        if workers == "0" and server == "0" and ncm == relay == NO:
            return "none"
        if workers == "7" and server == "0" and ncm == relay == NO:
            return "quiet"
        if workers == "7" and server == "1" and ncm == relay == YES:
            r = (self.line("partner", "iperf3-rate", self.pt) or "").split()
            if len(r) == 3 and r[0].isdigit() and re.fullmatch(r"[0-9.]+", r[1]) and r[2] in (
                    "bits/sec", "Kbits/sec", "Mbits/sec", "Gbits/sec"):
                mbps = float(r[1]) * {"b": 1e-6, "K": 1e-3, "M": 1, "G": 1e3}[r[2][0]]
                if int(r[0]) < 25 and mbps >= 1:
                    return "full"
        return UNKNOWN

    def hold(self, p, plan, at, end, nxt):
        """Until the next phase: a probe and the stop rules every PROBE_EVERY s, the toggles at their times,
        the bursts' dose before the end, the next phase's playback opened 3 s ahead when it holds one."""
        period = p["secs"] / p["toggles"] if p["toggles"] else 0
        toggles = [at + n * period + 0.05 for n in range(p["toggles"])]
        dose = bool(p["bursts"])
        open_next = nxt is not None and nxt["play"] == "held" and p["play"] != "held"
        self.probe(p)                              # one at once, then none so late it delays the next phase
        probe = time.time() + PROBE_EVERY
        while True:
            now = time.time()
            if toggles and now >= toggles[0]:
                self.toggle(p, plan, p["toggles"] - len(toggles))
                toggles.pop(0)
            elif dose and now >= end - 2.5:
                self.dose(p, end - 1.2)
                dose = False
            elif open_next and now >= end - 3:
                self.play()
                open_next = False
            elif probe <= now < end - 3:
                self.probe(p)
                probe = time.time() + PROBE_EVERY
            elif now >= end - 0.8:
                return
            else:
                time.sleep(0.1)

    def probe(self, p):
        load = self.probe_load()
        self.journal.add("probe", phase=p["name"], load=load)
        if load != p["load"]:
            raise Stop(f"{p['name']}: the load probe answered {load}, the plan {p['load']}")
        self.write_board()
        for u in ("cap", "arecord", "sampler") + (("aplay",) if p["play"] == "held" else ()):
            a = self.active(u)
            if a != YES:
                raise Stop(f"{p['name']}: the unit {u} active: {a}")
        rc, out = self.cmd(["python3", "-I", os.path.join(H, "grade.py"), "live", self.o], 60)
        if rc != 0:
            raise Stop(f"{p['name']}: the live check: {out.strip()[:300] or rc}")

    def toggle(self, p, plan, n):
        self.change(f"host: aplay opened for {plan['toggle_secs']} s and closed (T-ALT {n + 1}/{p['toggles']})")
        b = self.b
        argv = ["sudo", "-n", "chrt", "-f", "60", "taskset", "-c", b["CPUS_AUDIO"], "aplay", "-q", *self.alsa(),
                "-d", str(plan["toggle_secs"]), "/dev/zero"]
        # opened early in a second: the grader counts the whole seconds after the open's, so the playback,
        # which starts a little after its command, fills the first of them and stops after the last
        if (late := time.time() % 1) > 0.3:
            time.sleep(1.05 - late)
        opened = time.time()
        rc, _ = self.cmd(argv, plan["toggle_secs"] + 10)
        closed = time.time()
        self.journal.add("toggle", phase=p["name"], n=n, open=round(opened, 6), close=round(closed, 6),
                         rc=255 if rc is None else rc)
        if rc != 0:
            raise Stop(f"{p['name']}: T-ALT {n + 1}: aplay exited {rc}")

    def dose(self, p, until):
        """The bursts done and their length, from fifo-burst's own lines, journaled."""
        while True:
            got = (self.line("bridge", "burst-result", self.pt, p["name"]) or "").split()
            if len(got) == 2 and all(x.isdigit() for x in got) or time.time() >= until:
                break
            time.sleep(0.5)
        if len(got) != 2 or not all(x.isdigit() for x in got):
            raise Stop(f"{p['name']}: fifo-burst's end line not read")
        self.journal.add("dose", phase=p["name"], bursts=int(got[0]), dose_us=int(got[1]))
        if [int(x) for x in got] != [p["bursts"], p["dose_us"]]:
            raise Stop(f"{p['name']}: fifo-burst did {got[0]} bursts of {got[1]} us, the plan "
                       f"{p['bursts']} of {p['dose_us']}")

    # ---- END: the capture closed in END's second, the last anchor, the counter samples past END ----
    def end(self, plan):
        self.transition("END", "none", self.close_capture, self.closed, self.end_at)
        self.anchor()
        until = time.time() + 5
        lo = min(x["host_before"] - x["uptime"] for x in self.anchors)
        while time.time() < until and not any(type(s["uptime"]) is float and s["uptime"] + lo >= self.end_at
                                              for s in self.samples()):
            time.sleep(0.2)
        self.write_board(self.end_at)
        self.unit_stop("sampler", "arecord", "aplay")

    def close_capture(self):
        self.change("host: usbiso-ramp ended (TERM)")
        self.cmd(["systemctl", "--user", "kill", "-s", "TERM", self.unit_name("cap")])
        until = time.time() + 15
        while time.time() < until and self.footer() is None:
            time.sleep(0.2)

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

    # ---- restore: every intent's undo, newest first, then both boards against the found state ----
    def undo(self, what):
        w = shlex.split(what)
        if w[0] == "none":
            return YES
        if w[0] in ("load", "stop"):
            self.unit_stop("sshcycle", "aecp", "iperf-ncm", "iperf-relay")
            a = self.left("bridge")
            if w[0] == "load":
                b = self.left("partner")
                if b == YES:
                    self.board("partner", "unstage", self.pt)
                a = a if b == YES else b if a == YES else a
            return a
        if w[0] == "capture":
            self.unit_stop("cap", "arecord", "aplay", "sampler")
            return YES
        if w[0] == "unbind":
            r = self.ctl("unbind", self.b["PARTNER_EID"], 0, self.b["BRIDGE_EID"], int(w[1]))
            return UNKNOWN if r is None else YES if r["st"] == 0 else NO
        if w[0] == "format":
            r = self.ctl("setfmt", self.b["BRIDGE_EID"], "in", int(w[1]), w[2])
            return UNKNOWN if r is None else YES if r.get("ok") is True else NO
        if w[0] == "sim":
            self.board("partner", "mediad-halt")
            self.board("partner", "mediad-start", *w[1:])
            return YES
        if w[0] == "stack":
            self.board("bridge", "stack", timeout=int(self.b["STACK_SECS"]))
            time.sleep(int(self.b["SETTLE_SECS"]))
            return YES
        if w[0] == "unstage":
            a = self.left("bridge")
            if a == YES:
                self.board("bridge", "unstage", self.pt)
            return a
        return UNKNOWN

    def left(self, who):
        """The run's processes on a board stopped: yes when none is left."""
        last = self.line(who, "stop", self.pt)
        return YES if last == "left 0" else UNKNOWN if last is None else NO

    def verify(self):
        """yes when both boards, the bridge's input formats and bindings are as found and no unit is left."""
        answers = {}
        for who in ("bridge", "partner"):
            rc, out = self.board(who, "state")
            if rc != 0 or not out.strip():
                answers[who] = UNKNOWN
                continue
            now = [x for x in out.splitlines() if not x.startswith("boot ")]
            was = [x for x in self.found[who][1].splitlines() if not x.startswith("boot ")]
            answers[who] = YES if now == was else NO
            if kv(out).get("boot") != kv(self.found[who][1]).get("boot"):
                self.say(f"restore: the {who} rebooted since the run began")
        for i in range(4):
            f = self.ctl("getfmt", self.b["BRIDGE_EID"], "in", i)
            r = self.ctl("rx", self.b["BRIDGE_EID"], i)
            was_f, was_r = self.found["fmt_raw"][i], self.found["rx_raw"][i]
            if f is None or r is None:
                answers[f"input {i}"] = UNKNOWN
            else:
                same = (f["st"], f.get("fmt")) == (was_f["st"], was_f.get("fmt")) and all(
                    r.get(k) == was_r.get(k) for k in ("st", "tk", "tu"))
                answers[f"input {i}"] = YES if same else NO
        answers["host units"] = self.units_left()
        with open(os.path.join(self.o, "restore.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"verify": answers, "t": round(time.time(), 3)}) + "\n")
        bad = {k: v for k, v in answers.items() if v != YES}
        if bad:
            self.say(f"NOT RESTORED: {bad}")
        return NO if NO in bad.values() else UNKNOWN if bad else YES

    def restore(self):
        """Undo what the journal says changed (this run's own records when it wrote them, else the file);
        restored only when every probe answered yes."""
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_IGN)
        self.state = "restore"
        if self.uptimes:
            self.uptimes.kill()
        recs = self.journal.recs if self.journal else read_journal(os.path.join(self.o, "journal.jsonl"))
        intents = [r for r in recs if r.get("rec") == "intent"]
        if all(r["to"] in ("RESERVED", "SNAPSHOT") for r in intents):
            self.say("restore: nothing was changed")
            return True
        with open(os.path.join(self.o, "found.json"), encoding="utf-8") as f:
            self.found = json.load(f)
        guard = self.lock_check()
        if guard != YES:
            self.post(f"NOT RESTORED: the reservation check answered {guard}; RECOVERY says how")
            return False
        at_end = (recs[-1].get("rec") in ("result", "anchor") and self.state_of(recs) == "END"
                  and not any(r["to"] == "RESTORED" for r in intents))
        journal = None
        if at_end:
            journal = Journal(os.path.join(self.o, "journal.jsonl"), recs)
            try:
                journal.add("intent", **{"from": "END", "to": "RESTORED", "at": math.floor(time.time()),
                                         "time": round(time.time(), 6), "undo": "none"})
            except Stop:
                journal = None
        with open(os.path.join(self.o, "restore.jsonl"), "a", encoding="utf-8") as f:
            for r in reversed(intents):
                self.change(f"restore: {r['undo']} ({r['to']})")
                f.write(json.dumps({"undo": r["undo"], "of": r["to"], "answer": self.undo(r["undo"])}) + "\n")
                f.flush()
        self.unit_stop("cap", "arecord", "aplay", "sampler", "sshcycle", "aecp", "iperf-ncm", "iperf-relay")
        answer = self.verify()
        if journal:
            try:
                journal.add("result", to="RESTORED", guard=self.lock_check(), readback=answer)
            except Stop:
                pass
        if answer == YES:
            os.remove(os.path.join(self.o, "RECOVERY"))
            self.say("restored: both boards, the bridge's input formats and bindings as found; no unit left")
            return True
        self.post(f"NOT RESTORED ({answer}): {self.o}/RECOVERY")
        return False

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


def start(bench, label, plan_path):
    r = Runner(bench, label)
    plan = PLAN
    if plan_path:
        with open(plan_path, encoding="utf-8") as f:
            plan = json.load(f)
    check_plan(plan)
    os.makedirs(os.path.dirname(r.o), exist_ok=True)
    try:
        os.mkdir(r.o)
    except FileExistsError:
        raise Refused(f"{r.o} exists: take a new LABEL (a run directory holds one attempt)") from None
    lock(r.o, 0)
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
    r.run_id = f"{time.strftime('%Y%m%d%H%M%S')}-{os.getpid()}"
    r.pt = f"/tmp/usb-audio-ab-{r.run_id}"
    r.cid = r.b["CONTROLLER_ID"] or f"{(secrets.randbits(8) & 0xfc) | 2:02x}{secrets.token_hex(7)}"
    r.unit_max = int(r.b["LEAD_SECS"]) + sum(p["secs"] for p in plan["phases"]) + 900
    r.anchors = []
    with open(os.path.join(r.o, "run.json"), "w", encoding="utf-8") as f:
        json.dump({"run_id": r.run_id, "pt": r.pt, "cid": r.cid, "unit_max": r.unit_max}, f)
    r.journal = Journal(os.path.join(r.o, "journal.jsonl"))
    stopped = None

    def on_signal(sig, _frame):
        raise Stop(f"signal {signal.Signals(sig).name}")

    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, on_signal)
    r.say(f"start {label} (run {r.run_id}, controller {r.cid}): {len(plan['phases'])} phases, "
          f"{sum(p['secs'] for p in plan['phases'])} s")
    try:
        r.run_all(plan)
    except Stop as e:
        stopped = str(e)
        r.post(f"STOP in {r.state}: {stopped}")
    except Exception as e:                         # a fault of the runner's own stops and restores the same
        stopped = f"the runner failed: {e!r}"
        r.post(f"STOP in {r.state}: {stopped}")
    restored = r.restore()
    with open(os.path.join(r.o, "restore.end"), "w"):
        pass
    changed = any(x["rec"] == "intent" and x["to"] not in ("RESERVED", "SNAPSHOT") for x in r.journal.recs)
    if not changed:
        return 3
    rc, out = run(["python3", "-I", os.path.join(H, "grade.py"), "run", r.o], 600)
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
        while True:
            try:
                os.kill(guard_pid, 0)
            except ProcessLookupError:
                break
            time.sleep(2)
        if not os.path.exists(os.path.join(r.o, "RECOVERY")) or os.path.exists(os.path.join(r.o, "restore.end")):
            return 0
    lock(r.o, 900)
    if not os.path.exists(os.path.join(r.o, "RECOVERY")):
        print(f"{r.o}: restored already, or never changed: nothing to restore")
        return 0
    with open(os.path.join(r.o, "run.json"), encoding="utf-8") as f:
        run_info = json.load(f)
    r.run_id, r.pt, r.cid, r.unit_max = run_info["run_id"], run_info["pt"], run_info["cid"], run_info["unit_max"]
    r.say("restore requested" + (" by the guard" if guard_pid else ""))
    ok = r.restore()
    with open(os.path.join(r.o, "restore.end"), "w"):
        pass
    return 0 if ok else 1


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
