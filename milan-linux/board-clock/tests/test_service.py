# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""board-clockd as a computer meets it, between two network namespaces, on a wall clock of its own (fake_board.c).

Usage: unshare -rn python3 tests/test_service.py BUILD_DIR IMAGE_DATE_S      (make check runs it where it can)

    board (this namespace)              computer
    usb0  fe80::2    =   usbh  fe80::3
    eth0  fe80::12   =   ethh  fe80::13
"""

import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DAEMON = Path(sys.argv[1]).resolve() / "board-clockd-test"
RULES = Path(__file__).resolve().parents[1] / "init/board-clock.nft"
IMAGE_DATE_S = int(sys.argv[2])
NOW_S = IMAGE_DATE_S + 1_000_000
failed = 0


def check(ok, what):
    global failed
    print("PASS" if ok else "FAIL", what, flush=True)
    failed += not ok


def ip(*args, computer=None):
    inside = ["nsenter", f"--net=/proc/{computer}/ns/net"] if computer else []
    subprocess.run([*inside, "ip", *args], check=True)


def cable(board_end, board_address, far_end, far_address, computer):
    ip("link", "add", board_end, "type", "veth", "peer", "name", far_end, "netns", str(computer))
    for device, address, where in ((board_end, board_address, None), (far_end, far_address, computer)):
        ip("link", "set", device, "addrgenmode", "none", computer=where)
        ip("link", "set", device, "up", computer=where)
        ip("-6", "addr", "add", f"{address}/64", "dev", device, "nodad", computer=where)


def request(utc_s, header=""):
    return f"PUT /clock/{utc_s} HTTP/1.1\r\nHost: board\r\n{header}\r\n"


class Computer:
    """What the computer sends, from its own namespace."""

    def __init__(self, pid):
        self.pid = pid

    def run(self, code, *args):
        return subprocess.run(["nsenter", f"--net=/proc/{self.pid}/ns/net", sys.executable, "-c", code, *map(str, args)],
                              capture_output=True, text=True, timeout=20).stdout.strip()

    def send(self, text, address="fe80::2", device="usbh"):
        """The status of the answer to one request, a second after the one before; "" for none."""
        time.sleep(1.1)
        return self.send_now(text, address, device)

    def send_now(self, text, address="fe80::2", device="usbh"):
        return self.run("import socket,sys\n"
                        "t,a,d=sys.argv[1:]\n"
                        "s=socket.socket(socket.AF_INET6); s.settimeout(5)\n"
                        "try:\n s.connect((a,9102,0,socket.if_nametoindex(d))); s.sendall(t.encode()); r=s.recv(200)\n"
                        "except OSError: r=b''\n"
                        "print(r.decode().split(' ')[1] if r else '')", text, address, device)

    def date(self, utc_s, header="", **where):
        return self.send(request(utc_s, header), **where)


class Service:
    def __init__(self, folder, *options):
        self.log = Path(folder) / "log"
        self.out = self.log.open("w")
        self.process = subprocess.Popen([DAEMON, "-i", "usb0", *options], stderr=self.out)

    def text(self):
        return self.log.read_text()

    def wait_for(self, words, seconds=5):
        end = time.monotonic() + seconds
        while words not in self.text() and time.monotonic() < end:
            time.sleep(0.05)
        return words in self.text()

    def listens(self, seconds=2):
        return self.wait_for("1 of 1 addresses", seconds)

    def stop(self):
        self.process.send_signal(signal.SIGTERM)
        self.process.wait(5)
        self.out.close()


def test_dates(computer, folder):
    service = Service(folder)
    check(service.wait_for("listening on usb0 port 9102: 1 of 1 addresses"), "it listens on usb0's link-local address")
    began = time.monotonic()
    check(computer.send_now(request(NOW_S)) == "200", "the first date is taken")
    check(time.monotonic() - began < 1, "within a second of the first contact")
    check(re.search(r"date set by the computer: 20\d\d-\S+Z, was 1970-01-", service.text()) is not None,
          "one line with the new date and the old one")

    time.sleep(1.1)
    check(computer.send_now(request(int(NOW_S + time.monotonic() - began))) == "200" and service.text().count("date set") == 1,
          "the same date again: no step, no line")
    check(computer.date(NOW_S + 3600) == "200" and service.text().count("date set") == 2, "a second computer an hour ahead: a step")
    check(computer.date(IMAGE_DATE_S - 1) == "403" and "refused" in service.text() and service.text().count("date set") == 2,
          "a date before the image: refused, and nothing set")

    for text in ("GET /metrics HTTP/1.1\r\n\r\n", "OPTIONS /clock/1 HTTP/1.1\r\n\r\n", "x" * 1100):
        check(computer.send(text) == "400", f"refused: {text[:24]!r}")
    check(computer.date(NOW_S, address="fe80::12", device="ethh") == "", "no answer on eth0's address")
    check(computer.date(NOW_S, address="fe80::2", device="ethh") == "", "nor on usb0's address asked for through eth0")
    service.stop()


def test_rate(computer, folder):
    service = Service(folder)
    check(service.listens(), "stopped and started again at once: the port is free")
    answers = [computer.send_now(request(NOW_S + 100 * k)) for k in range(2)]
    check(answers == ["200", "429"] and service.text().count("date set") == 1,
          "a second request at once: sent away, as its time is old after the pause")
    check(computer.date(NOW_S + 100) == "200" and service.text().count("date set") == 2, "asked again: taken")
    time.sleep(1.1)
    halves = computer.run("import socket,sys,time\n"
                          "s=socket.socket(socket.AF_INET6); s.settimeout(5)\n"
                          "s.connect(('fe80::2',9102,0,socket.if_nametoindex('usbh')))\n"
                          "for part in (sys.argv[1][:14],sys.argv[1][14:]): s.sendall(part.encode()); time.sleep(0.4)\n"
                          "print(s.recv(200).decode().split(' ')[1])", request(NOW_S + 200))
    check(halves == "200" and service.text().count("date set") == 3, "a request in two pieces, cut within the time: taken whole")
    # a computer that connects and says nothing holds the service for two seconds, no longer
    time.sleep(1.1)
    silent = subprocess.Popen(["nsenter", f"--net=/proc/{computer.pid}/ns/net", sys.executable, "-c",
                               "import socket,time\ns=socket.socket(socket.AF_INET6)\n"
                               "s.connect(('fe80::2',9102,0,socket.if_nametoindex('usbh')))\ntime.sleep(15)"])
    began = time.monotonic()
    check(computer.date(NOW_S) == "429" and computer.date(NOW_S) == "200" and time.monotonic() - began < 8,
          "a silent computer holds up the next one, but does not lock it out")
    silent.kill()
    silent.wait()
    service.stop()


def test_token(computer, folder):
    token = Path(folder) / "token"
    token.write_text("s3cret\n")
    service = Service(folder, "-t", str(token))
    service.listens()
    check(computer.date(NOW_S) == "401", "with a token file: refused without the token")
    check(computer.date(NOW_S, "Authorization: Bearer wrong\r\n") == "401" and "date set" not in service.text(), "refused with a wrong one")
    check(computer.date(NOW_S, "Authorization: Bearer s3cret\r\n") == "200", "taken with the right one")
    check("s3cret" not in service.text(), "the log does not show the token")
    service.stop()

    service = Service(folder, "-t", str(Path(folder) / "absent"))
    check(service.listens(), "no token file: it runs, and asks for none")
    service.stop()
    (Path(folder) / "dangling").symlink_to("nowhere")
    (Path(folder) / "long").write_text("x" * 256)
    (Path(folder) / "two").write_text("two words\n")
    (Path(folder) / "empty").write_text("")
    for name in ("dangling", "long", "two", "empty", "."):
        service = Service(folder, "-t", str(Path(folder) / name))
        check(service.process.wait(5) == 1 and "no usable token" in service.text(), f"an unusable token file ({name}): not started")


def test_table(computer):
    """The nft table alone, in front of a socket that is bound to no device."""
    if shutil.which("nft") is None:
        check(os.environ.get("CI") != "true", "the nft table: SKIPPED, no nft here (a failure in CI)")
        return
    listener = socket.create_server(("::", 9102), family=socket.AF_INET6)
    connect = ("import socket,sys\ns=socket.socket(socket.AF_INET6); s.settimeout(1)\n"
               "try:\n s.connect((sys.argv[1],9102,0,socket.if_nametoindex(sys.argv[2]))); print('in')\n"
               "except OSError: print('out')")
    ways = (("fe80::2", "usbh"), ("fe80::12", "ethh"))
    check([computer.run(connect, *way) for way in ways] == ["in", "in"], "without the table both cables reach such a socket")
    subprocess.run(["nft", "-f", str(RULES)], check=True)
    check([computer.run(connect, *way) for way in ways] == ["in", "out"], "with it only usb0's does")
    subprocess.run(["nft", "delete", "table", "inet", "board_clock"], check=True)
    listener.close()


def test_ends(computer, folder):
    service = Service(folder)
    service.listens()
    ip("link", "del", "usb0")
    check(service.wait_for("usb0 absent", 8), "usb0 gone: it says so")
    cable("usb0", "fe80::2", "usbh", "fe80::3", computer.pid)
    end = time.monotonic() + 5
    while service.text().count("1 of 1") < 2 and time.monotonic() < end:
        time.sleep(0.05)
    check(computer.date(NOW_S) == "200", "usb0 back: it answers again")

    reader = subprocess.run(["pgrep", "-P", str(service.process.pid)], capture_output=True, text=True).stdout.split()
    service.stop()
    time.sleep(0.2)
    check(len(reader) == 1 and not Path(f"/proc/{reader[0]}").exists(), "stopped: no process of it is left, at once")


def main():
    holder = subprocess.Popen(["unshare", "-n", "sleep", "300"])
    folder = tempfile.mkdtemp()
    try:
        own = Path("/proc/self/ns/net").readlink()
        while Path(f"/proc/{holder.pid}/ns/net").readlink() == own:
            time.sleep(0.02)
        ip("link", "set", "lo", "up")
        cable("usb0", "fe80::2", "usbh", "fe80::3", holder.pid)
        cable("eth0", "fe80::12", "ethh", "fe80::13", holder.pid)
        computer = Computer(holder.pid)
        test_table(computer)
        for test in (test_dates, test_rate, test_token, test_ends):
            test(computer, folder)
    finally:
        holder.kill()
        holder.wait()
        shutil.rmtree(folder)
    print(f"test_service: {failed} failed")
    return failed != 0


if __name__ == "__main__":
    sys.exit(main())
