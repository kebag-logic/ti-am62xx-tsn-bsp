// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// playout.c - see playout.h.

#define _GNU_SOURCE
#include "playout.h"
#include "loop_prefetch.h"

#include <errno.h>
#include <sched.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "loop_prof.h"
#include "servo.h"

// milan-mediad -Z with AVB_LOOP_STATS=1 (loop_prof.h prof_copy): playout_stats.c compiles this file again with
// PLAYOUT_STATS, as a unit of its own, for the writer thread that times its copy out of the ring, playout_main_stats.
// This unit's thread then has none of that code, and is built as it is without it. Weak: a test that links this file
// alone has neither that thread nor loop_prof.c's counts.
#ifndef PLAYOUT_STATS
#define PLAYOUT_STATS 0
#endif
#if PLAYOUT_STATS
void *playout_main_stats(void *arg);
static _Thread_local struct prof_copy *copy_st; // the writer thread's counts, NULL for none
#else
void *playout_main_stats(void *arg) __attribute__((weak));
struct prof_copy *prof_copy_of(const void *owner) __attribute__((weak));
#endif

#define FS 48000
#define TICK_NS MEDIA_TICK_NS           // the writer wakes every 125 us, at PLAYOUT_TICK_PHASE_NS (playout.h)
#define SERVO_NS 50000000               // a servo update every 50 ms
#define RESET_NS 1000000                // a presentation error past 1 ms is placed again
// a jump or an underrun this long after the last placement (CLOCK_MONOTONIC)
// is isolated: the playout is placed again at the next tick
#define ISOLATED_NS 1000000000
// sooner, the next placement waits this long: a host that does not take the IN
// packets (its capture not open) keeps the error growing, and would otherwise
// have the playout placed afresh every tick
#define BACKOFF_NS 100000000
#define CHUNK 64u                       // frames written to the PCM at once
// take()'s chunk, one per writer thread: milan-mediad runs a second playout for the jack. Defined once, by this unit,
// for its writer thread and the stats unit's (PLAYOUT_STATS), so that each thread carries one
#if PLAYOUT_STATS
extern _Thread_local int32_t playout_take_buf[CHUNK * PLAYOUT_MAX_CHANNELS];
#else
_Thread_local int32_t playout_take_buf[CHUNK * PLAYOUT_MAX_CHANNELS];
#endif

static void live_update(struct playout *p, const struct milan_media_playout *r)
{
	shmblk_begin(&p->live);
	p->live.p = *r;
	shmblk_end(&p->live);
}

void playout_report(const struct playout *p, struct milan_media_playout *out)
{
	struct playout_live copy;
	if (shmblk_snapshot(&p->live, &copy, sizeof copy)) {
		*out = copy.p;
	}
}

// One producer (playout.h), so a load and a store: the count and the stops
// change together, and the writer reads both in one load
void playout_want(struct playout *p, int delta)
{
	uint64_t d = atomic_load_explicit(&p->demand, memory_order_relaxed);
	int32_t n = (int32_t)(uint32_t)d + delta;
	uint64_t stops = (d >> 32) + (n <= 0);
	atomic_store_explicit(&p->demand, stops << 32 | (uint32_t)n, memory_order_release);
}

int playout_listening(const struct playout *p)
{
	return (int32_t)(uint32_t)atomic_load_explicit(&p->demand, memory_order_acquire);
}

int playout_attach(struct playout *p, struct audio_sink *snk)
{
	struct audio_sink *none = NULL;
	if (p->cfg.snk != NULL || snk == NULL ||
	    !atomic_compare_exchange_strong_explicit(&p->attach, &none, snk, memory_order_release, memory_order_relaxed)) {
		return EBUSY;
	}
	return 0;
}

bool playout_has_sink(struct playout *p)
{
	return p->cfg.snk != NULL || atomic_load_explicit(&p->attach, memory_order_acquire) != NULL;
}

void playout_drained(struct playout *p, int64_t t)
{
	atomic_store_explicit(&p->drained, t, memory_order_release);
}

// The presentation time up to which the writer takes frames at now: now, but
// not past the listener's last drain (playout_drained), and that held back at
// most PLAYOUT_HOLD_MAX_NS, or half the queue if that is less, so the queue
// always keeps the other half
static int64_t take_until(struct playout *p, int64_t now)
{
	int64_t d = atomic_load_explicit(&p->drained, memory_order_acquire);
	if (d == 0 || d >= now) {
		return now;
	}
	int64_t hold = p->cfg.queue_ns / 2 < PLAYOUT_HOLD_MAX_NS ? p->cfg.queue_ns / 2 : PLAYOUT_HOLD_MAX_NS;
	return d > now - hold ? d : now - hold;
}

void playout_position_lines(const struct playout *p, struct pf_set *s)
{
	if (p == NULL || !atomic_load_explicit(&p->running, memory_order_relaxed) || p->ring == NULL) {
		return;
	}
	pf_add(s, &p->next, sizeof p->next, false);
	pf_add(s, &p->done, sizeof p->done, false);
}

void playout_lines(const struct playout *p, unsigned row, int64_t f, unsigned frames, struct pf_set *s)
{
	if (p == NULL || !atomic_load_explicit(&p->running, memory_order_relaxed) || p->ring == NULL) {
		return;
	}
	pf_ring(s, p->ring, sizeof(int32_t) * p->cfg.channels, p->ring_frames - 1u, (uint32_t)(uint64_t)f, frames, true);
	pf_ring(s, p->commits + (size_t)(row < PLAYOUT_ROWS ? row : PLAYOUT_ROW_UNTAGGED) * p->ring_frames,
		sizeof *p->commits, p->ring_frames - 1u, (uint32_t)(uint64_t)f, frames, true);
}

