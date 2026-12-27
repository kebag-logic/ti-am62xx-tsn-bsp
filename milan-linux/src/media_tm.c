// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm.c - milan-mediad's main thread's side of media_tm.h: it maps the
// media threads' rings, takes their records every 100 ms, judges each, rolls the
// windows and writes the block. All of it runs on the housekeeping CPU.

#define _GNU_SOURCE
#include "media_tm_roll.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <syslog.h>
#include <unistd.h>

#include "gptp_time.h"
#include "media.h"
#include "playout.h"
#include "shmblk.h"

#define SLOT_NS MEDIA_TICK_NS           // a record a slot, and a pass a tick
#define HISTORY 64u                     // ticks kept of a source: 6.4 s
#define RECOVERS_NS 1000000000LL        // after a step the talker's slots catch up with the new time this long at most
#define LOG_FAULTS 8u                   // lines in LOG_SPAN_NS at most
#define LOG_SPAN_NS 10000000000LL

_Static_assert(MTM_INPUTS == MILAN_MEDIA_MAX_AAF, "counts for every input");

struct mtm_passes *mtm_passes;
struct mtm_slots *mtm_slots;

struct sums {
	int64_t min, max, sum;
	uint32_t n;
};

// What one tick of the main thread says of a source: a report
struct part {
	int64_t start_ns, end_ns;
	struct sums of;
	uint32_t lost;                  // records of that time that were written over
	bool out;                       // its times are not one series
};

// A source's newest parts, oldest overwritten
struct history {
	struct part p[HISTORY];
	uint64_t n;
	uint64_t samples, left_out, lost;
};

// How far the main thread has come with a ring
struct feed {
	uint64_t next;                  // the serial it takes next
	uint64_t taken, lost, wrong;
	bool follows;                   // the record before `next` is known
};

static struct feed talker_feed, listener_feed;
static struct mtm_slot last_slot;       // the newest taken
static struct mtm_pass last_pass;
static int64_t recovers_until;          // gPTP time: until then the talker's times still hold a part of a step

// This tick's, of the records taken so far
static struct {
	struct sums slack, wake, level;
	uint64_t lost_before;
	bool out;
} talker_tick;
static struct {
	struct sums slack[MTM_INPUTS], delay, drain;
	uint64_t lost_before;
	bool out;
} listener_tick;

static struct history history[MTM_SOURCES];
static struct media_tm report;
static struct media_tm *block;
static void (*say)(int level, const char *fmt, ...);
static int64_t log_from_ns;
static unsigned logged;
static uint64_t unlogged;
static struct media_clock clock_was;    // the media clock at the last tick
static int64_t tick_was, tick_now;      // CLOCK_MONOTONIC
static uint32_t work_was[MTM_LOOPS][LOOP_BINS];

static const int64_t window_ns[MTM_WINDOWS] = {[MTM_1S] = 1000000000, [MTM_5S] = 5000000000};

bool media_tm_requested(void)
{
	const char *v = getenv("AVB_MEDIA_TELEMETRY");
	return v != NULL && strcmp(v, "1") == 0;
}

// ---- the memory ---------------------------------------------------------------------------------

enum { BLOCK, TALKER_RING, LISTENER_RING, NAMES };

// False when the name does not fit: cut short, it could be the media block's own
static bool name_of(char out[96], const char *media_name, unsigned which)
{
	static const char *const suffix[NAMES] = {[BLOCK] = MEDIA_TM_SUFFIX, [TALKER_RING] = MTM_TALKER_RING,
						  [LISTENER_RING] = MTM_LISTENER_RING};
	int n = snprintf(out, 96, "%s%s", media_name, suffix[which]);
	return n > 0 && n < 96;
}

