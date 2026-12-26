// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm.c - milan-mediad's main thread's side of media_tm.h: it empties the
// media threads' rings, rolls the windows and writes the block. All of it runs
// on the housekeeping CPU, every 100 ms.

#define _GNU_SOURCE
#include "media_tm_roll.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <syslog.h>

#include "media.h"
#include "shmblk.h"

#define COUNT_TRIES 100u                // for a whole copy of a thread's counts, which it writes in well under 1 us
#define HISTORY 128u                    // buckets kept of a source: 6.4 s of 50 ms ones
#define LOG_FAULTS 8u                   // lines in LOG_SPAN_NS at most
#define LOG_SPAN_NS 10000000000LL

struct mtm_thread mtm_talker, mtm_listener;
_Static_assert(MTM_INPUTS == MILAN_MEDIA_MAX_AAF, "counts for every input");
static struct mtm_thread own;           // the main thread's own source: the media clock's error

// A source's newest buckets, oldest overwritten
struct history {
	struct mtm_closed b[HISTORY];
	uint64_t n;
	uint64_t missed;
};

static struct history history[MTM_SOURCES];
static struct media_tm report;
static struct media_tm *block;
static void (*say)(int level, const char *fmt, ...);
static int64_t log_from_ns;
static unsigned logged;
static uint64_t unlogged;
static struct media_clock clock_was;     // the media clock at the last tick

static const int64_t window_ns[MTM_WINDOWS] = {[MTM_1S] = 1000000000, [MTM_5S] = 5000000000};

bool media_tm_requested(void)
{
	const char *v = getenv("AVB_MEDIA_TELEMETRY");
	return media_diagnostics && (v == NULL || strcmp(v, "0") != 0);
}

// False when the name does not fit: cut short, it could be the media block's own
static bool block_name(char *out, size_t len, const char *media_name)
{
	int n = snprintf(out, len, "%s" MEDIA_TM_SUFFIX, media_name);
	return n > 0 && (size_t)n < len;
}

// The sources of thread t, series 0 on, and its memory touched here, before
// the thread runs
static void thread_init(struct mtm_thread *t, enum mtm_source first, unsigned n, unsigned inputs)
{
	memset(t, 0, sizeof *t);
	t->n_series = n;
	t->n_inputs = inputs;
	for (unsigned k = 0; k < n; ++k) {
		t->series[k].closed.source = first + k;
		mtm_open(&t->series[k], 0);
	}
}

bool media_tm_start(const char *media_name, const struct mtm_settings *set, void (*log)(int, const char *, ...))
{
	char name[96];
	if (!block_name(name, sizeof name, media_name)) {
		errno = ENAMETOOLONG;
		return false;
	}
	say = log;
	media_clock_init(&clock_was);
	thread_init(&mtm_talker, MTM_TALKER_SLACK, MTM_LISTENER_SLACK - MTM_TALKER_SLACK, 0);
	thread_init(&mtm_listener, MTM_LISTENER_SLACK, MTM_CLOCK_ERROR - MTM_LISTENER_SLACK, set->inputs);
	thread_init(&own, MTM_CLOCK_ERROR, 1, 0);
	mtm_begin(&own, milan_mono_ns());
	memset(history, 0, sizeof history);
	memset(&report, 0, sizeof report);
	report.size = sizeof report;
	report.talks = set->talks;
	report.inputs = set->inputs;
	report.lead_ns = set->lead_ns;
	report.fixed_delay_ns = set->fixed_delay_ns;
	report.late_ns = set->late_ns;
	report.guard_ns = set->guard_ns;
	report.stop_ns = set->stop_ns;
	report.loops = set->loops;
	block = shmblk_create(name, sizeof *block, MEDIA_TM_MAGIC, MEDIA_TM_VERSION);
	return block != NULL;
}

void media_tm_remove(const char *media_name)
{
	char name[96];
	if (block_name(name, sizeof name, media_name)) {
		(void)shm_unlink(name);
	}
}

// The serial of the newest bucket taken, 0 before the first
static uint32_t last_serial(const struct history *h)
{
	return h->n > 0u ? h->b[(h->n - 1u) % HISTORY].serial : 0u;
}

static void take_closed(const struct mtm_closed *c)
{
	struct history *h = &history[c->source];
	h->missed += c->serial - last_serial(h) - 1u;
	h->b[h->n++ % HISTORY] = *c;
}

// After the thread has ended: a full ring lost its last buckets, and no later
// one makes up for them. The newest of each series is still in its memory.
static void take_rest(const struct mtm_thread *t)
{
	for (unsigned k = 0; k < t->n_series; ++k) {
		const struct mtm_closed *c = &t->series[k].closed;
		if (c->serial != last_serial(&history[c->source])) {
			take_closed(c);
		}
	}
}

static bool happened(const struct mtm_fault *f, enum mtm_fault_kind k)
{
	return (f->kinds & 1u << k) != 0u;
}

