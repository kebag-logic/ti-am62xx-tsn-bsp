// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm.c - milan-mediad's main thread's side of media_tm.h: it takes the
// media threads' reports and faults, rolls the windows and writes the block.
// All of it runs on the housekeeping CPU, every 100 ms.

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

#define HISTORY 128u                    // reports kept of a source: 6.4 s of 50 ms ones
#define RECOVERS_NS 1000000000LL        // after a step the talker's slots catch up with the new time this long at most
#define LOG_FAULTS 8u                   // lines in LOG_SPAN_NS at most
#define LOG_SPAN_NS 10000000000LL

struct mtm_thread mtm_talker, mtm_listener;
_Static_assert(MTM_INPUTS == MILAN_MEDIA_MAX_AAF, "counts for every input");
_Static_assert(MTM_RECORDS >= 2u * MTM_FAULTS_A_REPORT, "a tick's records fit");

// What one report, or one tick of the main thread, says of a source
struct part {
	int64_t start_ns, end_ns;
	int64_t min, max, sum;
	uint32_t samples;
	uint32_t reports;               // left out: how many it stands for. 0: it is in
};

// A source's newest parts, oldest overwritten
struct history {
	struct part p[HISTORY];
	uint64_t n;
	uint64_t samples, left_out, lost;
};

// How far the main thread has come with a media thread's ring
struct feed {
	uint64_t next;                  // the serial it takes next
	bool follows;                   // `last` is the one before it
	struct mtm_stamp last;
	int64_t recovers_until;         // the talker's times before it still hold a part of a step
	uint16_t unsure[MTM_REPORTS];   // by serial: the MTM_HAVE_* that a fault falling into it does not have after all
};

static struct history history[MTM_SOURCES];
static struct feed talker_feed, listener_feed;
static struct media_tm report;
static struct media_tm *block;
static void (*say)(int level, const char *fmt, ...);
static int64_t log_from_ns;
static unsigned logged;
static uint64_t unlogged;
static struct media_clock clock_was;     // the media clock at the last tick
static int64_t tick_was;                 // CLOCK_MONOTONIC then
static uint32_t work_was[MTM_LOOPS][LOOP_BINS];

static const int64_t window_ns[MTM_WINDOWS] = {[MTM_1S] = 1000000000, [MTM_5S] = 5000000000};

bool media_tm_requested(void)
{
	const char *v = getenv("AVB_MEDIA_TELEMETRY");
	return media_diagnostics && v != NULL && strcmp(v, "1") == 0;
}

// False when the name does not fit: cut short, it could be the media block's own
static bool block_name(char *out, size_t len, const char *media_name)
{
	int n = snprintf(out, len, "%s" MEDIA_TM_SUFFIX, media_name);
	return n > 0 && (size_t)n < len;
}

