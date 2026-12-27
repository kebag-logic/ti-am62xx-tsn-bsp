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

#include "loop.h"
#include "media_clock.h"
#include "media_tm.h"
#include "media_tm_thread.h"

struct mtm_settings {
	bool talks;                                     // a talker measures
	int64_t lead_ns, fixed_delay_ns, late_ns;       // talker.h struct talker_cfg's
	unsigned inputs;                                // the listener's, 0 without one
	int64_t guard_ns, early_ns;                     // playout.h playout_lead_ns, listener.h early_ns
	bool loops;                                     // milan-mediad -Z
};

// AVB_MEDIA_TELEMETRY is 1. The caller starts none with the diagnostics on: the threads that measure lack their code
bool media_tm_requested(void);
// Before the media threads start: their rings, and the block beside the media
// block `media_name`. False when there is none (errno, also for a name too long
// for the suffixes); the plain threads run then. `log` takes the faults' lines.
bool media_tm_start(const char *media_name, const struct mtm_settings *set, void (*log)(int, const char *, ...));
// No telemetry in this run: the block and the rings that an earlier run left
// go, or a reader would take them for this run's
void media_tm_remove(const char *media_name);
struct mtm_tick {
	int64_t now, gptp_now;                          // CLOCK_MONOTONIC, gPTP
	const struct media_clock *clock;                // after media_clock_follow
	struct loop *talker_loop, *listener_loop;       // NULL without the loops, or without the thread
};
// Every 100 ms, and once after both media threads have ended: their last records are in the rings
void media_tm_roll(const struct mtm_tick *t);

#endif // MILAN_MEDIA_TM_ROLL_H
