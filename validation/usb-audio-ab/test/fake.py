#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""fake.py: a fake bench for run-ab.py, no board, usbmon, ALSA or sudo needed.

    fake.py setup W HARNESS [BOARD HOST] a fresh bench in W: the harness in W/h, the fakes in W/bin, W/bench.env,
                                         the boards; the runner's commands that reach a board BOARD s long on the
                                         clock, its others HOST s (default CMD_SECS)
    fake.py world W                      the boards and the host's units now, as JSON (what a test compares)

Installed under other names it is the bench: ssh (both boards, answering as board.sh does), aecp-ctl.py,
usbiso-ramp, sudo, chrt, taskset, systemd-run, systemctl, aplay, arecord, iperf3, ip, lock-check, sleep and
date. Every call goes to W/calls.log, a JSON line each: the tool, the state the runner was in (USB_AB_STATE;
"unit" inside a unit), its process, its op, its arguments and what it printed. A call nothing here answers is logged as
tool "UNKNOWN" and fails.

The clock is run-ab.py's VirtualClock in W/clock: only the runner's sleeps move it, and only once every process
here that keeps time (the capture, the sampler, a poller's sleep) waits for a later time.
A command of the runner takes W/clock/cmd_secs on it (CMD_SECS: a board's, a host's), however long the host
takes to run it. When TERM closes the playback, its STOP_K OUT URBs in flight end stopped, as a PCM close unlinks
them: a record the reader still takes then shows them.

W/fault holds lines "STATE [OP] KIND [AT]". A call made in STATE (the runner's state; "restore" in a restore;
"unit" in a unit) whose op is OP (a board.sh or aecp-ctl op, a systemctl verb, systemd-run, aplay, put or
lock-check; without OP every call of ssh, aecp-ctl, systemd-run, systemctl and aplay) meets KIND at its AT-th
such call (AT "N": that one; "N+": from it on; default "1+", for the one-shot kinds "1"). systemctl's ops
are systemctl.show, systemctl.stop and systemctl.kill:
- fails (exit 1), hangs, empty (exit 0, nothing printed), garbage;
- one-shot: journal (the journal becomes unwritable), nolog (the run's change log too), lapse (the
  reservation lapses until W/unreserved is removed), term and kill (the runner gets the signal; in a restore,
  the process that made the call);
- slow (the call acts only after the restore: a command still in flight when the runner dies);
- the reservation check exits 0 and names no board (unnamed);
- an op's own wrong answer: short (burst-result one burst short), unlocked (listener), other-format (getfmt),
  setfail (setfmt: exit 1, ok false, no read back), incomplete (rx without its talker; state without its boot),
  boot (state in another boot), left (stop: 7 processes left), bad-hash (put), partial (uptimes: half a line),
  late (iperf3-log: no interval), slow-client (client, the relay's: half its rate), lost (systemd-run: the unit
  starts and ends at once), deactivating (systemctl stop: the unit stays deactivating, its process alive).
"""
import fcntl
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager

BRIDGE_EID, PARTNER_EID, FMT, ZERO = "020000fffe000002", "020000fffe000003", "0205022002006000", "0" * 16
FOUND_FMT = "0205021802006000"
BRIDGE_ARGS = "-i eth0 -Z -c /etc/avb/media.conf"
PARTNER_ARGS = "-i eth0 -c /etc/avb/media.conf"
COUNTERS = ("playout_underruns", "playout_placements", "playout_jumps", "usb_in_missed", "usb_out_missed",
            "listener1_seq_mismatch", "listener1_stream_interrupted", "listener1_media_unlocked")
BOARD_OPS = ("state", "uptime", "stage", "stack", "media", "gptp", "listener", "start-load", "load-check",
             "iperf3-server", "iperf3-log", "burst", "burst-state", "burst-result", "stop", "unstage", "sample",
             "uptimes", "mediad-args", "mediad-halt", "mediad-start")
TOOLS = ("ssh", "aecp-ctl.py", "usbiso-ramp", "sudo", "chrt", "taskset", "systemd-run", "systemctl", "aplay",
         "arecord", "iperf3", "ip", "lock-check", "sleep", "date")
FAULTED = ("ssh", "aecp-ctl.py", "systemd-run", "systemctl", "aplay")   # what a fault without an op hits
GENERIC = ("fails", "hangs", "empty", "garbage")
ONE_SHOT = ("journal", "nolog", "lapse", "term", "kill")
KINDS = GENERIC + ONE_SHOT + ("slow", "unnamed", "short", "unlocked", "other-format", "setfail", "incomplete", "boot",
                              "left", "bad-hash", "partial", "late", "lost", "deactivating", "slow-client")
IN_KEYS = ("urbs", "urb_err", "urb_stopped", "urb_lost", "sub_lost", "pkts", "pkt_5", "pkt_6", "pkt_7", "pkt_empty",
           "pkt_err", "pkt_odd", "pkt_stopped", "pkt_unread", "frames", "frames_odd", "checked", "silent", "offramp",
           "unread", "slips", "sf_skip")
OUT_KEYS = IN_KEYS[:16]
OTHER_COUNTS = None                # other_counts()'s, once read
CMD_SECS = (0.25, 0.02)            # a command's time on the clock: one to a board (ssh, its start included), a host's
STOP_K = 4                         # the OUT URBs in flight when the playback closes
RELAY_FIRST = 0.5                  # the relay's first interval, after its client starts (the server's -i 0.5)
RELAY_LOADED = 3.5                 # the same when the bridge is loaded already: seen on the bench, 3 s to connect
# an interval as the bench's partner logged it under load, of 5 Mb/s offered: the bridge's relay passes at most 1 Mb/s
RELAY_LINE = "[  6]   3.50-4.00   sec  34.0 KBytes   557 Kbits/sec  2.785 ms  235/264 (89%)"

W = None                           # the bench's directory: FAKE_W, which the test sets


def path(*p):
    return os.path.join(W, *p)


def dumps(r):
    return json.dumps(r, separators=(",", ":"))


# ---- the clock (run-ab.py's VirtualClock): W/clock/now, and W/clock/p.PID for each process that keeps time ----
def now():
    with open(path("clock", "now")) as f:
        return float(f.read())


def clock_entry(value, pid=None):
    """This process (or PID) is busy ("busy"), waits for a time, or never keeps time ("inf")."""
    pid = pid or os.getpid()
    tmp = path("clock", f"p.{pid}.new{os.getpid()}")
    with open(tmp, "w") as f:
        f.write(value)
    os.replace(tmp, path("clock", f"p.{pid}"))


def wait_until(t, pid=None):
    """Wait, as a process that keeps time, until the clock reaches T; busy again after."""
    clock_entry(repr(t), pid)
    while now() < t:
        time.sleep(0.002)
    clock_entry("busy", pid)


@contextmanager
def boards():
    """The boards' state, locked, written back on the way out."""
    with open(path("boards.lock"), "a+") as lk:
        fcntl.flock(lk.fileno(), fcntl.LOCK_EX)
        with open(path("boards.json"), encoding="utf-8") as f:
            st = json.load(f)
        yield st
        with open(path("boards.json.new"), "w", encoding="utf-8") as f:
            json.dump(st, f, indent=1)
        os.replace(path("boards.json.new"), path("boards.json"))


def peek():
    with open(path("boards.lock"), "a+") as lk:
        fcntl.flock(lk.fileno(), fcntl.LOCK_SH)
        with open(path("boards.json"), encoding="utf-8") as f:
            return json.load(f)


def log(tool, argv, out="", **more):
    rec = {"t": round(time.time(), 6), "vt": round(now(), 6), "pid": os.getpid(), "tool": tool,
           "state": os.environ.get("USB_AB_STATE", "test"), "argv": argv, "out": out[:400], **more}
    with open(path("calls.log"), "a", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        f.write(json.dumps(rec) + "\n")


def unknown(argv):
    log("UNKNOWN", argv)
    sys.exit(1)


# ---- faults ----
def fault_lines():
    """W/fault's lines as (line number, state, op or None, kind, first call, every call from it on)."""
    try:
        lines = [x.split() for x in open(path("fault")) if x.strip()]
    except OSError:
        return []
    got = []
    for n, w in enumerate(lines):
        at = w.pop() if len(w) > 2 and re.fullmatch(r"\d+\+?", w[-1]) else None
        kind, op = w[-1], w[1] if len(w) == 3 else None
        if at is None:
            at = "1" if kind in ONE_SHOT else "1+"
        got.append((n, w[0], op, kind, int(at.rstrip("+")), at.endswith("+")))
    return got


def fault(tool, op):
    """The fault this call meets, if any: its kind. Each line counts each call it matches; one-shot kinds act
    here and the call goes on; the first other kind that fires is the call's."""
    state = os.environ.get("USB_AB_STATE")
    got = None
    for n, st, fop, kind, first, on in fault_lines():
        if st != state or (fop is None and tool not in FAULTED) or (fop is not None and fop != op):
            continue
        with open(path(f"fault.count.{n}"), "a+") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            f.seek(0)
            k = int(f.read() or 0) + 1
            f.seek(0)
            f.truncate()
            f.write(str(k))
        if k == first or on and k > first:
            log(tool, [op or ""], fault=kind)
            if kind in ONE_SHOT:
                one_shot(kind, state)
            elif got is None:
                got = kind
    return got


def one_shot(kind, state):
    if kind in ("journal", "nolog"):          # a directory where the file was: no write succeeds
        j = os.path.join(os.environ["USB_AB_RUN"], "journal.jsonl" if kind == "journal" else "changes.log")
        if os.path.exists(j):
            os.replace(j, j + ".moved")
        os.mkdir(j)
    elif kind == "lapse":
        open(path("unreserved"), "w").close()
    elif kind in ("term", "kill"):
        pid = os.getppid() if state == "restore" else int(open(path("runner.pid")).read())
        os.kill(pid, signal.SIGTERM if kind == "term" else signal.SIGKILL)


def faulted(kind):
    if kind == "fails":
        sys.exit(1)
    if kind == "hangs":
        time.sleep(3600)
    if kind == "garbage":
        print("garbage ~ 0x7f")
    sys.exit(0)


def after_restore():
    """Until the run's restore has ended (60 s at most), then this command acts, unless it was killed."""
    end = os.path.join(os.environ["USB_AB_RUN"], "restore.end")
    until = time.monotonic() + 60
    while not os.path.exists(end) and time.monotonic() < until:
        time.sleep(0.05)


# ---- the boards, as board.sh answers ----
def initial():
    t = now()
    board = {"boot_id": "", "boot_at": t - 1000, "staged": [], "server": None, "stack_env": None}
    return {
        # input 1 found at another format: FORMAT sets FMT, and only its undo puts this one back
        "bridge": dict(board, boot_id="6d1e2c3a-0000-4000-8000-0123456789ab", args=BRIDGE_ARGS, load_until=0,
                       bursts={}, inputs=[{"fmt": FOUND_FMT if i == 1 else FMT, "tk": ZERO, "tu": 0}
                                          for i in range(4)]),
        "partner": dict(board, boot_id="7e2f3d4b-0000-4000-8000-0123456789ab", args=PARTNER_ARGS, mediad=True),
    }


def unit_alive(suffix):
    return any(alive(pid_of(n)) for n in units() if n.endswith(suffix))


def unit_started(suffix):
    """When the newest unit named ...SUFFIX started, on the clock, or None."""
    got = [float(open(path("units", n + ".start")).read()) for n in units() if n.endswith(suffix)]
    return max(got) if got else None


def server_up(b, t):
    """The iperf3 server: up, or with -1 up until its one client (the host's usb0 client) has gone."""
    s = b["server"]
    return bool(s) and (not s["one_off"] or t - s["at"] < 3 or unit_alive("-iperf-ncm"))


def bursting(b, name, t):
    x = b["bursts"].get(name)
    if not x or x.get("killed"):
        return "none"
    return "ended" if t >= x["at"] + x["n"] + 0.3 else "running"


def processes(b, who, t):
    n = 7 if who == "bridge" and b["load_until"] > t else 0
    n += server_up(b, t)
    if who == "bridge":
        n += sum(bursting(b, k, t) == "running" for k in b["bursts"])
    return n + b.get("stuck", 0)


def state_lines(who, b, t):
    lines = [f"build fake-{who}", f"boot {b['boot_id']}", f"id 02:00:00:00:00:0{2 if who == 'bridge' else 3}",
             "req_number 4 submit_cpu 0", "milan-ctrld: /usr/sbin/milan-ctrld -i eth0 ",
             f"milan-mediad: /usr/sbin/milan-mediad {b['args']} " if b.get("mediad", True) else "milan-mediad: none",
             "flexptpd: /usr/sbin/flexptpd -i eth0 ", "loops-refused no",
             f"iperf3 {'running' if server_up(b, t) else 'none'}", f"run_processes {processes(b, who, t)}",
             "local.env 0f0f", f"staged {''.join(p + ' ' for p in b['staged'])}none"]
    if b["stack_env"]:
        lines.append(f"avb.env {b['stack_env']}")      # what a real stack shows in its threads and daemons
    return lines


def sim_on(st):
    p = st["partner"]
    return p.get("mediad") and p["args"].split()[-2:] == ["-S", "0"]


def board(who, args, kind):
    """board.sh ARGS on WHO, meeting the op's fault KIND: (status, output)."""
    t, op, a = now(), args[0], args[1:]
    with boards() as st:
        b = st[who]
        if op == "state":
            lines = state_lines(who, b, t)
            if kind == "boot":
                lines[1] = "boot 00000000-0000-4000-8000-000000000000"
            if kind == "incomplete":
                del lines[1]
            return 0, "\n".join(lines) + "\n"
        if op == "uptime":
            return 0, f"{t - b['boot_at']:.2f}\n"
        if op == "stage":
            if a[0] in b["staged"]:
                return 1, ""
            b["staged"].append(a[0])
            return 0, "1\n"
        if op == "stack":
            b["stack_env"] = a[0] if a else None
            return 0, "Restarting AVB: OK\n"
        if op == "media":
            return 0, f"/usr/sbin/milan-mediad {b['args']} \nmilan-mediad[300]: rtc-poll: listener loop: 10 s\n"
        if op == "gptp":
            return 0, "port_state=SLAVE\nlocked=1\n"
        if op == "listener":
            i = st["bridge"]["inputs"][int(a[0])]
            locked = int(i["tk"] == PARTNER_EID and bool(sim_on(st)) and kind != "unlocked")
            return 0, f"listener{a[0]}_locked={locked}\nlistener{a[0]}_frames_rx=1000\n"
        if op == "start-load":
            b["load_until"], b["loaded_at"] = t + int(a[1]), t
            if a[2:] != ["-1"]:
                return 0, ""
            b["server"] = {"at": t, "one_off": True}
            return 0, "iperf3 -s running\n"
        if op == "load-check":
            return 0, f"load {7 if b['load_until'] > t else 0}/7 iperf3 {int(server_up(b, t))}/1\n"
        if op == "iperf3-server":
            b["server"] = {"at": t, "one_off": a[1:] == ["-1"]}
            return 0, "iperf3 -s running\n"
        if op == "burst":
            b["bursts"][a[1]] = {"at": t, "n": int(a[3]), "us": round(float(a[2]) * 1000)}
            return 0, ""
        if op == "burst-state":
            return 0, bursting(b, a[1], t) + "\n"
        if op == "burst-result":
            x = b["bursts"].get(a[1])
            done = x and bursting(b, a[1], t) == "ended"
            return 0, f"{x['n'] - (kind == 'short')} {x['us']}\n" if done else ""
        if op == "stop":
            if kind == "left":
                b["stuck"] = 7
                return 1, f"stopped 0 processes of {os.path.basename(a[0])}\nleft 7: 1 2 3 4 5 6 7\n"
            n = processes(b, who, t)
            b["load_until"], b["server"], b["stuck"] = 0, None, 0
            for x in b.get("bursts", {}).values():
                if t < x["at"] + x["n"] + 0.3:
                    x["killed"] = True
            return 0, f"stopped {n} processes of {os.path.basename(a[0])}\nleft 0\n"
        if op == "unstage":
            if a[0] in b["staged"]:
                b["staged"].remove(a[0])
            return 0, "unstaged\n"
        if op == "mediad-args":
            return (0, b["args"] + "\n") if b.get("mediad", True) else (1, "")
        if op == "mediad-halt":
            b["mediad"] = False
            return 0, "stopped\n"
        if op == "mediad-start":
            b["mediad"], b["args"] = True, " ".join(a)
            return 0, f"/usr/sbin/milan-mediad {b['args']} \n"
    return None


def serve(who, op, kind):
    """The long-running parts: sample prints a line in each second of uptime, uptimes one per line read,
    iperf3-log one each half second while the relay's client is connected."""
    st = peek()[who]
    if op == "uptimes":
        for _ in sys.stdin:
            if kind == "partial":
                print("123.", end="", flush=True)
                time.sleep(3600)
            print(f"{now() - st['boot_at']:.2f} {st['boot_id']}", flush=True)
        return 0
    if op == "iperf3-log":
        clock_entry("inf", os.getppid())       # its unit's shell only reads what this prints
    while op == "iperf3-log":
        started, loaded = unit_started("-iperf-relay"), peek()["bridge"].get("loaded_at")
        first = RELAY_LOADED if started and loaded and loaded <= started else RELAY_FIRST
        if (kind != "late" and server_up(peek()[who], now()) and unit_alive("-iperf-relay") and started is not None
                and now() >= started + first):
            print(RELAY_LINE, flush=True)
        wait_until(now() + 0.5)
    while True:
        up = now() - st["boot_at"]
        print(f"{up:.2f} {st['boot_id']} " + " ".join(f"{c}=0" for c in COUNTERS), flush=True)
        wait_until(st["boot_at"] + math.floor(up) + 1.5)


def relay_client(argv):
    """The relay's iperf3 client: an interval a second in its log, at the rate it offers (fault slow-client: half)."""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    rate = float(argv[argv.index("-b") + 1].rstrip("M")) * (0.5 if fault("iperf3", "client") == "slow-client" else 1)
    while True:
        wait_until(now() + float(argv[argv.index("-i") + 1]))
        with open(argv[argv.index("--logfile") + 1], "a") as f:
            f.write(f"{math.floor(now())}[  6]   0.00-1.00   sec   611 KBytes  {rate:.2f} Mbits/sec  521  \n")


def ssh(argv):
    a = [x for x in argv if x not in ("-T", "-n")]
    host, cmd = a[0], a[1:]
    who = {"bridge": "bridge", "partner": "partner"}.get(host)
    if cmd[:3] == ["sh", "-s", "--"] and who and cmd[3:4] and cmd[3] in BOARD_OPS:
        sys.stdin.buffer.read()
        args = cmd[3:]
    elif cmd[:1] == ["sh"] and len(cmd) >= 3 and cmd[1].endswith("/board.sh") and who and cmd[2] in BOARD_OPS:
        if not os.path.exists(path(f"put.{who}.{cmd[1].replace('/', '_')}")):
            log("ssh", argv, host=host, op=["no-script"])        # nobody put board.sh on this board
            print(f"sh: can't open '{cmd[1]}': No such file or directory", file=sys.stderr)
            return 2
        args = cmd[2:]
    elif len(cmd) == 1 and who == "bridge" and cmd[0].startswith("cat > "):
        w = cmd[0].split()
        if not (len(w) == 10 and w[2] == w[6] == w[9] and w[3:6] == ["&&", "chmod", "755"]):
            unknown(argv)
        kind = fault("ssh", "put")
        if kind in GENERIC:
            faulted(kind)
        data = sys.stdin.buffer.read() + (b"x" if kind == "bad-hash" else b"")
        out = f"{hashlib.sha256(data).hexdigest()}  {w[2]}\n"
        open(path(f"put.{who}.{w[2].replace('/', '_')}"), "w").close()
        log("ssh", argv, out, host=host, op=["put", w[2]])
        print(out, end="")
        return 0
    elif cmd == ["cat", "/proc/loadavg"] and who:
        kind = fault("ssh", "loadavg")
        if kind in GENERIC:
            faulted(kind)
        log("ssh", argv, host=host, op=["loadavg"])
        print("0.10 0.10 0.10 1/100 1")
        return 0
    else:
        unknown(argv)
    kind = fault("ssh", args[0])
    if kind in GENERIC:
        faulted(kind)
    if kind == "slow":
        after_restore()
    if args[0] in ("sample", "uptimes", "iperf3-log"):
        log("ssh", argv, host=host, op=args)
        return serve(who, args[0], kind)
    r = board(who, args, kind)
    if r is None:
        unknown(argv)
    log("ssh", argv, r[1], host=host, op=args)
    print(r[1], end="")
    return r[0]


# ---- aecp-ctl.py on the bridge's inputs ----
def aecp(argv):
    a = argv[2:] if argv[:1] == ["--controller"] else argv
    op, x = a[2], a[3:]
    kind = fault("aecp-ctl.py", op)
    if kind in GENERIC:
        faulted(kind)
    if kind == "slow":
        after_restore()
    rc = 0
    with boards() as st:
        ins = st["bridge"]["inputs"]
        if op == "getfmt" and x[0] == BRIDGE_EID and x[1] == "in":
            r = {"st": 0, "fmt": FOUND_FMT if kind == "other-format" else ins[int(x[2])]["fmt"]}
        elif op == "setfmt" and x[0] == BRIDGE_EID and x[1] == "in" and kind == "setfail":
            r, rc = {"st": 0, "set": x[3], "rsp": None, "readback": None, "ok": False}, 1
        elif op == "setfmt" and x[0] == BRIDGE_EID and x[1] == "in":
            ins[int(x[2])]["fmt"] = x[3]
            r = {"st": 0, "set": x[3], "rsp": x[3], "readback": x[3], "ok": True}
        elif op == "rx" and x[0] == BRIDGE_EID:
            i = ins[int(x[1])]
            r = {"st": 0} if kind == "incomplete" else {"st": 0, "tries": 1, "tk": i["tk"], "tu": i["tu"],
                                                        "sid": ZERO, "fl": 0}
        elif op in ("bind", "unbind") and x[0] == PARTNER_EID and x[2] == BRIDGE_EID:
            i = ins[int(x[3])]
            i["tk"], i["tu"] = (PARTNER_EID, int(x[1])) if op == "bind" else (ZERO, 0)
            r = {"st": 0, "ms": 2.0, "tries": 1, "tk": i["tk"], "tu": i["tu"], "sid": ZERO, "fl": 0}
        elif op == "cnt" and x[0] == BRIDGE_EID:
            r = {"st": 0, "valid": "00000001", "MEDIA_LOCKED": 1}
        else:
            unknown(argv)
    r["op"] = " ".join([op] + x)
    out = json.dumps(r)
    log("aecp-ctl.py", argv, out, op=[op] + x)
    print(out)
    return rc


# ---- the host's units and the runner's scope, as systemd --user runs them ----
def units():
    return [f[:-4] for f in os.listdir(path("units")) if f.endswith(".pid")]


def pid_of(name):
    try:
        return int(open(path("units", name + ".pid")).read())
    except (OSError, ValueError):
        return 0


def alive(pid):
    try:
        stat = open(f"/proc/{pid}/stat").read()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] not in ("Z", "X")


def scope_pids(name):
    try:
        return [int(x) for x in open(path("scopes", name)).read().split()]
    except OSError:
        return []


def join_scope():
    """A process the runner started joins its scope (systemd keeps the runner's descendants in it)."""
    name = os.environ.get("FAKE_SCOPE")
    if name:
        with open(path("scopes", name), "a") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            f.write(f"{os.getpid()}\n")


def systemd_run(argv):
    a, name, scope = list(argv), None, False
    env = {k: v for k, v in os.environ.items() if k not in ("USB_AB_STATE", "USB_AB_SCOPE", "FAKE_SCOPE")}
    while a and a[0].startswith("-"):
        o = a.pop(0)
        if o == "--unit":
            name = a.pop(0)
        elif o == "--scope":
            scope = True
        elif o in ("-p", "-E"):
            v = a.pop(0)
            if o == "-E":
                env.update([v.split("=", 1)])
    if scope:                                  # the runner, in its scope from here on: same process, exec'd
        os.environ["FAKE_SCOPE"] = name
        join_scope()
        log("systemd-run", argv, unit=name)
        os.execvp(a[0], a)
    kind = fault("systemd-run", "systemd-run")
    if kind in GENERIC:
        faulted(kind)
    if not name or not a or alive(pid_of(name)):
        unknown(argv)
    env["USB_AB_STATE"] = "unit"
    if kind == "lost":
        a = ["true"]
    with open(path("units", name + ".start"), "w") as f:
        f.write(repr(now()))
    with open(path("units", name + ".log"), "w") as out:
        # busy on the clock before it runs: it keeps time from its first wait (or says it never does)
        p = subprocess.Popen(a, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env, start_new_session=True,
                             preexec_fn=lambda: clock_entry("busy"))
    with open(path("units", name + ".pid"), "w") as f:
        f.write(f"{p.pid}\n")
    for x in ("stuck",):
        if os.path.exists(path("units", f"{name}.{x}")):
            os.remove(path("units", f"{name}.{x}"))
    log("systemd-run", argv, unit=name)
    return 0


def show(name):
    """ActiveState, SubState and ControlGroup of a unit or scope; its cgroup.procs written as it is now."""
    if name.endswith(".scope"):
        pids = [p for p in scope_pids(name.removesuffix(".scope")) if alive(p)]
        stuck = False
    else:
        base = name.removesuffix(".service")
        pids = [pid_of(base)] if alive(pid_of(base)) else []
        stuck = os.path.exists(path("units", base + ".stuck"))
    cg = f"/fake/{name}"
    d = path("sys/fs/cgroup", cg.lstrip("/"))
    if pids:
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "cgroup.procs"), "w") as f:
            f.write("".join(f"{p}\n" for p in pids))
        state = ("deactivating", "stop-sigterm") if stuck else ("active", "running")
        return f"ActiveState={state[0]}\nSubState={state[1]}\nControlGroup={cg}\n"
    shutil.rmtree(d, ignore_errors=True)
    return "ActiveState=inactive\nSubState=dead\nControlGroup=\n"


