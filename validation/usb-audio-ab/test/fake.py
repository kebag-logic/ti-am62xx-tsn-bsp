#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""fake.py: a fake bench for run-ab.py, no board, usbmon, ALSA or sudo needed.

    fake.py setup W           a fresh bench in W: the harness in W/h, the fakes in W/bin, W/bench.env, the boards
    fake.py world W           the boards and the host's units now, as JSON (what a test compares)

Installed under other names it is the bench: ssh (both boards, answering as board.sh does), aecp-ctl.py,
usbiso-ramp, sudo, chrt, taskset, systemd-run, systemctl, aplay, arecord, iperf3, ip and lock-check. Every call
goes to W/calls.log, a JSON line each: the tool, the state the runner was in (USB_AB_STATE; "unit" inside a
unit), its arguments and what it printed. A call nothing here answers is logged as tool "UNKNOWN" and fails.

W/fault holds lines "STATE KIND": calls made in STATE, but the reservation check, fail (KIND fails), hang
(hangs), print nothing (empty) or garbage (garbage); or once, on the first such call, the journal becomes
unwritable (journal), the reservation lapses until W/unreserved is removed (lapse), or the runner (its PID in
W/runner.pid) gets TERM or KILL. The reservation check in STATE exits 0 and names no board (unnamed); fifo-burst's
result is one burst short (short); the first listener read says unlocked (unlocked). STATE restore is the
runner's restore.
"""
import fcntl
import hashlib
import json
import math
import os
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
             "iperf3-server", "iperf3-rate", "burst", "burst-state", "burst-result", "stop", "unstage", "sample",
             "uptimes", "mediad-args", "mediad-halt", "mediad-start")
TOOLS = ("ssh", "aecp-ctl.py", "usbiso-ramp", "sudo", "chrt", "taskset", "systemd-run", "systemctl", "aplay",
         "arecord", "iperf3", "ip", "lock-check")
FAULTED = ("ssh", "aecp-ctl.py", "systemd-run", "systemctl", "aplay", "lock-check")


W = None                                       # the bench's directory: FAKE_W, which the test sets


def path(*p):
    return os.path.join(W, *p)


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
    rec = {"t": round(time.time(), 6), "tool": tool, "state": os.environ.get("USB_AB_STATE", "test"),
           "argv": argv, "out": out[:400], **more}
    with open(path("calls.log"), "a", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        f.write(json.dumps(rec) + "\n")


def unknown(argv):
    log("UNKNOWN", argv)
    sys.exit(1)


def fault_kind():
    """The fault's kind for the state this call runs in, or None."""
    try:
        lines = [x.split() for x in open(path("fault")) if x.strip()]
    except OSError:
        return None
    return next((k for s, k in lines if s == os.environ.get("USB_AB_STATE")), None)


def fault(tool, argv):
    """The fault for a call in its state, if any; one-shot kinds act here and the call goes on."""
    kind = fault_kind()
    if tool not in FAULTED or kind in (None, "short", "unlocked"):
        return None
    if kind == "unnamed" or tool == "lock-check" and kind in ("fails", "hangs", "empty", "garbage"):
        return "empty" if kind == "unnamed" and tool == "lock-check" else None
    if kind in ("fails", "hangs", "empty", "garbage"):
        log(tool, argv, fault=kind)
        return kind
    if not once(kind):
        return None
    log(tool, argv, fault=kind)
    if kind == "journal":                      # a directory where the journal was: no write succeeds
        j = os.path.join(os.environ["USB_AB_RUN"], "journal.jsonl")
        os.replace(j, j + ".moved")
        os.mkdir(j)
    elif kind == "lapse":
        open(path("unreserved"), "w").close()
    elif kind in ("term", "kill"):
        until = time.time() + 5                # the test writes it right after starting the runner
        while not os.path.exists(path("runner.pid")) and time.time() < until:
            time.sleep(0.05)
        os.kill(int(open(path("runner.pid")).read()), signal.SIGTERM if kind == "term" else signal.SIGKILL)
    return None


