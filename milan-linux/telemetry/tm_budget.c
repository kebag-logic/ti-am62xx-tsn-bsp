// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_budget.c - see tm_budget.h.

#include "tm_budget.h"

void tm_budget_init(struct tm_budget *b, uint64_t cpu_per_s, int64_t burst_ns, int64_t resume_ns, int64_t cpu_ns)
{
	tm_pace_init(&b->pace, cpu_per_s, burst_ns);
	b->resume_ns = resume_ns;
	b->cpu_seen_ns = cpu_ns;
	b->started_ns = 0;
	b->end_ns = 0;
}

int64_t tm_budget_pause_until(struct tm_budget *b, int64_t now_ns, int64_t cpu_ns)
{
	tm_pace_spend(&b->pace, now_ns, (uint64_t)(cpu_ns - b->cpu_seen_ns));
	b->cpu_seen_ns = cpu_ns;
	if (b->started_ns != 0) {
		return now_ns < b->end_ns ? b->end_ns : 0;      // its end, as set when it began
	}
	if (tm_pace_allowed(&b->pace, now_ns) > 0) {
		return 0;
	}
	b->end_ns = tm_pace_ready_ns(&b->pace, now_ns, (uint64_t)b->resume_ns);
	return b->end_ns;
}

bool tm_budget_begin(struct tm_budget *b, int64_t now_ns)
{
	if (b->started_ns != 0) {
		return false;
	}
	b->started_ns = now_ns;
	return true;
}

bool tm_budget_paused(const struct tm_budget *b)
{
	return b->started_ns != 0;
}

int64_t tm_budget_resume(struct tm_budget *b, int64_t now_ns)
{
	int64_t paused = now_ns - b->started_ns;
	b->started_ns = 0;
	return paused;
}
