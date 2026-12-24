#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""hostjitter.py: a host stall detector, read-only, for the USB audio runs.

Every PERIOD (1 ms) it sleeps on CLOCK_MONOTONIC and measures how late it woke. A guest vCPU that is not run
(hypervisor steal) or an IRQ/softirq storm on its CPU shows as a late wake. It also reads /proc/stat steal per CPU
and the xhci interrupt counts once a second.

  hostjitter.py OUT.jsonl SECONDS [--period-ms 1] [--late-ms 2] [--irq xhci]

Lines: {"t": epoch, "ev": "late", "late_ms": x}               one per wake later than --late-ms
       {"t": epoch, "ev": "sec", "wakes": n, "max_late_ms": x, "p999_ms": x, "steal_ms": {cpu: ms}, "irq": {...}}
Run it pinned to a CPU other than the usbiso-ramp reader (taskset -c), SCHED_OTHER: it measures what a normal
task sees.
"""
import json, os, signal, sys, time


def _term(*_):
    raise KeyboardInterrupt


signal.signal(signal.SIGTERM, _term)

a = sys.argv[1:]
if len(a) < 2:
    sys.exit(__doc__)
out, secs = a[0], float(a[1])
opt = {"--period-ms": "1", "--late-ms": "2", "--irq": "xhci"}
i = 2
while i < len(a):
    opt[a[i]] = a[i + 1]; i += 2
period = float(opt["--period-ms"]) / 1000.0
late_thr = float(opt["--late-ms"]) / 1000.0
irqname = opt["--irq"]
HZ = os.sysconf("SC_CLK_TCK")


def steal():
    r = {}
    for l in open("/proc/stat"):
        if l.startswith("cpu") and l[3] != " ":
            f = l.split()
            r[f[0][3:]] = int(f[8])
    return r


def irqs():
    r = {}
    with open("/proc/interrupts") as fh:
        cpus = fh.readline().split()
        for l in fh:
            if irqname in l:
                f = l.split()
                n = f[0].rstrip(":")
                cnt = [int(x) for x in f[1:1 + len(cpus)] if x.isdigit()]
                r[n] = {cpus[k][3:]: c for k, c in enumerate(cnt) if c}
    return r


fo = open(out, "a", buffering=1)
fo.write(json.dumps({"t": time.time(), "ev": "start", "period_ms": period * 1e3, "late_ms": late_thr * 1e3,
                     "cpu_affinity": sorted(os.sched_getaffinity(0)), "hz": HZ}) + "\n")
t_end = time.monotonic() + secs
s0, i0 = steal(), irqs()
lates = []
next_sec = time.monotonic() + 1.0
nxt = time.monotonic() + period
try:
    while True:
        now = time.monotonic()
        if now >= t_end:
            break
        d = nxt - now
        if d > 0:
            time.sleep(d)
        woke = time.monotonic()
        late = woke - nxt
        lates.append(late)
        if late > late_thr:
            fo.write(json.dumps({"t": round(time.time(), 6), "ev": "late", "late_ms": round(late * 1e3, 3)}) + "\n")
        nxt += period
        if woke - nxt > 1.0:  # far behind (long stall): resynchronise, the stall is already logged
            nxt = woke + period
        if woke >= next_sec:
            s1, i1 = steal(), irqs()
            ds = {c: round((s1[c] - s0.get(c, 0)) * 1000.0 / HZ, 1) for c in s1 if s1[c] != s0.get(c, 0)}
            di = {n: {c: v - i0.get(n, {}).get(c, 0) for c, v in m.items() if v != i0.get(n, {}).get(c, 0)}
                  for n, m in i1.items()}
            ls = sorted(lates)
            fo.write(json.dumps({"t": round(time.time(), 3), "ev": "sec", "wakes": len(ls),
                                 "max_late_ms": round(ls[-1] * 1e3, 3) if ls else None,
                                 "p999_ms": round(ls[int(len(ls) * 0.999)] * 1e3, 3) if ls else None,
                                 "steal_ms": ds, "irq": di}) + "\n")
            s0, i0, lates = s1, i1, []
            next_sec += 1.0
except KeyboardInterrupt:
    pass
fo.write(json.dumps({"t": time.time(), "ev": "end"}) + "\n")
