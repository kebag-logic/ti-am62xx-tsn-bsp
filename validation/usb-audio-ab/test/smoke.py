#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""smoke.py WORK_DIR clean|dropout: run-ab.py with real processes and the real clock; exit 0: CLEAN, or stopped at the
dropout; both boards saved, no process left.

Real: run-ab.py, host-load.sh, board.sh on both boards, usbiso-ramp and grade.py. The reader reads a synthetic capture,
moved to the present and paced; the rest are stand-ins on PATH. board.sh's stop ends all that names usb-audio-ab, so it
sees a /proc of this test's own processes only: those with SMOKE_BOARD in their environment.
"""
import json
import multiprocessing
import os
import pathlib
import struct
import subprocess
import sys
import time

sys.path[:0] = [str(d) for d in pathlib.Path(__file__).resolve().parents[:2]]
import desk  # noqa: E402
import fixture  # noqa: E402

PLAN = fixture.plan("held", fixture.phase("control", 6, load="none"), fixture.phase("full", 7))
BOARDS = {"bridge": 2, "partner": 3}
STAND_INS = {
    "ssh": """b=$W/$2; [ "$1" = -n ] && b=$W/$3
export SMOKE_BOARD=$b D=$b/usb-audio-ab PROC=$b/proc DATA=$b CGROUP=$b OSREL=$b/os-release LOG=$b/log SYS=$b/sys
ln -sfn /proc/$$ $b/proc/$$
case "$*" in *loadavg) exec cat /proc/loadavg ;; *"sh -s"*) shift 5; exec sh -s -- "$@" ;; esac
shift 4; exec sh $b/usb-audio-ab/board.sh "$@" """,
    "systemd-run": """out=/dev/null
while :; do case $1 in --unit) u=$2; shift 2 ;; -E) export "$2"; shift 2 ;; --*|-q) shift ;;
    -p) case $2 in StandardOutput=file:*) out=${2#*file:} ;; esac; shift 2 ;; *) break ;; esac; done
setsid "$@" < /dev/null > "$out" 2>> $W/units.log & echo $! > $W/units/$u""",
    "systemctl": """shift; do=$1; shift; pid() { cat $W/units/$1; }
case $do in kill) kill -TERM $(pid $3) ;; stop) kill -TERM -$(pid $1) ;;
is-active) for u; do kill -0 $(pid $u) 2> /dev/null && echo active || echo inactive; done ;; esac""",
    "sudo": f"""case "$*" in *chrt*) shift 4; exec "$@" ;; *" rx "*) echo '{desk.ANSWERS["rx"]}' ;;
*" getfmt "*) echo '{desk.ANSWERS["getfmt"]}' ;; esac""",
    "iperf3": """for a; do case $a in -s) s=1 ;; -u) u=1 ;; */iperf3.pid) p=$a ;; *.log|*.txt) l=$a ;; esac; done