// The reset's gate (playout.h). An input's call samples the generation (L0),
// announces itself (busy = 1), and checks the generation again (V); the writer
// closes the gate (a store), then places only once it reads busy at 0, and
// opens it with the next generation. busy = 1 and the second load on this
// side, the close and the load of busy on the writer's, are seq_cst: of each
// pair one sees the other's store. So a call that passed V announced itself
// before the close and holds the placement off until its busy = 0 (a release:
// its stores to the ring come before the clear); one that announced itself
// later finds the gate closed, or at another generation, and is refused. None
// of the four may be weaker: an acquire load after a release store may pass it
// (LDAPR), and the pair no longer excludes. No retry and no loop: a call that
// is refused returns 0, and the input's next PDU makes a new one; one admitted,
// its generation.
static uint64_t enter(struct playout *p)
{
	uint64_t g = atomic_load_explicit(&p->gate, memory_order_acquire);
	if (!(g & 1u)) {
		return 0;
	}
	atomic_store_explicit(&p->busy, 1, memory_order_seq_cst);
	if (atomic_load_explicit(&p->gate, memory_order_seq_cst) != g) {
		atomic_store_explicit(&p->busy, 0, memory_order_release);
		return 0;
	}
	return g;
}

static void leave(struct playout *p)
{
	atomic_store_explicit(&p->busy, 0, memory_order_release);
}

long playout_write(struct playout *p, int64_t f, unsigned off, unsigned n, unsigned stride, const int32_t *samples,
		   unsigned frames)
{
	int64_t from;
	return playout_write_span(p, f, off, n, stride, samples, frames, &from);
}

static size_t slot(const struct playout *p, int64_t g)
{
	return (size_t)((uint64_t)g & (p->ring_frames - 1u));
}

// What a write may store, frames [lo, hi): past the writer's guard and the
// last frame committed on its row or on one of its outputs (`h`), and less
// than a ring past what the writer has finished copying. The frames before
// lo are late, those from hi on past the ring.
struct run {
	int64_t lo, hi;
};

// The horizons: the last frame committed on each row and on each output. They
// are the input thread's own, of the generation it was admitted in.
//
// An input writes the same outputs PDU after PDU, and mostly no other row
// writes them. Each of those outputs then ends where the row ends, so such a
// write reads and moves the row's horizon alone, and leaves wl_out behind:
//   - only the outputs in both wl_own and wl_last of a row may be behind in
//     wl_out, and their horizon is that row's;
//   - any other write first brings wl_out up to date (settle);
//   - wl_own and wl_last change only with frames stored, so a write that
//     stored none takes no output from another row.

// Whether `row` repeats its last commit's outputs, each still its own
static bool repeats(const struct playout *p, unsigned row, uint64_t mask)
{
	return mask == p->wl_last[row] && (mask & ~p->wl_own[row]) == 0;
}

// wl_out up to date. An output a row owns but did not write last keeps its
// own, earlier horizon: the row's would refuse frames that are still free
static void settle(struct playout *p)
{
	for (unsigned r = 0; r < PLAYOUT_ROWS; ++r) {
		for (uint64_t m = p->wl_last[r] & p->wl_own[r]; m != 0; m &= m - 1u) {
			p->wl_out[__builtin_ctzll(m)] = p->wl_row[r];
		}
	}
}

// A new generation: nothing is committed yet
static void restart(struct playout *p, uint64_t gen)
{
	for (unsigned r = 0; r < PLAYOUT_ROWS; ++r) {
		p->wl_row[r] = INT64_MIN;
		p->wl_own[r] = 0;
		p->wl_last[r] = 0;
	}
	for (unsigned c = 0; c < PLAYOUT_MAX_CHANNELS; ++c) {
		p->wl_out[c] = INT64_MIN;
	}
	p->wl_gen = gen;
}

// The last frame committed on `row` or on an output of `mask`
static int64_t last_committed(struct playout *p, unsigned row, uint64_t mask)
{
	int64_t h = p->wl_row[row];
	if (repeats(p, row, mask)) {
		return h;
	}
	settle(p);
	for (uint64_t m = mask; m != 0; m &= m - 1u) {
		int64_t o = p->wl_out[__builtin_ctzll(m)];
		h = o > h ? o : h;
	}
	return h;
}

// The frames of a write's call: the first commit of a frame wins (playout.h).
// Each slot holds the outputs its write stored, so a map change needs nothing
// here: an output keeps its horizon whichever row writes it.
static struct run eligible(struct playout *p, uint64_t gen, unsigned row, uint64_t mask, int64_t f, unsigned frames,
			   int64_t next, int64_t done)
{
	if (gen != p->wl_gen) {
		restart(p, gen);
	}
	const int64_t h = last_committed(p, row, mask);
	const int64_t end = f + (int64_t)frames;
	int64_t lo = next + (int64_t)playout_guard(&p->cfg);
	lo = h >= lo ? h + 1 : lo;
	lo = f > lo ? f : lo < end ? lo : end;
	int64_t hi = done + (int64_t)p->ring_frames;
	hi = end < hi ? end : hi > lo ? hi : lo;
	return (struct run){lo, hi};
}

// The run stored: its last frame is the row's and the outputs' horizon, and
// the outputs are the row's own. For a repeat, the row's horizon says it all
static void committed(struct playout *p, unsigned row, uint64_t mask, struct run e)
{
	if (e.lo == e.hi) {
		return;
	}
	p->wl_row[row] = e.hi - 1;
	if (repeats(p, row, mask)) {
		return;
	}
	for (uint64_t m = mask; m != 0; m &= m - 1u) {
		p->wl_out[__builtin_ctzll(m)] = e.hi - 1;
	}
	for (unsigned r = 0; r < PLAYOUT_ROWS; ++r) {
		p->wl_own[r] &= ~mask;
	}
	p->wl_own[row] |= mask;
	p->wl_last[row] = mask;
}

// Frame g's record on `row`
static struct playout_commit *record_of(struct playout *p, unsigned row, int64_t g)
{
	return &p->commits[(size_t)row * p->ring_frames + slot(p, g)];
}

#if defined(__SANITIZE_THREAD__)
void __tsan_release(void *addr);
#endif

