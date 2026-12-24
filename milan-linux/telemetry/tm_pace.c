// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_pace.c - see tm_pace.h. The products stay in 64 bits: units under 2^33
// (8 GB, or 8 s of CPU) times 10^9, and a burst of a few seconds times the
// rate (2.5 s x 20 ms a second of CPU, the largest, is under 2^56).

#include "tm_pace.h"

#define NS_PER_S 1000000000ULL

void tm_pace_init(struct tm_pace *p, uint64_t per_s, int64_t burst_ns)
{
	p->per_s = per_s;
	p->burst_ns = burst_ns;
	p->due_ns = 0;
}

static int64_t later(int64_t a, int64_t b)
{
	return a > b ? a : b;
}

uint64_t tm_pace_allowed(const struct tm_pace *p, int64_t now_ns)
{
	int64_t room = now_ns + p->burst_ns - later(p->due_ns, now_ns);
	return room <= 0 ? 0u : (uint64_t)room * p->per_s / NS_PER_S;
}

int64_t tm_pace_ns(const struct tm_pace *p, uint64_t units)
{
	return (int64_t)((units * NS_PER_S + p->per_s - 1u) / p->per_s);
}

void tm_pace_spend(struct tm_pace *p, int64_t now_ns, uint64_t units)
{
	p->due_ns = later(p->due_ns, now_ns) + tm_pace_ns(p, units);
}

int64_t tm_pace_ready_ns(const struct tm_pace *p, int64_t now_ns, uint64_t units)
{
	// allowed(t) >= units once due + units / rate <= t + burst
	return later(now_ns, later(p->due_ns, now_ns) + tm_pace_ns(p, units) - p->burst_ns);
}