[ -z "${s:-}" ] || { setsid bash -c 'exec -a usb-audio-ab sleep 60' > /dev/null 2>&1 & echo $! > $p; exit; }
say() { echo "$(date +%s)[  6]$1   0.00-1.00   sec  2.75 MBytes  $2 Mbits/sec   59   23.7 KBytes" >> $l; }
while sleep 1; do if [ -n "${u:-}" ]; then say "" 5.00; else say '[TX-C]' 23.1; say '[RX-C]' 12.1; fi; done""",
    "milan-dp": "[ $# = 0 ] && cat $W/counts || echo locked=1",
    "pidof": "case $1 in milan-mediad) echo 7000001 ;; iperf3) [ ${D%/*} = $W/partner ] ;; *) false ;; esac",
    "lock": f"echo {desk.BRIDGE} {desk.PARTNER}",
    **dict.fromkeys(("aplay", "arecord", "stress-ng"), "exec sleep 60"), "tc": "", "ethtool": "", "logger": ""}
READER = """#!/bin/bash
[ "$1" = --live ] || exec {w}/reader "$@"
while [ $# -gt 0 ]; do case $1 in --t0) t0=$2 ;; --out) out=$2 ;; esac; shift; done
for ((t = t0; t < t0 + 16; t++)); do echo "$t 0"; done > {w}/drops
trap : TERM
{w}/reader --pcap <(exec {python} -I {me} {w} {how} $((t0 - {t0}))) --pcap-drops {w}/drops --dev 14 --ramp-bits 3 \\
    --t0 $t0 --end $((t0 + 13)) --out $out &
while kill -0 $! 2> /dev/null; do wait $!; done
"""


def pace(w, how, shift):
    """The capture's events, SHIFT s later, each when it is due; for a dropout, 20 ms of silent IN frames."""
    head, recs = fixture.records(w / "cap/usb.pcap")
    sys.stdout.buffer.write(head)
    for hdr, b in recs:
        sec, usec, *n = struct.unpack("<IIII", hdr)
        if (left := sec + shift + usec / 1e6 - time.time()) > 0:
            sys.stdout.buffer.flush()
            time.sleep(left)
        b = bytearray(b)
        struct.pack_into("<q", b, 16, sec + shift)
        if how == "dropout" and sec == desk.T0 + 5 and 500000 <= usec < 520000 and b[8] == ord("C") and b[10] == 0x82:
            b[192:] = bytes(len(b) - 192)
        sys.stdout.buffer.write(struct.pack("<IIII", sec + shift, usec, *n) + b)
    sys.stdout.buffer.flush()


def view(w):
    """Each board's /proc: a link for each process that has the board in its environment."""
    while True:
        for p in pathlib.Path("/proc").glob("[0-9]*"):
            for b in BOARDS:
                try:
                    if f"SMOKE_BOARD={w / b}".encode() in (p / "environ").read_bytes().split(b"\0"):
                        (w / b / "proc" / p.name).symlink_to(p)
                except OSError:                           # it ended, is not ours, or has its link
                    continue
        time.sleep(0.1)


def main():
    if len(sys.argv) == 4:                                # called by READER
        return pace(pathlib.Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]))
    w, how = desk.tool(sys.argv[1]), sys.argv[2]
    os.rename(w / "tool/build/usbiso-ramp", w / "reader")
    fixture.capture(w / "cap", PLAN, ["--pre=6000"], truncate=False)
    script = READER.format(w=w, how=how, python=sys.executable, me=__file__, t0=desk.T0)
    files = {f"bin/{f}": f"#!/bin/bash\n{text}\n" for f, text in STAND_INS.items()} | {
        "tool/build/usbiso-ramp": script, "plan.json": json.dumps(PLAN),
        "counts": "".join(f"{c}=0\n" for c in (*fixture.COUNTERS, *desk.SENT)) + "listener1_locked=1\n"}
    for b, n in BOARDS.items():
        files |= {f"{b}/{f}": text for f, text in {
            "os-release": "BUILD_ID=smoke\n", "log": "a line\n", "bulk/cgroup.procs": "",
            "proc/sys/kernel/random/boot_id": fixture.BOOT, "proc/7000001/cmdline": "milan-mediad\0-S\0" + "0\0",
            "proc/net/tcp": " 0: 00000000:1451 00000000:0000 0A \n", "usb-audio-ab/iperf3.log": desk.ARRIVED,
            "sys/class/net/eth0/address": f"02:00:00:00:00:0{n}\n",
            "usb-audio-ab/board.sh": (desk.H / "board.sh").read_text()}.items()}
        (w / b / "proc").mkdir(parents=True)
        (w / b / "proc/uptime").symlink_to("/proc/uptime")
    for f, text in files.items():
        (w / f).parent.mkdir(parents=True, exist_ok=True)
        (w / f).write_text(text)
        (w / f).chmod(0o755)
    (w / "units").mkdir()
    os.environ["W"] = str(w)
    multiprocessing.get_context("fork").Process(target=view, args=(w,), daemon=True).start()
    p = subprocess.run([sys.executable, "-I", w / "tool/run-ab.py", w / "bench.env", "run", w / "plan.json"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    pids = [f.read_text().strip() for f in w.glob("units/*")] + [
        x.name for x in w.glob("*/proc/[0-9]*") if x.is_symlink()]
    left = [pid for pid in pids if os.path.exists(f"/proc/{pid}")]
    ok = (p.returncode, (w / "out/run/stop.txt").exists()) == {"clean": (0, False), "dropout": (4, True)}[how] and (
        not left) and all("saved whole" in (w / f"out/run/save-{b}.txt").read_text() for b in BOARDS)
    print(f"smoke {how}: " + ("as stated" if ok else f"FAILED: exit {p.returncode}, left {left}\n{p.stdout}"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
