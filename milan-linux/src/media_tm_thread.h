// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm_thread.h - a media thread's side of media_tm.h, in its second build
// only: samples go into open buckets, and closed buckets and faults into a ring
// that the main thread empties.
//
// The thread stores to its own memory and never waits: no lock, no system call,
// no allocation. A full ring loses the record. The totals go on, so the next
// bucket makes them whole, and its serial shows that one is missing.
//
// Its counts are its own too. After each report, in a pass of its own, it gives
// the main thread a copy, whole, with the number of ring entries that belong to
// it: a late PDU, its tests and its record are seen together or not yet.
//
// What a pass may add besides a fixed part for each packet has a limit, however
// often a stream changes in it: a series closes one bucket for all its cuts on
// either side of a report, the cuts between two reads of the ring share one
// reading of the clock, and two faults at most are made a record of.

#ifndef MILAN_MEDIA_TM_THREAD_H
#define MILAN_MEDIA_TM_THREAD_H

#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "gptp_time.h"
#include "media.h"
#include "media_tm.h"

#define MTM_LINE 64u
#define MTM_RING 128u                   // the main thread empties it every 100 ms; a power of two
#define MTM_SERIES 6u                   // the sources one thread measures, at most
#define MTM_FAULTS_A_REPORT 4u          // records between two reports; the others are only counted
#define MTM_FAULTS_A_PASS 2u            // and in one pass, which must not take long
// The kinds that last: of a run of them only the first gets a record
#define MTM_LASTING (1u << MTM_LATE_SEND | 1u << MTM_LATE | 1u << MTM_EARLY)

// A closed bucket, as it leaves the thread
struct mtm_closed {
	uint16_t source;                // enum mtm_source
	bool unsure;                    // it began or ended later than it says, by an unknown time: no window counts it
	uint32_t serial;                // counts this source's closed buckets
	uint32_t generation;
	uint32_t samples;
	int64_t start_ns, end_ns;       // CLOCK_MONOTONIC, the end the next one's start
	int64_t sum, min, max;
	uint64_t total_samples;         // with this bucket, since the thread's start
	int64_t total_sum;
	uint64_t total_left_out;
};

struct mtm_entry {
	_Alignas(MTM_LINE) bool is_fault;
	union {
		struct mtm_closed closed;
		struct mtm_fault fault;
	};
};

// One source, in its thread's hands
struct mtm_series {
	_Alignas(MTM_LINE) int64_t sum; // the open bucket's
	int64_t min, max;
	uint32_t samples, left_out;
	int64_t start_ns;
	uint32_t generation;
	uint32_t cut_serial;            // the serial of the last bucket before this generation
	struct mtm_closed closed;       // the last one closed, until it is handed over
};

// What the thread counts since its start: 64-bit words, for the copy
struct mtm_counts {
	uint64_t handed;                // entries put into the ring
	uint64_t by_kind[MTM_FAULT_KINDS];
	uint64_t not_delivered;
	uint64_t input[MTM_INPUTS][MTM_INPUT_COUNTS];   // the listener's
};
#define MTM_WORDS(inputs) \
	((offsetof(struct mtm_counts, input) + (inputs) * sizeof((struct mtm_counts *)NULL)->input[0]) / sizeof(uint64_t))

struct mtm_thread {
	_Alignas(MTM_LINE) unsigned n_series;
	unsigned n_inputs;              // whose counts are published: 0 for the talker
	unsigned owed;                  // bit k: series k's closed bucket is still here
	unsigned counts_owed;           // the counts since the last report are not published yet
	unsigned faults;                // records since the last report
	unsigned pass_faults;           // and in this pass
	unsigned cut;                   // bit k: series k was cut in this pass
	unsigned lasting[MTM_INPUTS];   // the lasting kinds of each input's PDU before; the talker's slot before in [0]
	unsigned unsure;                // bit k: series k's open bucket is (struct mtm_closed)
	int64_t cut_ns;                 // the time that cuts share, 0 before the first of them
	int64_t report_ns;              // the last report's own CLOCK_MONOTONIC reading
	struct mtm_counts counts;
	struct mtm_series series[MTM_SERIES];
	// For the main thread, on lines that no slot or pass writes but the one after a report
	_Alignas(MTM_LINE) _Atomic uint32_t seq;        // odd while the copy is written
	_Atomic uint64_t published[MTM_WORDS(MTM_INPUTS)];
	_Alignas(MTM_LINE) _Atomic uint64_t tail;       // the main thread's
	struct mtm_entry ring[MTM_RING];
};

_Static_assert(offsetof(struct mtm_thread, seq) % MTM_LINE == 0u &&
	       offsetof(struct mtm_thread, seq) >= offsetof(struct mtm_thread, series) + sizeof(struct mtm_series[MTM_SERIES]),
	       "what the main thread reads shares no line with what every slot writes");
