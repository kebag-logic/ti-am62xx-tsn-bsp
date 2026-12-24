// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_budget.h - the process's CPU budget and its pauses (design 3.1, 5.1).
//
// Each look counts the CPU the process used since the last one. Over its
// budget the loop pauses until it has earned resume_ns of CPU back. The end
// is set when the pause begins and kept: a pause looked at again on each
// wake-up would never end, since each look spends the little the sleep
// before it earned.
//
//   look -> over budget? -> pause: end = when resume_ns is earned -> resume at end
//
// A pure function of the times and CPU readings it is given, so the unit
// test drives it with a clock of its own. Any origin from 0 up will do: the
// times only need to grow. An end past INT64_MAX is held there, so a clock
// must stay below INT64_MAX by the debt: CLOCK_MONOTONIC in ns takes 292
// years to reach it.

#ifndef MILAN_TM_BUDGET_H
#define MILAN_TM_BUDGET_H

#include <stdbool.h>
#include <stdint.h>

#include "tm_pace.h"

struct tm_budget {
	struct tm_pace pace;            // the CPU the process may spend
	int64_t resume_ns;              // the CPU a pause earns back before it ends
	int64_t cpu_seen_ns;            // the process's CPU clock at the last look
	bool paused;                    // a pause has begun and not ended
	int64_t started_ns;             // when it began
	int64_t end_ns;                 // when it ends, set when it began
};

// cpu_ns: the process's CPU clock now.
void tm_budget_init(struct tm_budget *b, uint64_t cpu_per_s, int64_t burst_ns, int64_t resume_ns, int64_t cpu_ns);
// Counts the CPU used since the last look. Over the budget, a pause begins
// at now, and *began says so. While a pause holds: its end, as set when it
// began. 0: none, or the pause is over, which tm_budget_resume then ends.
int64_t tm_budget_pause_until(struct tm_budget *b, int64_t now_ns, int64_t cpu_ns, bool *began);
bool tm_budget_paused(const struct tm_budget *b);
// The pause ends at now: how long it lasted. 0 when none was in progress.
int64_t tm_budget_resume(struct tm_budget *b, int64_t now_ns);

#endif // MILAN_TM_BUDGET_H
