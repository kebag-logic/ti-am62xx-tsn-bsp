#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""The fake bridge and partner of test/restore.sh, and its fake aecp-ctl.py.

    fake-board.py init BOARDS            both boards as found, in BOARDS/state.json
    fake-board.py board HOST SUB ARGS    board.sh's SUB on HOST (bridge or partner)
    aecp-ctl.py [--controller ID] IF OUT OP ARGS   (this file under that name) aecp-ctl.py's OP on the bridge

Files in BOARDS switch faults on while a run goes: never-lock, unbind-fails,
term-in-bind (SIGTERM to the PID in ../runner.pid during the bind) and
stack-sleep (seconds the stack restart takes).
"""
import fcntl
import json
import os
import signal
import sys
import time
from contextlib import contextmanager

ZERO = "0000000000000000"
PARTNER_EID = "020000fffe000003"
INITIAL_FMT = "0205022002006000"


@contextmanager
def locked(boards):
    os.makedirs(boards, exist_ok=True)
    with open(os.path.join(boards, "lock"), "a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def load_state(boards):
    with open(os.path.join(boards, "state.json"), encoding="utf-8") as f:
        return json.load(f)


def save_state(boards, state):
    with open(os.path.join(boards, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f)
        f.write("\n")


def commit(boards, state, host, what):
    save_state(boards, state)
    with open(os.path.join(boards, "changes.log"), "a", encoding="utf-8") as f:
        f.write(f"{host} {what}\n")


def read_state(boards):
    with locked(boards):
        return load_state(boards)


def initial_state():
    now = time.time()
    return {
        "bridge": {
            "mode": "normal",
            "mediad_args": "-i eth0 -x 3,2 -Z -D hw:CARD=MilanUSB,DEV=0",
            "mediad_running": True,
            "staged": [],
            "load": False,
            "iperf": False,
            "bursts": {},
            "t0": now,
            "fmt": [INITIAL_FMT] * 4,
            "rx": [ZERO] * 4,
        },
        "partner": {
            "mode": "normal",
            "mediad_args": "-i eth0 -x 3,2",
            "mediad_running": True,
            "staged": [],
            "load": False,
            "iperf": False,
            "bursts": {},
            "t0": now,
        },
    }


def init_state(boards):
    with locked(boards):
        state = initial_state()
        save_state(boards, state)
        with open(os.path.join(boards, "changes.log"), "a", encoding="utf-8") as f:
            f.write("bridge init\npartner init\n")


def fault(boards, name):
    return os.path.exists(os.path.join(boards, name))


def term_runner(boards):
    try:
        runner = os.path.join(os.path.dirname(os.path.abspath(boards)), "runner.pid")
        with open(runner, encoding="utf-8") as f:
            pid = int(f.read().strip())
        os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError):
        pass


def iperf_running(boards, current):
    """An iperf3 server started with -1 (one test, as the bridge's) ends with its client: the host's fake
    iperf3 --bidir."""
    if current["iperf"] != "one":
        return bool(current["iperf"])
    wanted = os.fsencode(os.path.join(os.path.dirname(os.path.abspath(boards)), "bin", "iperf3"))
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv = f.read().split(b"\0")
        except OSError:
            continue
        if wanted in argv and b"--bidir" in argv:
            return True
    return False


def uptime_of(state):
    return time.time() - state["t0"] + 100


def print_state(host, state, boards):
    print("build 4.1.0-fake")
    if fault(boards, "rebooted-" + host):
        print("boot 00000000-0000-0000-0000-0000000fake2")
    else:
        print("boot 00000000-0000-0000-0000-00000000fake")
    print("id 02:00:00:00:00:02" if host == "bridge" else "id 02:00:00:00:00:03")
    print("req_number 8 submit_cpu none")
    print("milan-ctrld: /usr/sbin/milan-ctrld -i eth0")
    if state["mediad_running"]:
        args = state["mediad_args"]
        if state["mode"] == "direct":
            args += " -R srp-none"
        print("milan-mediad: /usr/sbin/milan-mediad " + args)
    else:
        print("milan-mediad: none")
    print("flexptpd: /usr/sbin/flexptpd -i eth0")
    print("thread irq/291-dwc3 SCHED_FIFO 68 cpus 1")
    print("loops-refused no")
    iperf = iperf_running(boards, state)
    print("iperf3 " + ("running" if iperf else "none"))
    print(f"run processes {(7 if state['load'] else 0) + (1 if iperf else 0)}")
    print("local.env " + "1" * 64)
    print("staged " + "".join(d + " " for d in state["staged"]) + "none")


def board_command(boards, host, sub, args):
    if sub == "diag":
        # a sample a second, from 5 s back (the run's login runs 25 s before its control window, the fake
        # sleep a twentieth of that) to 2 s ahead (a window's closing sample at once, not 1 s later)
        state = read_state(boards)[host]
        at = uptime_of(state) - 5
        while True:
            while at <= uptime_of(state) + 2:
                mismatch = 1 if fault(boards, "wire-gap") else 0
                print(
                    f"{at:.2f} listener1_seq_mismatch={mismatch} "
                    "listener1_stream_interrupted=0 listener1_media_unlocked=0 "
                    "playout_underruns=0 playout_placements=0 playout_jumps=0 "
                    "usb_in_missed=0 usb_out_missed=0 load 1 1 1",
                    flush=True,
                )
                at += 1
            time.sleep(0.1)

    if sub == "stack" and fault(boards, "stack-sleep"):
        with open(os.path.join(boards, "stack-sleep"), encoding="utf-8") as f:
            delay = float(f.read().strip())
        time.sleep(delay)

    with locked(boards):
        state = load_state(boards)
        current = state[host]
        if sub == "state":
            print_state(host, current, boards)
        elif sub == "uptime":
            print(f"{uptime_of(current):.2f}")
        elif sub == "stage":
            directory = args[0]
            if directory in current["staged"]:
                return 1
            current["staged"].append(directory)
            commit(boards, state, host, "stage " + directory)
            print(1)
        elif sub == "stack":
            env = args[0] if args else None
            current["mode"] = "direct" if env is not None else "normal"
            commit(boards, state, host, "stack" + (" " + env if env is not None else ""))
            print("restarted")
        elif sub == "media":
            print("/usr/sbin/milan-mediad " + current["mediad_args"])
            print("milan-mediad[1]: rtc-poll: listener loop: ok")
        elif sub == "gptp":
            print("port_state=MASTER")
            print("locked=0")
        elif sub == "listener":
            n = int(args[0])
            locked_now = (
                not fault(boards, "never-lock")
                and state["bridge"]["rx"][n] == PARTNER_EID
            )
            print(f"listener{n}_locked={1 if locked_now else 0}")
            print(f"listener{n}_frames_rx=100")
        elif sub == "start-load":
            current["load"] = True
            commit(boards, state, host, "start-load " + " ".join(args))
        elif sub == "load-check":
            if current["load"]:
                running = 6 if fault(boards, "load-lost") else 7
                print(f"load {running}/7 iperf3 " + ("1/1" if iperf_running(boards, current) else "0/1"))
            else:
                print("load 0/7 iperf3 0/1")
            # The directory argument is intentionally not needed by the fake.
        elif sub == "iperf3-server":
            current["iperf"] = "one" if "-1" in args else True
            commit(boards, state, host, "iperf3-server " + " ".join(args))
            print("iperf3 -s running")
        elif sub == "iperf3-rate":
            print("3 0.20 Mbits/sec" if fault(boards, "iperf-low") else "3 5.00 Mbits/sec")
        elif sub == "burst":
            name = args[1]
            current["bursts"][name] = args[3]
            commit(boards, state, host, "burst " + " ".join(args))
        elif sub == "burst-result":
            name = args[1]
            if name in current["bursts"]:
                if fault(boards, "burst-short"):
                    print(int(current["bursts"][name]) - 1)
                else:
                    print(current["bursts"][name])
        elif sub == "stop":
            if fault(boards, "stop-fails"):
                print("left 7: 101 102 103 104 105 106 107")
                return 1
            current["load"] = False
            current["iperf"] = False
            commit(boards, state, host, "stop " + args[0])
            print("stopped load 1")
            print("left 0")
        elif sub == "unstage":
            directory = args[0]
            if directory in current["staged"]:
                current["staged"].remove(directory)
                commit(boards, state, host, "unstage " + directory)
            print("unstaged")
        elif sub == "mediad-args":
            print(current["mediad_args"])
        elif sub == "mediad-halt":
            current["mediad_running"] = False
            commit(boards, state, host, "mediad-halt")
            print("stopped")
        elif sub == "mediad-start":
            joined = " ".join(args)
            current["mediad_args"] = joined
            current["mediad_running"] = True
            commit(boards, state, host, "mediad-start " + joined)
            print("/usr/sbin/milan-mediad" + (" " + joined if joined else ""))
        else:
            print(f"fake board: unknown {sub}", file=sys.stderr)
            return 2
    return 0


def aecp_command(boards, argv):
    controller = "fake"
    if argv[:1] == ["--controller"]:
        if len(argv) < 2:
            return 2
        controller = argv[1]
        argv = argv[2:]
    if len(argv) < 3:
        return 2
    _ifname, _out, op = argv[:3]
    args = argv[3:]
    response = None
    result = 0
    terminate = False

    with locked(boards):
        state = load_state(boards)
        bridge = state["bridge"]
        if op == "getfmt":
            response = {"st": 0, "fmt": bridge["fmt"][int(args[2])]}
        elif op == "setfmt":
            index = int(args[2])
            value = args[3]
            if fault(boards, "setfmt-rejected"):
                response = {
                    "st": 2,
                    "set": value,
                    "rsp": None,
                    "readback": bridge["fmt"][index],
                    "ok": False,
                }
                result = 1
            else:
                bridge["fmt"][index] = value
                commit(boards, state, "bridge", "setfmt " + " ".join(args))
                response = {
                    "st": 0,
                    "set": value,
                    "rsp": value,
                    "readback": value,
                    "ok": True,
                }
        elif op == "bind":
            te, tu, _le, lu = args
            bridge["rx"][int(lu)] = te
            commit(boards, state, "bridge", "bind " + " ".join(args))
            response = {
                "st": 0,
                "ms": 1.0,
                "tries": 1,
                "tk": te,
                "tu": int(tu),
                "sid": ZERO,
                "fl": 0,
            }
            terminate = fault(boards, "term-in-bind")
        elif op == "unbind":
            if fault(boards, "unbind-fails"):
                response = {"st": None, "tries": 2}
                result = 1
            else:
                _te, _tu, _le, lu = args
                bridge["rx"][int(lu)] = ZERO
                commit(boards, state, "bridge", "unbind " + " ".join(args))
                response = {
                    "st": 0,
                    "ms": 1.0,
                    "tries": 1,
                    "tk": ZERO,
                    "tu": 0,
                    "sid": ZERO,
                    "fl": 0,
                }
        elif op == "rx":
            response = {
                "st": 0,
                "ms": 1.0,
                "tries": 1,
                "tk": bridge["rx"][int(args[1])],
                "tu": 0,
                "sid": ZERO,
                "fl": 0,
            }
        elif op == "cnt":
            response = {"st": 0}
        else:
            print(f"fake board: unknown {op}", file=sys.stderr)
            return 2
        response["op"] = " ".join([op] + args)
        response["ctl"] = controller

    if terminate:
        term_runner(boards)
    print(json.dumps(response), flush=True)
    return result


def default_boards():
    here = os.path.dirname(os.path.abspath(__file__))
    if os.path.basename(__file__) == "aecp-ctl.py":
        return os.path.join(os.path.dirname(here), "boards")
    return os.path.join(here, "boards")


def main():
    argv = sys.argv[1:]
    if os.path.basename(__file__) == "aecp-ctl.py":
        return aecp_command(default_boards(), argv)
    if len(argv) == 2 and argv[0] == "init":
        init_state(os.path.abspath(argv[1]))
        return 0
    if len(argv) >= 3 and argv[0] == "board":
        return board_command(default_boards(), argv[1], argv[2], argv[3:])
    return 2


if __name__ == "__main__":
    sys.exit(main())
