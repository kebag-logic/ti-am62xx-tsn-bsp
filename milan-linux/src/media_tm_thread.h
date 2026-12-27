// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm_thread.h - a media thread's side of media_tm.h, in its second build
// only. Two costs are kept apart:
//
//   a pass     adds to sums and extremes, in memory it writes anyway: no clock
//              reading, no lock, no system call, nothing shared
//   a report   every 50 ms: gives them to the main thread as one record, and
//              starts them anew. All else is worked out there, on CPU 0
//
// The report ring has one writer, which never waits for the reader nor looks at
// it: a report not taken in time is written over, and the reader finds out.
//
// A fault's own branch does what only a fault needs: it counts, and makes one
// record a pass at most, into a ring of its own. That one is not written over,
// as the first records tell most: with no place left a record is lost, counted.

#ifndef MILAN_MEDIA_TM_THREAD_H
#define MILAN_MEDIA_TM_THREAD_H

#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "gptp_time.h"
#include "media_tm.h"

#define MTM_LINE 64u
#define MTM_REPORTS 128u                // 6.4 s: the main thread, here every 100 ms, may be held up that long
#define MTM_RECORDS 64u                 // faults the main thread has not taken yet
#define MTM_FAULTS_A_REPORT 4u          // records between two reports; the other faults are only counted
#define MTM_REPORT_WORDS 24u            // three cache lines. A fourth costs its fetch: not without measuring it

// ---- the pieces a pass adds ---------------------------------------------------------------------

// What a report holds of one stream's slack. All of it from the same PDUs, so min <= mean <= max
struct mtm_sums {
	int64_t sum;
	uint64_t n;                     // as wide as the sum: the two are loaded, and stored, as a pair
	int32_t min, max;
};
#define MTM_NO_SUMS ((struct mtm_sums){.min = INT32_MAX, .max = INT32_MIN})

// A PDU's slack is the difference of its 32-bit stamp, so it fits
static inline void mtm_pdu(struct mtm_sums *s, int32_t slack)
{
	s->sum += slack;
	s->n++;
	s->min = slack < s->min ? slack : s->min;
	s->max = slack > s->max ? slack : s->max;
}

// The listener's passes over its ring
struct mtm_drains {
	int64_t delay_sum, delay_max;
	uint32_t passes, pdus, least, most;
};
#define MTM_NO_DRAINS ((struct mtm_drains){.delay_max = INT64_MIN, .least = UINT32_MAX})

static inline void mtm_delay(struct mtm_drains *d, int64_t delay)
{
	d->delay_sum += delay;
	d->delay_max = delay > d->delay_max ? delay : d->delay_max;
}

static inline void mtm_drain(struct mtm_drains *d, uint32_t pdus)
{
	d->passes++;
	d->pdus += pdus;
	d->least = pdus < d->least ? pdus : d->least;
	d->most = pdus > d->most ? pdus : d->most;
}

// The talker's slots that sent a PDU
struct mtm_slots {
	int64_t late_sum;                       // the hand-over after the slot's time: the slack's negative
	uint64_t n;                             // loaded and stored with it
	int64_t late_min, late_max;
	int64_t wake_max;
};
#define MTM_NO_SLOTS ((struct mtm_slots){.late_min = INT64_MAX, .late_max = INT64_MIN, .wake_max = INT64_MIN})

static inline void mtm_slot(struct mtm_slots *s, int64_t late, int64_t woke)
{
	s->late_sum += late;
	s->n++;
	s->late_min = late < s->late_min ? late : s->late_min;
	s->late_max = late > s->late_max ? late : s->late_max;
	s->wake_max = woke > s->wake_max ? woke : s->wake_max;
}

// ---- the report ---------------------------------------------------------------------------------

