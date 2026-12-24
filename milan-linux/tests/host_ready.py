#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
"""Whether this host runs a netns script that streams media in real time on time (#150).

The script's daemons run without SCHED_FIFO. Their 125 us ticks hold up only if the
host wakes a thread on time. This wakes every 125 us for SECONDS, on the CPUs and
at the niceness the script itself has, as its daemons will. It measures how late
each wake-up is. Past the limits, the script is refused with this reason, before
any daemon starts: a late failure of the stream checks would be the host's, not
the code's. The defaults pass on an idle host and refuse a loaded one (p99 in
milliseconds). The locked-memory limit is reported, not refused: below what
milan-mediad's mlockall needs, it logs "mlockall: Cannot allocate memory" and runs
unlocked, which these runs allow.

A short check cannot vouch for the whole run, so the script also watches the
host through it (--watch, a wake-up every 1 ms). A run that failed while the
host stalled is refused after it (--verdict, exit 3), with the measurement and
the failures above it. On a host that stayed on time, a failure stays a FAIL.

usage: host_ready.py <script name> [seconds]   before the run: exit 0 ready, 3 refused
       host_ready.py <script name> --watch FILE    through it, until SIGTERM: FILE holds the measurement
       host_ready.py <script name> --verdict FILE  after a failed run: exit 3 if the host stalled, else 1
  NETNS_HOST_CHECK=off  measure and report, never refuse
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


def watch(path: str) -> int:
    def stop(_sig, _frame):
        raise Stop
    signal.signal(signal.SIGTERM, stop)
    p99, worst, line = summary(wakeups(None, WATCH_PERIOD_NS), WATCH_PERIOD_NS)
    with open(path, "w") as fh:
        fh.write(f"{p99} {worst} {line}\n")
    return 0


def verdict(name: str, path: str) -> int:
    try:
        p99, worst, line = open(path).read().rstrip("\n").split(" ", 2)
    except (OSError, ValueError):
        print(f"{name}: FAIL (the host was not watched through the run)")
        return 1
    if stalled(int(p99), int(worst)):
        print(f"{name}: REFUSED after the run: the host woke threads too late through it ({line}; {limits()}). "
              "The failures above are the host's, not the code's: run it on an idle host or on idle CPUs (taskset)")
        return 3
    print(f"{name}: FAIL (the host stayed on time through the run: {line}; {limits()})")
    return 1


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: host_ready.py <script name> [seconds | --watch FILE | --verdict FILE]", file=sys.stderr)
        return 2
    name = sys.argv[1]
    if len(sys.argv) == 4 and sys.argv[2] == "--watch":
        return watch(sys.argv[3])
    if len(sys.argv) == 4 and sys.argv[2] == "--verdict":
        return verdict(name, sys.argv[3])
    seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 2.0
    p99, worst, line = summary(wakeups(seconds), PERIOD_NS)
    what = (f"{line} ({limits()}); {len(os.sched_getaffinity(0))} CPUs, load average {os.getloadavg()[0]:.1f}, "
            f"nice {os.nice(0)}")
    soft, _hard = resource.getrlimit(resource.RLIMIT_MEMLOCK)
    if soft != resource.RLIM_INFINITY and soft < MEMLOCK_WANT:
        print(f"[INFO] {name}: locked-memory limit {soft >> 10} KiB: milan-mediad's mlockall fails and it runs "
              "unlocked (its log's warning)")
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