def once(kind):
    """True the first time a call in its state meets this one-shot KIND."""
    if fault_kind() != kind:
        return False
    try:
        os.close(os.open(path("fault.done"), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return False
    return True


def faulted(kind):
    if kind == "fails":
        sys.exit(1)
    if kind == "hangs":
        time.sleep(3600)
    if kind == "garbage":
        print("garbage ~ 0x7f")
    sys.exit(0)


# ---- the boards, as board.sh answers ----
def initial():
    now = time.time()
    board = {"boot_id": "", "boot_at": now - 1000, "staged": [], "server": None, "stack_env": None}
    return {
        # input 1 found at another format: FORMAT sets FMT, and only its undo puts this one back
        "bridge": dict(board, boot_id="6d1e2c3a-0000-4000-8000-0123456789ab", args=BRIDGE_ARGS, load_until=0,
                       bursts={}, inputs=[{"fmt": FOUND_FMT if i == 1 else FMT, "tk": ZERO, "tu": 0}
                                          for i in range(4)]),
        "partner": dict(board, boot_id="7e2f3d4b-0000-4000-8000-0123456789ab", args=PARTNER_ARGS, mediad=True),
    }


def unit_alive(suffix):
    return any(alive(n) for n in units() if n.endswith(suffix))


def server_up(b):
    """The iperf3 server: up, or with -1 up until its one client (the host's usb0 client) has gone."""
    s = b["server"]
    return bool(s) and (not s["one_off"] or time.time() - s["at"] < 3 or unit_alive("-iperf-ncm"))


def bursting(b, name, now):
    x = b["bursts"].get(name)
    if not x:
        return "none"
    if x.get("killed"):
        return "none"
    return "ended" if now >= x["at"] + x["n"] + 0.3 else "running"


def processes(b, who):
    now = time.time()
    n = 7 if who == "bridge" and b["load_until"] > now else 0
    n += server_up(b)
    if who == "bridge":
        n += sum(bursting(b, k, now) == "running" for k in b["bursts"])
    return n


def state_lines(who, b):
    lines = [f"build fake-{who}", f"boot {b['boot_id']}", f"id 02:00:00:00:00:0{2 if who == 'bridge' else 3}",
             "req_number 4 submit_cpu 0", "milan-ctrld: /usr/sbin/milan-ctrld -i eth0 ",
             f"milan-mediad: /usr/sbin/milan-mediad {b['args']} " if b.get("mediad", True) else "milan-mediad: none",
             "flexptpd: /usr/sbin/flexptpd -i eth0 ", "loops-refused no",
             f"iperf3 {'running' if server_up(b) else 'none'}", f"run_processes {processes(b, who)}",
             "local.env 0f0f", f"staged {''.join(p + ' ' for p in b['staged'])}none"]
    if b["stack_env"]:
        lines.append(f"avb.env {b['stack_env']}")      # what a real stack shows in its threads and daemons
    return lines


def sim_on(st):
    p = st["partner"]
    return p.get("mediad") and p["args"].split()[-2:] == ["-S", "0"]


def board(who, args, stdin):
    """board.sh ARGS on WHO: (status, output)."""
    now, op, a = time.time(), args[0], args[1:]
    if op in ("sample", "uptimes"):
        return serve(who, op)
    with boards() as st:
        b = st[who]
        up = now - b["boot_at"]
        if op == "state":
            return 0, "\n".join(state_lines(who, b)) + "\n"
        if op == "uptime":
            return 0, f"{up:.2f}\n"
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
            locked = int(i["tk"] == PARTNER_EID and bool(sim_on(st)) and not once("unlocked"))
            return 0, f"listener{a[0]}_locked={locked}\nlistener{a[0]}_frames_rx=1000\n"
        if op == "start-load":
            b["load_until"] = now + int(a[1])
            return 0, ""
        if op == "load-check":
            workers = 7 if b["load_until"] > now else 0
            return 0, f"load {workers}/7 iperf3 {int(server_up(b))}/1\n"
        if op == "iperf3-server":
            b["server"] = {"at": now, "one_off": a[1:] == ["-1"]}
            return 0, "iperf3 -s running\n"
        if op == "iperf3-rate":
            fresh = server_up(b) and unit_alive("-iperf-relay")
            return 0, "1 5.00 Mbits/sec\n" if fresh else "99 \n"
        if op == "burst":
            b["bursts"][a[1]] = {"at": now, "n": int(a[3]), "us": round(float(a[2]) * 1000)}
            return 0, ""
        if op == "burst-state":
            return 0, bursting(b, a[1], now) + "\n"
        if op == "burst-result":
            x = b["bursts"].get(a[1])
            done = x and bursting(b, a[1], now) == "ended"
            return 0, f"{x['n'] - (fault_kind() == 'short')} {x['us']}\n" if done else ""
        if op == "stop":
            n = processes(b, who)
            b["load_until"], b["server"] = 0, None
            for x in b.get("bursts", {}).values():
                if now < x["at"] + x["n"] + 0.3:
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


def serve(who, op):
    """The long-running parts: sample prints a line in each second of uptime, uptimes one per line read."""
    st = peek()[who]
    if op == "uptimes":
        for _ in sys.stdin:
            print(f"{time.time() - st['boot_at']:.2f} {st['boot_id']}", flush=True)
        return 0, ""
    while True:
        up = time.time() - st["boot_at"]
        print(f"{up:.2f} {st['boot_id']} " + " ".join(f"{c}=0" for c in COUNTERS), flush=True)
        time.sleep(math.floor(up) + 1.5 - (time.time() - st["boot_at"]))


def ssh(argv):
    a = [x for x in argv if x not in ("-T", "-n")]
    host, cmd = a[0], a[1:]
    who = {"bridge": "bridge", "partner": "partner"}.get(host)
    data = b""
    if cmd[:3] == ["sh", "-s", "--"] and who and cmd[3:4] and cmd[3] in BOARD_OPS:
        sys.stdin.buffer.read()
        args = cmd[3:]
    elif cmd[:1] == ["sh"] and len(cmd) >= 3 and cmd[1].endswith("/board.sh") and who and cmd[2] in BOARD_OPS:
        args = cmd[2:]
    elif len(cmd) == 1 and who == "bridge" and cmd[0].startswith("cat > "):
        w = cmd[0].split()
        if not (len(w) == 10 and w[2] == w[6] == w[9] and w[3:6] == ["&&", "chmod", "755"]):
            unknown(argv)
        data = sys.stdin.buffer.read()
        out = f"{hashlib.sha256(data).hexdigest()}  {w[2]}\n"
        log("ssh", argv, out, host=host, op=["put", w[2]])
        print(out, end="")
        return 0
    elif cmd == ["cat", "/proc/loadavg"] and who:
        log("ssh", argv, host=host, op=["loadavg"])
        print("0.10 0.10 0.10 1/100 1")
        return 0
    else:
        unknown(argv)
    if args[0] in ("sample", "uptimes"):
        log("ssh", argv, host=host, op=args)
        return board(who, args, None)[0]
    r = board(who, args, data)
    if r is None:
        unknown(argv)
    log("ssh", argv, r[1], host=host, op=args)
    print(r[1], end="")
    return r[0]


# ---- aecp-ctl.py on the bridge's inputs ----
def aecp(argv):
    a = argv[2:] if argv[:1] == ["--controller"] else argv
    op, x = a[2], a[3:]
    with boards() as st:
        ins = st["bridge"]["inputs"]
        if op == "getfmt" and x[0] == BRIDGE_EID and x[1] == "in":
            r = {"st": 0, "fmt": ins[int(x[2])]["fmt"]}
        elif op == "setfmt" and x[0] == BRIDGE_EID and x[1] == "in":
            ins[int(x[2])]["fmt"] = x[3]
            r = {"st": 0, "set": x[3], "rsp": x[3], "readback": x[3], "ok": True}
        elif op == "rx" and x[0] == BRIDGE_EID:
            i = ins[int(x[1])]
            r = {"st": 0, "tries": 1, "tk": i["tk"], "tu": i["tu"], "sid": ZERO, "fl": 0}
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
    return 0


# ---- the host's units, as systemd --user runs them ----
def units():
    os.makedirs(path("units"), exist_ok=True)
    return [f[:-4] for f in os.listdir(path("units")) if f.endswith(".pid")]


def alive(name):
    try:
        pid = int(open(path("units", name + ".pid")).read())
        stat = open(f"/proc/{pid}/stat").read()
    except (OSError, ValueError):
        return False
    return stat.rsplit(")", 1)[1].split()[0] not in ("Z", "X")


def systemd_run(argv):
    a, name, env = list(argv), None, {k: v for k, v in os.environ.items() if k != "USB_AB_STATE"}
    while a and a[0].startswith("-"):
        o = a.pop(0)
        if o == "--unit":
            name = a.pop(0)
        elif o in ("-p", "-E"):
            v = a.pop(0)
            if o == "-E":
                env.update([v.split("=", 1)])
    if not name or not a or alive(name):
        unknown(argv)
    env["USB_AB_STATE"] = "unit"
    with open(path("units", name + ".log"), "w") as out:
        p = subprocess.Popen(a, stdin=subprocess.DEVNULL, stdout=out, stderr=out, env=env, start_new_session=True)
    with open(path("units", name + ".pid"), "w") as f:
        f.write(f"{p.pid}\n")
    log("systemd-run", argv, unit=name)
    return 0


def systemctl(argv):
    a = [x for x in argv if x not in ("--user", "-q")]
    if a[:1] == ["is-active"] and len(a) == 2:
        up = alive(a[1])
        log("systemctl", argv, "active" if up else "inactive")
        print("active" if up else "inactive")
        return 0 if up else 3
    if a[:1] == ["stop"]:
        for name in a[1:]:
            stop_unit(name.removesuffix(".service"))
        log("systemctl", argv)
        return 0
    if a[:3] == ["kill", "-s", "TERM"] and len(a) == 4:
        if alive(a[3]):
            os.killpg(int(open(path("units", a[3] + ".pid")).read()), signal.SIGTERM)
        log("systemctl", argv)
        return 0
    if a[:1] == ["list-units"] and a[-1].endswith("*"):
        prefix = a[-1][:-1]
        out = "".join(f"{n}.service loaded active running\n" for n in units() if n.startswith(prefix) and alive(n))
        log("systemctl", argv, out)
        print(out, end="")
        return 0
    unknown(argv)


def stop_unit(name):
    if not os.path.exists(path("units", name + ".pid")):
        return
    pid = int(open(path("units", name + ".pid")).read())
    for sig, wait in ((signal.SIGTERM, 2), (signal.SIGKILL, 1)):
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            break
        until = time.time() + wait
        while alive(name) and time.time() < until:
            time.sleep(0.05)
        if not alive(name):
            break


# ---- ALSA and iperf3: aplay's opens and closes in W/aplay.log ----
def aplay(argv):
    log("aplay", argv)
    secs = float(argv[argv.index("-d") + 1]) if "-d" in argv else None
    me = f"{os.getpid()}"

    def note(what):
        with open(path("aplay.log"), "a") as f:
            f.write(f"{what} {me} {time.time():.6f}\n")

    def closed(*_):
        note("close")
        sys.exit(0)

    signal.signal(signal.SIGTERM, closed)
    time.sleep(0.05)                           # opening the card
    note("open")
    if secs is None:
        while True:
            time.sleep(60)
    time.sleep(secs)
    note("close")
    time.sleep(0.1)                            # draining the buffer
    return 0


def played(t0, t1):
    """The share of [t0, t1) inside aplay's opens."""
    spans, opened = [], {}
    try:
        for line in open(path("aplay.log")):
            what, pid, t = line.split()
            if what == "open":
                opened[pid] = float(t)
            elif pid in opened:
                spans.append((opened.pop(pid), float(t)))
    except OSError:
        pass
    spans += [(a, time.time()) for a in opened.values()]
    return sum(max(0.0, min(b, t1) - max(a, t0)) for a, b in spans) / (t1 - t0)


# ---- usbiso-ramp: a clean capture of what the boards and aplay do ----
def usbiso_ramp(argv):
    t0, out = int(argv[argv.index("--t0") + 1]), argv[argv.index("--out") + 1]
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(time.time()))
    with open(os.path.join(out, "events.jsonl"), "a") as f:
        f.write(json.dumps({"ev": "ramp_start", "t": time.time()}, separators=(",", ":")) + "\n")
    open(os.path.join(out, "slips.jsonl"), "w").close()   # a clean capture slips nowhere
    sec = open(os.path.join(out, "sec.jsonl"), "w", buffering=1)
    sec.write(json.dumps({"rec": "header", "schema": 1, "t0": t0}, separators=(",", ":")) + "\n")
    keys = ("urbs", "urb_err", "urb_lost", "pkts", "pkt_ok", "pkt_empty", "pkt_err", "pkt_odd", "pkt_unread", "frames")
    total = {"in": dict.fromkeys(keys + ("checked", "silent", "offramp", "unread", "slips"), 0),
             "out": dict.fromkeys(keys, 0)}
    t = t0 + 1
    while True:
        while time.time() < t + 0.3 and not stop:
            time.sleep(0.05)
        if stop and t > math.floor(stop[0]):
            break
        st = peek()
        ramp = sim_on(st) and st["bridge"]["inputs"][1]["tk"] == PARTNER_EID
        k = 8 * round(1000 * played(t - 1, t))
        d_in = dict.fromkeys(total["in"], 0)
        d_in.update(urbs=1000, pkts=8000, pkt_ok=8000, frames=48000, checked=48000 if ramp else 0,
                    silent=0 if ramp else 48000)
        d_out = dict.fromkeys(keys, 0)
        d_out.update(urbs=k // 8, pkts=k, pkt_ok=k, frames=6 * k)
        rec = {"rec": "sec", "t": t, "in": d_in, "out": d_out, "other_ep_err": 0, "usbmon_dropped": 0,
               "usbmon_stats": "read"}
        sec.write(json.dumps(rec, separators=(",", ":")) + "\n")
        for d, x in (("in", d_in), ("out", d_out)):
            for key in x:
                total[d][key] += x[key]
        t += 1
    sec.write(json.dumps({"rec": "footer", "end": t - 1, "seconds": t - 1 - t0, **total, "other_ep_err": 0,
                          "usbmon_dropped": 0, "rc": 0}, separators=(",", ":")) + "\n")
    return 0


def passthrough(argv, skip):
    """sudo -n, chrt -f PRIO, taskset -c CPUS: the rest run as is."""
    a = list(argv)
    while a and a[0] in skip:
        a = a[1 + skip[a[0]]:]
    os.execvp(a[0], a)


def lock_check(argv):
    ok = not os.path.exists(path("unreserved"))
    out = f"reserved {BRIDGE_EID} {PARTNER_EID}\n" if ok else "not reserved\n"
    log("lock-check", argv, out)
    print(out, end="")
    return 0 if ok else 1


def tool(name, argv):
    kind = fault(name, argv)
    if kind:
        faulted(kind)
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
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        while True:
            time.sleep(60)
    if name == "ip":
        log(name, argv)
        print("inet6 fe80::1/64 scope link")
        return 0
    if name == "lock-check":
        return lock_check(argv)
    unknown(argv)


# ---- setup and the world ----
def setup(w, harness):
    os.makedirs(w)
    for d in ("h/build", "bin", "units", "sys/bus/usb/devices/3-1/3-1:1.0", "sys/class/sound/card9", "dev",
              "out"):
        os.makedirs(os.path.join(w, d))
    me = os.path.abspath(__file__)
    shutil.copy(me, os.path.join(w, "fake.py"))
    for f in ("run-ab.py", "board.sh", "grade.py"):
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
CMD_SECS=5
STACK_SECS=10
SETTLE_SECS=0
SIM_SECS=0
BIND_SECS=0
LEAD_SECS=6
""")
    with open(os.path.join(w, "boards.json"), "w") as f:
        json.dump(initial(), f, indent=1)
    open(os.path.join(w, "calls.log"), "w").close()


def world():
    """What a test compares: each board as board.sh's state shows it, plus what the fakes know beyond it."""
    st, now = peek(), time.time()
    got = {who: {"state": [x for x in state_lines(who, st[who]) if not x.startswith("boot ")],
                 "processes": processes(st[who], who)} for who in ("bridge", "partner")}
    got["inputs"] = st["bridge"]["inputs"]
    got["units"] = sorted(n for n in units() if alive(n))
    got["aplay open"] = round(played(now - 0.5, now), 3) > 0
    return got


def main():
    global W
    name = os.path.basename(sys.argv[0])
    if name == "fake.py":
        if sys.argv[1:2] == ["setup"] and len(sys.argv) == 4:
            setup(os.path.abspath(sys.argv[2]), os.path.abspath(sys.argv[3]))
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
