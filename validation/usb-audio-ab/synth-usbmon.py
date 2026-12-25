#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""synth-usbmon.py: a synthetic usbmon capture (pcap, LINKTYPE 220 = USB_LINUX_MMAPPED) of the bridge's audio
IN endpoint, with one known defect, to test usbiso-ramp on the desk.

Device bus 3 dev 14, ep 0x82, 1 ms URBs of 8 packets of 6 frames (32 ch x 4 bytes), a counting ramp on ch 8-15:
ch 8+c = (k mod 2^(32-B)) * 2^B + c, B = --ramp-bits (5: the test ramp, 3: milan-mediad -S's). The host's
playback: an OUT URB of the same 48 frames on ep 0x01 each ms. A second device (dev 8) completes a 1500-byte
bulk URB every ms. usbmon's drops: DIR/usb.drops, a line "T N" for each second (usbiso-ramp --pcap-drops).
Scenarios (defect at URB 1500 of 3000):
  clean       none
  devlate     packets 3, 4 empty (length 0, status 0), their 12 frames lost
  devlate_noloss packets 3, 4 empty, NO frame lost (the data comes later): the bridge late, nothing lost
  internal    full packets, the ramp jumps +12 at packet 3: lost inside the bridge
  hostmiss    packets 3, 4 status -18 (missed service), length 0, 12 frames lost: host
  sfgap       URB 1500 starts 16 microframes late (the host's ring ran dry), 12 frames lost at its packet 0: host
  ringdry     the host submits URBs 1490-1499 only 0.2 ms after URB 1489 completed (its ring ran dry), the start
              frames carry no jump (an xHCI without contiguous frame IDs), 12 frames lost at URB 1490 packet 0: host
  sevenframe  every 100th URB's packet 7 holds 7 frames; no defect
usage: synth-usbmon.py --scenario NAME --out DIR [--ramp-bits B] [--urbs N]
       [--zlp U:P] [--errpk U:P] [--silent-from U] [--silent U1:U2]
       [--offramp U] [--out-err U:N] [--gap U1:U2] [--cgap U:MS] [--no-play U1:U2]
       [--drop S:N] [--drops-gap S] [--no-drops]
       [--anchor-label WORD] [--no-anchor] [--stale-anchor]
       [--underrun-at S] [--diag-at S:KEY=N] [--diag-from S:KEY=N] [--diag-gap S1:S2]
       [--diag-offset X] [--diag-until S] [--no-wire-keys]
       S: seconds after the capture's start; --drop N drops in the record of second S, --drops-gap none for it
       (writes DIR/usb.pcap, DIR/usb.drops, DIR/run.log, DIR/usbcap.txt, DIR/diag-1hz.txt)"""
import argparse, os, struct

HDR = struct.Struct("<QBBBBHbbqiiIIiiiiII")
assert HDR.size == 64
DESC = struct.Struct("<iIII")
CH, FSZ, MAXP = 32, 128, 896
WRAP = STEP = 0
T0 = 1797913000.0


def frame(k, flip=False):
    v = [0] * CH
    if k is not None:
        for c in range(8):
            v[8 + c] = ((k % WRAP) * STEP + c) & 0xffffffff
    if flip:
        v[9] ^= 0x100
    return struct.pack("<32I", *v)


EVS = []                     # (time, record): written sorted by time, as usbmon delivers them


def rec(f, t, hdr, body=b""):
    data = HDR.pack(*hdr) + body
    EVS.append((t, len(EVS), struct.pack("<IIII", int(t), int(round((t % 1) * 1e6)) % 1000000, len(data), len(data)) + data))


def ranges(items):
    return [tuple(int(x) for x in item.split(":")) for item in items]


def main():
    global WRAP, STEP
    ap = argparse.ArgumentParser(); ap.add_argument("--scenario", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--ramp-bits", type=int, choices=(3, 5), default=5)
    ap.add_argument("--urbs", type=int, default=3000)
    ap.add_argument("--zlp", action="append", default=[]); ap.add_argument("--errpk", action="append", default=[])
    ap.add_argument("--silent-from", type=int); ap.add_argument("--silent", action="append", default=[])
    ap.add_argument("--offramp", type=int); ap.add_argument("--out-err", action="append", default=[])
    ap.add_argument("--gap", action="append", default=[]); ap.add_argument("--cgap", action="append", default=[])
    ap.add_argument("--anchor-label", default="bridge"); ap.add_argument("--no-anchor", action="store_true")
    ap.add_argument("--stale-anchor", action="store_true"); ap.add_argument("--underrun-at", type=float)
    ap.add_argument("--diag-offset", type=float, default=0.0); ap.add_argument("--diag-until", type=float)
    ap.add_argument("--no-wire-keys", action="store_true")
    ap.add_argument("--no-play", action="append", default=[])
    ap.add_argument("--drop", action="append", default=[]); ap.add_argument("--drops-gap", action="append", default=[])
    ap.add_argument("--no-drops", action="store_true")
    ap.add_argument("--diag-at", action="append", default=[]); ap.add_argument("--diag-from", action="append", default=[])
    ap.add_argument("--diag-gap", action="append", default=[])
    a = ap.parse_args(); s = a.scenario; os.makedirs(a.out, exist_ok=True)
    WRAP = 1 << (32 - a.ramp_bits); STEP = 1 << a.ramp_bits
    zlp = set(ranges(a.zlp)); errpk = set(ranges(a.errpk))
    silent_ranges = ranges(a.silent); gap_ranges = ranges(a.gap)
    oerr = {int(z.split(":")[0]): int(z.split(":")[1]) for z in a.out_err}
    cgaps = [(int(z.split(":")[0]), float(z.split(":")[1])) for z in a.cgap]
    noplay = ranges(a.no_play)
    f = open(os.path.join(a.out, "usb.pcap"), "wb")
    f.write(struct.pack("<IHHiIII", 0xa1b2c3d4, 2, 4, 0, 0, 262144, 220))
    k = 1000                     # next ramp counter the board sends
    sf_off = 0
    for u in range(a.urbs):
        t = T0 + u / 1000
        uid = 0xffff000000000000 + u
        ts = t - 0.010                      # the host keeps about 10 URBs queued
        if s == "ringdry" and 1490 <= u <= 1499: ts = T0 + 1.4901
        in_gap = any(lo <= u < hi for lo, hi in gap_ranges)
        if not in_gap:
            rec(f, ts, (uid, ord("S"), 0, 0x82, 14, 3, -1, ord("<"), int(ts), int(round((ts % 1) * 1e6)) % 1000000, -115,
                       8 * MAXP, 8 * 16, 0, 8, 1, -1, 0x2, 8), b"".join(DESC.pack(-18, i * MAXP, MAXP, 0) for i in range(8)))
        if u == 1500 and s == "sfgap": sf_off = 16
        descs, body = [], bytearray()
        silent = (a.silent_from is not None and u >= a.silent_from) or any(lo <= u < hi for lo, hi in silent_ranges)
        for p in range(8):
            n, st = 6, 0
            loss = False
            if s == "sevenframe" and u % 100 == 0 and p == 7: n = 7
            if u == 1500 and p in (3, 4) and s in ("devlate", "devlate_noloss", "hostmiss"):
                n = 0
                if s == "hostmiss": st = -18
                loss = s != "devlate_noloss"
            if (u, p) in zlp:
                n = 0; st = 0; loss = False
            if (u, p) in errpk:
                n = 0; st = -18; loss = False
            if loss: k += 6
            if u == 1500 and p == 3 and s == "internal": k += 12
            if u == 1500 and p == 0 and s == "sfgap": k += 12
            if u == 1490 and p == 0 and s == "ringdry": k += 12
            fr = []
            for j in range(n):
                kk = k if u >= 20 else None
                fr.append(kk); k += 1 if u >= 20 or silent else 0
            off = p * MAXP
            if len(body) < off: body += bytes(off - len(body))
            payload = b"".join(frame(None if silent else x, u == a.offramp and p == 0 and j == 0)
                               for j, x in enumerate(fr))
            body[off:off + len(payload)] = payload
            descs.append((st, off, len(payload)))
        last = max((o + l for _, o, l in descs if l), default=0)
        body = bytes(body[:last])
        errc = sum(1 for d in descs if d[0])
        tc = t + 0.0009
        for u0, ms in cgaps:
            end = T0 + u0 / 1000 + 0.0009 + ms / 1000
            # URBs are 1 ms apart; index comparison avoids rounding at the boundary.
            if u >= u0 and (u == u0 or u - u0 < ms): tc = max(tc, end)
        hdr = (uid, ord("C"), 0, 0x82, 14, 3, -1, 0, int(tc), int(round((tc % 1) * 1e6)) % 1000000, 0,
               sum(d[2] for d in descs), 16 * 8 + len(body), errc, 8, 1, (8 * u + sf_off) % 16384, 0x2, 8)
        if not in_gap:
            rec(f, tc, hdr, b"".join(DESC.pack(st, o, l, 0) for st, o, l in descs) + body)
        play = not any(lo <= u < hi for lo, hi in noplay)
        if play or u in oerr:
            to = t + 0.0004
            rec(f, to, (0xdddd000000000000 + u, ord("C"), 0, 0x01, 14, 3, -1, 0, int(to), int(round((to % 1) * 1e6)) % 1000000,
                        0, 8 * 6 * FSZ if play else 0, 0, oerr.get(u, 0), 8, 1, (8 * u) % 16384, 0, 0))
        rec(f, t + 0.0005, (0xeeee000000000000 + u, ord("C"), 3, 0x81, 8, 3, -1, 0, int(t), int(round((t % 1) * 1e6)) % 1000000,
                            0, 1500, 0, 0, 0, 0, 0, 0, 0))
    for _, _, b in sorted(EVS):
        f.write(b)
    f.close()
    with open(os.path.join(a.out, "run.log"), "w") as f:
        if not a.no_anchor:
            if a.stale_anchor:
                f.write(f"x clock anchor: host {T0 - 7000:.6f} {a.anchor_label} uptime 4000.00\n")
            f.write(f"x clock anchor: host {T0:.6f} {a.anchor_label} uptime 1000.00\n")
    with open(os.path.join(a.out, "usbcap.txt"), "w") as f:
        f.write("start 0\ndevice 3-1 bus 3 dev 14 serial X product Y\n")
    if not a.no_drops:
        drop = {int(T0) + int(z.split(":")[0]): int(z.split(":")[1]) for z in a.drop}
        gaps = {int(T0) + int(z) for z in a.drops_gap}
        with open(os.path.join(a.out, "usb.drops"), "w") as f:
            for t in range(int(T0) - 1, int(T0) + a.urbs // 1000 + 3):
                if t not in gaps:
                    f.write(f"{t} {drop.get(t, 0)}\n")
    setting = lambda z: (float(z.split(":")[0]), z.split(":")[1].split("=")[0], int(z.split("=")[1]))
    at, since = [setting(z) for z in a.diag_at], [setting(z) for z in a.diag_from]
    if a.underrun_at is not None:
        since.append((a.underrun_at, "playout_underruns", 1))
    dgaps = [tuple(float(x) for x in z.split(":")) for z in a.diag_gap]
    with open(os.path.join(a.out, "diag-1hz.txt"), "w") as f:
        for i in range(-3, a.urbs // 1000 + 5):
            when = 1000 + i + a.diag_offset
            if a.diag_until is not None and when > 1000 + a.diag_until: continue
            if any(lo < when - 1000 < hi for lo, hi in dgaps): continue
            kv = {} if a.no_wire_keys else dict.fromkeys(("listener1_seq_mismatch", "listener1_stream_interrupted",
                                                          "listener1_media_unlocked"), 0)
            kv.update(dict.fromkeys(("playout_underruns", "playout_placements", "playout_jumps", "usb_in_missed",
                                     "usb_out_missed"), 0))
            kv.update({k: n for s0, k, n in since if when >= 1000 + s0})
            kv.update({k: n for s0, k, n in at if abs(when - 1000 - s0) < 1e-6})
            f.write(f"{when:.2f} " + " ".join(f"{k}={v}" for k, v in kv.items()) + " load 1 1 1\n")


if __name__ == "__main__":
    main()
