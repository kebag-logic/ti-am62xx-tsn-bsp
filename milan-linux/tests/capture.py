#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""capture.py - record the frames an interface receives into a pcap.

Nanosecond timestamps in TAI (CLOCK_REALTIME plus the kernel's TAI offset), the
time base the bridge stamps AVTP with when it has no PTP clock, so the
validation kit's latency-peer.py reads them as it reads an I210's. A VLAN tag the
device took off the frame (PACKET_AUXDATA) is put back, as tcpdump does.

usage: capture.py IFACE OUT.pcap SECONDS [ETHERTYPE] [--handshake DIR]
  --handshake DIR: the record is bracketed by its caller's counters. After the
  warm-up this creates DIR/ready. The caller reads its counters, then writes
  its CLOCK_REALTIME in ns into DIR/go: the record holds the frames the kernel
  received from then on, for SECONDS, by the kernel's time of each, also those
  still queued when this reads them. Once the file is closed, it creates
  DIR/ended. No go within 30 s, a go without its time, or a failed write: exit
  1, and no DIR/ended
"""

import collections
import ctypes
import ctypes.util
import errno
import os
import socket
import struct
import sys
import time

SOL_PACKET = 263
PACKET_AUXDATA = 8
TP_STATUS_VLAN_VALID = 1 << 4
SO_TIMESTAMPNS = 35


class Timex(ctypes.Structure):
    _fields_ = [("modes", ctypes.c_uint), ("offset", ctypes.c_long), ("freq", ctypes.c_long),
                ("maxerror", ctypes.c_long), ("esterror", ctypes.c_long), ("status", ctypes.c_int),
                ("constant", ctypes.c_long), ("precision", ctypes.c_long), ("tolerance", ctypes.c_long),
                ("time_sec", ctypes.c_long), ("time_usec", ctypes.c_long), ("tick", ctypes.c_long),
                ("ppsfreq", ctypes.c_long), ("jitter", ctypes.c_long), ("shift", ctypes.c_int),
                ("stabil", ctypes.c_long), ("jitcnt", ctypes.c_long), ("calcnt", ctypes.c_long),
                ("errcnt", ctypes.c_long), ("stbcnt", ctypes.c_long), ("tai", ctypes.c_int),
                ("pad", ctypes.c_int * 11)]


def tai_offset() -> int:
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    tx = Timex()
    libc.adjtimex(ctypes.byref(tx))
    return tx.tai


def go_time(path):
    """The caller's CLOCK_REALTIME in ns from its go file, or None."""
    try:
        return int(open(path).read().strip())
    except (OSError, ValueError):
        return None


def main() -> int:
    args = sys.argv[1:]
    hs = None
    if "--handshake" in args:
        i = args.index("--handshake")
        hs = args[i + 1]
        del args[i:i + 2]
    ifname, out, seconds = args[0], args[1], float(args[2])
    ethertype = int(args[3], 0) if len(args) > 3 else 0x22F0
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
    s.bind((ifname, 3))
    s.setsockopt(SOL_PACKET, PACKET_AUXDATA, 1)
    # 8000 frames/s into Python: as much room for its stalls as an unprivileged
    # socket gets (net.core.rmem_max caps it, about 50 ms of frames by default)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 16 << 20)
    s.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS, 1)
    s.settimeout(0.2)
    tai = tai_offset() * 1_000_000_000
    f = None
    try:
        f = open(out, "wb")
        # classic pcap, nanosecond resolution, Ethernet
        f.write(struct.pack("<IHHiIII", 0xA1B23C4D, 2, 4, 0, 0, 65535, 1))
        n = record(s, f, seconds, ethertype, hs, tai)
        f.close()
    except OSError as e:
        print(f"capture: {out}: {e.strerror}", file=sys.stderr)
        if f is not None and not f.closed:
            try:
                f.close()                # what it still holds is lost: the record has failed
            except OSError:
                pass
        return 1
    if n is None:
        return 1
    if hs is not None:
        open(os.path.join(hs, "ended"), "w").close()
    print(f"capture: {n} frames in {seconds:.0f} s on {ifname} -> {out}")
    return 0


