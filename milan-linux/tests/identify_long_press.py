#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# Requires run-netns-identify.sh's network namespace and CPU 0 available.
# Inputs: CTRLD SHIM ENTITY NEW_DIRECTORY. Outputs: daemon log and LED/FIFO fixtures.

"""The USER button's long press against a running milan-ctrld (IDENTIFY.md, "The button").

usage: identify_long_press.py <milan-ctrld> <identify_evdev.so> <entity.conf> <directory>

The key events and the LEDs are identify_integration.py's: a FIFO and directories of regular files. The command that
the button runs is the board's avb-tracing itself, with its file and the services it restarts replaced. Checked:
LED4 through a long press, the file, one restart of each service and none before the button is let go, nothing from a
press let go early or cut off by the loss of the key's device, Identify alone from a tap and untouched by a long press,
a failed restart, and LED4's own settings back at the end and after a kill."""
import os
from pathlib import Path
import runpy
import shutil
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
HELD, TO_ON, TO_OFF, ON, DOWN, OWN = "lit", "100/100", "500/500", "50/2950", "1500/1500", "own settings"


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


# A busy host is no fault: a wait ends as soon as it has what it waits for. Under the 30 s that make a press stuck.
BUSY_S = 20


def wait(pred, what, seconds=BUSY_S):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if pred():
            return
        time.sleep(.02)
    raise AssertionError("FAIL: " + what)


def daemon_log():
    return (out / "daemon.log").read_text()


def as_sysfs(led):
    """The trigger with the one in use in brackets, as sysfs shows it: these files keep only what was written."""
    (led / "trigger").write_text(LED_FILES["trigger"])


def tap():
    # LED4 is lit meanwhile, and put back
    as_sysfs(led)
    pressed = key(1)
    wait(lambda: shown(led) == HELD, "LED4 is not lit while the button is held")
    let_go(pressed, .2)
    wait(lambda: shown(led) == OWN, "LED4 is still lit after a tap")
    as_sysfs(led)


