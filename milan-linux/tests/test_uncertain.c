// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_uncertain.c - the hold of an input through uncertain gPTP time
// (uncertain.h), on its own: a PDU every 125 us, its tu and this system's own
// verdict as a case has them, and when the hold is on and lost.

#include <stdio.h>

#include "../src/uncertain.h"

#define NS_MS 1000000ll
#define NS_S 1000000000ll
#define PDU_NS 125000ll

struct span {
	unsigned from_ms, to_ms;
};

struct row {
	const char *what;
	unsigned secs;
	unsigned locked_ms;             // the input locks then
	struct span tu, own;
	unsigned tu_every_ms;           // tu again after this long, for as long; 0: once
	struct span hold, lost;         // expected; {0, 0}: never
	uint8_t reason;                 // of the hold, at its start
};

static const struct row rows[] = {
	{"no uncertain moment", 20, 100, {0, 0}, {0, 0}, 0, {0, 0}, {0, 0}, 0},
	{"tu for 2 s", 20, 100, {5000, 7000}, {0, 0}, 0, {5000, 12000}, {0, 0}, HOLD_BY_TALKER},
	{"own time for 2 s", 20, 100, {0, 0}, {5000, 7000}, 0, {5000, 12000}, {0, 0}, HOLD_BY_US},
	{"the talker 0.5 s before this system", 20, 100, {5000, 7000}, {5500, 7500}, 0, {5000, 12500}, {0, 0}, HOLD_BY_TALKER},
	{"again 4 s after the first: one hold", 30, 100, {5000, 7000}, {11000, 13000}, 0, {5000, 18000}, {0, 0}, HOLD_BY_TALKER},
	{"changes for 5 s, the longest good one", 30, 100, {5000, 12000}, {5000, 10000}, 0, {5000, 17000}, {0, 0}, HOLD_BY_TALKER | HOLD_BY_US},
	{"tu for 20 s: lost after 15 s, over 5 s after it", 40, 100, {5000, 25000}, {0, 0}, 0, {5000, 30000}, {20000, 30000}, HOLD_BY_TALKER},
	{"tu before the lock, and over before it", 20, 3000, {500, 2500}, {0, 0}, 0, {0, 0}, {0, 0}, 0},
	{"tu always, from before the lock", 40, 100, {0, 40000}, {0, 0}, 0, {0, 0}, {0, 0}, 0},
	{"tu from before the lock, until 20 s: its end counts", 40, 100, {0, 20000}, {0, 0}, 0, {20000, 25000}, {0, 0}, HOLD_BY_TALKER},
	{"own time from before the lock, until 2 s: no change", 20, 100, {0, 0}, {0, 2000}, 0, {0, 0}, {0, 0}, 0},
	{"tu always, and own time for 2 s: never lost", 60, 100, {0, 60000}, {15000, 17000}, 0, {15000, 22000}, {0, 0}, HOLD_BY_US},
	{"tu for 0.25 s every 4 s: lost", 40, 100, {5000, 5250}, {0, 0}, 4000, {5000, 0}, {20000, 0}, HOLD_BY_TALKER},
};

static bool in(struct span s, unsigned ms)
{
	return ms >= s.from_ms && ms < s.to_ms;
}

static bool tu_at(const struct row *r, unsigned ms)
{
	return in(r->tu, r->tu_every_ms != 0u && ms >= r->tu.from_ms ? r->tu.from_ms + (ms - r->tu.from_ms) % r->tu_every_ms : ms);
}

static bool near(unsigned got_ms, unsigned want_ms)
{
	return got_ms + 1u >= want_ms && got_ms <= want_ms + 1u;
}

static bool run(const struct row *r)
{
	struct hold h = {0};
	struct span hold = {0, 0}, lost = {0, 0};
	unsigned holds = 0;
	uint8_t reason = 0, was = HOLD_NONE;
	for (int64_t t = 0; t < r->secs * 1000 * NS_MS; t += PDU_NS) {
		const unsigned ms = (unsigned)(t / NS_MS);
		// unlocked while the hold is lost, as the input is
		const bool locked = ms >= r->locked_ms && h.state != HOLD_LOST;
		hold_update(&h, locked, tu_at(r, ms), in(r->own, ms), 1000 * NS_MS + t);
		if (was == HOLD_NONE && h.state != HOLD_NONE) {
			hold.from_ms = ms;
			reason = h.reason;
			holds++;
		}
		if (was != HOLD_LOST && h.state == HOLD_LOST) {
			lost.from_ms = ms;
		}
		if (was == HOLD_LOST && h.state != HOLD_LOST) {
			lost.to_ms = ms;
		}
		if (was != HOLD_NONE && h.state == HOLD_NONE) {
			hold.to_ms = ms;
		}
		was = h.state;
	}
	const bool ok = holds == (r->reason != 0u) && near(hold.from_ms, r->hold.from_ms) && near(hold.to_ms, r->hold.to_ms) &&
			near(lost.from_ms, r->lost.from_ms) && near(lost.to_ms, r->lost.to_ms) && reason == r->reason;
	printf("[%s] %s: %u holds, %u..%u ms (%u..%u), lost %u..%u (%u..%u), reason %s\n", ok ? "PASS" : "FAIL", r->what, holds,
	       hold.from_ms, hold.to_ms, r->hold.from_ms, r->hold.to_ms, lost.from_ms, lost.to_ms, r->lost.from_ms, r->lost.to_ms,
	       hold_reason_name(reason));
	return ok;
}

