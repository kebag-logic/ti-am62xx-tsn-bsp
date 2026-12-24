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
// test drives it with a clock of its own.

#ifndef MILAN_TM_BUDGET_H
#define MILAN_TM_BUDGET_H

#include <stdbool.h>
#include <stdint.h>

#include "tm_pace.h"

struct tm_budget {
	struct tm_pace pace;            // the CPU the process may spend
	int64_t resume_ns;              // the CPU a pause earns back before it ends
	int64_t cpu_seen_ns;            // the process's CPU clock at the last look
	int64_t started_ns;             // a pause in progress since then; 0: none
	int64_t end_ns;                 // and when it ends, set when it began
};

// cpu_ns: the process's CPU clock now.
void tm_budget_init(struct tm_budget *b, uint64_t cpu_per_s, int64_t burst_ns, int64_t resume_ns, int64_t cpu_ns);
// Counts the CPU used since the last look. When a pause should hold at
// now: its end, which a pause in progress keeps. 0: none.
int64_t tm_budget_pause_until(struct tm_budget *b, int64_t now_ns, int64_t cpu_ns);
// The pause begins at now, unless one is in progress: whether it is new.
bool tm_budget_begin(struct tm_budget *b, int64_t now_ns);
bool tm_budget_paused(const struct tm_budget *b);
// The pause in progress ends at now: how long it lasted.
int64_t tm_budget_resume(struct tm_budget *b, int64_t now_ns);

#endif // MILAN_TM_BUDGET_H