def key(value, stamp=None):
    """The key's record, with the kernel's stamp in ns: now, or the one given. Returns the stamp."""
    stamp = stamp or time.monotonic_ns()
    os.write(fd, struct.pack("@llHHi", stamp // 1_000_000_000, (stamp // 1000) % 1_000_000, 1, 148, value))
    return stamp


def let_go(pressed, seconds):
    """The key let go `seconds` after the press by its stamps, however late this test gets to it."""
    at = pressed + int(seconds * 1e9)
    time.sleep(max(0, at - time.monotonic_ns()) / 1e9)
    key(0, at)


identify_led, led = make_led("led3"), make_led("led4")
state, calls = out / "tracing.env", out / "calls"
calls.write_text("")
fail = out / "fail"
run = out / "run"
run.mkdir()
# with milan-bridge.sh's mark while it has not come back
service = executable(out / "S95avb", f'echo "media $1" >> "{calls}"\ntouch "{run}/media-down"\nsleep 0.5\n'
                     f'[ ! -e "{fail}" ] && rm "{run}/media-down"\n')
exporter = executable(out / "S98telemetry", f'echo "exporter $1" >> "{calls}"\n')
diag = executable(out / "avb-diag", "exit 1\n")
# dd without the wait for the card: how long that takes on this host says nothing
stand_ins = out / "bin"
stand_ins.mkdir()
executable(stand_ins / "dd", f'''for word; do
	shift
	case "$word" in
	conv=fsync) continue ;;
	conv=notrunc,fsync) word=conv=notrunc ;;
	esac
	set -- "$@" "$word"
done
exec {shutil.which("dd")} "$@"
''')
# the board runs avb-tracing with a clean environment; the wrapper gives it the replacements
command = executable(out / "command", f'''PATH="{stand_ins}:$PATH" \\
AVB_TRACING_FILE="{state}" AVB_DIAG_BIN="{diag}" AVB_SERVICE="{service}" \\
AVB_RUN_DIR="{run}" \\
AVB_TELEMETRY_SERVICE="{exporter}" exec sh "{switch}" "$@"
''')
RESTARTED = "media restart-media\nexporter restart\n"

shm = "/identify-long-" + str(os.getpid())
(out / "shm-path").write_text("/dev/shm" + shm + "\n")
log = (out / "daemon.log").open("w")
# without diagnostics: with them the tracing cannot be switched
env = dict(os.environ, LD_PRELOAD=str(shim), IDENTIFY_TEST_FIFO=str(fifo), AVB_DIAGNOSTICS="0",
           AVB_RUN_DIR=str(run), AVB_TRACING_FILE=str(state), AVB_TRACING_BIN=str(command), AVB_TRACING_LED=str(led))


def start():
    p = subprocess.Popen([str(ctrld), "-i", "veth0", "-e", str(entity), "-g", "none", "-N", "none", "-d", shm, "-n",
                          "-B", str(fifo), "-I", str(identify_led)], env=env, stdout=log, stderr=log)
    wait(lambda: any(t.read_text().strip() == "milan-identify" for t in Path(f"/proc/{p.pid}/task").glob("*/comm")),
         "no worker")
    # LED4 is put off at the start
    wait(lambda: (led / "trigger").read_text() == "none", "LED4 is not put off at the start")
    as_sysfs(led)
    time.sleep(.3)
    return p


proc = start()


def long_press(pattern, after):
    pressed = key(1)
    wait(lambda: shown(led) == HELD, "LED4 is not lit while the button is held")
    time.sleep(max(0, pressed + 4_600_000_000 - time.monotonic_ns()) / 1e9)
    look = shown(led)
    assert look == HELD or time.monotonic_ns() - pressed >= 5_000_000_000, "FAIL: LED4 changes before 5 s"
    wait(lambda: shown(led) == pattern, f"LED4 does not show {pattern} at 5 s")
    before = state.read_text() if state.exists() else None
    time.sleep(1)
    assert calls.read_text() == "" and (state.read_text() if state.exists() else None) == before, \
        "FAIL: something was switched before the button was let go"
    key(0)
    wait(lambda: calls.read_text() == RESTARTED, "the services were not each restarted once")
    wait(lambda: shown(led) == after, f"LED4 does not show {after} afterwards")
    calls.write_text("")


try:
    assert shown(led) == OWN
    tap()
    wait(lambda: shown(identify_led) == "126/126", "a tap does not start Identify")
    time.sleep(1)
    assert calls.read_text() == "" and not state.exists() and shown(led) == OWN, "FAIL: a tap switched the tracing"
    tap()
    wait(lambda: shown(identify_led) == OWN, "the next tap does not end Identify")
    as_sysfs(identify_led)
    print("PASS: a tap is Identify alone", flush=True)
    long_press(TO_ON, ON)
    assert state.read_text() == "AVB_MEDIA_TELEMETRY=1\n"
    wait(lambda: "button: audio tracing on\n" in daemon_log(), "the switch to on is not logged")
    print("PASS: a long press switches the audio tracing on: LED4 lit, then its pattern, then the quiet sign", flush=True)
    pressed = key(1)
    wait(lambda: shown(led) == HELD, "LED4 is not lit while the button is held")
    let_go(pressed, 2)
    wait(lambda: shown(led) == ON, "LED4 does not go back after a press let go early")
    assert calls.read_text() == "" and state.read_text() == "AVB_MEDIA_TELEMETRY=1\n"
    print("PASS: let go after 2 s: nothing, and LED4 as before", flush=True)
    long_press(TO_OFF, OWN)
    assert state.read_text() == "AVB_MEDIA_TELEMETRY=0\n"
    wait(lambda: "button: audio tracing off\n" in daemon_log(), "the switch to off is not logged")
    assert shown(identify_led) == OWN and (identify_led / "trigger").read_text() == LED_FILES["trigger"], \
        "FAIL: a long press started Identify"
    print("PASS: the next long press switches it off; none of them started Identify", flush=True)
    as_sysfs(led)
    # the restart fails: the switch stays set, for the next start, and LED4 says that something is wrong
    fail.write_text("")
    key(1)
    wait(lambda: shown(led) == TO_ON, "LED4 does not show the pattern for on")
    key(0)
    wait(lambda: shown(led) == DOWN, "LED4 does not show that the media service did not come back")
    wait(lambda: f"button: {command} on failed;" in daemon_log(), "a failed restart is not logged")
    print("PASS: a failed restart is logged, and LED4 shows it", flush=True)
    fail.unlink()
    calls.write_text("")
    long_press(TO_OFF, OWN)
    print("PASS: the next long press brings the service back", flush=True)
    as_sysfs(led)
    # the key's device goes away during a press, and comes back: the press is over, and the next one counts
    key(1)
    wait(lambda: shown(led) == HELD, "LED4 is not lit while the button is held")
    fifo.rename(out / "gone")
    os.close(fd)
    wait(lambda: shown(led) == OWN, "LED4 is still lit for a press on a device that is gone")
    as_sysfs(led)
    (out / "gone").rename(fifo)
    fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    wait(lambda: daemon_log().count("identify: pb2-identify evdev reader") == 2, "the key's device is not opened again")
    assert calls.read_text() == "", "FAIL: a press cut off switched the tracing"
    print("PASS: a press cut off by the loss of the key's device is over at once", flush=True)
    long_press(TO_ON, ON)
    proc.terminate()
    assert wait_exit(proc, BUSY_S) == 0
    assert (led / "trigger").read_text() == "none" and shown(led) == OWN
    print("PASS: LED4 has its own settings back after SIGTERM", flush=True)
    # killed while tracing is on, and switched off before the next start: nothing blinks on
    proc = start()
    wait(lambda: shown(led) == ON, "LED4 does not show at the start that tracing is on")
    proc.kill()
    proc.wait()
    assert shown(led) == ON
    state.write_text("AVB_MEDIA_TELEMETRY=0\n")
    proc = start()
    assert shown(led) == OWN, "FAIL: LED4 blinks on after a kill"
    print("PASS: LED4 left blinking by a killed milan-ctrld is off after the next start", flush=True)
finally:
    if proc.poll() is None:
        proc.terminate()
        wait_exit(proc, 5)
    os.close(fd)
    log.close()
