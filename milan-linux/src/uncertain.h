// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// uncertain.h - when gPTP time is uncertain, and an input's hold through it.
//
// At a change of the grandmaster the talker and this system take the new time
// one after the other. Until both have it, a stream's timestamps and this
// system's gPTP time can be any distance apart, though the sound itself goes on
// at its pace. The talker says so with tu (IEEE 1722-2016 4.4.4.7). This system
// knows it of its own time (struct own_time): for UNCERTAIN_NS after each
// discontinuity, a step of its clock or another grandmaster. There is always
// one: with no other on the network it is this system itself, whose time is
// steady (gptp_status_grandmaster). So to lose one is a change, not a state.
//
// A locked input then holds (struct hold): no rate and no phase is taken from
// its stream's timestamps, and it stays locked. The hold ends HOLD_END_NS after
// the last uncertain moment (Milan v1.2 Annex B.1 has a listener bridge 5 s).
// One that lasts HOLD_LOST_NS is a lost reference: unlocked, until it ends.
//
//            uncertain                     HOLD_LOST_NS in it
//   HOLD_NONE --------> HOLD_ON ----------------------------> HOLD_LOST
//      ^  ^                |                                     |
//      |  +----------------+  HOLD_END_NS after the last         |
//      +---------------------  uncertain moment -----------------+
//
// Only a change counts. What was already uncertain when the input locked is its
// normal state, until it ends. The end of the talker's tu counts once, as its
// timestamps are others from then on; that of this system's 2 s is no change.
// So a talker that always sets tu can be played, and does not end in HOLD_LOST.
//
// Each thread that receives a stream has its own of both, on CLOCK_MONOTONIC_RAW,
// which no step of gPTP time moves.

#ifndef MILAN_UNCERTAIN_H
#define MILAN_UNCERTAIN_H

#include <stdbool.h>
#include <stdint.h>

#include "gptp_time.h"

#define UNCERTAIN_NS 2000000000ll       // own time, after a discontinuity
#define HOLD_END_NS 5000000000ll        // the hold goes on this long after the last uncertain moment
#define HOLD_LOST_NS 15000000000ll      // the longest good one: 5 s of changes, 2 s of tu after them, and 5 s

// ---- this system's own time

struct own_time {
	bool seen;                      // the counts below were read once
	bool gm_seen;
	uint32_t phc_steps;             // flexptpd's count of the PHC's steps (gptp_phc_steps)
	uint64_t gm_id;
	bool discontinuity;             // one was seen, the last at:
	int64_t at_ns;
	struct gptp_reading last;
};

static inline void own_time_discontinuity(struct own_time *o, int64_t mono)
{
	o->discontinuity = true;
	o->at_ns = mono;
}

// At every reading of the thread. A discontinuity is a step of the PHC, which
// flexptpd counts as it makes it, before the time model takes it, and the
// model's own step: a jump it counted, or one that nobody counted, which shows
// as gPTP time moving further than the monotonic clock by more than a
// re-anchoring does (GPTP_STEP_NS) and more than the clocks' rates can differ
// (GPTP_UNRATED_PPM). Returns how far gPTP time stepped since the last reading,
// 0 for not at all. All of it comes from the one reading, so a step is seen
// whole and once.
static inline int64_t own_time_pass(struct own_time *o, const struct gptp_time *clk, const struct gptp_reading *now)
{
	const uint32_t phc_steps = gptp_phc_steps(clk);
	const int64_t passed = now->mono - o->last.mono;
	const int64_t moved = now->gptp - o->last.gptp - passed;
	const int64_t steady = GPTP_STEP_NS + passed / 1000000 * GPTP_UNRATED_PPM;
	const bool stepped = o->seen && (now->jumps != o->last.jumps || moved > steady || moved < -steady);
	if (stepped || (o->seen && phc_steps != o->phc_steps)) {
		own_time_discontinuity(o, now->mono);
	}
	o->seen = true;
	o->phc_steps = phc_steps;
	o->last = *now;
	return stepped ? moved : 0;
}

// The grandmaster, each time the datapath block is read. The first only says which it is.
static inline void own_time_grandmaster(struct own_time *o, uint64_t gm_id, int64_t mono)
{
	if (o->gm_seen && gm_id != o->gm_id) {
		own_time_discontinuity(o, mono);
	}
	o->gm_seen = true;
	o->gm_id = gm_id;
}

static inline bool own_time_uncertain(const struct own_time *o, int64_t mono)
{
	return o->discontinuity && mono - o->at_ns < UNCERTAIN_NS;
}

// ---- an input's hold

enum hold_state { HOLD_NONE, HOLD_ON, HOLD_LOST };
#define HOLD_BY_TALKER 1u               // tu in the stream's PDUs
#define HOLD_BY_US 2u                   // this system's own time

struct hold {
	uint8_t state;                  // enum hold_state
	uint8_t reason;                 // HOLD_BY_*, of the last uncertain moment; 0 without a hold
	uint8_t normal;                 // HOLD_BY_* that were so when the input locked, and are still: not counted
	int64_t since_ns;               // the hold's first uncertain moment
	int64_t last_ns;                // and its last
};

// At each PDU of the stream, with its tu and this system's own verdict. locked: the input is.
static inline void hold_update(struct hold *h, bool locked, bool tu, bool own, int64_t mono)
{
	const uint8_t is = (uint8_t)((tu ? HOLD_BY_TALKER : 0u) | (own ? HOLD_BY_US : 0u));
	if (h->state != HOLD_NONE && mono - h->last_ns >= HOLD_END_NS) {
		h->state = HOLD_NONE;   // over, before this moment: that is another hold's
		h->reason = 0;
	}
	if (h->state == HOLD_NONE && !locked) {
		h->normal = is;
		return;
	}
	const uint8_t ended = (uint8_t)(h->normal & ~is & HOLD_BY_TALKER);
	const uint8_t counted = (uint8_t)((is & ~h->normal) | ended);
	h->normal &= is;
	if (counted != 0u) {
		if (h->state == HOLD_NONE) {
			h->state = HOLD_ON;
			h->since_ns = mono;
		}
		h->last_ns = mono;
		h->reason = counted;
	}
	if (h->state == HOLD_ON && mono - h->since_ns >= HOLD_LOST_NS) {
		h->state = HOLD_LOST;
	}
}

// ---- as the reports show them

static inline const char *hold_name(uint8_t state)
{
	return state == HOLD_ON ? "hold" : state == HOLD_LOST ? "lost" : "none";
}

static inline const char *hold_reason_name(uint8_t reason)
{
	static const char *const names[] = {"none", "talker_uncertain", "own_time_uncertain", "both_uncertain"};
	return names[reason & (HOLD_BY_TALKER | HOLD_BY_US)];
}

#endif // MILAN_UNCERTAIN_H
