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
	unsigned own_again_ms;          // another discontinuity of this system's time, within `own`; 0: none
	unsigned tu_every_ms;           // tu again after this long, for as long; 0: once
	struct span hold, lost;         // expected; {0, 0}: never
	uint8_t reason;                 // of the hold, at its start
};

static const struct row rows[] = {
	{"no uncertain moment", 20, 100, {0, 0}, {0, 0}, 0, 0, {0, 0}, {0, 0}, 0},
	{"tu for 2 s", 20, 100, {5000, 7000}, {0, 0}, 0, 0, {5000, 12000}, {0, 0}, HOLD_BY_TALKER},
	{"own time for 2 s", 20, 100, {0, 0}, {5000, 7000}, 0, 0, {5000, 12000}, {0, 0}, HOLD_BY_US},
	{"the talker 0.5 s before this system", 20, 100, {5000, 7000}, {5500, 7500}, 0, 0, {5000, 12500}, {0, 0}, HOLD_BY_TALKER},
	{"again 4 s after the first: one hold", 30, 100, {5000, 7000}, {11000, 13000}, 0, 0, {5000, 18000}, {0, 0}, HOLD_BY_TALKER},
	{"changes for 5 s, the longest good one", 30, 100, {5000, 12000}, {5000, 10000}, 0, 0, {5000, 17000}, {0, 0}, HOLD_BY_TALKER | HOLD_BY_US},
	{"tu for 20 s: lost after 15 s, over 5 s after it", 40, 100, {5000, 25000}, {0, 0}, 0, 0, {5000, 30000}, {20000, 30000}, HOLD_BY_TALKER},
	{"tu before the lock, and over before it", 20, 3000, {500, 2500}, {0, 0}, 0, 0, {0, 0}, {0, 0}, 0},
	{"tu always, from before the lock", 40, 100, {0, 40000}, {0, 0}, 0, 0, {0, 0}, {0, 0}, 0},
	{"tu from before the lock, until 20 s: its end counts", 40, 100, {0, 20000}, {0, 0}, 0, 0, {20000, 25000}, {0, 0}, HOLD_BY_TALKER},
	{"own time from before the lock, until 2 s: no change", 20, 100, {0, 0}, {0, 2000}, 0, 0, {0, 0}, {0, 0}, 0},
	{"own time from before the lock, another change in it", 20, 1000, {0, 0}, {500, 3500}, 1500, 0, {1500, 8500}, {0, 0}, HOLD_BY_US},
	{"tu always, and own time for 2 s: never lost", 60, 100, {0, 60000}, {15000, 17000}, 0, 0, {15000, 22000}, {0, 0}, HOLD_BY_US},
	{"tu for 0.25 s every 4 s: lost", 40, 100, {5000, 5250}, {0, 0}, 0, 4000, {5000, 0}, {20000, 0}, HOLD_BY_TALKER},
};

static bool in(struct span s, unsigned ms)
{
	return ms >= s.from_ms && ms < s.to_ms;
}

static bool tu_at(const struct row *r, unsigned ms)
{
	return in(r->tu, r->tu_every_ms != 0u && ms >= r->tu.from_ms ? r->tu.from_ms + (ms - r->tu.from_ms) % r->tu_every_ms : ms);
}

