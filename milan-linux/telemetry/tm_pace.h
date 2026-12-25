// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_pace.h - a rate with a small burst: how much of something may be spent
// now, and when the next amount may be (design 3.1, 3.5).
//
// The server keeps three: the bytes of the answers, the bytes of the
// refusals, and its own CPU time. Each is a virtual clock that every spend
// moves ahead by amount / rate. Spending is allowed while that clock is less
// than the burst ahead of the real one, so a quiet period earns at most the
// burst, never more:
//
//   spend n -> due += n / rate    allowed now: (now + burst - max(due, now)) x rate
//
// A pure function of the times it is given, so the host test drives it with
// any clock it likes.

#ifndef MILAN_TM_PACE_H
#define MILAN_TM_PACE_H

#include <stdint.h>

struct tm_pace {
	uint64_t per_s;                 // units a second: bytes, or CPU nanoseconds
	int64_t burst_ns;               // how far ahead of now the clock may run
	int64_t due_ns;                 // the virtual clock
};

void tm_pace_init(struct tm_pace *p, uint64_t per_s, int64_t burst_ns);
// The units that may be spent at now.
uint64_t tm_pace_allowed(const struct tm_pace *p, int64_t now_ns);
// Spend units at now; more than allowed is taken from the future.
void tm_pace_spend(struct tm_pace *p, int64_t now_ns, uint64_t units);
// The earliest time at which units may be spent.
int64_t tm_pace_ready_ns(const struct tm_pace *p, int64_t now_ns, uint64_t units);
// The nanoseconds units take at the rate, rounded up; INT64_MAX when that
// does not fit.
int64_t tm_pace_ns(const struct tm_pace *p, uint64_t units);

#endif // MILAN_TM_PACE_H