// A run's cells and outputs stored, before any of its tags: one release fence,
// so that a take that acquires one of the tags stored after it sees them all
// (C11 7.17.4). ThreadSanitizer does not model the fence: there each tag of the
// run is released as well, for its own slot alone
static inline void publish_fence(struct playout *p, unsigned row, struct run e)
{
	atomic_thread_fence(memory_order_release);
#if defined(__SANITIZE_THREAD__)
	for (int64_t g = e.lo; g < e.hi; ++g) {
		__tsan_release(&record_of(p, row, g)->tag);
	}
#else
	(void)p;
	(void)row;
	(void)e;
#endif
}

// The run's frames [e.lo, e.hi) on `row`, after publish_fence: relaxed, as the
// fence orders the run's cells and outputs before each. In stretches, up to the
// ring's end and then from its start
static inline void store_tags(struct playout *p, unsigned row, struct run e)
{
	int64_t g = e.lo;
	while (g < e.hi) {
		const int64_t ring_end = g + (int64_t)(p->ring_frames - slot(p, g));
		const int64_t end = e.hi < ring_end ? e.hi : ring_end;
		for (struct playout_commit *c = record_of(p, row, g); g < end; ++g, ++c) {
			atomic_store_explicit(&c->tag, g, memory_order_relaxed);
		}
	}
}

// playout_write_span's write, admitted by the gate in generation gen
static long span(struct playout *p, uint64_t gen, int64_t f, unsigned off, unsigned n, unsigned stride,
		 const int32_t *samples, unsigned frames, int64_t *from)
{
	const unsigned ch = p->cfg.channels;
	// the outputs stored, of the ring's channels (the copy stays within the
	// frame only for off + n <= ch, the caller's to keep)
	const uint64_t run = n == 0 || off >= 64 ? 0 : (n >= 64 ? ~0ull : (1ull << n) - 1u) << off;
	const uint64_t mask = run & (ch >= 64 ? ~0ull : (1ull << ch) - 1u);
	int64_t next = atomic_load_explicit(&p->next, memory_order_acquire);
	int64_t done = atomic_load_explicit(&p->done, memory_order_acquire);
	struct run e = eligible(p, gen, PLAYOUT_ROW_UNTAGGED, mask, f, frames, next, done);
	if (e.lo < e.hi) {
		for (int64_t g = e.lo; g < e.hi; ++g) {
			memcpy(&p->ring[slot(p, g) * ch + off], &samples[(size_t)(g - f) * stride], sizeof(int32_t) * n);
			record_of(p, PLAYOUT_ROW_UNTAGGED, g)->mask = mask;
		}
		publish_fence(p, PLAYOUT_ROW_UNTAGGED, e);
		store_tags(p, PLAYOUT_ROW_UNTAGGED, e);
	}
	committed(p, PLAYOUT_ROW_UNTAGGED, mask, e);
	// frames the writer claimed meanwhile count late, played or not (PTO401
	// R4): what is left is one run, up to the ring's end or the last
	atomic_thread_fence(memory_order_seq_cst);
	int64_t after = atomic_load_explicit(&p->next, memory_order_seq_cst);
	const int64_t first = after > e.lo ? after : e.lo;
	long written = first < e.hi ? (long)(e.hi - first) : 0;
	*from = written > 0 ? first : e.hi;
	return written;
}

long playout_write_span(struct playout *p, int64_t f, unsigned off, unsigned n, unsigned stride,
			const int32_t *samples, unsigned frames, int64_t *from)
{
	*from = f;
	uint64_t gen = enter(p);
	if (!gen) {
		return -1;
	}
	long written = span(p, gen, f, off, n, stride, samples, frames, from);
	leave(p);
	return written;
}

// What a routed write did: frames written, taken before or during the copy
// (late), past the ring (over), and the writer's position it began from
struct routed {
	long written;
	unsigned late, over;
	int64_t next;
};

// A routed write of n-channel frames into a playout of ch channels: the
// outputs it stores, those of the routes the copy takes, and in *adjacent
// whether it is one copy of 8 adjacent outputs (channels 0..7 in order, so
// reordered and duplicate routes keep their order of assignment by route)
static uint64_t routes_mask(const struct playout_route *routes, unsigned n_routes, unsigned n, unsigned ch,
			    bool *adjacent)
{
	bool adj = n == 8 && n_routes == 8 && ch >= 8 && routes[0].out <= ch - 8;
	for (unsigned r = 0; adj && r < 8; ++r) {
		adj = routes[r].channel == r && routes[r].out == routes[0].out + r;
	}
	*adjacent = adj;
	uint64_t mask = 0;
	for (unsigned r = 0; r < n_routes; ++r) {
		if (routes[r].channel < n && routes[r].out < ch) {
			mask |= 1ull << routes[r].out;
		}
	}
	return mask;
}

void playout_map_prepare(struct playout_map *m, unsigned n, unsigned ch)
{
	m->n_routes = m->n_routes < PLAYOUT_MAX_CHANNELS ? m->n_routes : PLAYOUT_MAX_CHANNELS;
	m->n = n;
	m->ch = ch;
	m->mask = routes_mask(m->routes, m->n_routes, n, ch, &m->adjacent);
}

// Frames [e.lo, e.hi) of 8 adjacent outputs from `out` on: what almost every
// write is, with diagnostics off. The slots are taken in stretches, up to the
// ring's end and then from its start, so that within one the cell and the
// record only step on. The stores and their order are store_routed's: each
// frame's cells and outputs, the fence, then the tags
static void store_adjacent(struct playout *p, unsigned row, unsigned out, uint64_t mask, struct run e, const int32_t *in)
{
	const unsigned ch = p->cfg.channels;
	int64_t g = e.lo;
	while (g < e.hi) {
		const int64_t ring_end = g + (int64_t)(p->ring_frames - slot(p, g));
		const int64_t end = e.hi < ring_end ? e.hi : ring_end;
		int32_t *cell = &p->ring[slot(p, g) * ch + out];
		struct playout_commit *c = record_of(p, row, g);
		for (; g < end; ++g, ++c, cell += ch, in += 8) {
			memcpy(cell, in, 8 * sizeof(*in));
			c->mask = mask;
		}
	}
	publish_fence(p, row, e);
	store_tags(p, row, e);
}