// as own_time_uncertain() says it: when the last discontinuity was, 0 while the time is certain
static int64_t own_at(const struct row *r, unsigned ms)
{
	const unsigned at_ms = r->own_again_ms != 0u && ms >= r->own_again_ms ? r->own_again_ms : r->own.from_ms;
	return in(r->own, ms) ? (1000 + at_ms) * NS_MS : 0;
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
		hold_update(&h, locked, tu_at(r, ms), own_at(r, ms), 1000 * NS_MS + t);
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

// The board's reader at mono: how far it says that gPTP time stepped
static int64_t pass_at(struct own_time *o, const struct gptp_time *g, int64_t mono)
{
	struct gptp_reading r = {.mono = mono};
	gptp_read_at(g, &r);
	return own_time_pass(o, g, &r);
}

// This system's own time, by the time model itself: a discontinuity is what the
// model takes for one, no more and no less, seen once and whole
static bool own_time(void)
{
	static const struct {
		const char *what;
		unsigned points;        // the measurements before it, one a second: two give a rate
		int64_t off;            // the next one's miss
		uint32_t phc_steps;     // flexptpd's count at it
		bool steps;
	} cases[] = {
		{"no rate yet, 40 us off after 1 s: drift", 1, 40000, 0, false},
		{"no rate yet, 1 s off", 1, NS_S, 0, true},
		{"rated, 19 us off: drift", 3, 19000, 0, false},
		{"rated, 21 us off: a step, small as it is", 3, 21000, 0, true},
		{"rated, 1 s back", 3, -NS_S, 0, true},
		{"rated, a step that flexptpd counted, 1 us", 3, 1000, 2, true},
	};
	bool all = true;
	for (unsigned k = 0; k < sizeof cases / sizeof cases[0]; ++k) {
		struct gptp_time g;
		struct own_time o = {0};
		int64_t mono = NS_S;
		gptp_time_init(&g);
		g.phc_fd = 0;           // never read: the test feeds the model
		for (unsigned p = 0; p < cases[k].points; ++p, mono += NS_S) {
			gptp_time_feed(&g, mono, mono + 5 * NS_S, 0);
		}
		int64_t moved = pass_at(&o, &g, mono - 1);
		bool ok = moved == 0 && own_time_uncertain(&o, mono - 1) == 0;
		gptp_time_feed(&g, mono, mono + 5 * NS_S + cases[k].off, cases[k].phc_steps);
		moved = pass_at(&o, &g, mono);
		ok = ok && (own_time_uncertain(&o, mono) == mono) == cases[k].steps;
		ok = ok && (cases[k].steps ? moved >= cases[k].off - 1 && moved <= cases[k].off + 1 : moved == 0);
		ok = ok && pass_at(&o, &g, mono + 1) == 0;
		ok = ok && (own_time_uncertain(&o, mono + UNCERTAIN_NS - 1) != 0) == cases[k].steps && own_time_uncertain(&o, mono + UNCERTAIN_NS) == 0;
		printf("[%s] this system's own time: %s: moved %lld ns\n", ok ? "PASS" : "FAIL", cases[k].what, (long long)moved);
		all = all && ok;
	}
	return all;
}

// Another grandmaster is a discontinuity too; the first one seen is none
static bool grandmaster(void)
{
	struct own_time o = {0};
	own_time_grandmaster(&o, 7, NS_S);
	own_time_grandmaster(&o, 7, 2 * NS_S);
	bool ok = own_time_uncertain(&o, 2 * NS_S) == 0;
	own_time_grandmaster(&o, 8, 3 * NS_S);
	ok = ok && own_time_uncertain(&o, 3 * NS_S) == 3 * NS_S;
	printf("[%s] this system's own time: another grandmaster\n", ok ? "PASS" : "FAIL");
	return ok;
}

// The hold's own times, to the nanosecond
static bool edges(void)
{
	struct hold h = {0};
	const int64_t t0 = 1000 * NS_MS;
	hold_update(&h, true, false, 0, t0 - 1);
	hold_update(&h, true, true, 0, t0);
	bool ok = h.state == HOLD_ON && h.since_ns == t0;
	for (int64_t t = NS_S; t < HOLD_LOST_NS; t += NS_S) {
		hold_update(&h, true, true, 0, t0 + t);
	}
	hold_update(&h, true, true, 0, t0 + HOLD_LOST_NS - 1);
	ok = ok && h.state == HOLD_ON;
	hold_update(&h, true, true, 0, t0 + HOLD_LOST_NS);
	ok = ok && h.state == HOLD_LOST;
	hold_update(&h, false, false, 0, t0 + HOLD_LOST_NS + HOLD_END_NS - 1);
	ok = ok && h.state == HOLD_LOST;
	hold_update(&h, false, false, 0, t0 + HOLD_LOST_NS + HOLD_END_NS);
	ok = ok && h.state == HOLD_NONE && h.reason == 0u;
	// no PDU for longer than a hold goes on: the next uncertain moment is a new one's
	hold_update(&h, true, true, 0, t0);
	hold_update(&h, true, true, 0, t0 + HOLD_LOST_NS);
	ok = ok && h.state == HOLD_ON && h.since_ns == t0 + HOLD_LOST_NS;
	printf("[%s] the hold: lost at 15 s, over 5 s after the last uncertain moment, both exactly\n", ok ? "PASS" : "FAIL");
	return ok;
}

int main(void)
{
	unsigned failures = (own_time() ? 0u : 1u) + (grandmaster() ? 0u : 1u) + (edges() ? 0u : 1u);
	for (unsigned k = 0; k < sizeof rows / sizeof rows[0]; ++k) {
		failures += run(&rows[k]) ? 0u : 1u;
	}
	printf("test_uncertain: %s\n", failures == 0u ? "PASS" : "FAIL");
	return failures == 0u ? 0 : 1;
}
