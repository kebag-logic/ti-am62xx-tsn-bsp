# A delayed host can refuse the talker check

Level: Developer.

A missing packet still fails.

One gap may instead return **NO VERDICT**, exit 3, when the actual sending thread demonstrably waited for a CPU across the missing slot deadlines.

This is not a pass: repeat the complete case and obtain a pass.

Every other assertion must pass, the audio drop must occur at that packet gap, and its size must equal the application overrun counter change.

The watcher reserves one CPU from the caller’s allowed set.

Without privileges, it samples the sending thread’s `schedstat` waiting counter every 0.25 ms, with monotonic and TAI clock stamps around each read.

Samples stay in memory until recording ends.

A measured run used 4.53% of that CPU.

The application uses the remaining CPUs; neither its code nor its scheduling policy changes.

For successive observations at `s_i` and `s_j`, let `L` be the increase in waiting time.

At most one wait was already underway at `s_i`; later waits total at most `s_j - s_i`.

Thus the whole interval `[s_j - L, s_i]` is proven waiting time.

Read brackets and a common TAI-to-monotonic offset shrink this interval rather than enlarge it.

A clock discontinuity that prevents a common offset refuses the explanation.

```text
s_j - L                   s_i              s_j
   |---- proven waiting ----|-- read interval --|
             first missing deadline
```

A missing slot’s deadline is its presentation time minus 125 us.

The first missing deadline must lie wholly inside the proven interval.

All later missing deadlines must also lie there, except a tail before the next received packet: its count is bounded by the observation interval divided by 125 us, rounded up.

The report prints added waiting time, proven duration, tail count and allowance.

It does not infer an upper bound on the actual wait.

Unreadable counters, missing indexed samples, decreasing counters, or any sample interval over 5 ms leave the gap as FAIL.

Two gaps, another packet or audio failure, an underrun, or mismatched loss counters also remain FAIL.

A clean run still requires every original check to pass; unavailable waiting evidence cannot excuse a failed run.

To modify the rule, first write its arithmetic and keep the original recordings and verdicts.

Check a proven hold, an omitted send, an omission during a short hold that misses the first deadline, a second gap, and a missing sample.

The focused checks are registered before timing checks in the normal build.

Changing the sampling period affects observer cost and proof resolution; it must not relax stream limits or turn a refusal into a pass.

The kernel documents the counter fields in [Scheduler statistics](https://docs.kernel.org/scheduler/sched-stats.html). [Task accounting](https://github.com/torvalds/linux/blob/v6.18/kernel/sched/stats.h) and [availability](https://github.com/torvalds/linux/blob/v6.18/include/linux/sched/stat.h) show why `CONFIG_SCHED_INFO` is needed and when waiting time is added.

No trace instance or system-wide scheduler setting is required.