// Frames [e.lo, e.hi) by any routes: each frame's cells and outputs, the
// fence, the tags, then the diagnostics' tags (none before its frame's tag)
static void store_routed(struct playout *p, unsigned row, unsigned path, int64_t f, const struct playout_route *routes,
			 unsigned n_routes, unsigned n, bool adjacent, uint64_t mask, struct run e, const int32_t *samples)
{
	const unsigned ch = p->cfg.channels;
	for (int64_t g = e.lo; g < e.hi; ++g) {
		int32_t *cell = &p->ring[slot(p, g) * ch];
		const int32_t *in = &samples[(size_t)(g - f) * n];
		if (adjacent) {
			memcpy(cell + routes[0].out, in, 8 * sizeof(*in));
		} else {
			for (unsigned r = 0; r < n_routes; ++r) {
				if (routes[r].channel < n && routes[r].out < ch) {
					cell[routes[r].out] = in[routes[r].channel];
				}
			}
		}
		record_of(p, row, g)->mask = mask;
	}
	publish_fence(p, row, e);
	store_tags(p, row, e);
	if (p->diag_tags == NULL || path >= MILAN_MEDIA_MAX_AAF || n_routes == 0) {
		return;
	}
	for (int64_t g = e.lo; g < e.hi; ++g) {
		atomic_store_explicit(&p->diag_tags[path * p->ring_frames + slot(p, g)], g, memory_order_release);
		if (atomic_load_explicit(&p->diag_first[path], memory_order_relaxed) == INT64_MAX)
			atomic_store_explicit(&p->diag_first[path], g, memory_order_release);
	}
}

// playout_write_record's write on `row`, admitted by the gate in generation
// gen; `path` its diagnostics' (MILAN_MEDIA_MAX_AAF: none). mask and adjacent
// are routes_mask's for these routes, n and the playout's channels
static struct routed routed(struct playout *p, uint64_t gen, unsigned row, unsigned path, int64_t f,
			    const struct playout_route *routes, unsigned n_routes, uint64_t mask, bool adjacent,
			    unsigned n, const int32_t *samples, unsigned frames)
{
	int64_t next = atomic_load_explicit(&p->next, memory_order_acquire);
	int64_t done = atomic_load_explicit(&p->done, memory_order_acquire);
	struct run e = eligible(p, gen, row, mask, f, frames, next, done);
	unsigned late = (unsigned)(e.lo - f), over = (unsigned)(f + (int64_t)frames - e.hi);

	// an empty run stores nothing, and has no fence
	if (e.lo < e.hi) {
		if (adjacent && p->diag_tags == NULL) {
			store_adjacent(p, row, routes[0].out, mask, e, &samples[(size_t)(e.lo - f) * 8]);
		} else {
			store_routed(p, row, path, f, routes, n_routes, n, adjacent, mask, e, samples);
		}
	}
	committed(p, row, mask, e);
	// PTO401 R4: the writer may have claimed frames while they were copied:
	// those count late, whether or not it read them in time
	atomic_thread_fence(memory_order_seq_cst);
	int64_t after = atomic_load_explicit(&p->next, memory_order_seq_cst);
	const int64_t first = after > e.lo ? after : e.lo;
	long written = first < e.hi ? (long)(e.hi - first) : 0;
	late += (unsigned)(e.hi - e.lo - written);
	return (struct routed){written, late, over, next};
}

static long record(struct playout *p, unsigned row, unsigned path, int64_t f, const struct playout_route *routes,
		   unsigned n_routes, uint64_t mask, bool adjacent, unsigned n, const int32_t *samples, unsigned frames,
		   struct media_trace_record *trace)
{
	uint64_t gen = enter(p);
	if (!gen) {
		if (trace) {
			trace->word[6] = MEDIA_TRACE_IDLE;
			trace->word[8] = (uint64_t)-1;
			media_trace_note(path, trace);
		}
		return -1;
	}
	struct routed w = routed(p, gen, row, path, f, routes, n_routes, mask, adjacent, n, samples, frames);
	leave(p);
	if (media_diagnostics && path < MILAN_MEDIA_MAX_AAF) {
		media_diag_note(path, MEDIA_RX_LATE_DROP, w.late);
		media_diag_note(path, MEDIA_RX_RING_OVER, w.over);
	}
	if (trace) {
		trace->word[4] = (uint64_t)f;
		trace->word[5] = (uint64_t)w.next;
		trace->word[6] = w.written == (long)frames ? MEDIA_TRACE_WRITE : MEDIA_TRACE_REJECT;
		trace->word[8] = (uint64_t)w.written;
		trace->word[10] = w.late;
		trace->word[11] = w.over;
		media_trace_note(path, trace);
	}
	return w.written;
}

// A raw routed write: its mask and adjacency worked out for this call
static long record_routes(struct playout *p, unsigned row, unsigned path, int64_t f, const struct playout_route *routes,
			  unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames,
			  struct media_trace_record *trace)
{
	bool adjacent;
	uint64_t mask = routes_mask(routes, n_routes, n, p->cfg.channels, &adjacent);
	return record(p, row, path, f, routes, n_routes, mask, adjacent, n, samples, frames, trace);
}

// A write by a prepared map: its mask and adjacency when it was prepared for
// this n and these channels (two compares), else worked out again
static long record_map(struct playout *p, unsigned row, unsigned path, int64_t f, const struct playout_map *m,
		       unsigned n, const int32_t *samples, unsigned frames, struct media_trace_record *trace)
{
	if (m->n == n && m->ch == p->cfg.channels) {
		return record(p, row, path, f, m->routes, m->n_routes, m->mask, m->adjacent, n, samples, frames, trace);
	}
	return record_routes(p, row, path, f, m->routes, m->n_routes, n, samples, frames, trace);
}

