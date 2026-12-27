#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# Requires run-netns-identify.sh's network namespace and CPU 0 available.
# Inputs: CTRLD SHIM ENTITY NEW_DIRECTORY. Outputs: daemon log and LED/FIFO fixtures.

"""The USER button's long press against a running milan-ctrld (IDENTIFY.md, "The button").

usage: identify_long_press.py <milan-ctrld> <identify_evdev.so> <entity.conf> <directory>

The key events and the LEDs are identify_integration.py's: a FIFO and directories of regular files. The command that
the button runs is the board's avb-tracing itself, with its file and the services it restarts replaced. Checked:
LED4 through a long press, the file, one restart of each service, nothing from a press let go early, Identify
untouched by a long press, a failed restart, and LED4's own settings back at the end."""
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import time

sys.dont_write_bytecode = True
here = Path(__file__).resolve().parent
wait_exit = runpy.run_path(str(here / "process_exit.py"))["wait_exit"]
switch = here.parent.parent / "br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-tracing"
ctrld, shim, entity, out = map(Path, sys.argv[1:])
out.mkdir()
fifo = out / "events"
os.mkfifo(fifo)
fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)

LED_FILES = {"trigger": "[none] timer heartbeat", "brightness": "0", "delay_on": "0", "delay_off": "0"}
HELD, TO_ON, TO_OFF, ON, OWN = "lit", "100/100", "500/500", "50/2950", "own settings"


def make_led(name):
    led = out / name
    led.mkdir()
    for key, value in LED_FILES.items():
        (led / key).write_text(value)
    return led


def shown(led):
    """What the LED shows: a steady light, a blink's on/off times, or its own settings."""
    if (led / "trigger").read_text() == "timer":
        return (led / "delay_on").read_text() + "/" + (led / "delay_off").read_text()
    return HELD if (led / "brightness").read_text() == "1" else OWN


def executable(path, text):
    path.write_text("#!/bin/sh\n" + text)
    path.chmod(0o755)
    return path


def wait(pred, what, seconds=3.0):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if pred():
            return
        time.sleep(.02)
    raise AssertionError("FAIL: " + what)


def daemon_log():
    return (out / "daemon.log").read_text()


def key(value):
    stamp = time.monotonic_ns()
    os.write(fd, struct.pack("@llHHi", stamp // 1_000_000_000, (stamp // 1000) % 1_000_000, 1, 148, value))


identify_led, led = make_led("led3"), make_led("led4")
state, calls = out / "tracing.env", out / "calls"
calls.write_text("")
fail = out / "fail"
service = executable(out / "S95avb", f'echo "media $1" >> "{calls}"\nsleep 0.5\n[ ! -e "{fail}" ]\n')
exporter = executable(out / "S98telemetry", f'echo "exporter $1" >> "{calls}"\n')
diag = executable(out / "avb-diag", "exit 1\n")
# the board runs avb-tracing with a clean environment; the wrapper gives it the replacements
command = executable(out / "command", f'''AVB_TRACING_FILE="{state}" AVB_DIAG_BIN="{diag}" AVB_SERVICE="{service}" \\
AVB_TELEMETRY_SERVICE="{exporter}" exec sh "{switch}" "$@"
''')
RESTARTED = "media restart-media\nexporter restart\n"

shm = "/identify-long-" + str(os.getpid())
(out / "shm-path").write_text("/dev/shm" + shm + "\n")
log = (out / "daemon.log").open("w")
# without diagnostics: with them the tracing cannot be switched
env = dict(os.environ, LD_PRELOAD=str(shim), IDENTIFY_TEST_FIFO=str(fifo), AVB_DIAGNOSTICS="0",
           AVB_TRACING_FILE=str(state), AVB_TRACING_BIN=str(command), AVB_TRACING_LED=str(led))
proc = subprocess.Popen([str(ctrld), "-i", "veth0", "-e", str(entity), "-g", "none", "-N", "none", "-d", shm, "-n",
                         "-B", str(fifo), "-I", str(identify_led)], env=env, stdout=log, stderr=log)


def long_press(pattern, after):
    key(1)
    wait(lambda: shown(led) == HELD, "LED4 is not lit while the button is held", 1)
    time.sleep(4.6)
    assert shown(led) == HELD, "FAIL: LED4 changes before 5 s"
    wait(lambda: shown(led) == pattern, f"LED4 does not show {pattern} at 5 s", 1)
    assert calls.read_text() == "", "FAIL: something was switched before the button was let go"
    key(0)
    wait(lambda: calls.read_text() == RESTARTED, "the services were not each restarted once", 5)
    wait(lambda: shown(led) == after, f"LED4 does not show {after} afterwards")
    calls.write_text("")


try:
    wait(lambda: any(p.read_text().strip() == "milan-identify"
                     for p in Path(f"/proc/{proc.pid}/task").glob("*/comm")), "no worker")
    time.sleep(.3)
    assert shown(led) == OWN
    long_press(TO_ON, ON)
    assert state.read_text() == "AVB_MEDIA_TELEMETRY=1\n"
    wait(lambda: "button: audio tracing on\n" in daemon_log(), "the switch to on is not logged")
    print("PASS: a long press switches the audio tracing on: LED4 lit, then its pattern, then the quiet sign", flush=True)
    key(1)
    wait(lambda: shown(led) == HELD, "LED4 is not lit while the button is held", 1)
    time.sleep(2)
    key(0)
    wait(lambda: shown(led) == ON, "LED4 does not go back after a press let go early", 1)
    assert calls.read_text() == "" and state.read_text() == "AVB_MEDIA_TELEMETRY=1\n"
    print("PASS: let go after 2 s: nothing, and LED4 as before", flush=True)
    long_press(TO_OFF, OWN)
    assert state.read_text() == "AVB_MEDIA_TELEMETRY=0\n"
    wait(lambda: "button: audio tracing off\n" in daemon_log(), "the switch to off is not logged")
    assert shown(identify_led) == OWN and (identify_led / "trigger").read_text() == LED_FILES["trigger"], \
        "FAIL: a long press started Identify"
    print("PASS: the next long press switches it off; none of them started Identify", flush=True)
    # as sysfs shows it, with the trigger in use in brackets: these files keep only what was written
    (led / "trigger").write_text(LED_FILES["trigger"])
    # the restart fails: the switch stays set, for the next start, and LED4 shows what the file says
    fail.write_text("")
    key(1)
    wait(lambda: shown(led) == TO_ON, "LED4 does not show the pattern for on", 6)
    key(0)
    wait(lambda: shown(led) == ON, "LED4 does not follow the file after a failed restart", 5)
    wait(lambda: f"button: {command} on failed;" in daemon_log(), "a failed restart is not logged")
    print("PASS: a failed restart is logged, and LED4 shows the file's state", flush=True)
    proc.terminate()
    assert wait_exit(proc, 5) == 0
    assert (led / "trigger").read_text() == "none" and shown(led) == OWN
    print("PASS: LED4 has its own settings back after SIGTERM", flush=True)
finally:
    if proc.poll() is None:
        proc.terminate()
        wait_exit(proc, 5)
    os.close(fd)
    log.close()