// Its memory touched here, before the thread runs
static void thread_init(struct mtm_thread *t)
{
	memset(t, 0, sizeof *t);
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
	tick_was = milan_mono_ns();
	thread_init(&mtm_talker);
	thread_init(&mtm_listener);
	memset(history, 0, sizeof history);
	memset(&talker_feed, 0, sizeof talker_feed);
	memset(&listener_feed, 0, sizeof listener_feed);
	memset(work_was, 0, sizeof work_was);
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

// ---- the windows ----------------------------------------------------------------------------------

static void add(enum mtm_source source, const struct part *p)
{
	struct history *h = &history[source];
	h->p[h->n++ % HISTORY] = *p;
	h->left_out += p->reports;
	h->samples += p->reports == 0u ? p->samples : 0u;
}

// A window ends at the newest report and goes back, by the reports' own times, to the one that makes it long enough. With
// less than half of its length covered there is none
static void roll_window(const struct history *h, int64_t length_ns, struct mtm_window *w)
{
	const int64_t end = h->p[(h->n - 1u) % HISTORY].end_ns;
	int64_t covered = 0;
	*w = (struct mtm_window){.min = INT64_MAX, .max = INT64_MIN};
	for (uint64_t back = 1; back <= h->n && back <= HISTORY; ++back) {
		const struct part *p = &h->p[(h->n - back) % HISTORY];
		if (p->end_ns <= end - length_ns) {
			break;
		}
		w->left_out += p->reports;
		if (p->reports != 0u) {
			continue;
		}
		covered += p->end_ns - p->start_ns;
		if (p->samples == 0u) {
			continue;               // its least and most are of nothing
		}
		w->sum += p->sum;
		w->samples += p->samples;
		w->min = p->min < w->min ? p->min : w->min;
		w->max = p->max > w->max ? p->max : w->max;
	}
	w->covered_us = 2 * covered >= length_ns ? (uint32_t)(covered / 1000) : 0u;
}

static void roll_source(const struct history *h, struct mtm_stat *s)
{
	if (h->n == 0u) {
		return;
	}
	s->end_ns = h->p[(h->n - 1u) % HISTORY].end_ns;
	s->samples = h->samples;
	s->left_out = h->left_out;
	s->lost = h->lost;
	for (unsigned at = 0; at < MTM_WINDOWS; ++at) {
		roll_window(h, window_ns[at], &s->window[at]);
	}
}

// ---- the reports ----------------------------------------------------------------------------------

#define STEPPED (MTM_HAVE_SLACK | MTM_HAVE_WAKE | MTM_HAVE_DELAY | MTM_TIME_SURE)

// The part of a report that ends at `at`, and whether it can be judged: the first one has no start, and after a lost one
// nobody knows whether gPTP time stepped
static struct part part_of(struct feed *f, const struct mtm_stamp *at, bool *stepped)
{
	uint64_t lost = at->serial - f->next;
	struct part p = {.start_ns = f->last.end_ns, .end_ns = at->end_ns, .reports = (uint32_t)lost + (lost != 0u)};
	const struct gptp_reading from = mtm_reading(&f->last), to = mtm_reading(at);
	*stepped = lost != 0u || mtm_stepped(&from, &to);
	// those lost too: which of them the time stepped in is not known
	for (uint64_t s = lost < MTM_REPORTS ? f->next : at->serial - MTM_REPORTS + 1u; s <= at->serial; ++s) {
		f->unsure[s % MTM_REPORTS] = *stepped ? STEPPED : 0u;
	}
	return p;
}

// `p` with the report's figures, or left out
static void add_part(enum mtm_source source, struct part p, bool out, int64_t min, int64_t max, int64_t sum, uint32_t samples)
{
	history[source].lost += p.reports > 1u ? p.reports - 1u : 0u;
	if (out && p.reports == 0u) {
		p.reports = 1;
	}
	p.min = min;
	p.max = max;
	p.sum = sum;
	p.samples = samples;
	add(source, &p);
}

static void take_talker(const void *given)
{
	const struct mtm_talker_report *r = given;
	struct feed *f = &talker_feed;
	bool stepped;
	struct part p = part_of(f, &r->at, &stepped);
	if (stepped) {
		f->recovers_until = r->at.end_ns + RECOVERS_NS;
	}
	const bool recovers = p.start_ns < f->recovers_until;
	if (recovers) {
		f->unsure[r->at.serial % MTM_REPORTS] |= MTM_TIME_SURE;
	}
	const struct mtm_slots *s = &r->slots;
	const bool out = recovers || (r->at.cuts & (MTM_CUT_SLOTS | MTM_CUT_ALL)) != 0u;
	add_part(MTM_TALKER_SLACK, p, out, s->n != 0u ? -s->late_max : 0, s->n != 0u ? -s->late_min : 0, -s->late_sum, s->n);
	add_part(MTM_TALKER_WAKE, p, out, 0, s->wake_max, 0, s->n);
	add_part(MTM_TALKER_FIFO, p, (r->at.cuts & MTM_CUT_FIFO) != 0u, r->level_min, r->level_max, r->level_sum, r->level_n);
}

// The late PDUs of input i: those the listener's own delay explains, those it does not, and the rest. The thread's count
// of them all comes round, this one goes on
static void take_causes(const struct mtm_listener_report *r, unsigned i, bool stepped)
{
	uint64_t *n = report.input[i];
	uint64_t late = n[MTM_N_LATE_COVERS] + n[MTM_N_LATE_SHORT] + n[MTM_N_LATE_UNKNOWN];
	late += (uint32_t)(r->late[i] - (uint32_t)late);
	if (!stepped) {
		n[MTM_N_LATE_COVERS] += r->covers[i];
		n[MTM_N_LATE_SHORT] += r->shorter[i];
	}
	n[MTM_N_LATE_UNKNOWN] = late - n[MTM_N_LATE_COVERS] - n[MTM_N_LATE_SHORT];
}

static void take_listener(const void *given)
{
	const struct mtm_listener_report *r = given;
	bool stepped;
	struct part p = part_of(&listener_feed, &r->at, &stepped);
	const bool out = stepped || (r->at.cuts & MTM_CUT_ALL) != 0u;
	for (unsigned i = 0; i < report.inputs && i < MTM_INPUTS; ++i) {
		add_part(MTM_LISTENER_SLACK + i, p, out || (r->at.cuts & MTM_CUT_INPUT(i)) != 0u, r->min[i], r->max[i], r->sum[i],
			 r->n[i]);
		take_causes(r, i, stepped);
	}
	const struct mtm_drains *d = &r->drains;
	add_part(MTM_LISTENER_DELAY, p, out, 0, d->delay_max, d->delay_sum, d->passes);
	add_part(MTM_LISTENER_DRAIN, p, (r->at.cuts & MTM_CUT_ALL) != 0u, d->least, d->most, d->pdus, d->passes);
}

static void take_report(struct feed *f, const struct mtm_stamp *at, const void *r, void (*take)(const void *))
{
	if ((at->cuts & MTM_BEGINS) == 0u) {
		take(r);
	}
	f->last = *at;
	f->next = at->serial + 1u;
}

// Every report given since the last time. Those written over are skipped: the next one taken tells how many
static void take_reports(struct mtm_reports *ring, struct feed *f, size_t size, void (*take)(const void *))
{
	union {
		struct mtm_stamp at;
		struct mtm_listener_report listener;
		struct mtm_talker_report talker;
	} r;
	uint64_t head = atomic_load_explicit(&ring->head, memory_order_acquire);
	uint64_t serial = head - f->next < MTM_REPORTS ? f->next : head - MTM_REPORTS + 1u;
	for (; serial != head; ++serial) {
		if (mtm_take(ring, serial, &r, size)) {
			take_report(f, &r.at, &r, take);
		}
	}
}

// ---- the faults -----------------------------------------------------------------------------------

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

// The records whose report is taken. Of one with a gPTP step, or lost, nobody knows which of its times are sound
static void take_records(struct mtm_faults *from, const struct feed *f, struct mtm_side *side, int64_t now)
{
	uint64_t tail = atomic_load_explicit(&from->tail, memory_order_relaxed);
	uint64_t head = atomic_load_explicit(&from->head, memory_order_acquire);
	for (; tail != head; ++tail) {
		struct mtm_fault r = from->record[tail % MTM_RECORDS];
		uint32_t behind = (uint32_t)f->next - r.report;         // 1: it falls into the report taken last
		if ((int32_t)behind <= 0) {
			break;
		}
		// the ring's length behind, its report was written over: the entry is the newest one's
		uint16_t unsure = behind >= MTM_REPORTS ? STEPPED : f->unsure[r.report % MTM_REPORTS];
		if (unsure != 0u) {
			r.have = (uint16_t)((r.have & ~unsure) | MTM_AFTER_STEP);
		}
		take_fault(side, &r, now);
	}
	// the places are the thread's again
	atomic_store_explicit(&from->tail, tail, memory_order_release);
	for (unsigned k = 0; k < MTM_FAULT_KINDS; ++k) {
		side->by_kind[k] = atomic_load_explicit(&from->by_kind[k], memory_order_relaxed);
	}
	side->not_delivered = atomic_load_explicit(&from->not_delivered, memory_order_relaxed);
}

static void take_input_counts(const struct mtm_faults *from)
{
	static const enum mtm_input_count to[MTM_THREAD_COUNTS] = {
		[MTM_T_MISSING] = MTM_N_MISSING, [MTM_T_BACK] = MTM_N_BACK, [MTM_T_TEST + MTM_TEST_HELD] = MTM_N_TEST + MTM_TEST_HELD,
		[MTM_T_TEST + MTM_TEST_IDLE] = MTM_N_TEST + MTM_TEST_IDLE, [MTM_T_TEST + MTM_TEST_SHORT] = MTM_N_TEST + MTM_TEST_SHORT,
	};
	for (unsigned i = 0; i < MTM_INPUTS; ++i) {
		for (unsigned k = 0; k < MTM_THREAD_COUNTS; ++k) {
			report.input[i][to[k]] = atomic_load_explicit(&from->input[i][k], memory_order_relaxed);
		}
	}
}

// ---- what the main thread measures itself -----------------------------------------------------------

// Whether the media clock tracks the input that is set as its source: not
// while it holds over, for a lost input or for one that another follows
static bool tracks(const struct media_clock *c)
{
	return c->following && c->locked && c->ref_source == c->source;
}

void media_tm_clock(const struct media_clock *is, int64_t now)
{
	const struct media_clock *was = &clock_was;
	struct part p = {.start_ns = tick_was, .end_ns = now, .min = INT64_MAX, .max = INT64_MIN};
	if (tracks(is) != tracks(was) || is->source != was->source || is->run != was->run || is->epoch != was->epoch) {
		p.reports = 1;
	} else if (tracks(is) && is->anchor_p != was->anchor_p) {
		p.sum = is->anchor_ts - media_clock_time_of(was, is->anchor_f);
		p.min = p.max = p.sum;
		p.samples = 1;
	}
	add(MTM_CLOCK_ERROR, &p);
	clock_was = *is;
}

// A loop's passes since the last tick, from the bins it counts them in (loop.h)
static void take_work(enum mtm_source source, struct loop *l, uint32_t was[LOOP_BINS], int64_t now)
{
	struct part p = {.start_ns = tick_was, .end_ns = now, .min = INT64_MAX, .max = INT64_MIN};
	for (unsigned b = 0; b < LOOP_BINS; ++b) {
		uint32_t is = atomic_load_explicit(&l->bins[b], memory_order_relaxed), n = is - was[b];
		was[b] = is;
		if (n != 0u) {
			int64_t from = (int64_t)b * LOOP_BIN_NS;
			p.min = p.samples == 0u ? from : p.min;
			p.max = from + LOOP_BIN_NS;
			p.sum += n * (from + LOOP_BIN_NS / 2);
			p.samples += n;
		}
	}
	add(source, &p);
}

static void take_loop(struct mtm_loop *l, const struct loop_prof *p)
{
	if (!atomic_load_explicit(&p->ready, memory_order_acquire)) {
		return;
	}
	l->passes = atomic_load_explicit(&p->passes, memory_order_relaxed);
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		l->over_ns[k] = p->over_ns[k];
		l->passes_over[k] = atomic_load_explicit(&p->over[k], memory_order_relaxed);
	}
}