long playout_write_record(struct playout *p, unsigned path, int64_t f, const struct playout_route *routes,
			  unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames,
			  struct media_trace_record *trace)
{
	unsigned row = path < MILAN_MEDIA_MAX_AAF ? path : PLAYOUT_ROW_UNTAGGED;
	return record_routes(p, row, path, f, routes, n_routes, n, samples, frames, trace);
}

long playout_write_map(struct playout *p, unsigned path, int64_t f, const struct playout_map *m, unsigned n,
		       const int32_t *samples, unsigned frames, struct media_trace_record *trace)
{
	unsigned row = path < MILAN_MEDIA_MAX_AAF ? path : PLAYOUT_ROW_UNTAGGED;
	return record_map(p, row, path, f, m, n, samples, frames, trace);
}

long playout_write_map_row(struct playout *p, unsigned row, int64_t f, const struct playout_map *m, unsigned n,
			   const int32_t *samples, unsigned frames)
{
	row = row < MILAN_MEDIA_MAX_AAF ? row : PLAYOUT_ROW_UNTAGGED;
	return record_map(p, row, MILAN_MEDIA_MAX_AAF, f, m, n, samples, frames, NULL);
}

long playout_write_path(struct playout *p, unsigned path, int64_t f, const struct playout_route *routes,
			unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames)
{
	return playout_write_record(p, path, f, routes, n_routes, n, samples, frames, NULL);
}

long playout_write_routed(struct playout *p, int64_t f, const struct playout_route *routes, unsigned n_routes,
			  unsigned n, const int32_t *samples, unsigned frames)
{
	return playout_write_path(p, MILAN_MEDIA_MAX_AAF, f, routes, n_routes, n, samples, frames);
}

long playout_write_row(struct playout *p, unsigned row, int64_t f, const struct playout_route *routes,
		       unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames)
{
	row = row < MILAN_MEDIA_MAX_AAF ? row : PLAYOUT_ROW_UNTAGGED;
	return record_routes(p, row, MILAN_MEDIA_MAX_AAF, f, routes, n_routes, n, samples, frames, NULL);
}

void playout_diag_bind(struct playout *p, unsigned path)
{
	if (p->diag_tags && path < MILAN_MEDIA_MAX_AAF)
		atomic_store_explicit(&p->diag_first[path], INT64_MAX, memory_order_release);
}

// Frame `frame`'s outputs of each row that committed it, into out: the rest
// silent. Its cells are read only after the acquire of their commit
static void take_frame(const struct playout *p, int32_t *out, int64_t frame)
{
	const unsigned ch = p->cfg.channels;
	const int32_t *cell = &p->ring[slot(p, frame) * ch];
	memset(out, 0, sizeof(int32_t) * ch);
	for (unsigned row = 0; row < PLAYOUT_ROWS; ++row) {
		const struct playout_commit *c = &p->commits[(size_t)row * p->ring_frames + slot(p, frame)];
		if (atomic_load_explicit(&c->tag, memory_order_acquire) != frame) {
			continue;
		}
		uint64_t m = c->mask;
		if (m == 0) {
			continue;
		}
		unsigned lo = (unsigned)__builtin_ctzll(m);
		uint64_t run = m >> lo;
		if ((run & (run + 1u)) == 0) {
			memcpy(out + lo, cell + lo, sizeof(int32_t) * (unsigned)__builtin_popcountll(m));
		} else {
			for (; m != 0; m &= m - 1u) {
				unsigned o = (unsigned)__builtin_ctzll(m);
				out[o] = cell[o];
			}
		}
	}
}

// Take frames [from, to) out of the ring into the PCM; then done, the end of
// what was copied, a release: no input writes a slot again before it. False
// on an underrun.
static bool take(struct playout *p, struct audio_sink *snk, int64_t from, int64_t to, struct milan_media_playout *rep)
{
	const unsigned ch = p->cfg.channels;
	int32_t *const buf = playout_take_buf;
	bool ok = true;
#if PLAYOUT_STATS
	// the copy's ticks, each chunk's from its claim to its done
	const int64_t first = from;
	uint64_t spent = 0;
#endif
	while (from < to) {
#if PLAYOUT_STATS
		const uint64_t t0 = prof_ticks();
#endif
		unsigned missing[MILAN_MEDIA_MAX_AAF] = {0};
		unsigned n = 0;
		unsigned chunk = to - from < (int64_t)CHUNK ? (unsigned)(to - from) : CHUNK;
		// PTO401 R4: claim the chunk before reading its cells. An input
		// that writes a cell and then still sees next at or below it knows
		// the writer reads that cell after its write (both sides fence):
		// no guard of a writer tick is needed between them
		atomic_store_explicit(&p->next, from + (int64_t)chunk, memory_order_seq_cst);
		atomic_thread_fence(memory_order_seq_cst);
		while (n < chunk) {
			if (p->diag_tags) {
				int64_t frame = from + (int64_t)n;
				size_t slot = (size_t)((uint64_t)frame & (p->ring_frames - 1u));
				for (unsigned path = 0; path < MILAN_MEDIA_MAX_AAF; ++path) {
					if (frame >= atomic_load_explicit(&p->diag_first[path], memory_order_acquire) &&
					    atomic_load_explicit(&p->diag_tags[path * p->ring_frames + slot],
								 memory_order_acquire) != frame)
						missing[path]++;
				}
			}
			take_frame(p, &buf[n * ch], from + (int64_t)n);
			n++;
		}
		atomic_store_explicit(&p->done, from + (int64_t)n, memory_order_release);
#if PLAYOUT_STATS
		spent += prof_ticks() - t0;
#endif
		if (p->diag_tags) {
			for (unsigned path = 0; path < MILAN_MEDIA_MAX_AAF; ++path)
				media_diag_note(path, MEDIA_RX_RING_UNDER, missing[path]);
		}
		from += n;
		if (snk != NULL && ok) {
			long w = snk->write(snk, buf, n);
			if (w == -EPIPE || w == -ESTRPIPE) {
				for (unsigned path = 0; path < MILAN_MEDIA_MAX_AAF; ++path)
					if (p->diag_tags && atomic_load(&p->diag_first[path]) != INT64_MAX)
						media_diag_note(path, MEDIA_PLAYBACK_XRUN, 1);
				ok = false;
			} else if (w > 0) {
				rep->frames += (uint64_t)w;
			}
		}
	}
#if PLAYOUT_STATS
	if (copy_st != NULL && to > first) {
		prof_copy_note(copy_st, spent, (uint64_t)(to - first));
	}
#endif
	return ok;
}

