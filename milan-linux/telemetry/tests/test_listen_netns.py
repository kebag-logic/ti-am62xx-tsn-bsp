# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""The board's listening path, between two network namespaces: no -L, a device with a link-local address.

Usage: unshare -rn python3 tests/test_listen_netns.py BUILD_DIR      (make check runs it where it can)

The board's namespace is this one; the USB host's is a second, joined by two veth pairs:

    board                                     host
    usbx  fe80::2, 2001:db8::2, 192.0.2.1  =  usbh  fe80::3, 192.0.2.2           (usb0)
    ethx  198.51.100.1                     =  ethh  198.51.100.2, 192.0.2.1/32 via ethx   (eth0)

The checks are those of design 3.5 and T11:
- the daemon listens on the link-local address, scoped to usbx, and on 192.0.2.1, nowhere else;
- the host reaches it at fe80::2%usbh, the way the launcher does;
- the host's route to 192.0.2.1 through eth0 delivers to the board (weak host), so SO_BINDTODEVICE must refuse it;
- usbx removed, the listeners go; back, they come back within 10 s.
"""

import os
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUILD = Path(sys.argv[1] if len(sys.argv) > 1 else "build").resolve()
DAEMON = BUILD / "milan-telemetryd-test"
LINK_LOCAL = "fe80::2"
V4 = "192.0.2.1"
PORT = 9101
SANITIZER = re.compile(r"AddressSanitizer|LeakSanitizer|runtime error:")


def ip(*args, host=None):
    """ip in the board's namespace, or with host= the PID holding the host's."""
    prefix = ["nsenter", f"--net=/proc/{host}/ns/net"] if host else []
    subprocess.run([*prefix, "ip", *args], check=True)


def pair(board, peer, host):
    ip("link", "add", board, "type", "veth", "peer", "name", peer, "netns", str(host))
    for dev, where in ((board, None), (peer, host)):
        ip("link", "set", dev, "addrgenmode", "none", host=where)  # no link-local address of the kernel's own
        ip("link", "set", dev, "up", host=where)


def add_usb(host):
    pair("usbx", "usbh", host)
    ip("-6", "addr", "add", "fe80::2/64", "dev", "usbx", "nodad")
    ip("-6", "addr", "add", "2001:db8::2/64", "dev", "usbx", "nodad")
    ip("addr", "add", f"{V4}/24", "dev", "usbx")
    ip("-6", "addr", "add", "fe80::3/64", "dev", "usbh", "nodad", host=host)
    ip("addr", "add", "192.0.2.2/24", "dev", "usbh", host=host)


def add_eth(host):
    pair("ethx", "ethh", host)
    ip("addr", "add", "198.51.100.1/24", "dev", "ethx")
    ip("addr", "add", "198.51.100.2/24", "dev", "ethh", host=host)
    ip("route", "add", f"{V4}/32", "via", "198.51.100.1", "dev", "ethh", host=host)


def connects(host, address, scope=""):
    """Whether the host's namespace gets a connection to address:PORT."""
    code = ("import socket,sys\n"
            f"family = socket.AF_INET6 if ':' in {address!r} else socket.AF_INET\n"
            "s = socket.socket(family)\ns.settimeout(2)\n"
            f"target = ({address!r}, {PORT}, 0, socket.if_nametoindex({scope!r})) if {bool(scope)} else ({address!r}, {PORT})\n"
            "try:\n    s.connect(target)\nexcept OSError:\n    sys.exit(1)\n")
    return subprocess.run(["nsenter", f"--net=/proc/{host}/ns/net", sys.executable, "-c", code]).returncode == 0


def proc_hex(address):
    """An address as /proc/net/tcp{,6} prints it: 32-bit words in host order."""
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    raw = socket.inet_pton(family, address)
    return "".join(f"{struct.unpack('=I', raw[i:i + 4])[0]:08X}" for i in range(0, len(raw), 4))


def listening():
    """The local addresses with a listening socket on PORT, as /proc/net/tcp{,6} hex."""
    found = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in Path(table).read_text().splitlines()[1:]:
            fields = line.split()
            address, port = fields[1].split(":")
            if int(port, 16) == PORT and fields[3] == "0A":
                found.add(address)
    return found


def wait_for(condition, seconds, what):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return time.monotonic()
        time.sleep(0.1)
    raise AssertionError(f"not within {seconds} s: {what}")


def check(host):
    expected = {proc_hex(LINK_LOCAL), proc_hex(V4)}
    wait_for(lambda: listening() == expected, 3, "the link-local and IPv4 listeners")
    print("ok  listens on fe80::2 of usbx and on 192.0.2.1, not on the global address")
    assert connects(host, LINK_LOCAL, scope="usbh"), "fe80::2%usbh refused"
    print("ok  the host connects to fe80::2%usbh")
    assert not connects(host, V4), "192.0.2.1 through eth0 reached a listener bound to usbx"
    print("ok  192.0.2.1 through eth0 is refused (SO_BINDTODEVICE)")
    ip("link", "del", "usbx")
    wait_for(lambda: not listening(), 6, "the listeners closed once the device went")
    print("ok  usbx gone, nothing listens")
    add_usb(host)
    t0 = time.monotonic()
    back = wait_for(lambda: listening() == expected, 10, "the listeners back with the device")
    print(f"ok  usbx back, listening again after {back - t0:.1f} s")


def main():
    if os.geteuid() != 0:
        sys.exit("test_listen_netns: run it under unshare -rn")
    ip("link", "set", "lo", "up")
    keeper = subprocess.Popen(["unshare", "-n", "sleep", "120"])     # holds the host's namespace
    try:                                                # whatever fails from here, the keeper goes too
        ours = os.readlink("/proc/self/ns/net")
        wait_for(lambda: os.readlink(f"/proc/{keeper.pid}/ns/net") != ours, 5,
                 "the keeper in a namespace of its own")
        add_usb(keeper.pid)
        add_eth(keeper.pid)
        with tempfile.TemporaryDirectory(prefix="tm-netns-") as tmp:
            root = Path(tmp) / "root"
            subprocess.run(["sh", str(HERE / "make-fixture-root.sh"), str(root)], check=True)
            d = subprocess.Popen([str(DAEMON), "-i", "usbx", "-a", V4, "-p", str(PORT), "-r", str(root),
                                  "-s", f"/tmnetns{os.getpid()}-"], stderr=subprocess.PIPE, text=True)
            try:
                check(keeper.pid)
            finally:
                d.send_signal(signal.SIGTERM)
                _, err = d.communicate(timeout=10)
            if d.returncode != 0 or SANITIZER.search(err):
                raise AssertionError(f"exit {d.returncode}: {err}")
    finally:
        keeper.kill()
        keeper.wait()
    print("test_listen_netns: OK")


if __name__ == "__main__":
    main()
