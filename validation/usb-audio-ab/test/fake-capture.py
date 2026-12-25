#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""Fake usbiso-ramp for the shell test harness.

Write compact start/ramp events and one clean evidence record per whole second.
"""
import argparse
import json
import os
import signal
import sys
import time


def fake_aplay():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    work = os.path.dirname(os.path.dirname(script_dir))
    wanted = os.fsencode(os.path.join(work, "bin", "aplay"))
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv = f.read().split(b"\0")
        except OSError:
            continue
        if wanted in argv:
            return True
    return False


def line(value):
    return json.dumps(value, separators=(",", ":")) + "\n"


def second_record(t, dev, out, ev_lines):
    return {
        "t": t,
        "in": {
            "urbs": 1000,
            "pkts": 8000,
            "frames": 48000,
            "p5": 0,
            "p6": 8000,
            "p7": 0,
            "zlp": 0,
            "odd": 0,
            "errpk": 0,
            "urberr": 0,
            "disc": 0,
            "offramp": 0,
            "silent": 0,
            "checked": 48000,
            "maxgap_ms": 1.0,
            "inflight_max": 10,
            "inflight_min": 9,
            "suppressed": 0,
        },
        "other_errpk": 0,
        "usbmon_dropped": 0,
        "usbmon_stats": "read",
        "ev_lines": ev_lines,
        "devs": {str(dev): [6144000, out, 0, 0, 0, 0, 0, 0]},
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", type=int, required=True)
    parser.add_argument("--dev", type=int, required=True)
    parser.add_argument("--ep", default="0x82")
    parser.add_argument("--ramp-bits", type=int, default=3)
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--ring-mb", type=int, default=128)
    parser.add_argument("--evidence-mb", type=int, default=256)
    args = parser.parse_args()

    os.makedirs(args.out, exist_ok=True)
    events_path = os.path.join(args.out, "events.jsonl")
    seconds_path = os.path.join(args.out, "sec.jsonl")
    start = time.time()
    stopping = False

    def request_stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    with open(events_path, "w", encoding="utf-8") as events:
        events.write(
            line(
                {
                    "ev": "start",
                    "t": start,
                    "src": "live",
                    "bus": args.live,
                    "dev": args.dev,
                    "ep": "0x82",
                    "channels": 32,
                    "ssize": 4,
                    "ch_first": 8,
                    "ch_n": 8,
                }
            )
            + line(
                {"ev": "ramp_start", "t": start, "k": 1000, "urb": 0, "pkt": 0, "frame": 0}
            )
        )
        events.flush()

    with open(seconds_path, "a", encoding="utf-8") as seconds:
        deadline = start + args.seconds
        next_second = int(start) + 1
        while not stopping and time.time() < deadline:
            time.sleep(min(0.1, max(0, deadline - time.time())))
            if stopping:
                break
            now = time.time()
            while next_second <= int(now) + 2:
                with open(events_path, encoding="utf-8") as current:
                    ev_lines = sum(1 for _ in current)
                out = 122880000 if fake_aplay() else 0
                seconds.write(line(second_record(next_second, args.dev, out, ev_lines)))
                seconds.flush()
                next_second += 1

    with open(events_path, "a", encoding="utf-8") as events:
        events.write(line({"ev": "end", "t": time.time(), "rc": 0}))
        events.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