// Drop the frames before `to` unplayed: claimed, and done with, as take()
// leaves them; no cell is touched
static void skip(struct playout *p, int64_t to)
{
	atomic_store_explicit(&p->next, to, memory_order_seq_cst);
	atomic_store_explicit(&p->done, to, memory_order_release);
}

// The writer's side of the gate (enter): `gen` is its own copy of p->gate
static void gate_close(struct playout *p, uint64_t *gen)
{
	if (*gen & 1u) {
		atomic_store_explicit(&p->gate, ++*gen, memory_order_seq_cst);
	}
}

static void gate_open(struct playout *p, uint64_t *gen)
{
	atomic_store_explicit(&p->gate, ++*gen, memory_order_seq_cst);
}

// No call that found the gate open is still in progress
static bool gate_quiet(struct playout *p)
{
	return atomic_load_explicit(&p->busy, memory_order_seq_cst) == 0;
}

// The placement's, with the gate quiet: no cell, commit or diagnostic tag of
// the frames before it counts. The open orders these stores before any write
static void clear(struct playout *p)
{
	memset(p->ring, 0, sizeof(int32_t) * p->ring_frames * p->cfg.channels);
	for (size_t i = 0; i < (size_t)p->ring_frames * PLAYOUT_ROWS; ++i) {
		atomic_store_explicit(&p->commits[i].tag, INT64_MIN, memory_order_relaxed);
	}
	if (p->diag_tags) {
		// the frames cleared are not there for the take's count
		for (size_t i = 0; i < (size_t)p->ring_frames * MILAN_MEDIA_MAX_AAF; ++i)
			atomic_store_explicit(&p->diag_tags[i], INT64_MIN, memory_order_relaxed);
	}
}

// The PCM stopped, and what it counted until then taken as it is: an xrun
// the stop itself finds is one (alsa_port_stop), and so is the write's that
// failed
static void halt(struct audio_sink *snk, struct milan_media_playout *rep, bool *halted)
{
	snk->stop(snk);
	rep->underruns = snk->underruns;
	*halted = true;
}

// A jump, or an underrun, at `mono`: the gate closed, the PCM halted (its
// pitch is posted at the next stop or placement, not here), and the next
// placement at the next tick if the last one held ISOLATED_NS, else
// BACKOFF_NS later. Published at once: the servo's next update may be far off
static void failed(struct playout *p, struct audio_sink *snk, uint64_t *gen, struct milan_media_playout *rep,
		   bool *halted, bool jump, int64_t mono, int64_t placed_at, int64_t *hold_until)
{
	gate_close(p, gen);
	atomic_store_explicit(&p->running, false, memory_order_release);
	if (jump) {
		rep->jumps++;
	}
	halt(snk, rep, halted);
	*hold_until = mono - placed_at >= ISOLATED_NS ? mono : mono + BACKOFF_NS;
	rep->locked = 0;
	live_update(p, rep);
}