// A new object each time: a reader of an old one keeps that one whole. Every page is there before the thread runs, or a
// page fault would be in its pass; milan-mediad's mlockall keeps them
static void *ring_map(const char *media_name, unsigned which, size_t size)
{
	char name[96];
	if (!name_of(name, media_name, which)) {
		errno = ENAMETOOLONG;
		return NULL;
	}
	(void)shm_unlink(name);
	const int fd = shm_open(name, O_RDWR | O_CREAT | O_EXCL, 0600);
	if (fd < 0) {
		return NULL;
	}
	const int none = posix_fallocate(fd, 0, (off_t)size);
	void *p = none == 0 ? mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_POPULATE, fd, 0) : MAP_FAILED;
	const int why = none != 0 ? none : errno;
	close(fd);
	if (p == MAP_FAILED) {
		(void)shm_unlink(name);
		errno = why;
		return NULL;
	}
	return p;
}

static void rings_unmap(void)
{
	if (mtm_passes != NULL) {
		munmap(mtm_passes, sizeof *mtm_passes);
	}
	if (mtm_slots != NULL) {
		munmap(mtm_slots, sizeof *mtm_slots);
	}
	mtm_passes = NULL;
	mtm_slots = NULL;
}

static bool rings_map(const char *media_name, bool talks, bool listens)
{
	mtm_slots = talks ? ring_map(media_name, TALKER_RING, sizeof *mtm_slots) : NULL;
	mtm_passes = listens && (!talks || mtm_slots != NULL) ? ring_map(media_name, LISTENER_RING, sizeof *mtm_passes) : NULL;
	if (mtm_slots != NULL) {
		mtm_slots->is = (struct mtm_ring_is){MTM_SLOTS_MAGIC, MTM_RING};
	}
	if (mtm_passes != NULL) {
		mtm_passes->is = (struct mtm_ring_is){MTM_PASSES_MAGIC, MTM_RING};
	}
	return (!talks || mtm_slots != NULL) && (!listens || mtm_passes != NULL);
}

static const struct sums none = {.min = INT64_MAX, .max = INT64_MIN};

static void begin_tick(void)
{
	talker_tick.slack = talker_tick.wake = talker_tick.level = none;
	talker_tick.lost_before = talker_feed.lost;
	talker_tick.out = false;
	for (unsigned i = 0; i < MTM_INPUTS; ++i) {
		listener_tick.slack[i] = none;
	}
	listener_tick.delay = listener_tick.drain = none;
	listener_tick.lost_before = listener_feed.lost;
	listener_tick.out = false;
}

static void begin(const struct mtm_settings *set)
{
	media_clock_init(&clock_was);
	tick_was = milan_mono_ns();
	talker_feed = listener_feed = (struct feed){0};
	memset(history, 0, sizeof history);
	memset(work_was, 0, sizeof work_was);
	log_from_ns = 0;
	logged = 0;
	unlogged = 0;
	report = (struct media_tm){.size = sizeof report, .talks = set->talks, .inputs = set->inputs, .lead_ns = set->lead_ns,
				   .fixed_delay_ns = set->fixed_delay_ns, .late_ns = set->late_ns, .guard_ns = set->guard_ns,
				   .early_ns = set->early_ns, .loops = set->loops};
	begin_tick();
}

bool media_tm_start(const char *media_name, const struct mtm_settings *set, void (*log)(int, const char *, ...))
{
	char name[96];
	say = log;
	begin(set);
	const bool named = name_of(name, media_name, BLOCK);
	block = named && rings_map(media_name, set->talks, set->inputs != 0u)
			? shmblk_create(name, sizeof *block, MEDIA_TM_MAGIC, MEDIA_TM_VERSION)
			: NULL;
	if (block == NULL) {
		const int why = named ? errno : ENAMETOOLONG;
		rings_unmap();
		errno = why;
	}
	return block != NULL;
}

void media_tm_remove(const char *media_name)
{
	char name[96];
	for (unsigned which = 0; which < NAMES; ++which) {
		if (name_of(name, media_name, which)) {
			(void)shm_unlink(name);
		}
	}
}

