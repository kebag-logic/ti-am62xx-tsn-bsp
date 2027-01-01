#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""run-ab.py: one graded run of the bridge's USB audio: a control without load, then one full load.

    run-ab.py BENCH LABEL [PLAN]   a run, its evidence in OUT/LABEL (a new one), its plan in OUT/LABEL.plan.json
    run-ab.py --check BENCH        READY alone, read only: is the bench as README's list leaves it?

Exit: the verdict in grade.txt, 0 CLEAN, 4 DEFECT, 5 INCOMPLETE or none; 1 CLEAN, but something of the run may still
run; 2 not ready, nothing started. BENCH: KEY=VALUE lines (bench.env.example). PLAN: JSON, as in EVIDENCE.md.

latch() finds the first anomaly; start() alone launches anything, and nothing after a stop; finish() is the one way out,
both boards' evidence first. On the boards this script changes nothing but its own load on the bridge (README).
"""
import contextlib
import hashlib
import io
import json
import math
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

H = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(H))
import grade  # noqa: E402

SENDER = ("talker_late", "talker_underruns", "talker_send_errors")   # the partner's: read in READY and in its save
STAGED = "/tmp/usb-audio-ab/board.sh"      # board.sh on the bridge, for what runs long
ENTRY = 4.0                        # the load read back within this much of its phase's start
FRESH = 3.0                        # the oldest the reader's newest second and the newest sample may be
NOTES = ("second", "end", "cgap", "busctx", "sf_step")    # events.jsonl's lines that report no lost packet
NO_LOAD, FULL = ("0", "0"), ("7", "1")       # the bridge's workers and its iperf3 server, as a sample names them
BAD_COUNTS = [(d, [k for k in spec if k not in grade.GOOD]) for d, spec in (("in", grade.IN), ("out", grade.DIR))]
BAD_FLAT = (*grade.OTHER_FAILED, *grade.HOST_STALL, "usbmon_dropped")
UUID = grade.UUID.pattern
VERDICTS = {0: "CLEAN", 4: "DEFECT", 5: "INCOMPLETE"}      # grade.py's exit status and its word
ANCHOR = ('coproc "$@"; for i in 1 2 3 4 5; do a=$EPOCHREALTIME; echo >&"${COPROC[1]}"; '
          'read -t 20 -r x <&"${COPROC[0]}" || exit 1; echo "$a $x $EPOCHREALTIME"; done')
PLAN = {"play": "held", "phases": [{"name": "control", "secs": 20, "load": "none", "bursts": 0, "dose_us": 0},
                                   {"name": "full", "secs": 900, "load": "full", "bursts": 0, "dose_us": 0}]}
BENCH_KEYS = {                     # the bench file's keys: None is required
    "HOST_IF": None, "BRIDGE_LL": None, "PARTNER_LL": None, "BRIDGE_USB_SERIAL": None, "BRIDGE_EID": None,
    "PARTNER_EID": None, "FMT": None, "BRIDGE_SSH": None, "PARTNER_SSH": None, "CPU_CAP": None,
    "CPUS_AUDIO": None, "CPUS_GEN": None, "LOCK_CHECK": None, "CHANGE_LOG": "",
    "OUT": str(H / "out"), "SSH": "ssh", "IPERF3": "iperf3", "SYSFS": "/sys", "NCM_MBPS": "40",
    "NCM_MIN_MBPS": "5", "RELAY_MBPS": "5", "CMD_SECS": "60", "LEAD_SECS": "30",
}


class Stop(Exception):
    """The run ends here: an anomaly, an answer that is not as it should be, or a signal."""


def check(ok, why):
    if not ok:
        raise Stop(why)


def read_bench(path):
    """KEY=VALUE lines, a value optionally in single or double quotes, no expansion; # starts a comment."""
    lines = [x for x in pathlib.Path(path).read_text(encoding="utf-8").splitlines() if x.strip() and x[0] != "#"]
    odd = [x[:60] for x in lines if x.split("=")[0] not in BENCH_KEYS or "=" not in x]
    got = {k: v.strip().strip("'\"") for k, v in (x.split("=", 1) for x in lines if x not in odd)}
    b = {k: got.get(k) or default for k, default in BENCH_KEYS.items()}
    check(not odd and None not in b.values(), f"{path}: not bench keys: {odd}; empty: {[k for k in b if b[k] is None]}")
    return b


