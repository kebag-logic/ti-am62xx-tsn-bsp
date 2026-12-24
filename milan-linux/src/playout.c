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

void playout_lines(const struct playout *p, int64_t f, unsigned frames, struct pf_set *s)
{
	if (p == NULL || !atomic_load_explicit(&p->running, memory_order_relaxed) || p->ring == NULL) {
		return;
	}
	pf_add(s, &p->next, sizeof p->next, false);
	pf_ring(s, p->ring, sizeof(int32_t) * p->cfg.channels, p->ring_frames - 1u, (uint32_t)(uint64_t)f, frames, true);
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
// is refused returns, and the input's next PDU makes a new one.
static bool enter(struct playout *p)
{
	uint64_t g = atomic_load_explicit(&p->gate, memory_order_acquire);
	if (!(g & 1u)) {
		return false;
	}
	atomic_store_explicit(&p->busy, 1, memory_order_seq_cst);
	if (atomic_load_explicit(&p->gate, memory_order_seq_cst) != g) {
		atomic_store_explicit(&p->busy, 0, memory_order_release);
		return false;
	}
	return true;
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

// playout_write_span's write, admitted by the gate
static long span(struct playout *p, int64_t f, unsigned off, unsigned n, unsigned stride, const int32_t *samples,
		 unsigned frames, int64_t *from)
{
	const unsigned ch = p->cfg.channels;
	int64_t next = atomic_load_explicit(&p->next, memory_order_acquire);
	long written = 0;
	for (unsigned j = 0; j < frames; ++j) {
		int64_t g = f + (int64_t)j;
		// taken, or about to be; or too far ahead for the ring
		if (g < next + (int64_t)playout_guard(&p->cfg) || g >= next + (int64_t)p->ring_frames) {
			continue;
		}
		memcpy(&p->ring[(size_t)((uint64_t)g & (p->ring_frames - 1u)) * ch + off], &samples[(size_t)j * stride],
		       sizeof(int32_t) * n);
		written++;
	}
	// the frames written are one run: past the writer's guard (and past any
	// frame it takes meanwhile, wiped below), up to the ring's end or the last
	const int64_t end = f + (int64_t)frames < next + (int64_t)p->ring_frames ? f + (int64_t)frames
										   : next + (int64_t)p->ring_frames;
	atomic_thread_fence(memory_order_seq_cst);
	int64_t after = atomic_load_explicit(&p->next, memory_order_seq_cst);
	for (int64_t g = f > next + (int64_t)playout_guard(&p->cfg) ? f : next + (int64_t)playout_guard(&p->cfg);
	     g < after && g < end; ++g) {
		memset(&p->ring[(size_t)((uint64_t)g & (p->ring_frames - 1u)) * ch + off], 0, sizeof(int32_t) * n);
		written--;
	}
	*from = written > 0 ? end - written : end;
	return written;
}

long playout_write_span(struct playout *p, int64_t f, unsigned off, unsigned n, unsigned stride,
			const int32_t *samples, unsigned frames, int64_t *from)
{
	*from = f;
	if (!enter(p)) {
		return -1;
	}
	long written = span(p, f, off, n, stride, samples, frames, from);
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

// playout_write_record's write, admitted by the gate
static struct routed routed(struct playout *p, unsigned path, int64_t f, const struct playout_route *routes,
			    unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames)
{
	const unsigned ch = p->cfg.channels;
	int64_t next = atomic_load_explicit(&p->next, memory_order_acquire);
	long written = 0;
	unsigned late = 0, over = 0;
	/* Validate the whole mapping once so reordered and duplicate routes
	 * retain the individual assignment order below. */
	bool adjacent = n == 8 && n_routes == 8 && ch >= 8 && routes[0].out <= ch - 8;
	for (unsigned r = 0; adjacent && r < 8; ++r)
		adjacent = routes[r].channel == r && routes[r].out == routes[0].out + r;

	for (unsigned j = 0; j < frames; ++j) {
		int64_t g = f + (int64_t)j;
		if (g < next + (int64_t)playout_guard(&p->cfg)) {
			late++;
			continue;
		}
		if (g >= next + (int64_t)p->ring_frames) {
			over++;
			continue;
		}
		int32_t *cell = &p->ring[(size_t)((uint64_t)g & (p->ring_frames - 1u)) * ch];
		const int32_t *in = &samples[(size_t)j * n];
		if (adjacent) {
			memcpy(cell + routes[0].out, in, 8 * sizeof(*in));
		} else {
			for (unsigned r = 0; r < n_routes; ++r) {
				if (routes[r].channel < n && routes[r].out < ch) {
					cell[routes[r].out] = in[routes[r].channel];
				}
			}
		}
		if (p->diag_tags && path < MILAN_MEDIA_MAX_AAF && n_routes) {
			size_t slot = (size_t)((uint64_t)g & (p->ring_frames - 1u));
			atomic_store_explicit(&p->diag_tags[path * p->ring_frames + slot], g, memory_order_release);
			if (atomic_load_explicit(&p->diag_first[path], memory_order_relaxed) == INT64_MAX)
				atomic_store_explicit(&p->diag_first[path], g, memory_order_release);
		}
		written++;
	}
	// PTO401 R4: the writer may have claimed frames while they were copied:
	// those count late (whether or not it read them in time), and their cells
	// are cleared so that nothing stale comes round with the ring. None past
	// the ring's end: those were not written
	atomic_thread_fence(memory_order_seq_cst);
	int64_t after = atomic_load_explicit(&p->next, memory_order_seq_cst);
	for (int64_t g = f > next + (int64_t)playout_guard(&p->cfg) ? f : next + (int64_t)playout_guard(&p->cfg);
	     g < after && g < f + (int64_t)frames && g < next + (int64_t)p->ring_frames; ++g) {
		int32_t *cell = &p->ring[(size_t)((uint64_t)g & (p->ring_frames - 1u)) * ch];
		for (unsigned r = 0; r < n_routes; ++r)
			if (routes[r].channel < n && routes[r].out < ch)
				cell[routes[r].out] = 0;
		late++;
		written--;
	}
	return (struct routed){written, late, over, next};
}

long playout_write_record(struct playout *p, unsigned path, int64_t f, const struct playout_route *routes,
			unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames, struct media_trace_record *trace)
{
	if (!enter(p)) {
		if (trace) {
			trace->word[6] = MEDIA_TRACE_IDLE;
			trace->word[8] = (uint64_t)-1;
			media_trace_note(path, trace);
		}
		return -1;
	}
	struct routed w = routed(p, path, f, routes, n_routes, n, samples, frames);
	leave(p);
	if (media_diagnostics) {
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

void playout_diag_bind(struct playout *p, unsigned path)
{
	if (p->diag_tags && path < MILAN_MEDIA_MAX_AAF)
		atomic_store_explicit(&p->diag_first[path], INT64_MAX, memory_order_release);
}

// Take frames [from, to) out of the ring into the PCM, leaving their cells
// silent for the frames that come round next. False on an underrun.
static bool take(struct playout *p, struct audio_sink *snk, int64_t from, int64_t to, struct milan_media_playout *rep)
{
	const unsigned ch = p->cfg.channels;
	int32_t *const buf = playout_take_buf;
	bool ok = true;
#if PLAYOUT_STATS
	// the copy's ticks, each chunk's from its claim to its last cell copied and cleared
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
			int32_t *cell = &p->ring[(size_t)((uint64_t)(from + (int64_t)n) & (p->ring_frames - 1u)) * ch];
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
			memcpy(&buf[n * ch], cell, sizeof(int32_t) * ch);
			memset(cell, 0, sizeof(int32_t) * ch);
			n++;
		}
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

// Drop frames [from, to) unplayed: claimed and left silent as take() leaves them
static void skip(struct playout *p, int64_t from, int64_t to)
{
	const unsigned ch = p->cfg.channels;
	atomic_store_explicit(&p->next, to, memory_order_seq_cst);
	atomic_thread_fence(memory_order_seq_cst);
	for (int64_t g = from; g < to; ++g) {
		memset(&p->ring[(size_t)((uint64_t)g & (p->ring_frames - 1u)) * ch], 0, sizeof(int32_t) * ch);
	}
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
			memset(p->ring, 0, sizeof(int32_t) * p->ring_frames * c->channels);
			if (p->diag_tags) {
				// the frames cleared are not there for the take's count
				for (size_t i = 0; i < (size_t)p->ring_frames * MILAN_MEDIA_MAX_AAF; ++i)
					atomic_store_explicit(&p->diag_tags[i], INT64_MIN, memory_order_relaxed);
			}
			// PTO401 R4 (option B): frame f is taken at its presentation
			// time; the USB IN requests and the queue lie after it, a
			// constant post_ns (= in_flight_ns + queue_ns) the servo holds
			w = media_clock_frame_at(&clock, now + c->in_flight_ns - c->post_ns) + 1;
			atomic_store_explicit(&p->next, w, memory_order_release);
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
				skip(p, w, w + late);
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
	if (media_diagnostics) {
		p->diag_tags = calloc((size_t)p->ring_frames * MILAN_MEDIA_MAX_AAF, sizeof *p->diag_tags);
		if (!p->diag_tags)
			return ENOMEM;
		for (unsigned i = 0; i < p->ring_frames * MILAN_MEDIA_MAX_AAF; ++i)
			atomic_init(&p->diag_tags[i], INT64_MIN);
		for (unsigned i = 0; i < MILAN_MEDIA_MAX_AAF; ++i)
			playout_diag_bind(p, i);
	}
	p->ring = calloc((size_t)p->ring_frames * cfg->channels, sizeof(int32_t));
	if (p->ring == NULL) {
		free(p->diag_tags);
		p->diag_tags = NULL;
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
		free(p->ring);
		free(p->diag_tags);
		p->ring = NULL;
		p->diag_tags = NULL;
	}
	return rc;
}

void playout_stop(struct playout *p)
{
	atomic_store(&p->stop, true);
	pthread_join(p->thread, NULL);
	free(p->ring);
	free(p->diag_tags);
	p->diag_tags = NULL;
	p->ring = NULL;
}