def systemctl(argv):
    a = [x for x in argv if x not in ("--user", "-q")]
    verb = a[0] if a else ""
    kind = fault("systemctl", f"systemctl.{verb}")
    if kind in GENERIC:
        faulted(kind)
    if verb == "show" and len(a) == 8 and a[1:7] == ["-p", "ActiveState", "-p", "SubState", "-p", "ControlGroup"]:
        out = show(a[7])
        log("systemctl", argv, out, op=["show", a[7]])
        print(out, end="")
        return 0
    if verb == "stop":
        if gone := [x for x in a[1:] if not alive(pid_of(x.removesuffix(".service")))]:
            # as systemd does: one unit that is not loaded, such as one that ended, and none of the others is stopped
            print(f"Failed to enqueue jobs: Unit {gone[0]} not loaded.", file=sys.stderr)
            log("systemctl", argv, op=["stop-refused", *a[1:]])
            return 5
        for name in a[1:]:
            base = name.removesuffix(".service")
            if kind == "deactivating" and alive(pid_of(base)):
                open(path("units", base + ".stuck"), "w").close()
            else:
                stop_unit(base)
        log("systemctl", argv, op=["stop", *a[1:]])
        return 0
    if verb == "kill" and a[1:2] == ["-s"] and len(a) == 4:
        sig = {"TERM": signal.SIGTERM, "KILL": signal.SIGKILL}[a[2]]
        if a[3].endswith(".scope"):
            for p in scope_pids(a[3].removesuffix(".scope")):
                for f in (os.killpg, os.kill):
                    try:
                        f(p, sig)
                    except (ProcessLookupError, PermissionError):
                        pass
        elif alive(pid_of(a[3].removesuffix(".service"))):
            os.killpg(pid_of(a[3].removesuffix(".service")), sig)
        log("systemctl", argv, op=["kill", a[2], a[3]])
        return 0
    unknown(argv)