static void *playout_main(void *arg)
{
	struct playout *p = arg;
	const struct playout_cfg *c = &p->cfg;
	struct audio_sink *snk = c->snk;
	struct milan_media_playout rep;
	memset(&rep, 0, sizeof rep);
	rep.pitch = 1000000;
	rep.in_flight_ns = c->in_flight_ns;
	rep.post_ns = c->post_ns;
	rep.err_min_ns = INT32_MAX;
	rep.err_max_ns = INT32_MIN;
	live_update(p, &rep);
	(void)pthread_setname_np(pthread_self(), "milan-playout");

	struct servo servo;
	double lo = snk != NULL ? (double)snk->pitch_min - 1e6 : 0.0;
	double hi = snk != NULL ? (double)snk->pitch_max - 1e6 : 0.0;
	servo_init(&servo, 0.0, lo, hi);
	bool running = false;
	int64_t w = 0;                  // the next frame to take
	double err_sum = 0;
	unsigned err_n = 0;
	int64_t next_servo = 0;
	int64_t hold_until = 0;         // no placement before this CLOCK_MONOTONIC time
	int64_t placed_at = 0;          // the last placement, on CLOCK_MONOTONIC
	bool measure = false;           // the next measurement takes the sink's latency
	uint64_t gen = 0;               // p->gate, which only this thread stores
	uint32_t stops = 0;             // the stops of demand handled (playout_want)
	bool idle = true;               // no input listened at the last tick
	bool halted = false;            // the sink stopped since it last started
	bool pitch_owed = true;         // the sink's pitch may be off nominal: posted at a stop or a placement

	struct timespec tick;
	media_tick_align(&tick, PLAYOUT_TICK_PHASE_NS);
	struct media_clock clock;       // this thread's view of the board's media clock
	media_clock_init(&clock);
	while (!atomic_load(&p->stop)) {
		if (c->mc != NULL) {
			media_clock_read(c->mc, &clock);
		}
		tick.tv_nsec += TICK_NS;
		if (tick.tv_nsec >= 1000000000) {
			tick.tv_nsec -= 1000000000;
			tick.tv_sec++;
		}
		clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &tick, NULL);
		struct timespec m;
		clock_gettime(CLOCK_MONOTONIC, &m);
		const int64_t mono = ts_ns(&m);
		if (mono - ts_ns(&tick) > 10 * (int64_t)TICK_NS) {
			// held off its core: do not catch up tick by tick
			media_tick_align(&tick, PLAYOUT_TICK_PHASE_NS);
		}
		if (c->capture_fill != NULL) {
			c->capture_fill(c->capture);
		}

		if (snk == NULL) {
			// No sink yet: never placed, so running stays false and every
			// input's write is refused; nothing but this thread touches the
			// ring. A sink handed over (playout_attach) is taken up here:
			// its pitch range, then the first placement below, which clears
			// the ring before running is published (no input writes it
			// before), starts the sink and measures its latency.
			snk = atomic_load_explicit(&p->attach, memory_order_acquire);
			if (snk == NULL) {
				continue;
			}
			lo = (double)snk->pitch_min - 1e6;
			hi = (double)snk->pitch_max - 1e6;
		}

		int64_t now = gptp_now(c->clk);
		// One load: the count and the stops agree. A stop is handled once,
		// at the tick that sees it, even if an input listens again since
		uint64_t demand = atomic_load_explicit(&p->demand, memory_order_acquire);
		const bool listening = (int32_t)(uint32_t)demand > 0;
		if ((uint32_t)(demand >> 32) != stops || (!listening && !idle)) {
			if (running) {
				gate_close(p, &gen);
				atomic_store_explicit(&p->running, false, memory_order_release);
				running = false;
				halt(snk, &rep, &halted);
			}
			if (pitch_owed) {
				snk->set_pitch(snk, 1000000);
				pitch_owed = false;
			}
			// the next stream owes nothing to this one's failures
			hold_until = 0;
			rep.active = 0;
			rep.locked = 0;
			rep.pitch = 1000000;
			live_update(p, &rep);
		}
		stops = (uint32_t)(demand >> 32);
		idle = !listening;
		if (idle) {
			continue;
		}

		if (!running && mono < hold_until) {
			continue;
		}
		if (!running && !gate_quiet(p)) {
			// a call admitted before the gate closed still writes the
			// ring: placed at a later tick, once it is done
			atomic_store_explicit(&p->deferred, atomic_load_explicit(&p->deferred, memory_order_relaxed) + 1,
					      memory_order_relaxed);
			continue;
		}
		if (!running) {
			// placed: the first frame the gadget can still present on
			// time. The gate is closed and no call is in progress: the
			// ring is this thread's until it opens
			if (!halted) {
				halt(snk, &rep, &halted);
			}
			if (pitch_owed) {
				snk->set_pitch(snk, 1000000);
				pitch_owed = false;
			}
			servo_init(&servo, 0.0, lo, hi);
			rep.pitch = 1000000;
			clear(p);
			// PTO401 R4 (option B): frame f is taken at its presentation
			// time; the USB IN requests and the queue lie after it, a
			// constant post_ns (= in_flight_ns + queue_ns) the servo holds
			w = media_clock_frame_at(&clock, now + c->in_flight_ns - c->post_ns) + 1;
			atomic_store_explicit(&p->next, w, memory_order_release);
			// the prime below may take no frame (queue_ns 0): a done left
			// past w by a step back would admit writes a ring past w
			atomic_store_explicit(&p->done, w, memory_order_release);
			int64_t end = media_clock_frame_at(&clock, now + c->in_flight_ns + c->queue_ns - c->post_ns);
			(void)take(p, snk, w, end, &rep);
			w = end > w ? end : w;
			snk->start(snk);
			halted = false;
			pitch_owed = true;
			gate_open(p, &gen);
			atomic_store_explicit(&p->running, true, memory_order_release);
			running = true;
			placed_at = mono;
			rep.placements++;
			rep.active = 1;
			live_update(p, &rep);
			measure = c->measure_latency;
			next_servo = now + SERVO_NS;
			err_sum = 0;
			err_n = 0;
			continue;
		}

		// when the next frame will reach the host, against its presentation time
		// PCM delay and gPTP time are separate reads. A preemption between
		// them must not manufacture a clock jump while the PCM still has
		// frames queued. Bound the sample's time by both clock reads.
		int64_t sample_start = gptp_now(c->clk);
		long d = snk != NULL ? snk->delay(snk) : 0;
		now = gptp_now(c->clk);
		int64_t offset = (int64_t)d * 1000000000 / FS + c->in_flight_ns - media_clock_time_of(&clock, w) - c->post_ns;
		int64_t err_lo = snk != NULL ? sample_start + offset : 0;
		int64_t err_hi = snk != NULL ? now + offset : 0;
		int64_t err = err_lo + (err_hi - err_lo) / 2;
		if (measure) {
			// the sink's own latency (playout.h): as many frames as it
			// is surely late are skipped, up to half the queue, which
			// the PCM keeps. The next measurement is against 1 ms again
			measure = false;
			int64_t late = now < sample_start ? 0 : err_lo * FS / 1000000000;
			int64_t most = c->queue_ns * FS / 2000000000;
			late = late < 0 ? 0 : late < most ? late : most;
			atomic_store_explicit(&p->latency_ns, err_lo, memory_order_relaxed);
			atomic_store_explicit(&p->latency_skipped, (unsigned)late, memory_order_relaxed);
			atomic_fetch_add_explicit(&p->latency_n, 1, memory_order_release);
			if (late > 0) {
				skip(p, w + late);
				w += late;
				continue;
			}
		}
		if (now < sample_start || err_lo > RESET_NS || err_hi < -RESET_NS) {
			// No more frames are written during backoff. Stop the PCM now:
			// leaving it running manufactures underruns after its queue drains.
			// stop() first accounts for any real underrun before this decision.
			failed(p, snk, &gen, &rep, &halted, true, mono, placed_at, &hold_until);
			running = false;
			continue;
		}
		// A wide interval is not a useful servo measurement. Still refill
		// the PCM below, and retain its ordinary underrun/error checks.
		if (now - sample_start <= TICK_NS) {
			err_sum += (double)err;
			err_n++;
			if (media_diagnostics) {
				rep.err_min_ns = err < rep.err_min_ns ? (int32_t)err : rep.err_min_ns;
				rep.err_max_ns = err > rep.err_max_ns ? (int32_t)err : rep.err_max_ns;
			}
		}
		rep.queue_frames = (int32_t)d;

		int64_t end = media_clock_frame_at(&clock, take_until(p, now) + c->in_flight_ns + c->queue_ns - c->post_ns);
		if (end > w) {
			if (!take(p, snk, w, end, &rep)) {
				failed(p, snk, &gen, &rep, &halted, false, mono, placed_at, &hold_until);
				running = false;
				continue;
			}
			w = end;
		}

		if (now >= next_servo || next_servo - now > SERVO_NS) {
			next_servo = now + SERVO_NS;
			if (err_n > 0) {
				double avg = err_sum / err_n;
				// late (positive) is too much queued: the gadget must send faster
				double out = servo_step(&servo, avg * FS / 1e9, SERVO_NS * 1e-9);
				long pitch = 1000000 - (long)(out >= 0 ? out + 0.5 : out - 0.5);
				if (snk != NULL && pitch != (long)rep.pitch) {
					snk->set_pitch(snk, pitch);
					rep.pitch = (uint32_t)pitch;
				}
				rep.err_avg_ns = (int32_t)avg;
				if (media_diagnostics)
					atomic_store(&p->err_ns, (int)avg);
			}
			rep.locked = servo.locked;
			if (snk != NULL) {
				rep.underruns = snk->underruns;
			}
			live_update(p, &rep);
			err_sum = 0;
			err_n = 0;
			rep.err_min_ns = INT32_MAX;
			rep.err_max_ns = INT32_MIN;
		}
	}
	if (snk != NULL) {
		snk->stop(snk);
	}
	return NULL;
}