// ---- the windows --------------------------------------------------------------------------------

static void sum(struct sums *s, int64_t v)
{
	s->min = v < s->min ? v : s->min;
	s->max = v > s->max ? v : s->max;
	s->sum += v;
	s->n++;
}

static void add(enum mtm_source source, const struct part *p)
{
	struct history *h = &history[source];
	h->p[h->n++ % HISTORY] = *p;
	h->left_out += p->out;
	h->lost += p->lost;
	h->samples += p->out ? 0u : p->of.n;
}

// This tick's part of a source
static struct part part_of(const struct sums *s, uint64_t lost, bool out)
{
	return (struct part){.start_ns = tick_was, .end_ns = tick_now, .of = *s, .lost = (uint32_t)lost, .out = out};
}

static void add_records(enum mtm_source source, const struct sums *s, uint64_t lost, bool out)
{
	const struct part p = part_of(s, lost, out);
	add(source, &p);
}

// The time that a part's records speak for
static int64_t covered_ns(const struct part *p)
{
	const int64_t covered = p->end_ns - p->start_ns - (int64_t)p->lost * SLOT_NS;
	return p->out || covered < 0 ? 0 : covered;
}

// A window ends at the newest part and goes back to the one that makes it long enough. With less than half of its length
// covered there is none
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
		w->left_out += p->out;
		covered += covered_ns(p);
		if (p->out || p->of.n == 0u) {
			continue;
		}
		w->sum += p->of.sum;
		w->samples += p->of.n;
		w->min = p->of.min < w->min ? p->of.min : w->min;
		w->max = p->of.max > w->max ? p->of.max : w->max;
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

// ---- the faults ---------------------------------------------------------------------------------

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
	char skipped[32] = "", woke[48] = "", done[64] = "";
	if (happened(f, MTM_SKIPPED)) {
		snprintf(skipped, sizeof skipped, " skipped %u slots;", f->missed);
	}
	if ((f->have & MTM_HAVE_WAKE) != 0u) {
		snprintf(woke, sizeof woke, " woke %lld us late;", (long long)f->wake_late_ns / 1000);
	}
	if ((f->have & MTM_HAVE_SLACK) != 0u) {
		snprintf(done, sizeof done, " done %lld us after the slot's time;", (long long)-f->slack_ns / 1000);
	}
	say(LOG_WARNING, "talker:%s%s%s%s%s%s", happened(f, MTM_LATE_SEND) ? " late;" : "", skipped,
	    happened(f, MTM_SEND_ERROR) ? " a PDU not taken;" : "", woke, done, stepped_near(f));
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
	say(LOG_WARNING, "listener: input %u:%s%s%s%s%s%s%s", f->index, missing, late, happened(f, MTM_EARLY) ? " too early;" : "",
	    happened(f, MTM_BACK) ? " the sequence went back;" : "", delay, pdu, stepped_near(f));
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

static struct mtm_fault *place_of(struct mtm_side *side)
{
	if (side->found < MTM_KEPT) {
		return &side->first[side->found];
	}
	if (side->found < 2u * MTM_KEPT) {
		return &side->last[side->found - MTM_KEPT];
	}
	memmove(&side->last[0], &side->last[1], sizeof side->last - sizeof side->last[0]);
	return &side->last[MTM_KEPT - 1u];
}

static void found(struct mtm_side *side, struct mtm_fault f)
{
	for (unsigned k = 0; k < MTM_FAULT_KINDS; ++k) {
		side->by_kind[k] += happened(&f, k);
	}
	f.taken_ns = tick_now;
	*place_of(side) = f;
	side->found++;
	log_fault(&f, side == &report.talker ? log_talker : log_listener);
}

// ---- the talker's records -----------------------------------------------------------------------

// A slot against the one before it
struct slot_is {
	uint32_t skipped;               // slots skipped between them
	bool stepped;                   // gPTP time did, or the media clock started over
	int64_t slack;
};