def stop_unit(name):
    pid = pid_of(name)
    if not pid:
        return
    for x in ("stuck",):
        if os.path.exists(path("units", f"{name}.{x}")):
            os.remove(path("units", f"{name}.{x}"))
    for sig, wait in ((signal.SIGTERM, 2), (signal.SIGKILL, 1)):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            break
        until = time.time() + wait
        while alive(pid) and time.time() < until:
            time.sleep(0.02)
        if not alive(pid):
            break


# ---- ALSA: aplay's opens and closes in W/aplay.log, on the clock ----
def aplay(argv):
    kind = fault("aplay", "aplay")
    if kind in GENERIC:
        faulted(kind)
    log("aplay", argv)
    me = f"{os.getpid()}"

    def note(what):
        with open(path("aplay.log"), "a") as f:
            f.write(f"{what} {me} {now():.6f}\n")

    def closed(*_):
        note("stop")                           # TERM: the PCM closed, its URBs in flight unlinked
        os._exit(0)

    signal.signal(signal.SIGTERM, closed)
    wait_until(now() + 0.05)                   # opening the card
    note("open")
    clock_entry("inf")
    while True:
        time.sleep(60)


def played(t0, t1):
    """The open intervals of aplay that overlap [t0, t1): (open, close, stopped), close the clock now while its
    process still runs (one killed by KILL noted no close: it played until it was killed, at an unknown time);
    stopped when TERM closed it. A span TERM closed at T0 is in [T0, T1) too: its stopped URBs end there."""
    spans, opened = [], {}
    try:
        for line in open(path("aplay.log")):
            what, pid, t = line.split()
            if what == "open":
                opened[pid] = float(t)
            elif pid in opened:
                spans.append((opened.pop(pid), float(t), what == "stop"))
    except OSError:
        pass
    spans += [(a, now(), False) for pid, a in opened.items() if alive(int(pid))]
    return [(a, b, stopped) for a, b, stopped in spans if a < t1 and (b > t0 or stopped and b == t0)]