#if PLAYOUT_STATS
void *playout_main_stats(void *arg)
{
	copy_st = prof_copy_of(arg);
	return playout_main(arg);
}
#endif

int playout_start(struct playout *p, const struct playout_cfg *cfg)
{
	memset(p, 0, sizeof *p);
	p->cfg = *cfg;
	if (cfg->channels == 0 || cfg->channels > PLAYOUT_MAX_CHANNELS) {
		return EINVAL;
	}
	p->cfg.guard_frames = playout_guard(cfg);
	// PTO401 R4 (option B): the playout hands frame f to the media interface
	// at its presentation time; what the gadget holds (its IN requests and the
	// queue) is a constant latency after it, the same at every placement
	p->cfg.post_ns = cfg->in_flight_ns + cfg->queue_ns;
	if (playout_guard(&p->cfg) < PLAYOUT_GUARD_MIN) {
		return EINVAL;
	}
	// the frames that may be written ahead of the writer: what may arrive
	// ahead_ns early, what it keeps queued, the guard, and room
	int64_t need = (cfg->ahead_ns + cfg->queue_ns + cfg->in_flight_ns) * 48 / 1000000 + 2 * (int64_t)playout_guard(&p->cfg) + 64;
	p->ring_frames = PLAYOUT_MIN_RING;
	while ((int64_t)p->ring_frames < need && p->ring_frames < (1u << 20)) {
		p->ring_frames <<= 1;
	}
	if (playout_alloc(p) != 0) {
		return ENOMEM;
	}
	pthread_attr_t attr;
	pthread_attr_init(&attr);
	pthread_attr_setstacksize(&attr, 256u * 1024u);
	if (cfg->rt_priority > 0) {
		struct sched_param sp = {.sched_priority = cfg->rt_priority};
		pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
		pthread_attr_setschedpolicy(&attr, SCHED_FIFO);
		pthread_attr_setschedparam(&attr, &sp);
	}
	if (cfg->cpu >= 0) {
		cpu_set_t set;
		CPU_ZERO(&set);
		CPU_SET(cfg->cpu, &set);
		pthread_attr_setaffinity_np(&attr, sizeof set, &set);
	}
	void *(*thread)(void *) = playout_main;
#if !PLAYOUT_STATS
	// the copy's counts (AVB_LOOP_STATS=1): the copy of the thread that keeps them, if this binary has it. With
	// PLAYOUT_STATS this unit's own keeps them
	if (playout_main_stats != NULL && prof_copy_of != NULL && prof_copy_of(p) != NULL) {
		thread = playout_main_stats;
	}
#endif
	int rc = pthread_create(&p->thread, &attr, thread, p);
	pthread_attr_destroy(&attr);
	if (rc) {
		playout_free(p);
	}
	return rc;
}

void playout_stop(struct playout *p)
{
	atomic_store(&p->stop, true);
	pthread_join(p->thread, NULL);
	playout_free(p);
}

int playout_alloc(struct playout *p)
{
	p->ring = calloc((size_t)p->ring_frames * p->cfg.channels, sizeof(int32_t));
	p->commits = calloc((size_t)p->ring_frames * PLAYOUT_ROWS, sizeof *p->commits);
	if (p->ring == NULL || p->commits == NULL) {
		playout_free(p);
		return ENOMEM;
	}
	for (size_t i = 0; i < (size_t)p->ring_frames * PLAYOUT_ROWS; ++i) {
		atomic_init(&p->commits[i].tag, INT64_MIN);
	}
	if (media_diagnostics) {
		p->diag_tags = calloc((size_t)p->ring_frames * MILAN_MEDIA_MAX_AAF, sizeof *p->diag_tags);
		if (p->diag_tags == NULL) {
			playout_free(p);
			return ENOMEM;
		}
		for (size_t i = 0; i < (size_t)p->ring_frames * MILAN_MEDIA_MAX_AAF; ++i)
			atomic_init(&p->diag_tags[i], INT64_MIN);
		for (unsigned i = 0; i < MILAN_MEDIA_MAX_AAF; ++i)
			playout_diag_bind(p, i);
	}
	return 0;
}

void playout_free(struct playout *p)
{
	free(p->ring);
	free(p->commits);
	free(p->diag_tags);
	p->ring = NULL;
	p->commits = NULL;
	p->diag_tags = NULL;
}
