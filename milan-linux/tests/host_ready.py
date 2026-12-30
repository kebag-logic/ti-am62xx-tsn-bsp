#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Whether this host runs a netns script that streams media in real time on time (#150).

The script's daemons run without SCHED_FIFO. Their 125 us ticks hold up only if the
host wakes a thread on time. This wakes every 125 us for SECONDS, on the CPUs and
at the niceness the script itself has, as its daemons will. It measures how late
each wake-up is. Past the limits, the script is refused with this reason (exit 3),
before any daemon starts. A refusal is the only outcome the host decides.

A short check cannot vouch for the whole run, so the script also watches the
host through it (--watch, a wake-up every 1 ms). After a failed run, --report
prints that measurement beside the failures, as context: the run is a FAIL
(exit 1) whatever the host did, since only a timing check can fail for a stall,
and a code defect can stall the host too.

The locked-memory limit is reported, not refused: below what milan-mediad's
mlockall needs, the daemon may run unlocked (its log says whether it did).

usage: host_ready.py <script name> [seconds]   before the run: exit 0 ready, 3 refused
       host_ready.py <name> --cpus N               before the first of them: refused on fewer than N CPUs (exit 3)
       host_ready.py <script name> --watch FILE    through it, until SIGTERM: FILE holds the measurement
       host_ready.py <script name> --report FILE   after a failed run: the measurement, as context (exit 0)
  NETNS_HOST_CHECK=off  measure, count and report before the run, never refuse
  NETNS_WAKEUP_P99_US   the limit on the 99th percentile (200)
  NETNS_WAKEUP_MAX_US   the limit on the latest wake-up (5000)
"""
import os
import resource
import signal
import sys
import time

PERIOD_NS = 125_000
WATCH_PERIOD_NS = 1_000_000  # through the run: lighter, and still sees every stall of a millisecond
MEMLOCK_WANT = 64 << 20


class Stop(Exception):
    pass


def wakeups(seconds: float | None, period_ns: int = PERIOD_NS) -> list[int]:
    """Each wake-up's lateness in ns against an absolute grid, for `seconds`, or until SIGTERM."""
    late = []
    t = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
    n = None if seconds is None else int(seconds * 1e9 / period_ns)
    try:
        while n is None or len(late) < n:
            t += period_ns
            now = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
            if t > now:
                time.sleep((t - now) / 1e9)
            woke = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
            late.append(woke - t)
            if woke - t > period_ns:
                t = woke  # one stall counts once, not once for each tick it covers
    except Stop:
        pass
    return sorted(late)


def summary(late: list[int], period_ns: int) -> tuple[int, int, str]:
    """The 99th percentile and the latest wake-up in us, and the line that says them."""
    if not late:
        return 0, 0, "no wake-up measured"
    p99 = late[int(0.99 * (len(late) - 1))] // 1000
    worst = late[-1] // 1000
    return p99, worst, f"{len(late)} wake-ups every {period_ns // 1000} us: p99 {p99} us, max {worst} us late"


def stalled(p99: int, worst: int) -> bool:
    return (p99 > int(os.environ.get("NETNS_WAKEUP_P99_US", "200"))
            or worst > int(os.environ.get("NETNS_WAKEUP_MAX_US", "5000")))


def limits() -> str:
    return (f"limits {os.environ.get('NETNS_WAKEUP_P99_US', '200')}, "
            f"{os.environ.get('NETNS_WAKEUP_MAX_US', '5000')}")


def enough_cpus(name: str, want: int) -> int:
    """Whether the scripts have CPUs enough for their own processes, which wait for each other otherwise."""
    have = len(os.sched_getaffinity(0))
    if have >= want:
        print(f"[INFO] {name}: {have} CPUs, {want} needed")
        return 0
    what = (f"it needs {want} CPUs and has {have}: on fewer, its own processes wait for each other, "
            "and packets due every 125 us are left out")
    if os.environ.get("NETNS_HOST_CHECK") == "off":
        print(f"[INFO] {name}: run anyway (NETNS_HOST_CHECK=off): {what}")
        return 0
    print(f"{name}: REFUSED, {what}. NETNS_HOST_CHECK=off runs it anyway")
    return 3


def watch(path: str) -> int:
    def stop(_sig, _frame):
        # once: a script past its time limit has two of them sent here, its own stop_watch and the limit's
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise Stop
    signal.signal(signal.SIGTERM, stop)
    p99, worst, line = summary(wakeups(None, WATCH_PERIOD_NS), WATCH_PERIOD_NS)
    with open(path, "w") as fh:
        fh.write(f"{p99} {worst} {line}\n")
    return 0


def report(name: str, path: str) -> int:
    try:
        p99, worst, line = open(path).read().rstrip("\n").split(" ", 2)
    except (OSError, ValueError):
        print(f"[INFO] {name}: the host was not watched through the run")
        return 0
    if stalled(int(p99), int(worst)):
        print(f"[INFO] {name}: the host woke threads late through the run ({line}; {limits()}). This is the "
              "measurement only: it does not tell which failure above, if any, the stall caused")
    else:
        print(f"[INFO] {name}: the host stayed on time through the run ({line}; {limits()})")
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: host_ready.py <script name> [seconds | --cpus N | --watch FILE | --report FILE]", file=sys.stderr)
        return 2
    name = sys.argv[1]
    if len(sys.argv) == 4 and sys.argv[2] == "--cpus":
        return enough_cpus(name, int(sys.argv[3]))
    if len(sys.argv) == 4 and sys.argv[2] == "--watch":
        return watch(sys.argv[3])
    if len(sys.argv) == 4 and sys.argv[2] == "--report":
        return report(name, sys.argv[3])
    seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 2.0
    p99, worst, line = summary(wakeups(seconds), PERIOD_NS)
    what = (f"{line} ({limits()}); {len(os.sched_getaffinity(0))} CPUs, load average {os.getloadavg()[0]:.1f}, "
            f"nice {os.nice(0)}")
    soft, _hard = resource.getrlimit(resource.RLIMIT_MEMLOCK)
    if soft != resource.RLIM_INFINITY and soft < MEMLOCK_WANT:
        print(f"[INFO] {name}: locked-memory limit {soft >> 10} KiB, under the {MEMLOCK_WANT >> 20} MiB "
              "milan-mediad locks: its mlockall may fail and leave it unlocked (its log says so)")
    if not stalled(p99, worst):
        print(f"[INFO] {name}: host ready: {what}")
        return 0
    if os.environ.get("NETNS_HOST_CHECK") == "off":
        print(f"[INFO] {name}: host not ready, run anyway (NETNS_HOST_CHECK=off): {what}")
        return 0
    print(f"{name}: REFUSED, the host wakes threads too late for a real-time stream without SCHED_FIFO: {what}. "
          "Run it on an idle host or on idle CPUs (taskset), or NETNS_HOST_CHECK=off to run anyway")
    return 3


if __name__ == "__main__":
    sys.exit(main())