// The slots between two records, by their times: the count's low half must say the same, or the slots started over
static struct slot_is slot_since(const struct mtm_slot *s, const struct mtm_slot *last)
{
	const uint16_t counted = (uint16_t)(s->skipped - last->skipped);
	const int64_t between = (s->t - last->t + SLOT_NS / 2) / SLOT_NS - 1;
	const bool stepped = s->jumps != last->jumps || between < 0 || (uint16_t)between != counted;
	const int64_t skipped = stepped ? counted : between;
	return (struct slot_is){.skipped = (uint32_t)skipped, .stepped = stepped,
				.slack = report.lead_ns + skipped * SLOT_NS - s->woke - s->work};
}

static uint8_t slot_kinds(const struct mtm_slot *s, const struct slot_is *is, bool sure)
{
	uint8_t kinds = 0;
	if (sure && s->sent != 0u && is->slack < -report.late_ns) {
		kinds |= 1u << MTM_LATE_SEND;
	}
	if (is->skipped != 0u && (s->flags & MTM_SLOT_OUTPUT) != 0u) {
		kinds |= 1u << MTM_SKIPPED;
	}
	return kinds | (s->sent < s->pdus ? 1u << MTM_SEND_ERROR : 0u);
}

static struct mtm_fault slot_fault(const struct mtm_slot *s, const struct slot_is *is, bool recovers)
{
	const bool loops = (s->flags & MTM_SLOT_LOOPS) != 0u, tu = (s->flags & MTM_SLOT_TU) != 0u;
	const unsigned times = MTM_HAVE_WAKE | (loops && s->sent != 0u ? MTM_HAVE_SLACK : 0u);
	return (struct mtm_fault){
		.gptp_ns = s->t - is->slack, .presentation_ns = s->t - report.lead_ns + report.fixed_delay_ns, .slack_ns = is->slack,
		.wake_late_ns = s->woke, .missed = is->skipped,
		.have = (uint16_t)(MTM_HAVE_STAMP | (is->stepped ? 0u : times) | (recovers ? MTM_AFTER_STEP : tu ? 0u : MTM_TIME_SURE))};
}

static void slot_figures(const struct mtm_slot *s, const struct slot_is *is)
{
	if (s->sent != 0u) {
		sum(&talker_tick.wake, s->woke);
	}
	if (s->sent != 0u && (s->flags & MTM_SLOT_LOOPS) != 0u) {
		sum(&talker_tick.slack, is->slack);
	}
	if ((s->flags & MTM_SLOT_PLAYS) != 0u) {
		sum(&talker_tick.level, s->level);
	}
}

// The first record has none before it to tell what came between, nor has the first after lost ones: it tells of a step only
static void judge_slot(const struct mtm_slot *s)
{
	const bool first = talker_feed.taken == 0u, follows = talker_feed.follows;
	const struct slot_is is = slot_since(s, &last_slot);
	const bool stepped = follows ? is.stepped : !first && s->jumps != last_slot.jumps;
	last_slot = *s;
	talker_feed.follows = true;
	if (stepped || first) {
		recovers_until = stepped ? s->t + RECOVERS_NS : INT64_MIN;
	}
	const bool recovers = stepped || s->t < recovers_until;
	talker_tick.out |= recovers;
	if (!follows) {
		return;
	}
	slot_figures(s, &is);
	struct mtm_fault f = slot_fault(s, &is, recovers);
	f.kinds = slot_kinds(s, &is, !recovers);
	if (f.kinds != 0u) {
		found(&report.talker, f);
	}
}

// ---- the listener's records ---------------------------------------------------------------------

static bool pass_stepped(const struct mtm_pass *p, const struct mtm_pass *last)
{
	const int64_t raw = p->mono - last->mono, apart = p->now - last->now - raw, limit = GPTP_BACK_NS + raw / 1000;
	const bool timed = (p->flags & last->flags & MTM_PASS_TICK) != 0u;
	return p->jumps != last->jumps || (timed && (apart > limit || apart < -limit));
}