// ---- the tick -------------------------------------------------------------------------------------

static void publish(int64_t now, int64_t gptp_now)
{
	report.published_ns = now;
	report.published_gptp_ns = gptp_now;
	shmblk_begin(block);
	memcpy((char *)block + sizeof(struct shmblk_hdr), (const char *)&report + sizeof(struct shmblk_hdr),
	       sizeof report - sizeof(struct shmblk_hdr));
	shmblk_end(block);
}

void media_tm_roll(struct loop *talker_loop, struct loop *listener_loop, int64_t now, int64_t gptp_now)
{
	take_reports(&mtm_talker.reports, &talker_feed, sizeof(struct mtm_talker_report), take_talker);
	take_records(&mtm_talker.faults, &talker_feed, &report.talker, now);
	take_reports(&mtm_listener.reports, &listener_feed, sizeof(struct mtm_listener_report), take_listener);
	take_records(&mtm_listener.faults, &listener_feed, &report.listener, now);
	take_input_counts(&mtm_listener.faults);
	if (talker_loop != NULL) {
		take_work(MTM_TALKER_WORK, talker_loop, work_was[MTM_LOOP_TALKER], now);
		take_loop(&report.loop[MTM_LOOP_TALKER], &talker_loop->prof);
	}
	if (listener_loop != NULL) {
		take_work(MTM_LISTENER_WORK, listener_loop, work_was[MTM_LOOP_LISTENER], now);
		take_loop(&report.loop[MTM_LOOP_LISTENER], &listener_loop->prof);
	}
	for (unsigned s = 0; s < MTM_SOURCES; ++s) {
		roll_source(&history[s], &report.stat[s]);
	}
	tick_was = now;
	publish(now, gptp_now);
}