static const char *stepped_near(const struct mtm_fault *f)
{
	return (f->have & MTM_AFTER_STEP) != 0u ? " gPTP time stepped just then or shortly before" : "";
}

static void log_talker(const struct mtm_fault *f)
{
	char skipped[32] = "", woke[48] = "", done[64] = "", pdu[64] = "";
	if (happened(f, MTM_SKIPPED)) {
		snprintf(skipped, sizeof skipped, " skipped %u slots;", f->missed);
	}
	if ((f->have & MTM_HAVE_WAKE) != 0u) {
		snprintf(woke, sizeof woke, " woke %lld us late;", (long long)f->wake_late_ns / 1000);
	}
	if ((f->have & MTM_HAVE_SLACK) != 0u) {
		snprintf(done, sizeof done, " done %lld us after the slot's time;", (long long)-f->slack_ns / 1000);
	}
	if ((f->have & MTM_HAVE_PDU) != 0u) {
		snprintf(pdu, sizeof pdu, " output %u sequence %u;", f->index, f->seq);
	}
	say(LOG_WARNING, "talker:%s%s%s%s%s%s%s", happened(f, MTM_LATE_SEND) ? " late;" : "", skipped,
	    happened(f, MTM_SEND_ERROR) ? " a PDU not taken;" : "", woke, done, pdu, stepped_near(f));
}

static void log_listener(const struct mtm_fault *f)
{
	char missing[32] = "", late[64] = "", pdu[64] = "", delay[48] = "";
	if (happened(f, MTM_MISSING)) {
		snprintf(missing, sizeof missing, " %u PDUs missing;", f->missed);
	}
	if ((f->have & MTM_HAVE_LATE) != 0u) {
		snprintf(late, sizeof late, " late by %lld us;", (long long)f->deficit_ns / 1000);
	}
	if ((f->have & MTM_HAVE_DELAY) != 0u) {
		snprintf(delay, sizeof delay, " read %lld us after the tick;", (long long)f->delay_ns / 1000);
	}
	if ((f->have & MTM_HAVE_PDU) != 0u) {
		snprintf(pdu, sizeof pdu, " sequence %u;", f->seq);
	}
	say(LOG_WARNING, "listener: input %u:%s%s%s%s%s%s%s%s", f->index, missing, late, happened(f, MTM_EARLY) ? " too early;" : "",
	    happened(f, MTM_BACK) ? " the sequence went back;" : "", happened(f, MTM_STOPPED) ? " stopped;" : "", delay, pdu,
	    stepped_near(f));
}

static void log_fault(const struct mtm_fault *f, void (*log)(const struct mtm_fault *))
{
	if (f->taken_ns - log_from_ns >= LOG_SPAN_NS) {
		if (unlogged > 0u) {
			say(LOG_WARNING, "media telemetry: %llu more faults, not logged one by one",
			    (unsigned long long)unlogged);
		}
		log_from_ns = f->taken_ns;
		logged = 0;
		unlogged = 0;
	}
	if (logged == LOG_FAULTS) {
		unlogged++;
		return;
	}
	logged++;
	log(f);
}

static void take_fault(struct mtm_side *side, const struct mtm_fault *f, int64_t now)
{
	struct mtm_fault *to = NULL;
	if (side->delivered < MTM_KEPT) {
		to = &side->first[side->delivered];
	} else if (side->delivered < 2u * MTM_KEPT) {
		to = &side->last[side->delivered - MTM_KEPT];
	} else {
		memmove(&side->last[0], &side->last[1], sizeof side->last - sizeof side->last[0]);
		to = &side->last[MTM_KEPT - 1u];
	}
	*to = *f;
	to->taken_ns = now;
	side->delivered++;
	log_fault(to, side == &report.talker ? log_talker : log_listener);
}

// Thread t's counts as it last published them. False if it was writing each time: the next tick takes them
static bool read_counts(struct mtm_thread *t, struct mtm_counts *out)
{
	uint64_t *to = (uint64_t *)out;
	for (unsigned tries = 0; tries < COUNT_TRIES; ++tries) {
		uint32_t before = atomic_load_explicit(&t->seq, memory_order_acquire);
		for (unsigned k = 0; k < MTM_WORDS(MTM_INPUTS); ++k) {
			to[k] = atomic_load_explicit(&t->published[k], memory_order_relaxed);
		}
		atomic_thread_fence(memory_order_acquire);
		if ((before & 1u) == 0u && atomic_load_explicit(&t->seq, memory_order_relaxed) == before) {
			return true;
		}
	}
	return false;
}

// The entries that belong to the counts, from where the last ones ended. Faults
// go to `side`, NULL for a thread that has none
static void take_ring(struct mtm_thread *t, uint64_t handed, struct mtm_side *side, int64_t now)
{
	uint64_t tail = atomic_load_explicit(&t->tail, memory_order_relaxed);
	for (; tail != handed; ++tail) {
		const struct mtm_entry *e = &t->ring[tail % MTM_RING];
		if (e->is_fault) {
			take_fault(side, &e->fault, now);
		} else {
			take_closed(&e->closed);
		}
	}
	// the places are the thread's again
	atomic_store_explicit(&t->tail, tail, memory_order_release);
}