static int64_t pass_delay(const struct mtm_pass *p)
{
	return (int64_t)p->wake_late + p->drained;
}

// By how much a late PDU missed each test that found it. The record says which held one did; of the two others one is for
// an idle playout, and the last for a write that came short
static void missed_by(const struct mtm_pdu *d, int64_t by[MTM_LATE_TESTS])
{
	const bool held = (d->flags & MTM_PDU_HELD_LATE) != 0u, idle = d->written < 0;
	const bool judged = (d->flags & (MTM_PDU_TV | MTM_PDU_TU)) == MTM_PDU_TV;
	const bool short_write = !idle && (!held || d->written < (int)MEDIA_CLOCK_SLOT_FRAMES);
	by[MTM_TEST_HELD] = held ? -(int64_t)d->margin : 0;
	by[MTM_TEST_IDLE] = idle && judged ? -PLAYOUT_HOLD_MAX_NS - (int64_t)d->margin : 0;
	by[MTM_TEST_SHORT] = short_write ? report.guard_ns - d->margin : 0;
}

// Whether the listener's own delay is as long as what the late PDU was short of. It can be measured a little short, so
// between the two answers there is none
static enum mtm_input_count cause_of(bool delay_known, int64_t delay, int64_t deficit)
{
	if (delay_known && delay >= deficit) {
		return MTM_N_LATE_COVERS;
	}
	return delay_known && delay + MTM_DELAY_UNSURE_NS < deficit ? MTM_N_LATE_SHORT : MTM_N_LATE_UNKNOWN;
}

static void late_pdu(struct mtm_fault *f, const struct mtm_pdu *d)
{
	int64_t by[MTM_LATE_TESTS];
	missed_by(d, by);
	for (unsigned k = 0; k < MTM_LATE_TESTS; ++k) {
		if (by[k] > 0) {
			f->tests |= (uint8_t)(1u << k);
			f->deficit_ns = by[k] > f->deficit_ns ? by[k] : f->deficit_ns;
			report.input[f->index][MTM_N_TEST + k]++;
		}
	}
	f->kinds |= 1u << MTM_LATE;
	f->have |= MTM_HAVE_LATE;
	f->written = d->written;
	report.input[f->index][cause_of((f->have & MTM_HAVE_DELAY) != 0u, f->delay_ns, f->deficit_ns)]++;
}

static void sequence(struct mtm_fault *f, const struct mtm_pdu *d)
{
	const bool missing = d->gap < 127u;             // a step of 2 to 127
	f->kinds |= 1u << (missing ? MTM_MISSING : MTM_BACK);
	f->have |= MTM_HAVE_LAST_SEQ;
	f->last_seq = (uint8_t)(d->seq - d->gap - 1u);
	f->missed = missing ? d->gap : 0u;
	report.input[f->index][missing ? MTM_N_MISSING : MTM_N_BACK] += missing ? d->gap : 1u;
}

static struct mtm_fault pdu_fault(const struct mtm_pass *p, const struct mtm_pdu *d, bool stepped)
{
	const bool tv = (d->flags & MTM_PDU_TV) != 0u, sure = tv && (d->flags & MTM_PDU_TU) == 0u && !stepped;
	const bool delay = !stepped && (p->flags & (MTM_PASS_TICK | MTM_PASS_BEFORE)) == MTM_PASS_TICK;
	return (struct mtm_fault){
		.gptp_ns = p->now, .presentation_ns = p->now + d->margin, .slack_ns = d->margin, .delay_ns = pass_delay(p),
		.have = (uint16_t)(MTM_HAVE_PDU | (tv ? MTM_HAVE_STAMP | MTM_HAVE_SLACK : 0u) | (delay ? MTM_HAVE_DELAY : 0u) |
				   (sure ? MTM_TIME_SURE : 0u) | (stepped ? MTM_AFTER_STEP : 0u)),
		.index = d->flags & MTM_PDU_INPUT, .seq = d->seq};
}