# ---- usbiso-ramp: a clean capture of what the boards and aplay do; its evidence, its own replay ----
def record(t):
    """The record of [t - 1, t): 1000 IN URBs on the ramp once the partner's ramp is bound, an OUT URB for
    each whole millisecond aplay held open; at a TERM's close, the STOP_K in flight end stopped."""
    st = peek()
    ramp = sim_on(st) and st["bridge"]["inputs"][1]["tk"] == PARTNER_EID
    ms, stops = set(), 0
    for a, b, stopped in played(t - 1, t):
        ms.update(range(max(math.ceil(a * 1000), (t - 1) * 1000), min(math.floor(b * 1000), t * 1000)))
        if stopped and t - 1 <= b < t:
            stops += STOP_K
    d_in = dict.fromkeys(IN_KEYS, 0)
    d_in.update(urbs=1000, pkts=8000, pkt_6=8000, frames=48000, checked=48000 if ramp else 0,
                silent=0 if ramp else 48000)
    k = len(ms)
    d_out = dict.fromkeys(OUT_KEYS, 0)
    d_out.update(urbs=k + stops, urb_stopped=stops, pkts=8 * (k + stops), pkt_6=8 * k, pkt_stopped=8 * stops,
                 frames=48 * k)
    first, last = (round(min(ms) / 1000 + 0.0009, 6), round(max(ms) / 1000 + 0.0009, 6)) if k else (0, 0)
    return {"rec": "sec", "t": t, "in": d_in, "out": d_out, "out_first": first, "out_last": last,
            **other_counts(), "usbmon_stats": "read"}


