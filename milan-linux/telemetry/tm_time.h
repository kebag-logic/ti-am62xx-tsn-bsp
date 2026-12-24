// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_time.h - the two clocks of the exporter: CLOCK_MONOTONIC for every
// deadline and age (the media block's diag times are on it too), and the
// process CPU clock for the limiter's cost of a build.

#ifndef MILAN_TM_TIME_H
#define MILAN_TM_TIME_H

#include <stdint.h>
#include <time.h>

static inline int64_t tm_clock_ns(clockid_t clock)
{
	struct timespec ts;
	clock_gettime(clock, &ts);
	return (int64_t)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static inline int64_t tm_mono_ns(void)
{
	return tm_clock_ns(CLOCK_MONOTONIC);
}

static inline int64_t tm_cpu_ns(void)
{
	return tm_clock_ns(CLOCK_PROCESS_CPUTIME_ID);
}

#endif // MILAN_TM_TIME_H