static void judge_pdu(const struct mtm_pass *p, const struct mtm_pdu *d, bool stepped)
{
	struct mtm_fault f = pdu_fault(p, d, stepped);
	if ((d->flags & (MTM_PDU_TV | MTM_PDU_TU)) == MTM_PDU_TV && d->written != MTM_NOT_PLAYED) {
		sum(&listener_tick.slack[f.index], d->margin);
	}
	if (d->gap != 0u) {
		sequence(&f, d);
	}
	if ((d->flags & MTM_PDU_LATE) != 0u) {
		late_pdu(&f, d);
	}
	if ((d->flags & MTM_PDU_TV) != 0u && d->margin > report.early_ns) {
		f.kinds |= 1u << MTM_EARLY;
	}
	if (f.kinds != 0u) {
		found(&report.listener, f);
	}
}

static void judge_pass(const struct mtm_pass *p, const struct mtm_pdu pdu[MTM_PDUS])
{
	const bool stepped = listener_feed.taken != 0u && pass_stepped(p, &last_pass);
	last_pass = *p;
	listener_tick.out |= stepped;
	if ((p->flags & MTM_PASS_TICK) != 0u) {
		sum(&listener_tick.delay, pass_delay(p));
		sum(&listener_tick.drain, p->pdus);
	}
	for (unsigned k = 0; k < p->pdus && k < MTM_PDUS; ++k) {
		judge_pdu(p, &pdu[k], stepped);
	}
	report.listener.unseen += p->pdus > MTM_PDUS ? p->pdus - MTM_PDUS : 0u;
}

// ---- the rings ----------------------------------------------------------------------------------

enum taken { GONE, WRONG, TAKEN };

static enum taken take_slot(uint64_t serial)
{
	struct mtm_slot s;
	if (!mtm_take_slot(mtm_slots, serial, &s)) {
		return GONE;
	}
	if (s.serial != (uint32_t)serial) {
		return WRONG;
	}
	judge_slot(&s);
	return TAKEN;
}

static enum taken take_pass(uint64_t serial)
{
	struct mtm_pass p;
	struct mtm_pdu pdu[MTM_PDUS];
	if (!mtm_take_pass(mtm_passes, serial, &p, pdu)) {
		return GONE;
	}
	if (p.serial != (uint32_t)serial) {
		return WRONG;
	}
	judge_pass(&p, pdu);
	return TAKEN;
}

// Past the records written over, the one being written over now with them
static void skip_lost(struct feed *f, uint64_t head)
{
	if (head - f->next >= MTM_RING) {
		const uint64_t oldest = head - MTM_RING + 1u;
		f->lost += oldest - f->next;
		f->next = oldest;
		f->follows = false;
	}
}

// All records given by now
static void take_ring(const _Atomic uint64_t *ring_head, struct feed *f, enum taken (*take)(uint64_t serial))
{
	const uint64_t head = atomic_load_explicit(ring_head, memory_order_acquire);
	skip_lost(f, head);
	while (f->next != head) {
		const enum taken is = take(f->next);
		if (is == GONE) {
			skip_lost(f, atomic_load_explicit(ring_head, memory_order_acquire));
			if (head - f->next > MTM_RING) {
				return;         // even `head` is written over: the rest at the next tick
			}
			continue;
		}
		if (is == WRONG) {
			f->wrong++;
			f->lost++;
			f->follows = false;
		}
		f->taken += is == TAKEN;
		f->next++;
	}
}