def other_counts():
    """The counts of a record beside IN's and OUT's, as the harness's grader names them, each 0."""
    global OTHER_COUNTS
    if OTHER_COUNTS is None:
        spec = importlib.util.spec_from_file_location("grade", path("h", "grade.py"))
        grade = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(grade)
        OTHER_COUNTS = {k: 0 for k in grade.COUNTS if k not in ("in", "out")}
    return OTHER_COUNTS


def footer(recs, end, t0):
    tot = {d: {k: sum(r[d][k] for r in recs) for k in keys} for d, keys in (("in", IN_KEYS), ("out", OUT_KEYS))}
    return {"rec": "footer", "end": end, "seconds": end - t0, **tot, **other_counts(),
            "events": len(recs), "rc": 0}      # its capture holds a line a record


def usbiso_ramp(argv):
    opt = {argv[i]: argv[i + 1] for i in range(len(argv) - 1) if argv[i].startswith("--")}
    out = opt["--out"]
    if "--pcap" in opt:                        # the replay: the evidence holds the header and the records
        lines = [json.loads(x) for x in open(opt["--pcap"])]
        t0, end = int(opt["--t0"]), int(opt["--end"])
        recs = [r for r in lines[1:] if t0 <= r["t"] <= end + 1]
        with open(os.path.join(out, "sec.jsonl"), "w") as f:
            f.write("".join(dumps(r) + "\n" for r in [lines[0], *recs, footer(recs, end, t0)]))
        open(os.path.join(out, "slips.jsonl"), "w").close()
        return 0
    t0, start = int(opt["--t0"]), now()
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(now()))
    with open(path("h", "usbiso-ramp.c"), "rb") as f:             # the source hash, as the build puts it in
        reader = hashlib.sha256(f.read()).hexdigest()[:16]
    header = {"rec": "header", "schema": 4, "t0": t0, "dev": int(opt["--dev"]), "ramp_bits": int(opt["--ramp-bits"]),
              "ppu_in": 8, "ppu_out": 8, "reader": reader}
    with open(os.path.join(out, "events.jsonl"), "a") as f:
        f.write(dumps({"ev": "start", "t": start}) + "\n")
    open(os.path.join(out, "slips.jsonl"), "w").close()   # a clean capture slips nowhere
    sec = open(os.path.join(out, "sec.jsonl"), "w", buffering=1)
    evidence = open(os.path.join(out, "evidence.pcap"), "w", buffering=1)
    drops = open(os.path.join(out, "evidence.drops"), "w", buffering=1)
    for f in (sec, evidence):
        f.write(dumps(header) + "\n")
    recs, t, end = [], t0, None
    while True:
        if end is None and (stop or now() >= start + float(opt["--seconds"])):
            end = math.floor(stop[0] if stop else now())
        if end is not None and t > end + 1:
            break
        wait_until(t + 1.05)                   # a record is written once the next one closes
        r = record(t)
        recs.append(r)
        for f in (sec, evidence):
            f.write(dumps(r) + "\n")
        drops.write(f"{t} 0\n")
        t += 1
    sec.write(dumps(footer(recs, end, t0)) + "\n")
    return 0