// What a report's figures cannot be used for
#define MTM_CUT_INPUT(i) (1u << (i))    // the input's stream, or its clock, is not the same in all of it
#define MTM_CUT_SLOTS (1u << 8)         // an output started or stopped, or the slots started anew on a new time
#define MTM_CUT_FIFO (1u << 9)          // the USB host did not play in all of it
#define MTM_CUT_ALL (1u << 10)          // the loop took its core, or left it
#define MTM_BEGINS (1u << 11)           // nothing is measured yet: it only gives the next one its start

struct mtm_stamp {
	uint64_t serial;                // counts the thread's reports, from 0
	int64_t end_ns;                 // CLOCK_MONOTONIC; the next one's start
	int64_t gptp, raw;              // gPTP time and CLOCK_MONOTONIC_RAW at one time, and the steps counted by then:
	uint32_t jumps;                 // two reports in a row tell whether gPTP time stepped between them
	uint32_t cuts;                  // MTM_CUT_*, MTM_BEGINS
};

struct mtm_listener_report {
	struct mtm_stamp at;
	struct mtm_drains drains;       // none on the packet socket, which has no tick
	int64_t sum[MTM_INPUTS];
	int32_t min[MTM_INPUTS], max[MTM_INPUTS];
	uint32_t n[MTM_INPUTS];
	uint32_t late[MTM_INPUTS];      // since the thread's start, modulo 2^32; what follows, in this report
	uint16_t covers[MTM_INPUTS], shorter[MTM_INPUTS];
};

struct mtm_talker_report {
	struct mtm_stamp at;
	struct mtm_slots slots;
	int64_t level_sum;              // frames
	int32_t level_min, level_max;
	uint32_t level_n;               // 0: the host did not play
	uint32_t pad;
};

_Static_assert(sizeof(struct mtm_listener_report) <= MTM_REPORT_WORDS * sizeof(uint64_t), "a report's lines");
_Static_assert(sizeof(struct mtm_talker_report) <= MTM_REPORT_WORDS * sizeof(uint64_t), "a report's lines");
_Static_assert(sizeof(struct mtm_listener_report) % sizeof(uint64_t) == 0u &&
	       sizeof(struct mtm_talker_report) % sizeof(uint64_t) == 0u, "whole words");

struct mtm_reports {
	_Alignas(MTM_LINE) _Atomic uint64_t head;       // reports given so far
	_Alignas(MTM_LINE) _Atomic uint64_t word[MTM_REPORTS][MTM_REPORT_WORDS];
};

// The writer's own: the serial of the report it is making
static inline uint32_t mtm_serial(const struct mtm_reports *r)
{
	return (uint32_t)atomic_load_explicit(&r->head, memory_order_relaxed);
}

// The memory of the thread's next report, for its prefetch
static inline const void *mtm_next(const struct mtm_reports *r)
{
	return &r->word[atomic_load_explicit(&r->head, memory_order_relaxed) % MTM_REPORTS];
}

static inline void mtm_give(struct mtm_reports *r, const void *report, size_t size)
{
	uint64_t head = atomic_load_explicit(&r->head, memory_order_relaxed);
	_Atomic uint64_t *to = r->word[head % MTM_REPORTS];
	// a reader that finds a word of this one in its copy of the one before in this place also sees this head
	atomic_thread_fence(memory_order_release);
	for (size_t k = 0; k < size / sizeof(uint64_t); ++k) {
		uint64_t word;
		memcpy(&word, (const char *)report + k * sizeof word, sizeof word);
		atomic_store_explicit(&to[k], word, memory_order_relaxed);
	}
	atomic_store_explicit(&r->head, head + 1u, memory_order_release);
}

// The main thread's: report `serial`, one given already. False when the writer has come round to its place: the copy may
// be of two reports. The serial in it proves nothing, the writer puts that first
static inline bool mtm_take(const struct mtm_reports *r, uint64_t serial, void *report, size_t size)
{
	const _Atomic uint64_t *from = r->word[serial % MTM_REPORTS];
	for (size_t k = 0; k < size / sizeof(uint64_t); ++k) {
		uint64_t word = atomic_load_explicit(&from[k], memory_order_relaxed);
		memcpy((char *)report + k * sizeof word, &word, sizeof word);
	}
	atomic_thread_fence(memory_order_acquire);
	return atomic_load_explicit(&r->head, memory_order_relaxed) - serial < MTM_REPORTS;
}