def check_plan(plan):
    """A control without load, then at most one full load."""
    check(not (why := grade.mismatch(plan, grade.PLAN, "the plan")), why)
    ph = plan["phases"]
    check([p["load"] for p in ph] in (["none"], ["none", "full"]) and len({p["name"] for p in ph}) == len(ph)
          and all(p["secs"] > grade.PROBE_EVERY and not p["bursts"] and not p["dose_us"] for p in ph),
          "the plan: a phase with load none, then at most one with load full; each over 5 s, no bursts")
    return plan


def facts(text):
    """board.sh's lines "KEY VALUE" and milan-dp's KEY=VALUE as a dict, a key's first line."""
    return dict(reversed(re.findall(r"^([\w.-]+)[:=]? ?(.*?) *$", text, re.M)))


class Bench:
    """The host's clock and commands: all of the bench that a run reaches. The desk test replaces it."""
    now, sleep = staticmethod(time.time), staticmethod(time.sleep)

    def cmd(self, argv, timeout, stdin=None, watch=lambda: None):
        """(exit status, stdout) of ARGV, status None when it did not end in TIMEOUT s; WATCH runs every 0.1 s. Its
        process group is killed when it is left; what runs there as root ends by its own time limit."""
        p = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin else subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        until = time.monotonic() + timeout
        try:
            while True:
                try:
                    out = p.communicate(stdin, 0.1)[0]
                    return p.returncode, out.decode(errors="replace")
                except subprocess.TimeoutExpired:
                    stdin = None                      # taken by the first call
                    if time.monotonic() >= until:
                        return None, ""
                    watch()
        finally:
            if p.returncode is None:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(p.pid, signal.SIGKILL)