def passthrough(argv, skip):
    """sudo -n, chrt -f PRIO, taskset -c CPUS: the rest run as is."""
    a = list(argv)
    while a and a[0] in skip:
        a = a[1 + skip[a[0]]:]
    os.execvp(a[0], a)


def lock_check(argv):
    kind = fault("lock-check", "lock-check")
    if kind in GENERIC:
        log("lock-check", argv, fault=kind)
        faulted(kind)
    ok = not os.path.exists(path("unreserved"))
    out = (f"reserved {BRIDGE_EID} {PARTNER_EID}\n" if kind != "unnamed" else "reserved\n") if ok else "not reserved\n"
    log("lock-check", argv, out)
    print(out, end="")
    return 0 if ok else 1


def tool(name, argv):
    join_scope()
    if name == "ssh":
        return ssh(argv)
    if name == "aecp-ctl.py":
        return aecp(argv)
    if name == "usbiso-ramp":
        log(name, argv)
        return usbiso_ramp(argv)
    if name == "sudo":
        return passthrough(argv, {"-n": 0})
    if name == "chrt":
        return passthrough(argv, {"-f": 1})
    if name == "taskset":
        return passthrough(argv, {"-c": 1})
    if name == "systemd-run":
        return systemd_run(argv)
    if name == "systemctl":
        return systemctl(argv)
    if name == "aplay":
        return aplay(argv)
    if name in ("arecord", "iperf3"):
        log(name, argv)
        if name == "iperf3" and "-u" in argv:
            return relay_client(argv)
        clock_entry("inf")
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        while True:
            time.sleep(60)
    if name == "ip":
        log(name, argv)
        print("inet6 fe80::1/64 scope link")
        return 0
    if name == "lock-check":
        return lock_check(argv)
    if name == "sleep":                        # a poller's sleep: the clock's, for the shell that runs it
        wait_until(now() + float(argv[0]), os.getppid())
        return 0
    if name == "date" and argv == ["+%s"]:
        print(math.floor(now()))
        return 0
    unknown(argv)


