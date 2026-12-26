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

#ifndef MILAN_MEDIA_TM_THREAD_H
#define MILAN_MEDIA_TM_THREAD_H

#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "media_tm.h"

#define MTM_LINE 64u
#define MTM_RING 128u                   // the main thread empties it every 100 ms; a power of two
#define MTM_SERIES 4u                   // the sources one thread measures
#define MTM_FAULTS_A_REPORT 4u          // records between two reports; the others are only counted

// A closed bucket, as it leaves the thread
struct mtm_closed {
	uint32_t source;                // enum mtm_source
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

struct mtm_thread {
	struct mtm_series series[MTM_SERIES];
	unsigned n_series;
	unsigned owed;                  // bit k: series k's closed bucket is still here
	unsigned faults;                // records since the last report
	bool late;                      // the slot before was late: this one starts no run of late slots
	int64_t report_ns;              // the last report's own CLOCK_MONOTONIC reading
	// Written by the thread alone and seldom, read by the main thread at any time: on a line of their own, so that
	// the main thread's reads never take the one above, which every slot writes
	_Alignas(MTM_LINE) _Atomic uint64_t by_kind[MTM_FAULT_KINDS];
	_Atomic uint64_t not_delivered;
	_Atomic uint32_t head;
	_Alignas(MTM_LINE) _Atomic uint32_t tail;       // the main thread's
	struct mtm_entry ring[MTM_RING];
};

_Static_assert(offsetof(struct mtm_thread, by_kind) % MTM_LINE == 0u &&
	       offsetof(struct mtm_thread, by_kind) >= offsetof(struct mtm_thread, report_ns) + sizeof(int64_t),
	       "the counters share no line with what every slot writes");
_Static_assert(offsetof(struct mtm_thread, tail) % MTM_LINE == 0u &&
	       offsetof(struct mtm_thread, ring) >= offsetof(struct mtm_thread, tail) + MTM_LINE,
	       "nor does the main thread's tail with what this thread writes");

// What the thread writes of its struct in a slot, from the start: for its prefetch
#define MTM_THREAD_WRITES offsetof(struct mtm_thread, tail)

extern struct mtm_thread mtm_talker;

static inline void mtm_sample(struct mtm_series *s, int64_t v)
{
	s->sum += v;
	s->samples++;
	s->min = v < s->min ? v : s->min;
	s->max = v > s->max ? v : s->max;
}

// The next free place in the ring, or NULL; mtm_commit hands it over
static inline struct mtm_entry *mtm_place(struct mtm_thread *t)
{
	uint32_t head = atomic_load_explicit(&t->head, memory_order_relaxed);
	uint32_t tail = atomic_load_explicit(&t->tail, memory_order_acquire);
	return head - tail < MTM_RING ? &t->ring[head % MTM_RING] : NULL;
}

static inline void mtm_commit(struct mtm_thread *t)
{
	atomic_store_explicit(&t->head, atomic_load_explicit(&t->head, memory_order_relaxed) + 1u, memory_order_release);
}

static inline void mtm_hand_over(struct mtm_thread *t, unsigned k)
{
	struct mtm_entry *e = mtm_place(t);
	t->owed &= ~(1u << k);
	if (e != NULL) {
		e->is_fault = false;
		e->closed = t->series[k].closed;
		mtm_commit(t);
	}
}

// One closed bucket into the ring, if there is any: once a pass, so that a
// report costs its pass no more than closing them
static inline void mtm_pass(struct mtm_thread *t)
{
	if (t->owed != 0u) {
		mtm_hand_over(t, (unsigned)__builtin_ctz(t->owed));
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
	mtm_open(s, now);
}

// Every series ends its bucket at the report's own reading, t->report_ns
static inline void mtm_report(struct mtm_thread *t)
{
	for (unsigned k = 0; k < t->n_series; ++k) {
		mtm_close(t, k, t->report_ns);
	}
	t->faults = 0;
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
	t->late = false;
}

// It stops measuring: every closed bucket out, the last ones too
static inline void mtm_end(struct mtm_thread *t)
{
	mtm_report(t);
	while (t->owed != 0u) {
		mtm_pass(t);
	}
}

// A discontinuity of series k, seen at `now`: no window spans it. The bucket
// that ends there goes out as a report's does, one a pass. A bucket that holds
// nothing yet ends nowhere: it starts at `now`. So a cut beside a report closes
// nothing a second time.
static inline void mtm_restart(struct mtm_thread *t, unsigned k, int64_t now)
{
	struct mtm_series *s = &t->series[k];
	if (s->samples == 0u && s->cut_serial == s->closed.serial) {
		s->start_ns = now;      // since the last discontinuity
		return;
	}
	if (s->samples != 0u || s->left_out != 0u) {
		mtm_close(t, k, now);
	} else {
		s->start_ns = now;
	}
	s->generation++;
	s->cut_serial = s->closed.serial;
}

// The same for all the thread measures: its streams or their clock changed. A
// late slot before it says nothing of one after it.
static inline void mtm_restart_all(struct mtm_thread *t, int64_t now)
{
	for (unsigned k = 0; k < t->n_series; ++k) {
		mtm_restart(t, k, now);
	}
	t->late = false;
}

static inline void mtm_count(_Atomic uint64_t *n)
{
	atomic_store_explicit(n, atomic_load_explicit(n, memory_order_relaxed) + 1u, memory_order_relaxed);
}

// What went wrong in a slot, a bit a kind: each is counted. True if the slot
// gets a record: any but a late one after a late one, since a talker catching
// up sends many of those, and the first tells how it came to it.
static inline bool mtm_slot_faults(struct mtm_thread *t, unsigned kinds)
{
	for (unsigned k = 0; k < MTM_FAULT_KINDS; ++k) {
		if ((kinds & 1u << k) != 0u) {
			mtm_count(&t->by_kind[k]);
		}
	}
	unsigned late = kinds & 1u << MTM_LATE_SEND;
	bool record = kinds != late || (late != 0u && !t->late);
	t->late = late != 0u;
	return record;
}

// The record, to the main thread within the quota
static inline void mtm_fault(struct mtm_thread *t, const struct mtm_fault *f)
{
	struct mtm_entry *e = t->faults < MTM_FAULTS_A_REPORT ? mtm_place(t) : NULL;
	if (e == NULL) {
		mtm_count(&t->not_delivered);
		return;
	}
	t->faults++;
	e->is_fault = true;
	e->fault = *f;
	mtm_commit(t);
}

#endif // MILAN_MEDIA_TM_THREAD_H