// What thread t published since the last time: its counts, and what it put into
// the ring up to them
static void take_thread(struct mtm_thread *t, struct mtm_side *side, int64_t now)
{
	struct mtm_counts counts;
	if (!read_counts(t, &counts)) {
		return;
	}
	take_ring(t, counts.handed, side, now);
	if (side != NULL) {
		memcpy(side->by_kind, counts.by_kind, sizeof side->by_kind);
		side->not_delivered = counts.not_delivered;
	}
	if (t == &mtm_listener) {
		memcpy(report.input, counts.input, sizeof report.input);
	}
}

// The windows end at the newest bucket and grow back while the buckets are of
// its generation, follow one another and cover all of the time they say
static void roll_windows(const struct history *h, struct mtm_window *w)
{
	const struct mtm_closed *newest = &h->b[(h->n - 1u) % HISTORY];
	struct mtm_window sum = {.min = INT64_MAX, .max = INT64_MIN};
	unsigned at = 0;
	for (uint64_t back = 0; back < h->n && back < HISTORY && at < MTM_WINDOWS; ++back) {
		const struct mtm_closed *c = &h->b[(h->n - 1u - back) % HISTORY];
		if (c->unsure || c->generation != newest->generation || c->serial != newest->serial - (uint32_t)back) {
			return;
		}
		sum.sum += c->sum;
		sum.samples += c->samples;
		sum.min = c->min < sum.min ? c->min : sum.min;
		sum.max = c->max > sum.max ? c->max : sum.max;
		int64_t length = newest->end_ns - c->start_ns;
		for (; at < MTM_WINDOWS && length >= window_ns[at]; ++at) {
			w[at] = sum;
			w[at].length_us = (uint32_t)(length / 1000);
		}
	}
}

static void roll_source(const struct history *h, struct mtm_stat *s)
{
	if (h->n == 0u) {
		return;
	}
	const struct mtm_closed *newest = &h->b[(h->n - 1u) % HISTORY];
	memset(s, 0, sizeof *s);
	s->end_ns = newest->unsure ? 0 : newest->end_ns;
	s->samples = newest->total_samples;
	s->sum = newest->total_sum;
	s->left_out = newest->total_left_out;
	s->missed = h->missed;
	s->generation = newest->generation;
	roll_windows(h, s->window);
}

// Whether the media clock tracks the input that is set as its source: not
// while it holds over, for a lost input or for one that another follows
static bool tracks(const struct media_clock *c)
{
	return c->following && c->locked && c->ref_source == c->source;
}

void media_tm_clock(const struct media_clock *is, int64_t now)
{
	const struct media_clock *was = &clock_was;
	if (tracks(is) != tracks(was) || is->source != was->source || is->run != was->run || is->epoch != was->epoch) {
		mtm_restart(&own, 0, now);
	} else if (tracks(is) && is->anchor_p != was->anchor_p) {
		mtm_sample(&own.series[0], is->anchor_ts - media_clock_time_of(was, is->anchor_f));
	}
	clock_was = *is;
}

static void take_loop(struct mtm_loop *l, const struct loop_prof *p)
{
	if (p == NULL || !atomic_load_explicit(&p->ready, memory_order_acquire)) {
		return;
	}
	l->passes = atomic_load_explicit(&p->passes, memory_order_relaxed);
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		l->over_ns[k] = p->over_ns[k];
		l->passes_over[k] = atomic_load_explicit(&p->over[k], memory_order_relaxed);
	}
}

void media_tm_roll(const struct loop_prof *talker_loop, const struct loop_prof *listener_loop, int64_t now,
		   int64_t gptp_now)
{
	own.report_ns = now;
	mtm_end(&own);
	take_thread(&own, NULL, now);
	take_thread(&mtm_talker, &report.talker, now);
	take_thread(&mtm_listener, &report.listener, now);
	for (unsigned s = 0; s < MTM_SOURCES; ++s) {
		roll_source(&history[s], &report.stat[s]);
	}
	take_loop(&report.loop[MTM_LOOP_TALKER], talker_loop);
	take_loop(&report.loop[MTM_LOOP_LISTENER], listener_loop);
	report.published_ns = now;
	report.published_gptp_ns = gptp_now;
	shmblk_begin(block);
	memcpy((char *)block + sizeof(struct shmblk_hdr), (const char *)&report + sizeof(struct shmblk_hdr),
	       sizeof report - sizeof(struct shmblk_hdr));
	shmblk_end(block);
}

void media_tm_end(const struct loop_prof *talker_loop, const struct loop_prof *listener_loop, int64_t now,
		  int64_t gptp_now)
{
	take_thread(&mtm_talker, &report.talker, now);
	take_rest(&mtm_talker);
	take_thread(&mtm_listener, &report.listener, now);
	take_rest(&mtm_listener);
	media_tm_roll(talker_loop, listener_loop, now, gptp_now);
}