# ---- setup and the world ----
def setup(w, harness, cmd_secs=CMD_SECS):
    """CMD_SECS: (a board command's, a host command's) time on the clock."""
    os.makedirs(w)
    for d in ("h/build", "bin", "units", "scopes", "clock", "sys/bus/usb/devices/3-1/3-1:1.0",
              "sys/class/sound/card9", "sys/fs/cgroup", "dev", "out"):
        os.makedirs(os.path.join(w, d))
    with open(os.path.join(w, "clock", "now"), "w") as f:
        f.write(repr(float(math.floor(time.time()))))
    with open(os.path.join(w, "clock", "cmd_secs"), "w") as f:
        f.write(" ".join(map(repr, cmd_secs)))
    me = os.path.abspath(__file__)
    shutil.copy(me, os.path.join(w, "fake.py"))
    for f in ("run-ab.py", "board.sh", "grade.py", "usbiso-ramp.c"):
        shutil.copy(os.path.join(harness, f), os.path.join(w, "h", f))
    shutil.copy(me, os.path.join(w, "h", "aecp-ctl.py"))
    shutil.copy(me, os.path.join(w, "h/build/usbiso-ramp"))
    with open(os.path.join(w, "h/build/fifo-burst-arm64"), "w") as f:
        f.write("fake fifo-burst\n")
    for t in TOOLS:
        if t not in ("aecp-ctl.py", "usbiso-ramp"):
            os.symlink(os.path.join(w, "fake.py"), os.path.join(w, "bin", t))
    dev = os.path.join(w, "sys/bus/usb/devices/3-1")
    for k, v in (("serial", "fake-serial"), ("busnum", "3"), ("devnum", "14"), ("product", "Fake bridge")):
        with open(os.path.join(dev, k), "w") as f:
            f.write(v + "\n")
    with open(os.path.join(w, "sys/class/sound/card9/id"), "w") as f:
        f.write("FakeCard\n")
    os.symlink(os.path.join(dev, "3-1:1.0"), os.path.join(w, "sys/class/sound/card9/device"))
    open(os.path.join(w, "dev/usbmon3"), "w").close()
    with open(os.path.join(w, "bench.env"), "w") as f:
        f.write(f"""# the fake bench
HOST_IF=fake0
BRIDGE_LL=fe80::2
PARTNER_LL=fe80::3
BRIDGE_USB_SERIAL=fake-serial
BRIDGE_EID={BRIDGE_EID}
PARTNER_EID={PARTNER_EID}
FMT={FMT}
BRIDGE_SSH=bridge
PARTNER_SSH=partner
CPU_CAP=2
CPUS_AUDIO=4-5
CPUS_GEN=6-7
LOCK_CHECK={w}/bin/lock-check
STATUS_FILE={w}/status.txt
OUT={w}/out
SYSFS={w}/sys
USBMON={w}/dev/usbmon
CMD_SECS=15
STACK_SECS=10
SETTLE_SECS=2
SIM_SECS=2
BIND_SECS=1
LEAD_SECS=12
""")
    global W
    W = w
    with open(os.path.join(w, "boards.json"), "w") as f:
        json.dump(initial(), f, indent=1)
    open(os.path.join(w, "calls.log"), "w").close()


