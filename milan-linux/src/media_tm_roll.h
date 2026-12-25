// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm_roll.h - what milan-mediad's main thread does for media_tm.h: it
// makes the block before the media threads start, and every 100 ms takes what
// they measured, rolls the windows and publishes them.

#ifndef MILAN_MEDIA_TM_ROLL_H
#define MILAN_MEDIA_TM_ROLL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "loop_prof.h"
#include "media_clock.h"
#include "media_tm_thread.h"

struct mtm_settings {
	bool talks;                                     // a talker measures
	int64_t lead_ns, fixed_delay_ns, late_ns;       // talker.h struct talker_cfg's
	unsigned inputs;                                // the listener's, 0 without one
	int64_t guard_ns, stop_ns;                      // playout.h playout_lead_ns, listener.h interrupt_ns
	bool loops;                                     // milan-mediad -Z
};

// DIAG is on, and AVB_MEDIA_TELEMETRY is not 0
bool media_tm_requested(void);
// Before the media threads start: their memory touched, and the block made
// beside the media block `media_name`. False when there is none (errno); the
// plain threads run then. `log` takes the faults' lines.
bool media_tm_start(const char *media_name, const struct mtm_settings *set, void (*log)(int, const char *, ...));
// No telemetry in this run: a block that an earlier run left goes
void media_tm_remove(const char *media_name);
// The media clock before and after media_clock_follow: a tracking step's
// size is its error. A restart, another reference or another run is none.
void media_tm_clock(const struct media_clock *was, const struct media_clock *is, int64_t now);
// Every 100 ms, and once more after the threads have ended. A loop is NULL
// without the loops or without its thread; `now` is CLOCK_MONOTONIC.
void media_tm_roll(const struct loop_prof *talker_loop, const struct loop_prof *listener_loop, int64_t now,
		   int64_t gptp_now);

#endif // MILAN_MEDIA_TM_ROLL_H
