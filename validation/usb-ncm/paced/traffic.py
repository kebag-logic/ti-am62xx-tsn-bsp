#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Verified TCP transfers and small UDP datagrams for lifecycle.sh.

serve answers clients: U uploads a pattern the server checks, D downloads
one the client checks. client prints one JSON line and fails unless every
byte arrived intact. udpsend and udpsink count sequence-numbered datagrams.
"""
import argparse
import errno
import json
import socket
import sys
import threading
import time

PATTERN = bytes((i * 131 + 7) % 251 for i in range(65536))
CHUNK = 1024 * 1024


def pattern_view(offset, size):
    start = offset % len(PATTERN)
    count = (start + size + len(PATTERN) - 1) // len(PATTERN)
    return memoryview(PATTERN * count)[start:start + size]


def valid(data, offset):
    view = memoryview(data)
    return view[:] == pattern_view(offset, len(view))[:]


def recv_exact(sock, size):
    data = bytearray()
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            raise EOFError("unexpected EOF")
        data.extend(part)
    return bytes(data)


def send_pattern(sock, size):
    offset = 0
    while offset < size:
        amount = min(CHUNK, size - offset)
        sock.sendall(pattern_view(offset, amount))
        offset += amount


def handle_connection(conn):
    with conn:
        try:
            header = recv_exact(conn, 9)
            mode = header[:1]
            if mode not in (b"U", b"D"):
                return
            size = int.from_bytes(header[1:], "big")
            if mode == b"D":
                send_pattern(conn, size)
                return
            done = 0
            matched = True
            while done < size:
                data = conn.recv(min(CHUNK, size - done))
                if not data:
                    break
                if not valid(data, done):
                    matched = False
                done += len(data)
            status = b"K" if matched and done == size else b"E"
            conn.sendall(status + done.to_bytes(8, "big"))
        except (OSError, EOFError, ValueError):
            pass


def serve(args):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((args.bind, args.port))
        server.listen()
        while True:
            conn, _ = server.accept()
            threading.Thread(target=handle_connection, args=(conn,), daemon=True).start()
    return 0


def client(args):
    started = time.monotonic()
    done = 0
    passed = False
    error = None
    try:
        if args.bytes < 0:
            raise ValueError("bytes must be non-negative")
        with socket.create_connection((args.connect, args.port), args.timeout) as sock:
            sock.settimeout(args.timeout)
            sock.sendall(args.mode.encode("ascii") + args.bytes.to_bytes(8, "big"))
            if args.mode == "U":
                send_pattern(sock, args.bytes)
                done = args.bytes
                reply = recv_exact(sock, 9)
                done = int.from_bytes(reply[1:], "big")
                passed = reply[:1] == b"K" and done == args.bytes
            elif args.mode == "D":
                matched = True
                while True:
                    data = sock.recv(CHUNK)
                    if not data:
                        break
                    if not valid(data, done):
                        matched = False
                    done += len(data)
                passed = matched and done == args.bytes
    except (OSError, EOFError, ValueError, OverflowError) as exc:
        error = str(exc) or exc.__class__.__name__
    elapsed = time.monotonic() - started
    result = {
        "mode": args.mode,
        "bytes": done,
        "seconds": round(elapsed, 6),
        "mbps": round(done * 8 / elapsed / 1000000, 3) if elapsed else 0.0,
        "ok": passed and done == args.bytes and error is None,
    }
    if error is not None:
        result["error"] = error
    print(json.dumps(result))
    return 0 if result["ok"] else 1


def udpsend(args):
    sent = 0
    if args.size < 8:
        print(json.dumps({"sent": sent}))
        return 0
    sequence = 0
    payload = bytes(args.size - 8)
    end = time.monotonic() + args.seconds
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)
        while time.monotonic() < end:
            packet = sequence.to_bytes(8, "big") + payload
            try:
                sock.sendto(packet, (args.connect, args.port))
                sent += 1
                sequence += 1
            except OSError as exc:
                if exc.errno in (errno.ENOBUFS, errno.EAGAIN, errno.EWOULDBLOCK):
                    time.sleep(0.0005)
                else:
                    break
    print(json.dumps({"sent": sent}))
    return 0


def udpsink(args):
    received = 0
    max_seq = 0
    end = time.monotonic() + args.seconds
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((args.bind, args.port))
        sock.settimeout(0.5)
        while time.monotonic() < end:
            try:
                data, _ = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            received += 1
            if len(data) >= 8:
                sequence = int.from_bytes(data[:8], "big")
                max_seq = max(max_seq, sequence)
    print(json.dumps({"received": received, "max_seq": max_seq}))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    serve_parser = subparsers.add_parser("serve")
    serve_parser.add_argument("--bind", required=True)
    serve_parser.add_argument("--port", type=int, required=True)
    serve_parser.set_defaults(func=serve)
    client_parser = subparsers.add_parser("client")
    client_parser.add_argument("--connect", required=True)
    client_parser.add_argument("--port", type=int, required=True)
    client_parser.add_argument("--mode", choices=("U", "D"), required=True)
    client_parser.add_argument("--bytes", type=int, required=True)
    client_parser.add_argument("--timeout", type=float, default=60)
    client_parser.set_defaults(func=client)
    send_parser = subparsers.add_parser("udpsend")
    send_parser.add_argument("--connect", required=True)
    send_parser.add_argument("--port", type=int, required=True)
    send_parser.add_argument("--size", type=int, required=True)
    send_parser.add_argument("--seconds", type=float, required=True)
    send_parser.set_defaults(func=udpsend)
    sink_parser = subparsers.add_parser("udpsink")
    sink_parser.add_argument("--bind", required=True)
    sink_parser.add_argument("--port", type=int, required=True)
    sink_parser.add_argument("--seconds", type=float, required=True)
    sink_parser.set_defaults(func=udpsink)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
