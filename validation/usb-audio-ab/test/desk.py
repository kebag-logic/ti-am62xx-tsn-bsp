# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""desk.py: a scripted bench for run-ab.py: its clock, its commands' answers, and what the reader, the sampler and
the load write as that clock moves, which it does only in sleep(). The answers are the real bench's, its IDs replaced;
the reader's files are fixture.py's capture of the plan, each line written when the reader would."""
import contextlib
import hashlib
import json
import math
import os
import pathlib
import shutil

import fixture
import grade

T0, UPTIME, LEAD = fixture.T0, fixture.UPTIME, 8
H = pathlib.Path(__file__).resolve().parent.parent
BRIDGE, PARTNER = "020000fffe000002", "020000fffe000003"
SENT = {"talker_late": 5, "talker_underruns": 0, "talker_send_errors": 0}
STATE = """build 4.1.0+938995fc3c90
boot {boot}
id 02:00:00:00:00:0{n}
milan-mediad: /usr/sbin/milan-mediad -i eth0 -o 2000000 -L 48 -M 192 -R 500000 -P 70 -a 3 -s{sim}\x20
loops-refused no
missing-tools none
iperf3 {server}
run_processes {procs}
staged {sha}
gptp port_state=SLAVE locked=1\x20
listener1_locked=1
""" + "".join(f"{k}={v}\n" for k, v in SENT.items())
RISEN = {"playout_placements": 65, "playout_jumps": 64, "usb_in_missed": 550, "usb_out_missed": 34}  # before the run
ARRIVED = ("Accepted connection from fe80::1, port 52568\n"
           "[  6]   0.00-0.50   sec  63.3 KBytes  1.04 Mbits/sec  0.288 ms  201/255 (79%)\n")
LOGS = {"[TX-C]": "iperf-ncm.txt", "[RX-C]": "iperf-ncm.txt", "": "iperf-relay.txt"}       # of the host's iperf3
INTERVAL = "%d[  6]%s   0.00-1.00   sec  2.75 MBytes  %s Mbits/sec   59   23.7 KBytes       \n"
ANSWERS = {"sudo": "", "lock": f"reserved {BRIDGE} {PARTNER}\n",
           "getfmt": '{"st": 0, "fmt": "0205022002006000", "op": "getfmt"}\n',
           "rx": '{"st": 0, "ms": 1.76, "tries": 1, "tk": "%s", "tu": 0, "op": "rx"}\n' % PARTNER}


def tool(w):
    """run-ab.py's files and what READY looks for on the host, in W: the tool's directory, bench.env, /sys and PATH."""
    w = pathlib.Path(w).resolve()
    usb = w / "sys/bus/usb/devices/3-1"
    shutil.copytree(H, w / "tool", ignore=lambda _, names: [x for x in names if "." not in x])
    for d in (w / "tool/build", w / "bin", usb / "3-1:1.0/sound/card1"):
        d.mkdir(parents=True)
    shutil.copy(os.environ["USBISO_RAMP"], w / "tool/build/usbiso-ramp")
    for c in ("aplay", "arecord", "iperf3", "systemd-run", "systemctl", "sudo", "ssh"):
        (w / "bin" / c).touch(0o755)
    for f, text in (("serial", "SERIAL"), ("busnum", "3"), ("devnum", "14"), ("3-1:1.0/sound/card1/id", "bridge")):
        (usb / f).write_text(f"{text}\n")
    (w / "bench.env").write_text(
        f"HOST_IF=usb0\nBRIDGE_LL=fe80::2\nPARTNER_LL=fe80::3\nBRIDGE_USB_SERIAL='SERIAL'\nBRIDGE_EID={BRIDGE}\n"
        f"PARTNER_EID={PARTNER}\nFMT=0205022002006000\nBRIDGE_SSH=bridge\nPARTNER_SSH=partner\nCPU_CAP=2\n"
        f"CPUS_AUDIO=4\nCPUS_GEN=6\nLOCK_CHECK={w}/bin/lock\nSYSFS={w}/sys\nOUT={w}/out\nLEAD_SECS={LEAD}\n")
    os.environ["PATH"] = f"{w}/bin:{os.environ['PATH']}"
    return w


class Desk:
    def __init__(self, base, plan, out):
        self.base, self.o, self.end = base, out, fixture.starts(plan)[-1]
        self.t = T0 - LEAD - 2                        # READY takes 2.3 s: CAPTURE's t0 is the fixture's
        self.calls, self.due, self.n, self.units, self.held = [], [], 0, {}, set()    # held: units that write no more
        self.graded = None                            # what the grader answers in the place of its verdict
        self.faults, self.ill = {}, ("", 0, "")       # {command: {nth: how}}; a command, from when on, how
        self.counters, self.load, self.boot = dict.fromkeys(fixture.COUNTERS, 0) | RISEN, (0, 0), fixture.BOOT
        self.sampled, self.mbps = 0.5, {"[TX-C]": 23.1, "[RX-C]": 12.1, "": 5.0}    # when in a second; Mb/s
        self.facts, self.saved, self.arrived = {"bridge": {}, "partner": {}}, {}, ARRIVED    # the boards' answers

    # ---- the clock, and what is written as it moves ----
    now = lambda self: self.t

    def at(self, t, do, by=None):
        """DO() at the time T, unless BY, the unit that would, has ended by then."""
        self.n += 1
        self.due.append((t, self.n, do, by))

    def sleep(self, secs):
        until = self.t + max(secs, 0.0001)
        while (first := min(self.due, default=None, key=lambda x: x[:2])) and first[0] <= until:
            self.due.remove(first)
            self.t = max(self.t, first[0])
            if first[3] is None or self.units.get(first[3]) and first[3] not in self.held:
                first[2]()
        self.t = max(self.t, until)

    def add(self, name, text):
        with open(self.o / name, "a", encoding="utf-8") as f:
            f.write(text)

    write = lambda self, t, name, text, by=None: self.at(t, lambda: self.add(name, text), by)

    def sample(self):
        counters = "".join(f"{c}={v} " for c, v in self.counters.items())
        self.add("board-raw.txt", f"{self.t - T0 + UPTIME:.2f} {self.boot} {counters}load=%d iperf3=%d\n" % self.load)

    # ---- the units: what each writes once it runs ----
    def started(self, name):
        self.units[name], t = True, self.t
        if name == "cap":
            for f in ("evidence.pcap", "evidence.drops"):
                os.symlink(self.base / f, self.o / f)
            head, *recs, self.tail, self.foot = (self.base / "sec.jsonl").read_text().splitlines(keepends=True)
            self.add("sec.jsonl", head)
            self.add("slips.jsonl", "")
            self.write(t + 0.06, "events.jsonl", '{"ev":"ramp_start","t":%.6f,"k":1,"resync":0}\n' % (t + 0.06), name)
            for n, line in enumerate(recs, T0):       # a second's event at its end, its record a second later
                self.write(n + 0.001, "events.jsonl", '{"ev":"second","t":%d,"maxgap_ms":1.0}\n' % n, name)
                self.write(n + 1.002, "sec.jsonl", line, name)
        for k in range(1, self.end - T0 + LEAD + 90):
            if name == "sampler":
                self.at(math.ceil(t - self.sampled) + self.sampled + k, self.sample, name)
            if name == "load":
                for way, log in LOGS.items():
                    self.at(t + k, lambda k=k, w=way, f=log: self.add(f, INTERVAL % (t + k, w, self.mbps[w])), name)

    def term(self):
        """The reader's TERM: the second it came in is the last one; the tail's record and the footer follow."""
        end = math.floor(self.t)
        foot = self.foot if end == self.end else json.dumps({**json.loads(self.foot), "end": end}) + "\n"
        self.write(end + 1.05, "sec.jsonl", self.tail + foot, "cap")
        self.at(end + 1.1, lambda: self.units.update(cap=False), "cap")

    # ---- the commands: (its name in the log, its seconds, its effect and answer) ----
    def answer(self, argv):
        units = [x[:-len(".service")].split("-", 5)[5] for x in argv if x.endswith(".service")]
        if argv[0] == "systemd-run":
            return f"unit {units[0]}", 0.02, lambda: self.started(units[0])
        if argv[0] == "systemctl":
            return {"is-active": ("is-active", 0.01, lambda: "".join("active\n" if self.units.get(u) else "inactive\n"
                                                                     for u in units)),
                    "list-units": ("list-units", 0.01, lambda: ""), "kill": ("TERM cap", 0.02, self.term),
                    "stop": (f"stop {(units or [''])[0]}", 0.05, lambda: self.units.update({units[0]: False}))}[argv[2]]
        names = [pathlib.Path(x).name for x in argv]
        if (what := next((x for x in names[1:] if x in ANSWERS), names[0])) in ANSWERS:
            return what, 0.1, lambda: ANSWERS[what]
        if argv[0] == "bash":
            return "bridge uptimes", 0.3, lambda: "".join(
                f"{self.t + a:.6f} {self.t + a + 0.006 - T0 + UPTIME:.2f} {self.boot} {self.t + a + 0.012:.6f}\n"
                for a in (-0.25, -0.2, -0.15, -0.1, -0.05))
        who, what = argv[2], argv[6]
        return f"{who} {what}", 0.9 if what == "state" else 0.3, lambda: getattr(self, what.replace("-", "_"))(who)

    def state(self, who):
        up, server = (1, "running") if who == "partner" else (0, "none")
        sha = hashlib.sha256((H / "board.sh").read_bytes()).hexdigest()
        text = STATE.format(boot=self.boot, n=2 + up, sim=" -S 0" * up, procs=up, sha=sha, server=server)
        key = lambda line: line.replace("=", " ").replace(":", " ").split()[0]
        return "".join(self.facts[who].get(key(x), x) for x in text.splitlines(keepends=True))

    def start_load(self, _who):
        self.load = (7, 1)
        return "iperf3 -s running\n"
    stop = lambda self, _who: setattr(self, "load", (0, 0)) or "left 0\n"

    def save(self, who):
        counters = {k: self.saved.get(k, v) for k, v in (self.counters if who == "bridge" else SENT).items()}
        sent = "".join(f"{k}={v}\n" for k, v in counters.items() if v is not None)
        log = f"== cat iperf3.log\n{self.arrived}" if self.load[0] else ""
        return f"boot {self.boot}\n== milan-dp\n{sent}{log}saved whole\n"

    def cmd(self, argv, timeout, stdin=None, watch=lambda: None):
        if argv[0] == "python3":
            if self.graded:
                return self.graded()
            with open(self.o / "graded.txt", "w+", encoding="utf-8") as f, contextlib.redirect_stdout(f):
                return grade.run(argv[-2], argv[-1]), f.seek(0) or f.read()
        name, secs, effect = self.answer(argv)
        self.calls.append((self.t, name))
        how = self.faults.get(name, {}).get(sum(x == name for _, x in self.calls)) or (
            name == self.ill[0] and self.t >= self.ill[1] and self.ill[2])
        secs, how = (how[0], self.at(self.t + 0.02, lambda do=how[1]: do(self))) if type(how) is tuple else (secs, how)
        until = self.t + (timeout if how == "hangs" else secs)
        while self.t < until:
            self.sleep(min(until - self.t, 0.1))
            if self.t < until:                        # as Bench.cmd: not once the command has ended
                watch()
        said = {"fails": (1, ""), "hangs": (None, ""), "empty": (0, "")}
        return said.get(how, (0, f"{how}\n")) if how else (0, effect() or "")
