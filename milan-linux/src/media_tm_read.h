// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm_read.h - which figures of the timing block (media_tm.h) are readings
// of now, one rule for its two readers: the telemetry exporter and
// `milan-dp -t`. The block outlives its writer and has a place for every source
// there can be, so a figure in it may be old, or of something this run has not.
//
// Times here come from another process: each is compared before it is
// subtracted, which could overflow.

#ifndef MILAN_MEDIA_TM_READ_H
#define MILAN_MEDIA_TM_READ_H

#include <stdbool.h>

#include "media_tm.h"

// A source reports every 100 ms, and the block is written as often: over this, it stands still
#define MEDIA_TM_STALE_NS 2000000000LL

enum media_tm_state {
	MEDIA_TM_CURRENT,
	MEDIA_TM_WRITER_GONE,
	MEDIA_TM_UNPUBLISHED,   // made, with nothing in it yet, its size neither
	MEDIA_TM_OTHER_SIZE,
	MEDIA_TM_AHEAD,         // dated after now: from a clock that this reader does not share
	MEDIA_TM_STALE,
};

// Whether `at` is a time that was, and its age can be taken
static inline bool media_tm_past(int64_t at, int64_t now_ns)
{
	return at > 0 && at <= now_ns;
}

// writer_lives: m->writer_pid is a running milan-mediad. now_ns: CLOCK_MONOTONIC, read after the copy was made
static inline enum media_tm_state media_tm_state(const struct media_tm *m, bool writer_lives, int64_t now_ns)
{
	if (!writer_lives) {
		return MEDIA_TM_WRITER_GONE;
	}
	if (m->published_ns <= 0) {
		return MEDIA_TM_UNPUBLISHED;
	}
	if (m->size < sizeof *m) {
		return MEDIA_TM_OTHER_SIZE;
	}
	if (m->published_ns > now_ns) {
		return MEDIA_TM_AHEAD;
	}
	return now_ns - m->published_ns <= MEDIA_TM_STALE_NS ? MEDIA_TM_CURRENT : MEDIA_TM_STALE;
}

// Whether the listener reads its ring on a tick. On the packet socket it has
// none: no delay after it, and no count of what a pass found.
static inline bool media_tm_ticks(const struct media_tm *m)
{
	return m->inputs != 0u && m->stat[MTM_LISTENER_DELAY].samples != 0u;
}

// A source that this run has: its thread runs, a loop's work only with the
// loops, a slack for each of its inputs, a delay only with a tick
static inline bool media_tm_measured(const struct media_tm *m, unsigned source)
{
	if (m->stat[source].end_ns == 0 || ((source == MTM_TALKER_WORK || source == MTM_LISTENER_WORK) && m->loops == 0u)) {
		return false;
	}
	if (source < MTM_LISTENER_SLACK) {
		return m->talks != 0u;
	}
	if (source < MTM_LISTENER_SLACK + MTM_INPUTS) {
		return source - MTM_LISTENER_SLACK < m->inputs;
	}
	if (source == MTM_LISTENER_DELAY || source == MTM_LISTENER_DRAIN) {
		return media_tm_ticks(m);
	}
	return source == MTM_CLOCK_ERROR || m->inputs != 0u;
}

// Whether a source still reports. If not, its windows are old
static inline bool media_tm_moving(const struct media_tm *m, unsigned source, int64_t now_ns)
{
	int64_t end = m->stat[source].end_ns;
	return media_tm_measured(m, source) && media_tm_past(end, now_ns) && now_ns - end <= MEDIA_TM_STALE_NS;
}

// Whether a window has figures: with under half of its time covered it has none, whatever samples are in it
static inline bool media_tm_filled(const struct mtm_window *w)
{
	return w->covered_us != 0u && w->samples != 0u;
}

// Which of a window's figures a source measures (media_tm.h enum mtm_source)
enum { MEDIA_TM_MIN = 1, MEDIA_TM_MAX = 2, MEDIA_TM_AVG = 4 };

static inline bool media_tm_measures(unsigned source, unsigned figure)
{
	unsigned figures = MEDIA_TM_MIN | MEDIA_TM_MAX | MEDIA_TM_AVG;
	if (source == MTM_TALKER_WAKE) {
		figures = MEDIA_TM_MAX;
	} else if (source == MTM_LISTENER_DELAY) {
		figures = MEDIA_TM_MAX | MEDIA_TM_AVG;
	}
	return (figures & figure) != 0u;
}

// Whether a source counts things, whose mean needs decimals of its own; the others are ns
static inline bool media_tm_is_count(unsigned source)
{
	return source == MTM_TALKER_FIFO || source == MTM_LISTENER_DRAIN;
}

// A window's mean in 1/scale of the samples' unit, cut to a whole number as C does.
// Whole and rest apart: the sum of 5 s times the scale could overflow.
static inline int64_t media_tm_mean(const struct mtm_window *w, int64_t scale)
{
	int64_t n = (int64_t)w->samples;
	return w->sum / n * scale + w->sum % n * scale / n;
}

// Whether this run has the loop, and it counts already
static inline bool media_tm_loop_runs(const struct media_tm *m, unsigned loop)
{
	bool there = loop == MTM_LOOP_TALKER ? m->talks != 0u : m->inputs != 0u;
	return m->loops != 0u && there && m->loop[loop].over_ns[0] != 0;
}

// Threshold k can equal one before it: the slow pass's is a setting (AVB_LOOP_SLOW_US), the others are fixed
static inline bool media_tm_threshold_repeats(const struct mtm_loop *l, unsigned k)
{
	for (unsigned before = 0; before < k; ++before) {
		if (l->over_ns[before] == l->over_ns[k]) {
			return true;
		}
	}
	return false;
}

#endif // MILAN_MEDIA_TM_READ_H
