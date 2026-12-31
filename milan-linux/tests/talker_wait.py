#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
"""The talker's own runnable waiting time; a proven host delay is never PASS."""
import json
import os
from pathlib import Path
import signal
import sys
import time

SLOT = 125_000
PERIOD = 250_000


def need(condition, reason):
    if not condition:
        raise ValueError(reason)


def watch(pid, output):
    rows, errors, stopped = [], [], []
    signal.signal(signal.SIGTERM, lambda *_: stopped.append(True))
    start, cpu_start = time.monotonic_ns(), time.process_time_ns()
    try:
        os.sched_setaffinity(0, {int(os.environ['TALKER_WATCH_CPU'])})
        tasks = [p for p in Path(f'/proc/{pid}/task').iterdir() if (p/'comm').read_text().strip() == 'milan-talker']
        need(len(tasks) == 1, 'no unique talker thread')
        target = start
        with (tasks[0]/'schedstat').open('rb', buffering=0) as source:
            while not stopped and time.monotonic_ns()-start < 120_000_000_000:
                before, tai = time.monotonic_ns(), time.clock_gettime_ns(time.CLOCK_TAI)
                source.seek(0)
                counters = list(map(int, source.read().split()))
                after = time.monotonic_ns()
                need(len(counters) == 3 and min(counters) >= 0, 'malformed task counters')
                rows.append([len(rows), before, tai, after, counters[1]])
                target += PERIOD
                if target <= after:
                    target += ((after-target)//PERIOD+1)*PERIOD
                time.sleep(max(0, target-time.monotonic_ns())/1e9)
    except (OSError, ValueError, KeyError) as error:
        errors.append(type(error).__name__)
    if not stopped:
        errors.append('watch ended before the capture')
    cpu_ns, elapsed_ns = time.process_time_ns()-cpu_start, time.monotonic_ns()-start
    print(f'talker task watcher: {len(rows)} samples, {100*cpu_ns/elapsed_ns:.2f}% of one CPU', flush=True)
    Path(output).write_text(json.dumps(dict(rows=rows, count=len(rows), errors=errors,
        cpu_ns=cpu_ns, elapsed_ns=elapsed_ns))+'\n')


def interval(rows, count, gap, other_fault=False):
    if other_fault or len(rows) != count or len(rows) < 2:
        return None
    if any(len(r) != 5 or r[0] != i or any(type(x) is not int for x in r) for i, r in enumerate(rows)):
        return None
    if any(not a[1] < b[1] <= a[1]+5_000_000 or b[4] < a[4] for a, b in zip(rows, rows[1:])):
        return None
    if any(not r[1] <= r[3] <= r[1]+5_000_000 or r[4] < 0 for r in rows):
        return None
    # One common offset must fit all read brackets; clock uncertainty shrinks the proof.
    low, high = max(r[2]-r[3] for r in rows), min(r[2]-r[1] for r in rows)
    if low > high:
        return None
    h, k, n = gap['h'], gap['k'], gap['missing']
    if not 0 < n < 256 or k['present']-h['present'] != (n+1)*SLOT:
        return None
    deadlines = [h['present']+i*SLOT-SLOT for i in range(1, n+1)]
    for a, b in zip(rows, rows[1:]):
        waited = b[4]-a[4]
        # Later waits total at most the observation interval: this earlier interval is proven.
        start, end = b[3]-waited, a[1]
        if not start <= deadlines[0]-high <= deadlines[0]-low <= end or end > k['receive']-high:
            continue
        tail = [d for d in deadlines if not start <= d-high <= d-low <= end]
        allowance = (b[3]-a[1]+SLOT-1)//SLOT
        if len(tail) <= allowance and all(end <= d-high <= d-low <= k['receive']-high for d in tail):
            return dict(waited_ns=waited, proven_ns=end-start, tail=len(tail), allowance=allowance)
    return None


def packet_gaps(path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]/'validation/pb2-tsn'))
    import avtplib as A
    previous, frame, gaps = None, 0, []
    for received, _wire, packet in A.iter_avtp(str(path)):
        if packet.subtype != 2:
            continue
        current = dict(present=received+A.s32(packet.avtp_ts-(received & 0xffffffff)), receive=received)
        if previous is not None:
            missing = (packet.seq-previous[0]-1) & 255
            if missing:
                gaps.append((dict(h=previous[1], k=current, missing=missing), frame))
        previous = packet.seq, current
        frame += 6                       # this case checks six sample frames per PDU
    return gaps


def grade(directory, counters):
    data = {n: json.loads((directory/f'{n}.json').read_text()) for n in ('wait', 'aaf', 'ramp')}
    gaps = packet_gaps(directory/'talker.pcap')
    need(len(gaps) == 1, 'not exactly one packet gap')
    gap, frame = gaps[0]
    aaf, ramp, wait = data['aaf'], data['ramp'], data['wait']
    streams = [s for s in aaf['streams'] if 'stream_id' in s]   # the analyzer also summarizes CRF traffic
    need(len(streams) == 1, 'not exactly one audio stream')
    stream, missing, dropped = streams[0], gap['missing'], ramp['dropped_frames']
    need(aaf['failures'] == [f"stream {stream['stream_id']}: 1 sequence gaps ({missing} frames missing) > 0"],
         'another packet failure')
    need(ramp['failures'] == [f'{dropped} dropped frames'] and ramp['events_total'] == len(ramp['events']) == 1,
         'another audio failure')
    event = ramp['events'][0]
    need(event['kind'] == 'drop' and event['frame'] == frame and event['frames'] == dropped, 'audio loss elsewhere')
    u0, o0, u1, o1 = counters
    need(u0 == u1 and 0 < dropped == o1-o0, 'loss does not match the application counters')
    need(not wait['errors'], 'task waiting evidence unavailable')
    proof = interval(wait['rows'], wait['count'], gap)
    need(proof is not None, 'no proven scheduling interval covers the gap')
    print(f"talker wait: {proof['waited_ns']} ns added; {proof['proven_ns']} ns proven; "
          f"{proof['tail']} tail deadlines, allowance {proof['allowance']}")
    print('talker: NO VERDICT (proven host scheduling delay; rerun must pass)')
    return 3


if __name__ == '__main__':
    try:
        mode, *args = sys.argv[1:]
        if mode == 'run':
            cpus = sorted(os.sched_getaffinity(0))
            need(len(cpus) >= 2, 'two CPUs needed for the separate task watcher')
            os.environ['TALKER_WATCH_CPU'] = str(cpus[-1])
            os.sched_setaffinity(0, cpus[:-1])
            os.execvp(args[0], args)
        elif mode == 'watch':
            watch(int(args[0]), args[1])
        elif mode == 'grade':
            sys.exit(grade(Path(args[0]), list(map(int, args[1:]))))
        else:
            raise ValueError('unknown operation')
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        reason = str(error) if isinstance(error, ValueError) else type(error).__name__
        print(f'talker wait: {reason}; FAIL')
        sys.exit(1)