static void take_talker(void)
{
	take_ring(&mtm_slots->head, &talker_feed, take_slot);
	const uint64_t lost = talker_feed.lost - talker_tick.lost_before;
	add_records(MTM_TALKER_SLACK, &talker_tick.slack, lost, talker_tick.out);
	add_records(MTM_TALKER_WAKE, &talker_tick.wake, lost, talker_tick.out);
	add_records(MTM_TALKER_FIFO, &talker_tick.level, lost, false);
}

static void take_listener(void)
{
	take_ring(&mtm_passes->head, &listener_feed, take_pass);
	const uint64_t lost = listener_feed.lost - listener_tick.lost_before;
	for (unsigned i = 0; i < report.inputs && i < MTM_INPUTS; ++i) {
		add_records(MTM_LISTENER_SLACK + i, &listener_tick.slack[i], lost, listener_tick.out);
	}
	add_records(MTM_LISTENER_DELAY, &listener_tick.delay, lost, listener_tick.out);
	add_records(MTM_LISTENER_DRAIN, &listener_tick.drain, lost, false);
}

// ---- what the main thread measures itself -------------------------------------------------------

// Whether the media clock tracks the input that is set as its source: not
// while it holds over, for a lost input or for one that another follows
static bool tracks(const struct media_clock *c)
{
	return c->following && c->locked && c->ref_source == c->source;
}

static void take_clock(const struct media_clock *is)
{
	const struct media_clock *was = &clock_was;
	struct sums error = none;
	const bool other = tracks(is) != tracks(was) || is->source != was->source || is->run != was->run || is->epoch != was->epoch;
	if (!other && tracks(is) && is->anchor_p != was->anchor_p) {
		sum(&error, is->anchor_ts - media_clock_time_of(was, is->anchor_f));
	}
	add_records(MTM_CLOCK_ERROR, &error, 0, other);
	clock_was = *is;
}

// A loop's passes since the last tick, from the bins it counts them in (loop.h)
static void take_work(enum mtm_source source, struct loop *l, uint32_t was[LOOP_BINS])
{
	struct sums work = none;
	for (unsigned b = 0; b < LOOP_BINS; ++b) {
		const uint32_t is = atomic_load_explicit(&l->bins[b], memory_order_relaxed), n = is - was[b];
		const int64_t from = (int64_t)b * LOOP_BIN_NS;
		was[b] = is;
		if (n != 0u) {
			work.min = work.n == 0u ? from : work.min;
			work.max = from + LOOP_BIN_NS;
			work.sum += n * (from + LOOP_BIN_NS / 2);
			work.n += n;
		}
	}
	add_records(source, &work, 0, false);
}

static void take_passes(struct mtm_loop *l, const struct loop_prof *p)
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

static void take_loop(enum mtm_source source, unsigned which, struct loop *l)
{
	if (l != NULL) {
		take_work(source, l, work_was[which]);
		take_passes(&report.loop[which], &l->prof);
	}
}

// ---- the tick -----------------------------------------------------------------------------------

static void publish(int64_t gptp_now)
{
	report.published_ns = tick_now;
	report.published_gptp_ns = gptp_now;
	shmblk_begin(block);
	memcpy((char *)block + sizeof(struct shmblk_hdr), (const char *)&report + sizeof(struct shmblk_hdr),
	       sizeof report - sizeof(struct shmblk_hdr));
	shmblk_end(block);
}

void media_tm_roll(const struct mtm_tick *t)
{
	tick_now = t->now;
	if (mtm_slots != NULL) {
		take_talker();
	}
	if (mtm_passes != NULL) {
		take_listener();
	}
	take_clock(t->clock);
	take_loop(MTM_TALKER_WORK, MTM_LOOP_TALKER, t->talker_loop);
	take_loop(MTM_LISTENER_WORK, MTM_LOOP_LISTENER, t->listener_loop);
	for (unsigned s = 0; s < MTM_SOURCES; ++s) {
		roll_source(&history[s], &report.stat[s]);
	}
	begin_tick();
	tick_was = tick_now;
	publish(t->gptp_now);
}