def frame(s, ethertype, block):
    """The next frame received of the ethertype, its VLAN tag put back, and the kernel's CLOCK_REALTIME of it in
    ns: (data, ns); (None, None) for another; None when none came (block) or none is queued."""
    try:
        data, anc, _flags, addr = s.recvmsg(2048, 1024, 0 if block else socket.MSG_DONTWAIT)
    except socket.timeout:
        return None
    except OSError as e:
        if e.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
            return None
        raise
    if addr[2] == socket.PACKET_OUTGOING:
        return None, None
    ts = None
    tci = None
    for level, kind, val in anc:
        if level == socket.SOL_SOCKET and kind == SO_TIMESTAMPNS:
            sec, nsec = struct.unpack("qq", val[:16])
            ts = sec * 1_000_000_000 + nsec
        elif level == SOL_PACKET and kind == PACKET_AUXDATA:
            status, _len, _snap, _mac, _net, vtci, vtpid = struct.unpack("IIIHHHH", val[:20])
            if status & TP_STATUS_VLAN_VALID:
                tci = (vtpid or 0x8100, vtci)
    if tci is not None:
        data = data[:12] + struct.pack(">HH", tci[0], tci[1]) + data[12:]
    inner = struct.unpack(">H", data[16:18])[0] if data[12:14] == b"\x81\x00" else struct.unpack(">H", data[12:14])[0]
    if inner != ethertype or ts is None:
        return None, None
    return data, ts


def record(s, f, seconds, ethertype, hs, tai):
    """The frames whose kernel time lies in the record, into f; their count, or None (no go)."""
    # Frames are handled the same way through a 0.3 s warm-up and only kept
    # after it, so the interpreter's first-pass stalls fall outside the record.
    # With a handshake, the record starts at the caller's go instead. A frame
    # is kept by the kernel's time of it, never by when this reads it, so one
    # queued through a stall falls on its own side of each end
    warm = time.monotonic() + 0.3
    start = time.time_ns() + 300_000_000 if hs is None else None
    deadline = None
    early = collections.deque(maxlen=64)    # the last read while waiting for go: those after it are kept
    gone = None                             # the kernel time of the last frame the full deque let go
    n = 0

    def keep(data, ts):
        nonlocal n
        if start <= ts < start + int(seconds * 1e9):
            ts += tai
            f.write(struct.pack("<IIII", ts // 1_000_000_000, ts % 1_000_000_000, len(data), len(data)))
            f.write(data)
            n += 1

    while start is None or time.time_ns() < start + int(seconds * 1e9) + 10_000_000:
        if start is None and time.monotonic() >= warm:
            if deadline is None:
                open(os.path.join(hs, "ready"), "w").close()
                deadline = time.monotonic() + 30
            if os.path.exists(os.path.join(hs, "go")):
                start = go_time(os.path.join(hs, "go"))
                if start is None:
                    print("capture: a go without the caller's time: no record", file=sys.stderr)
                    return None
                if gone is not None and gone >= start:
                    print("capture: frames of the record were let go while waiting for its go: no record",
                          file=sys.stderr)
                    return None
                for data, ts in early:
                    keep(data, ts)
                early.clear()
            elif time.monotonic() > deadline:
                print("capture: no go within 30 s of ready: no record", file=sys.stderr)
                return None
        got = frame(s, ethertype, True)
        if got is None or got[0] is None:
            continue
        if start is None:
            if len(early) == early.maxlen:
                gone = early[0][1]
            early.append(got)
        else:
            keep(*got)
    # the record's end has passed by 10 ms: every frame of it is queued by now, ahead of any after it (the queue
    # is in the order the kernel received them)
    while True:
        got = frame(s, ethertype, False)
        if got is None or got[0] is not None and got[1] >= start + int(seconds * 1e9):
            return n
        if got[0] is not None:
            keep(*got)


if __name__ == "__main__":
    sys.exit(main())