_Static_assert(offsetof(struct mtm_thread, tail) % MTM_LINE == 0u &&
	       offsetof(struct mtm_thread, ring) >= offsetof(struct mtm_thread, tail) + MTM_LINE,
	       "nor does the main thread's tail with what this thread writes");

// What the thread writes of its struct in a slot, for its prefetch: from the start up to its inputs' counts, and its series
#define MTM_WRITES(inputs) (offsetof(struct mtm_thread, counts) + MTM_WORDS(inputs) * sizeof(uint64_t))

extern struct mtm_thread mtm_talker, mtm_listener;

static inline void mtm_sample(struct mtm_series *s, int64_t v)
{
	s->sum += v;
	s->samples++;
	s->min = v < s->min ? v : s->min;
	s->max = v > s->max ? v : s->max;
}

// The next free place in the ring, or NULL. An entry put there is the main
// thread's with the next published counts, which hold how many there are
static inline struct mtm_entry *mtm_place(struct mtm_thread *t)
{
	uint64_t tail = atomic_load_explicit(&t->tail, memory_order_acquire);
	return t->counts.handed - tail < MTM_RING ? &t->ring[t->counts.handed % MTM_RING] : NULL;
}

// The counts as they are now, between two passes, for the main thread
static inline void mtm_publish(struct mtm_thread *t)
{
	const uint64_t *from = (const uint64_t *)&t->counts;
	uint32_t seq = atomic_load_explicit(&t->seq, memory_order_relaxed);
	atomic_store_explicit(&t->seq, seq + 1u, memory_order_relaxed);
	atomic_thread_fence(memory_order_release);
	for (unsigned k = 0; k < MTM_WORDS(t->n_inputs); ++k) {
		atomic_store_explicit(&t->published[k], from[k], memory_order_relaxed);
	}
	atomic_store_explicit(&t->seq, seq + 2u, memory_order_release);
	t->counts_owed = 0;
}

static inline void mtm_hand_over(struct mtm_thread *t, unsigned k)
{
	struct mtm_entry *e = mtm_place(t);
	t->owed &= ~(1u << k);
	if (e != NULL) {
		e->is_fault = false;
		e->closed = t->series[k].closed;
		t->counts.handed++;
	}
}

// The next cut reads the clock: the thread has waited, or reads its ring anew
static inline void mtm_new_time(struct mtm_thread *t)
{
	t->cut_ns = 0;
}

// The next cut may close a bucket too
static inline void mtm_allow_cuts(struct mtm_thread *t)
{
	t->cut = 0;
	mtm_new_time(t);
}

// A new pass. One closed bucket goes into the ring, if there is any, and after
// the last one the counts go out, so that a report costs its pass no more than
// closing the buckets
static inline void mtm_pass(struct mtm_thread *t)
{
	t->pass_faults = 0;
	mtm_allow_cuts(t);
	if (t->owed != 0u) {
		mtm_hand_over(t, (unsigned)__builtin_ctz(t->owed));
	} else if (t->counts_owed != 0u) {
		mtm_publish(t);
	}
}

static inline void mtm_open(struct mtm_series *s, int64_t now)
{
	s->sum = 0;
	s->min = INT64_MAX;
	s->max = INT64_MIN;
	s->samples = 0;
	s->left_out = 0;
	s->start_ns = now;
}

// Series k's bucket ends at `now`, and the next one starts there
static inline void mtm_close(struct mtm_thread *t, unsigned k, int64_t now)
{
	struct mtm_series *s = &t->series[k];
	struct mtm_closed *c = &s->closed;
	if ((t->owed & 1u << k) != 0u) {
		mtm_hand_over(t, k);
	}
	c->serial++;
	c->generation = s->generation;
	c->unsure = (t->unsure & 1u << k) != 0u;
	c->samples = s->samples;
	c->start_ns = s->start_ns;
	c->end_ns = now;
	c->sum = s->sum;
	c->min = s->min;
	c->max = s->max;
	c->total_samples += s->samples;
	c->total_sum += s->sum;
	c->total_left_out += s->left_out;
	t->owed |= 1u << k;
	t->unsure &= ~(1u << k);
	mtm_open(s, now);
}

// Every series ends its bucket at the report's own reading, t->report_ns.
// Counts still owed go out here: few passes since the last report, or a cut in
// each, kept them back, and must not for longer.
static inline void mtm_report(struct mtm_thread *t)
{
	for (unsigned k = 0; k < t->n_series; ++k) {
		mtm_close(t, k, t->report_ns);
	}
	if (t->counts_owed != 0u) {
		mtm_publish(t);
	}
	t->faults = 0;
	t->counts_owed = 1;
	mtm_allow_cuts(t);
}

