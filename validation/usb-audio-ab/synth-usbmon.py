#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""synth-usbmon.py: a synthetic usbmon capture (pcap, LINKTYPE 220 = USB_LINUX_MMAPPED) of the bridge's audio
endpoints, with known defects, to test usbiso-ramp on the desk.

Device bus 3 dev 14. IN ep 0x82: 1 ms URBs of 8 packets of 6 frames (32 ch x 4 bytes), a counting ramp on
ch 8-15: ch 8+c = (k mod 2^(32-B)) * 2^B + c, B = --ramp-bits (5: the test ramp, 3: milan-mediad -S's). OUT ep
0x01: the host's playback, a 1 ms URB of 8 packets of 6 frames, submitted and completed. A second device (dev 8)
completes a 1500-byte bulk URB every ms. usbmon's drops: DIR/usb.drops, a line "T N" for each second
(usbiso-ramp --pcap-drops). URB u completes in second T0 + u // 1000, T0 = 1797913000; --pre N adds the IN URBs
-N to -1 before it, with no playback: the 1 s lead usbiso-ramp accounts before the plan, and what comes before it.
Scenarios (defect at URB 1500):
  clean       none
  devlate     packets 3, 4 empty (length 0, status 0), their 12 frames lost
  devlate_noloss packets 3, 4 empty, NO frame lost (the data comes later): the bridge late, nothing lost
  internal    full packets, the ramp jumps +12 at packet 3: lost inside the bridge
  hostmiss    packets 3, 4 status -18 (missed service), length 0, 12 frames lost: host
  sfgap       URB 1500 starts 2 microframes late, their 12 frames lost: host
  ringdry     the host submits URBs 1490-1499 only 0.2 ms after URB 1489 completed (its ring ran dry), the start
              frames carry no jump (an xHCI without contiguous frame IDs), 12 frames lost at URB 1490 packet 0
  sevenframe  every 100th URB's packet 7 holds 7 frames; no defect
Options, U a URB and P a packet (U1:U2 a range of URBs, U2 not included):
  --zlp U:P        an empty IN packet, nothing lost      --errpk U:P      an IN packet in error, nothing lost
  --silent U1:U2   IN frames all zero, the ramp runs on  --silent-from U  the same, to the end
  --lead U         IN frames all zero before URB U, the ramp not yet started
  --offramp U      one frame off the ramp                --gap U1:U2      no IN URB submitted or completed
  --cgap U:MS      completions from URB U held MS ms     --no-play U1:U2  no OUT URB
  --out-err U:N    N packets of OUT URB U in error       --out-urb-err U  OUT URB U fails, -71, length 0
  --out-stop U:K   the playback stopped at URB U: OUT URBs U-K to U-1, in flight, end at once unlinked (-ENOENT)
                   just after URB U-K-1 (give --no-play from U)
  --out-unlink U   OUT URB U ends unlinked (-ENOENT), the playback going on
  --drop S:N       N usbmon drops in second T0 + S       --drops-gap S    no line for second T0 + S
  --no-drops       no usb.drops
usage: synth-usbmon.py --scenario NAME --out DIR [--ramp-bits B] [--urbs N] [--pre N] [options]
       (writes DIR/usb.pcap and DIR/usb.drops)"""
import argparse, os, struct

HDR = struct.Struct("<QBBBBHbbqiiIIiiiiII")
assert HDR.size == 64
DESC = struct.Struct("<iIII")
CH, FSZ, MAXP = 32, 128, 896
WRAP = STEP = 0
T0 = 1797913000.0
EXDEV = -18                  # usbmon's status of a submitted iso packet, and of a packet the host missed
ENOENT = -2                  # a URB the host unlinked


def frame(k, flip=False):
    v = [0] * CH
    if k is not None:
        for c in range(8):
            v[8 + c] = ((k % WRAP) * STEP + c) & 0xffffffff
    if flip:
        v[9] ^= 0x100
    return struct.pack("<32I", *v)


EVS = []                     # (time, order, record): written sorted by time, as usbmon delivers them


def ts(t):
    return int(t), int(round((t % 1) * 1e6)) % 1000000


def rec(t, hdr, body=b""):
    data = HDR.pack(*hdr) + body
    EVS.append((t, len(EVS), struct.pack("<IIII", *ts(t), len(data), len(data)) + data))


def ranges(items):
    return [tuple(int(x) for x in item.split(":")) for item in items]


def inside(u, rs):
    return any(lo <= u < hi for lo, hi in rs)


def main():
    global WRAP, STEP
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--ramp-bits", type=int, choices=(3, 5), default=5)
    ap.add_argument("--urbs", type=int, default=3000); ap.add_argument("--pre", type=int, default=0)
    for o in ("--zlp", "--errpk", "--silent", "--gap", "--cgap", "--no-play", "--out-err", "--drop", "--drops-gap"):
        ap.add_argument(o, action="append", default=[])
    ap.add_argument("--out-urb-err", action="append", type=int, default=[])
    ap.add_argument("--out-stop", action="append", default=[])
    ap.add_argument("--out-unlink", action="append", type=int, default=[])
    ap.add_argument("--silent-from", type=int); ap.add_argument("--lead", type=int)
    ap.add_argument("--offramp", type=int); ap.add_argument("--no-drops", action="store_true")
    a = ap.parse_args(); s = a.scenario; os.makedirs(a.out, exist_ok=True)
    lead = -a.pre if a.lead is None else a.lead
    WRAP = 1 << (32 - a.ramp_bits); STEP = 1 << a.ramp_bits
    zlp, errpk = set(ranges(a.zlp)), set(ranges(a.errpk))
    silent_ranges, gap_ranges, noplay = ranges(a.silent), ranges(a.gap), ranges(a.no_play)
    oerr = {int(z.split(":")[0]): int(z.split(":")[1]) for z in a.out_err}
    cgaps = [(int(z.split(":")[0]), float(z.split(":")[1])) for z in a.cgap]
    stopped = {}                 # OUT URB: the time it ends unlinked
    for z in a.out_stop:
        u0, n = (int(x) for x in z.split(":"))
        for i, u in enumerate(range(u0 - n, u0)):
            stopped[u] = T0 + (u0 - n) / 1000 + 0.0002 + i * 1e-6
    k = 1000                     # next ramp counter the board sends
    sf_off = 0
    for u in range(-a.pre, a.urbs):
        t = T0 + u / 1000
        uid = 0xffff000000000000 + u
        tsub = t - 0.010                    # the host keeps about 10 URBs queued
        if s == "ringdry" and u >= 1490:     # URBs 1490-1499 submitted late, in order, the later ones after them
            tsub = max(tsub, T0 + 1.4901 + (u - 1490) * 1e-6)
        in_gap = inside(u, gap_ranges)
        if not in_gap:
            rec(tsub, (uid, ord("S"), 0, 0x82, 14, 3, -1, ord("<"), *ts(tsub), -115, 8 * MAXP, 8 * 16, 0, 8,
                       1, -1, 0x2, 8),
                b"".join(DESC.pack(EXDEV, i * MAXP, MAXP, 0) for i in range(8)))
        if u == 1500 and s == "sfgap": sf_off = 2
        descs, body = [], bytearray()
        silent = (a.silent_from is not None and u >= a.silent_from) or inside(u, silent_ranges)
        for p in range(8):
            n, st = 6, 0
            loss = False
            if s == "sevenframe" and u % 100 == 0 and p == 7: n = 7
            if u == 1500 and p in (3, 4) and s in ("devlate", "devlate_noloss", "hostmiss"):
                n = 0
                if s == "hostmiss": st = EXDEV
                loss = s != "devlate_noloss"
            if (u, p) in zlp:
                n = 0; st = 0; loss = False
            if (u, p) in errpk:
                n = 0; st = EXDEV; loss = False
            if loss: k += 6
            if u == 1500 and p == 3 and s == "internal": k += 12
            if u == 1500 and p == 0 and s == "sfgap": k += 12
            if u == 1490 and p == 0 and s == "ringdry": k += 12
            fr = []
            for _ in range(n):
                fr.append(k if u >= lead else None); k += 1 if u >= lead else 0
            off = p * MAXP
            if len(body) < off: body += bytes(off - len(body))
            flip = u == a.offramp and p == 0
            payload = b"".join(frame(None if silent else x, flip and j == 0) for j, x in enumerate(fr))
            body[off:off + len(payload)] = payload
            descs.append((st, off, len(payload)))
        last = max((o + ln for _, o, ln in descs if ln), default=0)
        body = bytes(body[:last])
        tc = t + 0.0009
        for u0, ms in cgaps:
            # URBs are 1 ms apart; index comparison avoids rounding at the boundary.
            if u >= u0 and (u == u0 or u - u0 < ms): tc = max(tc, T0 + u0 / 1000 + 0.0009 + ms / 1000)
        if not in_gap:
            rec(tc, (uid, ord("C"), 0, 0x82, 14, 3, -1, 0, *ts(tc), 0, sum(d[2] for d in descs), 16 * 8 + len(body),
                     sum(1 for d in descs if d[0]), 8, 1, (8 * u + sf_off) % 16384, 0x2, 8),
                b"".join(DESC.pack(st, o, ln, 0) for st, o, ln in descs) + body)
        if u >= 0 and not inside(u, noplay):
            oid = 0xdddd000000000000 + u
            to_s, to_c = t - 0.004, t + 0.0004
            rec(to_s, (oid, ord("S"), 0, 0x01, 14, 3, -1, ord(">"), *ts(to_s), -115, 8 * 6 * FSZ, 8 * 16, 0, 8,
                       1, -1, 0, 8),
                b"".join(DESC.pack(EXDEV, i * 6 * FSZ, 6 * FSZ, 0) for i in range(8)))
            nerr = oerr.get(u, 0)
            if u in stopped or u in a.out_unlink:
                to_c = stopped.get(u, to_c)
                status, od = ENOENT, [(EXDEV, i * 6 * FSZ, 0) for i in range(8)]
            elif u in a.out_urb_err:
                status, od = -71, [(0, i * 6 * FSZ, 0) for i in range(8)]
            else:
                status, od = 0, [(EXDEV if i < nerr else 0, i * 6 * FSZ, 0 if i < nerr else 6 * FSZ) for i in range(8)]
            rec(to_c, (oid, ord("C"), 0, 0x01, 14, 3, -1, ord(">"), *ts(to_c), status, sum(d[2] for d in od), 8 * 16,
                       sum(1 for d in od if d[0]), 8, 1, (8 * u) % 16384, 0, 8),
                b"".join(DESC.pack(st, o, ln, 0) for st, o, ln in od))
        rec(t + 0.0005, (0xeeee000000000000 + u, ord("C"), 3, 0x81, 8, 3, -1, 0, *ts(t), 0, 1500, 0, 0, 0, 0, 0, 0, 0))
    with open(os.path.join(a.out, "usb.pcap"), "wb") as f:
        f.write(struct.pack("<IHHiIII", 0xa1b2c3d4, 2, 4, 0, 0, 262144, 220))
        for _, _, b in sorted(EVS):
            f.write(b)
    if not a.no_drops:
        drop = {int(T0) + int(z.split(":")[0]): int(z.split(":")[1]) for z in a.drop}
        gaps = {int(T0) + int(z) for z in a.drops_gap}
        with open(os.path.join(a.out, "usb.drops"), "w") as f:
            for t in range(int(T0) - a.pre // 1000 - 2, int(T0) + a.urbs // 1000 + 3):
                if t not in gaps:
                    f.write(f"{t} {drop.get(t, 0)}\n")


if __name__ == "__main__":
    main()