def world():
    """What a test compares: each board as board.sh's state shows it, plus what the fakes know beyond it."""
    st, t = peek(), now()
    got = {who: {"state": [x for x in state_lines(who, st[who], t) if not x.startswith("boot ")],
                 "processes": processes(st[who], who, t)} for who in ("bridge", "partner")}
    got["inputs"] = st["bridge"]["inputs"]
    got["units"] = sorted(n for n in units() if alive(pid_of(n)))
    got["scope"] = sorted(n for n in os.listdir(path("scopes")) if any(alive(p) for p in scope_pids(n)))
    got["aplay open"] = any(b >= t for _, b, _ in played(t - 0.5, t))
    return got


def main():
    global W
    name = os.path.basename(sys.argv[0])
    if name == "fake.py":
        if sys.argv[1:2] == ["setup"] and len(sys.argv) in (4, 6):
            setup(os.path.abspath(sys.argv[2]), os.path.abspath(sys.argv[3]),
                  *([tuple(map(float, sys.argv[4:]))] if len(sys.argv) == 6 else []))
            return 0
        if sys.argv[1:2] == ["world"] and len(sys.argv) == 3:
            W = os.path.abspath(sys.argv[2])
            print(json.dumps(world(), indent=1))
            return 0
        print(__doc__, file=sys.stderr)
        return 2
    W = os.environ["FAKE_W"]
    return tool(name, sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
