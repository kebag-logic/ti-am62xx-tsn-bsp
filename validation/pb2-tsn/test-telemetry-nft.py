#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Host test of the telemetry exporter's nft table (milan-linux/telemetry/init/telemetry.nft).

In a user and network namespace of its own (unshare -rn), the "board" gets two veths, usb0 and eth0. Their peers
sit in a second namespace, the "hosts". A listener on every address of the board, on the exporter's port and on
one other port, stands in for a socket that is not bound to usb0. With the table loaded, as S98telemetry loads it:

  - over usb0, the port answers, in IPv4 and IPv6;
  - over eth0, the port does not answer, in IPv4 and IPv6, and the table's counter counts those tries;
  - over eth0, another port still answers: the table drops the exporter's port only;
  - without the table, the port answers over eth0 too (the test itself sees a drop when there is one).

usage: unshare -rn python3 -I test-telemetry-nft.py   (selftest.sh runs it so, when nft and user namespaces exist)
Exit 0 = pass, 1 = fail. Addresses are documentation ranges (RFC 5737, RFC 3849).
"""
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time

RULES = Path(__file__).resolve().parents[2] / 'milan-linux/telemetry/init/telemetry.nft'
PORT = 9101
OTHER_PORT = 9102
BOARD = {'usb0': ('192.0.2.1', '2001:db8:1::1'), 'eth0': ('198.51.100.1', '2001:db8:2::1')}
HOSTS = {'usb0': ('192.0.2.2', '2001:db8:1::2'), 'eth0': ('198.51.100.2', '2001:db8:2::2')}
PEER = {'usb0': 'h-usb0', 'eth0': 'h-eth0'}
FAILS = []


def run(*args, check=True):
    """Run a command; return its output."""
    done = subprocess.run(args, capture_output=True, text=True)
    if check and done.returncode != 0:
        raise SystemExit(f'{" ".join(args)}: {done.stderr.strip()}')
    return done.stdout


def ok(text):
    print(f'  ok    {text}')


def bad(text):
    print(f'  FAIL  {text}')
    FAILS.append(text)


def make_hosts():
    """Start the hosts' namespace (a sleeping process) and wire both veths to it; return its process."""
    hosts = subprocess.Popen(['unshare', '-n', 'sleep', '60'])
    run('ip', 'link', 'set', 'lo', 'up')
    for dev, peer in PEER.items():
        run('ip', 'link', 'add', dev, 'type', 'veth', 'peer', 'name', peer)
        # the peer moves once the hosts' namespace exists
        for _ in range(50):
            if subprocess.run(['ip', 'link', 'set', peer, 'netns', str(hosts.pid)],
                              capture_output=True).returncode == 0:
                break
            time.sleep(0.02)
        else:
            raise SystemExit(f'cannot move {peer} into the hosts namespace')
        v4, v6 = BOARD[dev]
        run('ip', 'addr', 'add', f'{v4}/24', 'dev', dev)
        run('ip', 'addr', 'add', f'{v6}/64', 'dev', dev, 'nodad')
        run('ip', 'link', 'set', dev, 'up')
        h4, h6 = HOSTS[dev]
        in_hosts = ['nsenter', '-t', str(hosts.pid), '-n', '--preserve-credentials']
        run(*in_hosts, 'ip', 'link', 'set', 'lo', 'up')
        run(*in_hosts, 'ip', 'addr', 'add', f'{h4}/24', 'dev', peer)
        run(*in_hosts, 'ip', 'addr', 'add', f'{h6}/64', 'dev', peer, 'nodad')
        run(*in_hosts, 'ip', 'link', 'set', peer, 'up')
    return hosts


def listen(port):
    """Accept and close connections on every IPv4 and IPv6 address of the board, in a thread."""
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    sock.bind(('::', port))
    sock.listen(8)

    def serve():
        while True:
            conn, _ = sock.accept()
            conn.close()
    threading.Thread(target=serve, daemon=True).start()


def answers(hosts, address, port):
    """Whether a connection from the hosts' namespace to address:port is accepted within 0.5 s."""
    code = ('import socket,sys\n'
            'a=sys.argv[1]; f=socket.AF_INET6 if ":" in a else socket.AF_INET\n'
            's=socket.socket(f); s.settimeout(0.5)\n'
            'try:\n s.connect((a,int(sys.argv[2]))); print("yes")\n'
            'except OSError: print("no")\n')
    out = run('nsenter', '-t', str(hosts.pid), '-n', '--preserve-credentials',
              sys.executable, '-I', '-c', code, address, str(port))
    return out.strip() == 'yes'


def dropped_packets():
    """The table's counter: packets dropped so far."""
    text = run('nft', 'list', 'table', 'inet', 'telemetry')
    found = re.search(r'counter packets (\d+)', text)
    return int(found.group(1)) if found else -1


def expect(hosts, dev, port, want, why):
    """Check that each of dev's board addresses answers on port, or not, as want says."""
    for address in BOARD[dev]:
        got = answers(hosts, address, port)
        text = f'{why}: {dev} {address} port {port} {"answers" if got else "does not answer"}'
        (ok if got == want else bad)(text)


def main():
    hosts = make_hosts()
    try:
        listen(PORT)
        listen(OTHER_PORT)
        expect(hosts, 'eth0', PORT, True, 'no table')
        run('nft', '-D', f'TELEMETRY_PORT={PORT}', '-f', str(RULES))
        expect(hosts, 'usb0', PORT, True, 'table loaded')
        before = dropped_packets()
        expect(hosts, 'eth0', PORT, False, 'table loaded')
        after = dropped_packets()
        if after > before >= 0:
            ok(f"the table's counter counted the eth0 tries ({before} -> {after} packets)")
        else:
            bad(f"the table's counter did not count the eth0 tries ({before} -> {after})")
        expect(hosts, 'eth0', OTHER_PORT, True, 'table loaded, another port')
    finally:
        hosts.kill()
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