class Run:
    def __init__(self, bench, bench_path, label, plan):
        check(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*", label), "LABEL: letters, digits, '.', '_' and '-' only")
        self.bench, self.plan, self.label, self.b = bench, check_plan(plan), label, read_bench(bench_path)
        self.o = pathlib.Path(self.b["OUT"]).resolve() / label
        self.id = f"{time.strftime('%Y%m%d%H%M%S')}-{os.getpid()}"
        self.secs = int(self.b["LEAD_SECS"]) + sum(p["secs"] for p in plan["phases"])
        self.evidence_mb = 14 * (self.secs + 60) + 64    # about 13 MB a second with playback (EVIDENCE.md)
        self.stopped = self.signal = None                # the first anomaly; a signal that came
        self.over = self.deaf = self.ending = False
        self.state, self.seq, self.t0 = "START", 0, 0
        self.units, self.was = {}, {"bridge": {}, "partner": {}}   # host units: systemd's names; what a save must find
        self.read, self.ramp, self.second, self.record = {}, False, 0, None      # latch()'s place in the files
        self.samples, self.sampled, self.looked, self.anchors = [], 0, 0, []
        self.load, self.want = None, NO_LOAD             # the newest sample's; what each must show, None in the start
        self.board_sh = (H / "board.sh").read_bytes()
        self.o.mkdir(parents=True)                       # a LABEL used before is refused here
        self.plan_path = f"{self.o}.plan.json"           # PLAN, outside the run directory (EVIDENCE.md)
        self.write(self.plan_path, json.dumps(plan, indent=1))

    # ---- what the run writes ----
    def write(self, name, text, mode="w"):
        with open(self.o / name, mode, encoding="utf-8") as f:
            return f.write(text)

    def say(self, text):
        try:
            print(text, flush=True)
        except (OSError, ValueError):                    # the terminal is gone: the run and its saves go on
            sys.stdout = io.StringIO()
        self.write("run.log", f"{time.strftime('%FT%T')} {text}\n", "a")

    def journal(self, rec, **keys):
        self.write("journal.jsonl", json.dumps({"seq": self.seq, "rec": rec, **keys}) + "\n", "a")
        self.seq += 1

    # ---- the latch: the first anomaly stops the run for good ----
    def latch(self):
        """Stop once anything written since the last call, a process of the run or a signal gives a reason."""
        if self.over:
            return
        if self.units:
            now = self.bench.now()
            due = now >= self.looked + 1
            if due:
                self.looked = now
                self.stopped = self.stopped or self.dead_units()
            # The unit query may block. Read what arrived during it before judging freshness or starting work, and
            # judge by the time before the reading: a pause of this tool after it makes no record older.
            before = self.bench.now()
            for look in (self.new_events, self.new_samples, self.new_records):
                self.stopped = self.stopped or look()
            if due:
                self.stopped = self.stopped or self.stale_progress(before)
        self.stopped = self.stopped or self.signal       # last: a signal may come while a look waits
        check(not self.stopped, self.stopped)

    def new_lines(self, name):
        """The complete lines written to NAME since the last call."""
        data = (self.o / name).read_bytes() if (self.o / name).exists() else b""
        data = data[self.read.get(name, 0):data.rfind(b"\n") + 1]
        self.read[name] = self.read.get(name, 0) + len(data)
        return data.decode(errors="replace").splitlines()

    def new_events(self):
        """events.jsonl: after the first ramp frame, any line not of NOTES, or that says the reader left some out."""
        for line in self.new_lines("events.jsonl"):
            e = grade.parsed(line) or {}
            if self.ramp and (e.get("ev") not in NOTES or e.get("suppressed")):
                return f"events.jsonl: {line[:300]}"
            self.ramp = self.ramp or e.get("ev") == "ramp_start"
            self.second = e["t"] if e.get("ev") == "second" else self.second

    def new_samples(self):
        """board-raw.txt: a line not whole, a second missing, another boot, a counter not as in the first sample."""
        for line in self.new_lines("board-raw.txt"):
            m = re.fullmatch(rf"(\d+\.\d+) ({UUID})((?: \w+=\d+)+) ?", line)
            fields = [x.split("=") for x in m.group(3).split()] if m else []
            if sorted(k for k, _ in fields) != sorted([*grade.COUNTERS, "load", "iperf3"]):
                return f"board-raw.txt: not a whole sample: {line[:300]!r}"
            got = dict(fields)
            s = {"uptime": float(m.group(1)), "boot_id": m.group(2), **{c: int(got[c]) for c in grade.COUNTERS}}
            self.samples.append(s)
            self.sampled, self.load, first = self.bench.now(), (got["load"], got["iperf3"]), self.samples[0]
            self.was["bridge"] |= {c: str(first[c]) for c in grade.COUNTERS}      # its save must find them again
            wrong = [f"{c} {first[c]} then {s[c]}" for c in grade.COUNTERS if s[c] != first[c]]
            wrong += ["another boot"] * (s["boot_id"] != self.was["bridge"]["boot"])
            wrong += ["a second missing"] * (int(s["uptime"]) - int(first["uptime"]) != len(self.samples) - 1)
            wrong += [f"load and server {self.load}, not {self.want}"] * (self.want not in (None, self.load))
            if wrong:
                return f"board-raw.txt: {', '.join(wrong)}: {line[:60]}"

    def new_records(self):
        """sec.jsonl, slips.jsonl: a count that C1 to C3 (EVIDENCE.md) want 0, a line not a record, a slip."""
        for line in self.new_lines("sec.jsonl"):
            r = grade.parsed(line)
            bad = {" ".join(k).strip(): n for k, n in grade.line_counts(line, BAD_COUNTS, BAD_FLAT).items() if n}
            if bad or r is None:
                return f"sec.jsonl: {bad or 'not a record'}: {line[:100]}"
            self.record = r
        for name in ("slips.jsonl", "load-ended"):       # load-ended: host-load.sh's
            for line in self.new_lines(name):
                return f"{name}: {line[:300]}"

    def dead_units(self):
        """Check process state before reading files: this query can wait for an answer."""
        units = [u for u in self.units if u != "cap" or not self.ending]
        if dead := [u for u, state in self.unit_states(units) if state != "active"]:
            return f"not running: {', '.join(dead)}"

    def stale_progress(self, now):
        """No current event or sample for FRESH s at NOW, a time before all pending records were read."""
        if not self.ending and self.t0 and now - max(self.second, self.t0) > FRESH:
            return f"events.jsonl: its newest second is {self.second}, now {now:.1f}"
        if self.sampled and now - self.sampled > FRESH:
            return f"board-raw.txt: no sample for {now - self.sampled:.1f} s"

    def wait(self, until, done=lambda: False):
        """The one wait of a run: the latch every 0.1 s until DONE, or until the host's time UNTIL (then False)."""
        while True:
            self.latch()
            if done():
                return True
            if (left := until - self.bench.now()) <= 0:
                return False
            self.bench.sleep(min(left, 0.1))

    # ---- commands: each must answer as wanted, or the run stops ----
    def need(self, what, argv, want=lambda out: True, stdin=None):
        """ARGV's stdout, once it exits 0 and WANT holds on it."""
        rc, out = self.bench.cmd(argv, int(self.b["CMD_SECS"]), stdin, self.latch)
        check(rc == 0 and want(out), f"{what}: {'no answer' if rc is None else f'exit {rc}'}: {out.strip()[-300:]!r}")
        return out

    def start(self, what, argv, want=lambda out: True, stdin=None):
        """The only launcher: never after a stop, the latch right before the launch. It is logged before that."""
        with open(self.b["CHANGE_LOG"] or self.o / "changes.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%FT%T%z')} {what}: {shlex.join(argv)[:300]} (usb-audio-ab {self.label})\n")
        self.latch()
        check(not self.stopped and not self.over, f"{what}: not started")
        self.need(what, argv, want, stdin)

    def unit(self, name, cpus, argv, *opts):
        """A host user unit, watched once its launch was tried; it ends by itself 5 min after the plan at the latest."""
        unit = f"usb-audio-ab-{self.id}-{name}.service"
        try:
            self.start(f"host: {name}", ["systemd-run", "--user", "-q", "--collect", "--unit", unit, "-p",
                                         f"CPUAffinity={cpus}", "-p", f"RuntimeMaxSec={self.secs + 300}", *opts, *argv])
        finally:
            self.units[name] = unit

    def unit_states(self, names):
        """Each unit of NAMES with its state, as systemctl names it."""
        out = self.bench.cmd(["systemctl", "--user", "is-active", *(self.units[n] for n in names)], 10)[1].split()
        known = len(out) == len(names) and {*out} <= {"active", "inactive", "failed", "activating", "deactivating"}
        return list(zip(names, out if known else ["unknown"] * len(names)))

    def on_board(self, host, *args):
        return [self.b["SSH"], "-T", host, "sh", "-s", "--", *args]

    # ---- READY: is the bench as README's list leaves it? Read only ----
    def ready(self):
        b = self.b
        for c in (H / "build/usbiso-ramp", "aplay", "arecord", b["IPERF3"], "systemd-run", "sudo", "bash", b["SSH"]):
            check(shutil.which(c), f"building: {c} not found")
        check(shutil.disk_usage(self.o).free >= self.evidence_mb << 20, f"{self.o}: under {self.evidence_mb} MB free")
        self.need("sudo -n", ["sudo", "-n", "true"])
        self.need("a unit of another run", ["systemctl", "--user", "list-units", "--plain", "--no-legend",
                                            "usb-audio-ab-*"], lambda out: not out.strip())
        self.device = self.host_device()
        self.need("step 1, LOCK_CHECK names both boards", [b["LOCK_CHECK"]],
                  lambda out: {b["BRIDGE_EID"], b["PARTNER_EID"]} <= set(out.split()))
        self.board_ready("bridge", b["BRIDGE_SSH"], ("boot",), {
            "staged": (3, hashlib.sha256(self.board_sh).hexdigest()), "run_processes": (3, "0"), "iperf3": (3, "none"),
            "loops-refused": (4, "no"), "listener1_locked": (8, "1")})
        for step, op, want in ((7, ["getfmt", b["BRIDGE_EID"], "in", "1"], {"st": 0, "fmt": b["FMT"]}),
                               (8, ["rx", b["BRIDGE_EID"], "1"], {"st": 0, "tk": b["PARTNER_EID"], "tu": 0})):
            tool = ["sudo", "-n", "timeout", "30", "python3", "-I", str(H / "aecp-ctl.py")]
            self.need(f"step {step}, {op[0]} of input 1", [*tool, b["HOST_IF"], str(self.o / "aecp"), *op],
                      lambda out: want.items() <= (grade.parsed(out) or {}).items())
        # the partner last: from here to its save no command goes to it, for one can make its stream late (README)
        self.board_ready("partner", b["PARTNER_SSH"], ("boot", *SENDER), {
            "iperf3": (5, "running"), "milan-mediad": (6, r".* -S 0( .*)?"), **{k: (6, r"\d+") for k in SENDER}})

    def board_ready(self, who, host, keep, want):
        """WHO's state has every fact WANT names, each as its pattern (step of the list, pattern); KEEP is kept."""
        eid = self.b[f"{who.upper()}_EID"]
        st = facts(self.need(f"the {who}'s state", self.on_board(host, "state"), stdin=self.board_sh))
        want = {"id": (1, ":".join(eid[i:i + 2] for i in (0, 2, 4, 10, 12, 14))), "boot": (1, UUID), "build": (1, ".+"),
                "missing-tools": (1, "none"), "gptp": (4, "(.* )?(port_state=MASTER|locked=1)( .*)?"), **want}
        wrong = [f"step {n}: {k} is {st.get(k)!r}, not {v}" for k, (n, v) in want.items()
                 if not re.fullmatch(v, st.get(k, ""))]
        check(not wrong, f"the {who}: {'; '.join(wrong)}")
        self.was[who] = {k: st[k] for k in keep}

    def host_device(self):
        """The bridge's USB device, by its serial: (bus, device number, sound card)."""
        text = lambda path: path.read_text(encoding="utf-8").strip()
        for d in (f.parent for f in pathlib.Path(self.b["SYSFS"], "bus/usb/devices").glob("*/serial")):
            if text(d / "serial") == self.b["BRIDGE_USB_SERIAL"] and (card := list(d.glob("*/sound/card*/id"))):
                return text(d / "busnum"), text(d / "devnum"), text(card[0])
        raise Stop("step 1: no USB sound card with BRIDGE_USB_SERIAL")

    # ---- CAPTURE: the reader, the card open both ways as the plan says, the bridge's sampler ----
    def capture(self):
        b, (bus, dev, card) = self.b, self.device
        self.t0 = math.floor(self.bench.now()) + int(b["LEAD_SECS"])
        rt = ["sudo", "-n", "chrt", "-f"]
        alsa = f"-q -D hw:CARD={card},DEV=0 -t raw -c 32 -f S32_LE -r 48000 --buffer-time=200000".split()
        reader = (f"--live {bus} --dev {dev} --ep 0x82 --ep-out 0x01 --ramp-bits 3 --t0 {self.t0} --seconds "
                  f"{self.secs + 60} --ring-mb 128 --evidence-mb {self.evidence_mb} --out").split()
        self.unit("cap", b["CPU_CAP"], [*rt, "50", str(H / "build/usbiso-ramp"), *reader, str(self.o)])
        self.unit("arecord", b["CPUS_AUDIO"], [*rt, "60", "arecord", *alsa, "/dev/null"])
        if self.plan["play"] == "held":
            self.unit("aplay", b["CPUS_AUDIO"], [*rt, "60", "aplay", *alsa, "/dev/zero"])
        self.unit("sampler", b["CPUS_GEN"], [b["SSH"], "-T", b["BRIDGE_SSH"], "sh", STAGED, "sample", self.id],
                  "-p", f"StandardOutput=file:{self.o}/board-raw.txt")
        check(self.wait(self.t0 - 3, lambda: self.record and self.ramp and len(self.samples) >= 2),
              "no header, no ramp or no two counter samples 3 s before the lead")

    def anchor(self):
        """Journals the narrowest of five answers on one login: "BEFORE UPTIME BOOT_ID AFTER", outer ones the host's."""
        argv = ["bash", "-c", ANCHOR, "anchor", self.b["SSH"], "-T", self.b["BRIDGE_SSH"], "sh", STAGED, "uptimes"]
        good = rf"(\d+\.\d+ \d+\.\d+ {UUID} \d+\.\d+\n){{5}}"
        out = self.need("the bridge's uptime", argv, lambda out: re.fullmatch(good, out))
        a, up, boot, z = min(map(str.split, out.splitlines()), key=lambda w: float(w[3]) - float(w[0]))
        self.anchors.append((float(a) - float(up), float(z) - float(up)))
        self.journal("anchor", host_before=float(a), uptime=float(up), host_after=float(z), boot_id=boot)

    def write_board(self, end=math.inf):
        """board.jsonl: from the last sample surely before the first phase to the first surely after END."""
        lo, hi = min(a for a, _ in self.anchors), max(z for _, z in self.anchors)
        first = max((i for i, s in enumerate(self.samples) if s["uptime"] + hi <= self.t0), default=0)
        last = next((i for i, s in enumerate(self.samples) if s["uptime"] + lo >= end), len(self.samples))
        rows = enumerate(self.samples[first:last + 1])
        self.write("board.jsonl", "".join(json.dumps({"seq": n, **s}) + "\n" for n, s in rows))

    # ---- the phases ----
    def move(self, to, work=lambda: None, at=None):
        """A transition: its intent, in the second AT when one is given, its work, and its result once that held."""
        self.wait(at or 0)
        now = self.bench.now()
        check(at is None or now < at + 1, f"{to} due at {at}, too late at {now:.3f}")
        self.journal("intent", **{"from": self.state, "to": to, "at": at or math.floor(now), "time": round(now, 6)})
        self.state, self.moved = to, now
        work()
        self.journal("result", to=to, readback="yes")
        self.say(f"{to}: done")

    def start_load(self):
        """The one start of the load: the host's half as one unit, then the bridge's by one login, then both read back.
        The relay's client connects before the bridge is loaded: after it, that took 3 s on the bench."""
        at, b, self.want = self.bench.now(), self.b, None
        self.unit("load", b["CPUS_GEN"], ["bash", str(H / "host-load.sh")], *(
            x for k, v in {**b, "OUT": self.o, "SECS": self.secs + 300}.items() for x in ("-E", f"{k}={v}")))
        self.start("the bridge: its load", self.on_board(b["BRIDGE_SSH"], "start-load", self.id, str(self.secs + 60)),
                   lambda out: out == "iperf3 -s running\n", self.board_sh)
        check(self.wait(at + ENTRY, lambda: self.load_found() == "full") and self.bench.now() < at + ENTRY + 0.5,
              f"the load not read back in {ENTRY:.0f} s: {self.load}, Mb/s {self.rates(1)}")
        self.want = FULL

    def rates(self, newest=0):
        """[usb0 out, usb0 in, the relay's client] in Mb/s: of each one's NEWEST interval, 0 when old, or the mean."""
        got = []                                         # rounded down: none reaches a floor by it
        for name, way in (("iperf-ncm.txt", r"\[TX-C\]"), ("iperf-ncm.txt", r"\[RX-C\]"), ("iperf-relay.txt", "")):
            log = self.o / name
            rows = re.findall(rf"^(\d+) ?\[ *\d+\]{way} .* ([\d.]+) ([KMG]?)bits/sec(?!.*er *$)",
                              log.read_text(encoding="utf-8") if log.exists() else "", re.M)[-newest:]
            fresh = rows and (not newest or self.bench.now() - int(rows[-1][0]) <= FRESH)
            mbps = [float(v) * {"": 1e-6, "K": 1e-3, "M": 1, "G": 1e3}[u] for _, v, u in rows]
            got.append(math.floor(sum(mbps) / len(mbps) * 10) / 10 if fresh else 0)
        return got

    def load_found(self):
        """none or full when every part of the load answers as one of them, else unknown."""
        *usb0, relay = self.rates(1)
        full = self.load == FULL and min(usb0) >= float(self.b["NCM_MIN_MBPS"]) and relay > 0
        return "none" if self.want == NO_LOAD == self.load else "full" if full else "unknown"

    def hold(self, p, at):
        """The phase P from AT: a probe at once and in each second AT + 5 n, each with the load, then grade.py live."""
        for n in range(math.ceil(p["secs"] / grade.PROBE_EVERY)):
            self.wait(at + n * grade.PROBE_EVERY)
            load, now = self.load_found(), self.bench.now()
            self.journal("probe", phase=p["name"], time=round(now, 6), load=load)
            check(load == p["load"] and now - at < (n * grade.PROBE_EVERY + 1 if n else grade.PROBE_EVERY),
                  f"{p['name']}: probe {n} at {now - at:.1f} s found {load}: {self.load}, Mb/s {self.rates(1)}")
            self.write_board()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc = grade.live(self.o, self.plan, self.bench.now())
            check(rc == 0, out.getvalue().strip()[:400])
        self.wait(at + p["secs"])
        check(self.load_found() == p["load"], f"{p['name']}: at its end: {self.load}, Mb/s {self.rates(1)}")

    def go(self):
        self.journal("plan", schema=4, **self.plan)
        self.move("READY", self.ready)
        self.move("CAPTURE", self.capture)
        self.wait(self.t0 - 2)
        self.anchor()
        at = self.t0
        for p in self.plan["phases"]:
            self.move(p["name"], self.start_load if p["load"] == "full" else lambda: None, at)
            self.hold(p, at)
            at += p["secs"]
        self.move("END", self.end_reader, at)
        self.deaf, ended = True, self.moved              # no signal changes the run from here on
        self.anchor()
        lo = min(a for a, _ in self.anchors)
        check(self.wait(self.bench.now() + 5, lambda: self.samples[-1]["uptime"] + lo >= ended), "no sample after END")
        self.write_board(ended)

    # ---- the one way out ----
    def end_reader(self):
        """TERM to the reader, once: it reads its tail, writes its footer and exits."""
        if not self.ending:
            self.ending = True
            self.need("TERM to the reader", ["systemctl", "--user", "kill", "-s", "TERM", self.units["cap"]])
        seen, state = [], lambda: seen.append(self.unit_states(["cap"])[0][1]) or seen[-1]
        ended = self.wait(self.bench.now() + 15, lambda: state() in ("inactive", "unknown" if not self.over else ""))
        self.looked = 0                                  # the other units once more, now that the footer is written
        self.latch()
        check(ended and seen[-1] == "inactive" and (self.record or {}).get("rc") == 0, "no good footer of the reader")

    def save(self, who, host):
        """WHO's evidence in save-WHO.txt: whether it is whole, and its boot and counters as READY read them."""
        rc, out = self.bench.cmd(self.on_board(host, "save", self.id), int(self.b["CMD_SECS"]), self.board_sh)
        now = facts(out)
        why = [f"{k} was {v}, is {now.get(k)}" for k, v in self.was[who].items() if now.get(k) != v]
        if rc != 0 or not out.endswith("\nsaved whole\n"):
            why.insert(0, f"unavailable, {'no answer' if rc is None else f'exit {rc}'}")
        elif who == "partner" and self.want != NO_LOAD:  # what the relay brought, by the partner's iperf3 server
            got = [float(x) for x in re.findall(r" ([\d.]+) [KMG]?bits/sec", out.rsplit("Accepted connection", 1)[-1])]
            why += [] if any(got) else ["nothing of the relay's load arrived"]
        self.write(f"save-{who}.txt", f"{out}\n{'; '.join(why) or 'as READY read it'}\n")
        self.say(f"save-{who}.txt: {'; '.join(why) or 'whole'}")
        return not why

    def finish(self):
        """After a stop and a clean end: the reader's footer, both saves whatever fails, and only then the stops."""
        def tried(do, *args):
            try:
                return do(*args)
            except Exception as e:
                with contextlib.suppress(OSError):
                    self.say(f"{do.__name__}: {e}")
        self.over = self.deaf = True
        if self.stopped:
            tried(self.write, "stop.txt", f"{self.bench.now():.3f} {self.state}: {self.stopped}\n")
            tried(self.say, f"STOP in {self.state}: {self.stopped}")
            tried(self.end_reader)
            tried(self.write_board)
        saved = [tried(self.save, "bridge", self.b["BRIDGE_SSH"]), tried(self.save, "partner", self.b["PARTNER_SSH"])]
        if not self.stopped and saved == [True, True]:
            tried(self.move, "SAVED")
        for name in [u for u, state in self.unit_states(self.units) if state != "inactive"]:
            tried(self.need, f"stop {name}", ["systemctl", "--user", "stop", self.units[name]])
        bridge = tried(self.need, "the bridge's load", self.on_board(self.b["BRIDGE_SSH"], "stop"),
                       lambda out: out.endswith("left 0\n"), self.board_sh)
        left = [u for u, state in self.unit_states(self.units) if state != "inactive"] + ["bridge load"] * (not bridge)
        tried(self.say, f"the load's mean Mb/s: {self.rates()}")
        grader = ["python3", "-I", str(H / "grade.py"), "run", str(self.o), self.plan_path]
        rc, out = tried(self.bench.cmd, grader, 3600) or (None, "")
        written = out if tried(self.write, "grade.txt", out) else ""
        verdict = (written.strip().splitlines() or ["nothing written"])[-1]
        if not verdict.startswith(f"RUN {VERDICTS.get(rc)}: "):    # no exit status counts without its written verdict
            how = "no answer" if rc is None else f"exit {rc}"
            rc, verdict = 5, f"RUN INCOMPLETE: grade.py gave no verdict ({how}): {verdict}"
        tried(self.say, verdict + f"; MAY STILL RUN: {', '.join(left)}" * bool(left))
        return rc or (1 if left else 0)


def main(args, bench):
    only_check, run = len(args) == 2 and args[0] == "--check", None
    if not only_check and (len(args) not in (2, 3) or args[0].startswith("-")):
        print(__doc__, file=sys.stderr)
        return 2
    def on_signal(number, _frame):
        if run and not run.deaf:
            run.signal = signal.Signals(number).name
    try:
        path, label, *plan = [args[1], time.strftime("check-%Y%m%d%H%M%S")] if only_check else args
        run = Run(bench, path, label, grade.read_plan(plan[0]) if plan else PLAN)
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, on_signal)
        if only_check:
            return run.ready() or print("ready") or 0
        run.go()
    except Exception as e:                               # a fault of the script's own stops the run as any other
        why = str(e) if isinstance(e, Stop) else repr(e)
        if not (run and run.units):
            print(f"not ready, nothing started: {why}", flush=True)
            return 2
        run.stopped = run.stopped or why
    return run.finish()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], Bench()))
