#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""synth-usbmon.py: a synthetic usbmon capture (pcap, LINKTYPE 220 = USB_LINUX_MMAPPED) of the bridge's audio
IN endpoint, with one known defect, to test usbiso-ramp on the desk. Also writes the ALSA side's ramp.json and
the truth.

Device bus 3 dev 14, ep 0x82, 1 ms URBs of 8 packets of 6 frames (32 ch x 4 bytes), tm-ramp on ch 8-15:
ch 8+c = (k mod 2^(32-B)) * 2^B + c, B = --ramp-bits (5: the test ramp, 3: milan-mediad -S's). A second device
(dev 8) completes a 1500-byte bulk URB every ms.
Scenarios (defect at URB 1500 of 3000):
  clean       none
  devlate     packets 3, 4 empty (length 0, status 0), their 12 frames lost: the bridge answered empty; the gadget
              timing shows a 600 us late IN completion and 2 -EXDEV after it (the bridge confirmed)
  hostskip    the same USB view as devlate, but the gadget's completions all ran on time: 2 -EXDEV on time
              (the host did not poll; the empty packets are the host's report)
  devlate_noloss packets 3, 4 empty, NO frame lost (the data comes later): the bridge late, nothing lost
  internal    full packets, the ramp jumps +12 at packet 3: lost inside the bridge
  hostmiss    packets 3, 4 status -18 (missed service), length 0, 12 frames lost: host
  sfgap       URB 1500 starts 16 microframes late (the host's ring ran dry), 12 frames lost at its packet 0: host
  ringdry     the host submits URBs 1490-1499 only 0.2 ms after URB 1489 completed (its ring ran dry), the start
              frames carry no jump (an xHCI without contiguous frame IDs), 12 frames lost at URB 1490 packet 0: host
  hostsw      USB clean; only the ALSA side loses 12 frames: host software
  sevenframe  every 100th URB's packet 7 holds 7 frames; no defect
usage: synth-usbmon.py --scenario NAME --out DIR [--ramp-bits B]
       (writes DIR/usb.pcap, DIR/ramp.json, DIR/truth.json, DIR/gadget.txt)"""
import argparse, json, os, struct

HDR = struct.Struct("<QBBBBHbbqiiIIiiiiII")
assert HDR.size == 64
DESC = struct.Struct("<iIII")
CH, FSZ, MAXP = 32, 128, 896
WRAP = STEP = 0
T0 = 1797913000.0


def frame(k):
    v = [0] * CH
    if k is not None:
        for c in range(8):
            v[8 + c] = ((k % WRAP) * STEP + c) & 0xffffffff
    return struct.pack("<32I", *v)


EVS = []                     # (time, record): written sorted by time, as usbmon delivers them


def rec(f, t, hdr, body=b""):
    data = HDR.pack(*hdr) + body
    EVS.append((t, len(EVS), struct.pack("<IIII", int(t), int(round((t % 1) * 1e6)) % 1000000, len(data), len(data)) + data))


def main():
    global WRAP, STEP
    ap = argparse.ArgumentParser(); ap.add_argument("--scenario", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--ramp-bits", type=int, choices=(3, 5), default=5)
    a = ap.parse_args(); s = a.scenario; os.makedirs(a.out, exist_ok=True)
    WRAP = 1 << (32 - a.ramp_bits); STEP = 1 << a.ramp_bits
    f = open(os.path.join(a.out, "usb.pcap"), "wb")
    f.write(struct.pack("<IHHiIII", 0xa1b2c3d4, 2, 4, 0, 0, 262144, 220))
    k = 1000                     # next ramp counter the board sends
    alsa = []                    # frames as the host ALSA capture would get them (counters, None = silence)
    truth = {"scenario": s, "disc": [], "zlp": [], "pkterr": [], "sfgap": []}
    sf_off = 0
    for u in range(3000):
        t = T0 + u / 1000
        uid = 0xffff000000000000 + u
        ts = t - 0.010                      # the host keeps about 10 URBs queued
        if s == "ringdry" and 1490 <= u <= 1499: ts = T0 + 1.4901
        rec(f, ts, (uid, ord("S"), 0, 0x82, 14, 3, -1, ord("<"), int(ts), int(round((ts % 1) * 1e6)) % 1000000, -115,
                   8 * MAXP, 8 * 16, 0, 8, 1, -1, 0x2, 8), b"".join(DESC.pack(-18, i * MAXP, MAXP, 0) for i in range(8)))
        if u == 1500 and s == "sfgap":
            sf_off = 16; truth["sfgap"].append(u)
        descs, body = [], bytearray()
        for p in range(8):
            n, st = 6, 0
            if s == "sevenframe" and u % 100 == 0 and p == 7: n = 7
            if u == 1500 and p in (3, 4) and s in ("devlate", "hostskip", "devlate_noloss", "hostmiss"):
                n = 0; truth["zlp" if s != "hostmiss" else "pkterr"].append([u, p])
                if s == "hostmiss": st = -18
                if s != "devlate_noloss": k += 6
            if u == 1500 and p == 3 and s == "internal": k += 12; truth["disc"].append({"urb": u, "pkt": p, "step": 12})
            if u == 1500 and p == 0 and s == "sfgap": k += 12; truth["disc"].append({"urb": u, "pkt": p, "step": 12})
            if u == 1490 and p == 0 and s == "ringdry": k += 12; truth["disc"].append({"urb": u, "pkt": p, "step": 12})
            if u == 1500 and p == 5 and s in ("devlate", "hostskip", "hostmiss"): truth["disc"].append({"urb": u, "pkt": p, "step": 12})
            fr = []
            for _ in range(n):
                kk = k if u >= 20 else None
                fr.append(kk); k += 1 if u >= 20 else 0
            off = p * MAXP
            if len(body) < off: body += bytes(off - len(body))
            payload = b"".join(frame(x) for x in fr)
            body[off:off + len(payload)] = payload
            descs.append((st, off, len(payload)))
            alsa += fr
        last = max((o + l for _, o, l in descs if l), default=0)
        body = bytes(body[:last])
        errc = sum(1 for d in descs if d[0])
        hdr = (uid, ord("C"), 0, 0x82, 14, 3, -1, 0, int(t + 0.0009), int(round(((t + 0.0009) % 1) * 1e6)) % 1000000, 0,
               sum(d[2] for d in descs), 16 * 8 + len(body), errc, 8, 1, (8 * u + sf_off) % 16384, 0x2, 8)
        rec(f, t + 0.0009, hdr, b"".join(DESC.pack(st, o, l, 0) for st, o, l in descs) + body)
        rec(f, t + 0.0005, (0xeeee000000000000 + u, ord("C"), 3, 0x81, 8, 3, -1, 0, int(t), int(round((t % 1) * 1e6)) % 1000000,
                            0, 1500, 0, 0, 0, 0, 0, 0, 0))
    for _, _, b in sorted(EVS):
        f.write(b)
    f.close()
    # the ALSA view: the same frames (silence before the ramp), except hostsw drops 12 frames at URB ~1500
    if s == "hostsw":
        cut = alsa.index(1000 + 1500 * 48 - 20 * 48 + 24)
        del alsa[cut:cut + 12]; truth["disc"].append({"alsa_only": True, "step": 12})
    defects, exp = [], None
    for i, x in enumerate(alsa):
        if x is None: continue
        if exp is not None and x != exp:
            st = ((x - exp + WRAP // 2) % WRAP) - WRAP // 2
            defects.append([round(T0 + i / 48000 + 0.2, 3), i, "discontinuities", st, exp, x])
        exp = (x + 1) % WRAP
    json.dump({"wire": {"defects": defects, "discontinuities": len(defects)}}, open(os.path.join(a.out, "ramp.json"), "w"))
    json.dump(truth, open(os.path.join(a.out, "truth.json"), "w"))
    # the gadget's DIAG snapshots, one per second; board mono = host epoch - T0 + 1000 s
    late = s == "devlate"; ontime = s == "hostskip"
    with open(os.path.join(a.out, "gadget.txt"), "w") as g:
        for i in range(5):
            th = T0 - 0.5 + i; mono = int((th - T0 + 1000) * 1e9); after = 2 if late and th > T0 + 1.5 else 0
            on = 2 if ontime and th > T0 + 1.5 else 0
            g.write(f"=== {th:.6f}\nUAC_DIAG v=1 start_ns=1 mono_ns={mono}\nep=usb_in status=0 count=0 last_ns=0\n")
            if after or on: g.write(f"ep=usb_in status=-18 count={after + on} last_ns={int((1001.5009) * 1e9)}\n")
            g.write(f"UAC_IN_TIMING v=1 mono_ns={mono} max_gap_ns={600000 if after else 130000} late_ns=300000 window_ns=1000000\n")
            g.write(f"exdev_after_gap={after} exdev_on_time={on}\n")
            if after:
                g.write(f"rec t_ns={int(1001.5005e9)} gap_ns=600000 status=0\n")
                for k in (1, 2): g.write(f"rec t_ns={int(1001.5005e9) + k * 1000} gap_ns=1000 status=-18\n")
            if on:
                for k in (1, 2): g.write(f"rec t_ns={int(1001.5009e9) + k * 125000} gap_ns=125000 status=-18\n")


if __name__ == "__main__":
    main()