// The thread measures from `now` on, after a time in which it did not
static inline void mtm_begin(struct mtm_thread *t, int64_t now)
{
	for (unsigned k = 0; k < t->n_series; ++k) {
		struct mtm_series *s = &t->series[k];
		mtm_open(s, now);
		s->generation++;
		s->cut_serial = s->closed.serial;
	}
	t->unsure = 0;
	memset(t->lasting, 0, sizeof t->lasting);
}

// It stops measuring: every closed bucket out, the last ones too, and the counts
static inline void mtm_end(struct mtm_thread *t)
{
	mtm_report(t);
	while (t->owed != 0u || t->counts_owed != 0u) {
		mtm_pass(t);
	}
}

// The open bucket starts again at `now`, its samples left out
static inline void mtm_drop(struct mtm_series *s, int64_t now)
{
	uint32_t left_out = s->left_out + s->samples;
	mtm_open(s, now);
	s->left_out = left_out;
}

// A discontinuity of series k, seen at `now`: no window spans it. The bucket
// that ends there goes out as a report's does, one a pass. One with no sample
// ends nowhere, it starts at `now`: so a cut beside a report closes nothing a
// second time. Nor does a second cut in one pass: what came between the two is
// left out, or a burst of them would close a bucket each.
static inline void mtm_restart(struct mtm_thread *t, unsigned k, int64_t now)
{
	struct mtm_series *s = &t->series[k];
	if (s->samples == 0u) {
		s->start_ns = now;
	} else if ((t->cut & 1u << k) != 0u) {
		mtm_drop(s, now);
	} else {
		mtm_close(t, k, now);
	}
	t->cut |= 1u << k;
	if (s->cut_serial != s->closed.serial) {        // a bucket went out since the last discontinuity
		s->generation++;
		s->cut_serial = s->closed.serial;
	}
}

// The same for all the thread measures: its streams or their clock changed. A
// late slot before it says nothing of one after it.
static inline void mtm_restart_all(struct mtm_thread *t, int64_t now)
{
	for (unsigned k = 0; k < t->n_series; ++k) {
		mtm_restart(t, k, now);
	}
	memset(t->lasting, 0, sizeof t->lasting);
}

// The same for series `first` to `end` - 1, at a time that all cuts share up to
// the next mtm_new_time, however many there are. Those after the first of them
// came later than that time, so it is not known what the buckets on either side
// of them cover.
static inline void mtm_cut(struct mtm_thread *t, unsigned first, unsigned end)
{
	bool later = t->cut_ns != 0;
	if (!later) {
		t->cut_ns = milan_mono_ns();
	}
	const unsigned these = (1u << end) - (1u << first), unsure = later ? these : 0u;
	t->unsure |= unsure;
	for (unsigned k = first; k < end; ++k) {
		mtm_restart(t, k, t->cut_ns);
	}
	t->unsure = (t->unsure & ~these) | unsure;
}

// Whether one more record is within the quota. One that is not costs no more
// than its count
static inline bool mtm_quota(struct mtm_thread *t)
{
	if (t->faults < MTM_FAULTS_A_REPORT && t->pass_faults < MTM_FAULTS_A_PASS) {
		return true;
	}
	t->counts.not_delivered++;
	return false;
}

// What went wrong in a slot, or with a PDU of input `in`, a bit a kind: each is
// counted. True if the thread is to make a record of it (mtm_fault): within the
// quota, and not of one that is only late, or early, as the one before was. A
// thread that catches up has many of those, and the first tells how it came to
// it.
static inline bool mtm_faults(struct mtm_thread *t, unsigned in, unsigned kinds)
{
	bool record = (kinds & ~t->lasting[in]) != 0u;
	t->lasting[in] = kinds & MTM_LASTING;
	for (unsigned left = kinds; left != 0u; left &= left - 1u) {
		t->counts.by_kind[__builtin_ctz(left)]++;
	}
	return record && mtm_quota(t);
}

// The record that mtm_faults asked for, to the main thread. It is of the quota
// with a full ring too: making it is what takes the time.
static inline void mtm_fault(struct mtm_thread *t, const struct mtm_fault *f)
{
	t->faults++;
	t->pass_faults++;
	struct mtm_entry *e = mtm_place(t);
	if (e == NULL) {
		t->counts.not_delivered++;
		return;
	}
	e->is_fault = true;
	e->fault = *f;
	t->counts.handed++;
}

// Whether gPTP time stepped between two readings: a step that was counted, or
// one that shows against the raw clock beyond what their rates differ
static inline bool mtm_stepped(const struct gptp_reading *from, const struct gptp_reading *to)
{
	int64_t raw = to->mono_raw - from->mono_raw, limit = GPTP_BACK_NS + raw / 1000;
	int64_t apart = (to->gptp - from->gptp) - raw;
	return to->jumps != from->jumps || apart > limit || apart < -limit;
}

#endif // MILAN_MEDIA_TM_THREAD_H