// ---- the faults ---------------------------------------------------------------------------------

// Of the block's counts of an input (enum mtm_input_count), those that the thread knows at once
enum { MTM_T_MISSING, MTM_T_BACK, MTM_T_TEST, MTM_THREAD_COUNTS = MTM_T_TEST + MTM_LATE_TESTS };

// The thread's counts since its start, each written by it alone, and its records
struct mtm_faults {
	_Alignas(MTM_LINE) _Atomic uint64_t by_kind[MTM_FAULT_KINDS];
	_Atomic uint64_t not_delivered;
	_Atomic uint64_t input[MTM_INPUTS][MTM_THREAD_COUNTS];  // the listener's
	_Atomic uint64_t head;                          // records given
	_Alignas(MTM_LINE) _Atomic uint64_t tail;       // records taken: the main thread's
	_Alignas(MTM_LINE) struct mtm_fault record[MTM_RECORDS];
};

// The thread's own: how many records it may still make
struct mtm_quota {
	uint32_t made;                  // since the last report
	bool pass_has_one;
};

static inline void mtm_count(_Atomic uint64_t *n, uint64_t more)
{
	atomic_store_explicit(n, atomic_load_explicit(n, memory_order_relaxed) + more, memory_order_relaxed);
}

// The place of the pass's one record, or NULL, counted: the pass has one already, the quota is used up, or no place is
// left. It is the main thread's after mtm_fault_done
static inline struct mtm_fault *mtm_fault_place(struct mtm_faults *f, struct mtm_quota *q)
{
	uint64_t head = atomic_load_explicit(&f->head, memory_order_relaxed);
	if (q->pass_has_one || q->made == MTM_FAULTS_A_REPORT ||
	    head - atomic_load_explicit(&f->tail, memory_order_acquire) == MTM_RECORDS) {
		mtm_count(&f->not_delivered, 1);
		return NULL;
	}
	q->pass_has_one = true;
	q->made++;
	return &f->record[head % MTM_RECORDS];
}

static inline void mtm_fault_done(struct mtm_faults *f)
{
	atomic_store_explicit(&f->head, atomic_load_explicit(&f->head, memory_order_relaxed) + 1u, memory_order_release);
}

struct mtm_thread {
	struct mtm_reports reports;
	struct mtm_faults faults;
};

extern struct mtm_thread mtm_talker, mtm_listener;

// The report's stamp: at `now`, a reading the loop has taken, and `mono`, the report's own CLOCK_MONOTONIC one
static inline struct mtm_stamp mtm_stamp(const struct mtm_reports *r, const struct gptp_reading *now, int64_t mono, uint32_t cuts)
{
	return (struct mtm_stamp){.serial = atomic_load_explicit(&r->head, memory_order_relaxed), .end_ns = mono,
				  .gptp = now->gptp, .raw = now->mono, .jumps = now->jumps, .cuts = cuts};
}

// Whether gPTP time stepped between two readings: a step that was counted, or
// one that shows against the raw clock beyond what their rates differ
static inline bool mtm_stepped(const struct gptp_reading *from, const struct gptp_reading *to)
{
	int64_t raw = to->mono - from->mono, limit = GPTP_BACK_NS + raw / 1000;
	int64_t apart = (to->gptp - from->gptp) - raw;
	return to->jumps != from->jumps || apart > limit || apart < -limit;
}

static inline struct gptp_reading mtm_reading(const struct mtm_stamp *s)
{
	return (struct gptp_reading){.gptp = s->gptp, .mono = s->raw, .jumps = s->jumps};
}

#endif // MILAN_MEDIA_TM_THREAD_H