// This system's own time: which passes and grandmasters are a discontinuity, and how far gPTP time jumped
static bool own_time(void)
{
	static struct gptp_time clk;
	struct own_time o = {0};
	int64_t mono = 1000 * NS_MS;
	bool ok = own_time_pass(&o, &clk, &(struct gptp_reading){.gptp = 5, .mono = mono, .jumps = 3}) == 0;
	own_time_grandmaster(&o, 7, mono);
	ok = ok && !own_time_uncertain(&o, mono);       // the first look says nothing of a change
	mono += NS_MS;
	ok = ok && own_time_pass(&o, &clk, &(struct gptp_reading){.gptp = 5 + NS_MS, .mono = mono, .jumps = 3}) == 0;
	own_time_grandmaster(&o, 7, mono);
	ok = ok && !own_time_uncertain(&o, mono);
	mono += NS_MS;
	ok = ok && own_time_pass(&o, &clk, &(struct gptp_reading){.gptp = 5 + 502 * NS_MS, .mono = mono, .jumps = 4}) == 500 * NS_MS;
	ok = ok && own_time_uncertain(&o, mono + UNCERTAIN_NS - 1) && !own_time_uncertain(&o, mono + UNCERTAIN_NS);
	mono += UNCERTAIN_NS;
	own_time_grandmaster(&o, 8, mono);
	ok = ok && own_time_uncertain(&o, mono);
	mono += UNCERTAIN_NS;
	int64_t gptp = 0;
	(void)own_time_pass(&o, &clk, &(struct gptp_reading){.gptp = gptp, .mono = mono, .jumps = 5});
	// two seconds later the two clocks are 1000 ppm and a re-anchoring apart: the same time, going on
	mono += UNCERTAIN_NS;
	gptp += UNCERTAIN_NS + UNCERTAIN_NS / 1000 + GPTP_STEP_NS;
	ok = ok && own_time_pass(&o, &clk, &(struct gptp_reading){.gptp = gptp, .mono = mono, .jumps = 5}) == 0;
	ok = ok && !own_time_uncertain(&o, mono);
	// steps with no jump counted, forward and back: seen whole
	for (int64_t by = GPTP_STEP_NS + 1; by > -NS_S; by -= NS_S) {
		gptp += by;
		ok = ok && own_time_pass(&o, &clk, &(struct gptp_reading){.gptp = gptp, .mono = mono, .jumps = 5}) == by;
		ok = ok && own_time_uncertain(&o, mono);
		ok = ok && own_time_pass(&o, &clk, &(struct gptp_reading){.gptp = gptp, .mono = mono, .jumps = 5}) == 0;
	}
	printf("[%s] this system's own time: a jump, another grandmaster, a step that nobody counted\n", ok ? "PASS" : "FAIL");
	return ok;
}

// The hold's own times, to the nanosecond
static bool edges(void)
{
	struct hold h = {0};
	const int64_t t0 = 1000 * NS_MS;
	hold_update(&h, true, false, false, t0 - 1);
	hold_update(&h, true, true, false, t0);
	bool ok = h.state == HOLD_ON && h.since_ns == t0;
	for (int64_t t = NS_S; t < HOLD_LOST_NS; t += NS_S) {
		hold_update(&h, true, true, false, t0 + t);
	}
	hold_update(&h, true, true, false, t0 + HOLD_LOST_NS - 1);
	ok = ok && h.state == HOLD_ON;
	hold_update(&h, true, true, false, t0 + HOLD_LOST_NS);
	ok = ok && h.state == HOLD_LOST;
	hold_update(&h, false, false, false, t0 + HOLD_LOST_NS + HOLD_END_NS - 1);
	ok = ok && h.state == HOLD_LOST;
	hold_update(&h, false, false, false, t0 + HOLD_LOST_NS + HOLD_END_NS);
	ok = ok && h.state == HOLD_NONE && h.reason == 0u;
	// no PDU for longer than a hold goes on: the next uncertain moment is a new one's
	hold_update(&h, true, true, false, t0);
	hold_update(&h, true, true, false, t0 + HOLD_LOST_NS);
	ok = ok && h.state == HOLD_ON && h.since_ns == t0 + HOLD_LOST_NS;
	printf("[%s] the hold: lost at 15 s, over 5 s after the last uncertain moment, both exactly\n", ok ? "PASS" : "FAIL");
	return ok;
}

int main(void)
{
	unsigned failures = (own_time() ? 0u : 1u) + (edges() ? 0u : 1u);
	for (unsigned k = 0; k < sizeof rows / sizeof rows[0]; ++k) {
		failures += run(&rows[k]) ? 0u : 1u;
	}
	printf("test_uncertain: %s\n", failures == 0u ? "PASS" : "FAIL");
	return failures == 0u ? 0 : 1;
}
