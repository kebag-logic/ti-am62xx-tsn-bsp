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
#include "media_tm.h"
#include "media_tm_thread.h"

struct mtm_settings {
	bool talks;                                     // a talker measures
	int64_t lead_ns, fixed_delay_ns, late_ns;       // talker.h struct talker_cfg's
	unsigned inputs;                                // the listener's, 0 without one
	int64_t guard_ns, stop_ns;                      // playout.h playout_lead_ns, listener.h interrupt_ns
	bool loops;                                     // milan-mediad -Z
};

// AVB_MEDIA_TELEMETRY is 1. The caller starts none with the diagnostics on: the threads that measure lack their code
bool media_tm_requested(void);
// Before the media threads start: their rings mapped, and the block
// made beside the media block `media_name`. False when there is none (errno,
// also for a name too long for the suffix); the plain threads run then. `log`
// takes the faults' lines.
bool media_tm_start(const char *media_name, const struct mtm_settings *set, void (*log)(int, const char *, ...));
// No telemetry in this run, also with the diagnostics off: a block that an
// earlier run left goes, or a reader would take it for this run's
void media_tm_remove(const char *media_name);
// Every 100 ms, and once after both media threads have ended: their last
// records are in the rings. A loop is NULL without the loops or without its
// thread; `now` is CLOCK_MONOTONIC.
void media_tm_roll(struct loop *talker_loop, struct loop *listener_loop, int64_t now, int64_t gptp_now);

#endif // MILAN_MEDIA_TM_ROLL_H
