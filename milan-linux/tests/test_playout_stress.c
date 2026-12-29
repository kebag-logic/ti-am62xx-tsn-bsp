// SPDX-License-Identifier: Apache-2.0
// The reset's gate on real threads and the real clock: an input writes a
// tagged PDU every 125 us by a random route, and at random fails the sink's
// write (EPIPE), steps gPTP time (a jump) or stops and starts (a demand blip);
// one EPIPE comes at half time in any case. Each call is checked against its
// own loads: refused (-1, *from = f) exactly when the gate read closed or
// changed; admitted, the credit from its two loads of the writer's position,
// its load of done and its horizon (#125, #151). Every frame the sink takes must be silent or the tag of a write
// admitted in the generation it is taken in.
// Not under ThreadSanitizer: the steady state's claim protocol rests on fences,
// which it does not model. STRESS_SECONDS (default 2) sets the length.
#define _GNU_SOURCE
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static void hook(const volatile void *x, char op, uint64_t v);
static inline uint64_t h_u64(const void *p, size_t n)
{
	uint64_t u = 0;
	__builtin_memcpy(&u, p, n < sizeof u ? n : sizeof u);
	return u;
}

// GCC's own definition (stdatomic.h), noting what each load read
#undef atomic_load_explicit
#define atomic_load_explicit(PTR, MO)                                                                                  \
	__extension__({                                                                                                \
		__auto_type h_p_ = (PTR);                                                                              \
		__typeof__((void)0, *h_p_) h_v_;                                                                       \
		__atomic_load(h_p_, &h_v_, (MO));                                                                      \
		hook(h_p_, 'l', h_u64(&h_v_, sizeof h_v_));                                                            \
		h_v_;                                                                                                  \
	})

static int stepped_clock_gettime(clockid_t id, struct timespec *ts);
#define clock_gettime stepped_clock_gettime
#include "../src/playout.c"
#undef clock_gettime

#define CH 32
#define PTO 2000000
#define TAG(id, f) ((int32_t)(0x40000000u | (uint32_t)(id) << 20 | ((uint32_t)(uint64_t)(f) & 0xfffffu)))
#define TAG_ID(v) (((uint32_t)(v) >> 20) & 0x3ffu)

bool media_diagnostics;
void media_diag_note(unsigned path, enum media_diag_kind k, uint64_t c)
{
	(void)path;
	(void)k;
	(void)c;
}
void media_trace_note(unsigned path, const struct media_trace_record *r)
{
	(void)path;
	(void)r;
}

static struct playout P;
static atomic_llong step;               // gPTP time is CLOCK_MONOTONIC plus this

static int stepped_clock_gettime(clockid_t id, struct timespec *ts)
{
	int r = clock_gettime(id == CLOCK_TAI ? CLOCK_MONOTONIC : id, ts);
	if (id == CLOCK_TAI)
		*ts = ns_ts(ts_ns(ts) + atomic_load_explicit(&step, memory_order_relaxed));
	return r;
}

// The input's loads in its current write: the gate (L0, V), the writer's
// position before (N) and after (A) its copy, and the end of what it copied (D)
static _Thread_local bool input;
static _Thread_local unsigned gate_loads, next_loads;
static _Thread_local uint64_t l0, v0;
static _Thread_local int64_t N, A, D;
static _Thread_local unsigned id_now;
static atomic_ullong admitted[1024];    // the generation each write id was admitted in

static void hook(const volatile void *x, char op, uint64_t v)
{
	(void)op;
	if (!input)
		return;
	if (x == &P.gate && gate_loads++ == 0)
		l0 = v;
	else if (x == &P.gate && gate_loads == 2) {
		v0 = v;
		// admitted: its tags may be taken from here on, published before
		// any cell; a check that fails publishes nothing
		if ((l0 & 1u) && v == l0)
			atomic_store_explicit(&admitted[id_now], v, memory_order_release);
	} else if (x == &P.next && next_loads++ == 0)
		N = (int64_t)v;
	else if (x == &P.next)
		A = (int64_t)v;
	else if (x == &P.done)
		D = (int64_t)v;
}

static atomic_bool epipe;
static atomic_ullong violations, taken, credited, writes, refused, bad_credit, bad_call;
static char first[200];

static struct audio_sink sink;

// The PCM: frames written since it was prepared, taken at 48 kHz on the real
// clock from its start; empty, it has underrun until it is stopped
static int64_t pcm_written, pcm_start;
static bool pcm_started, pcm_xrun;

static int64_t pcm_queued(void)
{
	if (!pcm_started)
		return pcm_written;
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	int64_t q = pcm_written - (ts_ns(&t) - pcm_start) * 48 / 1000000;
	if (q < 0)
		pcm_xrun = true;
	return q < 0 ? 0 : q;
}

static long k_delay(struct audio_sink *s)
{
	(void)s;
	return pcm_queued();
}

static long k_write(struct audio_sink *s, const int32_t *b, unsigned n)
{
	(void)s;
	int64_t f0 = atomic_load_explicit(&P.next, memory_order_relaxed) - n;
	uint64_t gen = atomic_load_explicit(&P.gate, memory_order_relaxed);
	for (unsigned i = 0; i < n; ++i)
		for (unsigned c = 0; c < CH; ++c) {
			int32_t v = b[i * CH + c];
			if (!v)
				continue;
			unsigned id = TAG_ID(v);
			uint64_t g = atomic_load_explicit(&admitted[id], memory_order_acquire);
			if (v != TAG(id, f0 + i) || g != gen) {
				if (atomic_fetch_add(&violations, 1) == 0)
					snprintf(first, sizeof first,
						 "frame %lld: write %u's tag of frame %u, admitted at %llu, taken at %llu",
						 (long long)(f0 + i), id, (unsigned)v & 0xfffff, (unsigned long long)g,
						 (unsigned long long)gen);
			} else if (c == 8 || c == 3)
				atomic_fetch_add_explicit(&taken, 1, memory_order_relaxed);
		}
	pcm_queued();
	if (atomic_exchange(&epipe, false) || pcm_xrun) {
		if (!pcm_xrun)
			sink.underruns++;
		pcm_xrun = true;
		return -EPIPE;
	}
	pcm_written += n;
	return n;
}

static int k_start(struct audio_sink *s)
{
	(void)s;
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	pcm_start = ts_ns(&t);
	pcm_started = true;
	return 0;
}
static void k_stop(struct audio_sink *s)
{
	(void)s;
	if (pcm_xrun && pcm_started)
		sink.underruns++;
	pcm_started = pcm_xrun = false;
	pcm_written = 0;
}
static int k_pitch(struct audio_sink *s, long p)
{
	(void)s;
	(void)p;
	return 0;
}
static struct audio_sink sink = {.delay = k_delay, .write = k_write, .start = k_start, .stop = k_stop,
				 .set_pitch = k_pitch, .channels = CH, .pitch_min = 999000, .pitch_max = 1001000};

static const struct playout_route adjacent[8] = {{0, 8}, {1, 9}, {2, 10}, {3, 11}, {4, 12}, {5, 13}, {6, 14}, {7, 15}};
static const struct playout_route scattered[8] = {{0, 3}, {1, 17}, {2, 5}, {3, 30}, {4, 0}, {5, 12}, {6, 21}, {7, 9}};

// The model's own horizons, not the playout's: of generation m_gen, the last
// frame this thread's writes stored on the untagged row and on each output
static uint64_t m_gen;
static int64_t m_row, m_out[64];

// The last frame stored on the untagged row or on an output of `mask`, in
// generation gen: INT64_MIN for none (playout.c, eligible)
static int64_t horizon(uint64_t gen, uint64_t mask)
{
	if (gen != m_gen) {
		m_gen = gen;
		m_row = INT64_MIN;
		for (unsigned c = 0; c < 64; ++c)
			m_out[c] = INT64_MIN;
	}
	int64_t h = m_row;
	for (unsigned c = 0; c < 64; ++c)
		if (mask >> c & 1u && m_out[c] > h)
			h = m_out[c];
	return h;
}

// Frames [lo, hi) stored: their last is the row's and the outputs' horizon
static void stored(uint64_t mask, int64_t lo, int64_t hi)
{
	if (hi == lo)
		return;
	m_row = hi - 1;
	for (unsigned c = 0; c < 64; ++c)
		if (mask >> c & 1u)
			m_out[c] = hi - 1;
}

// One write, checked against §6 with its own N, A, D and horizon
static void write_one(unsigned id, int64_t f, unsigned frames, int route)
{
	static int32_t samples[64 * 8];
	for (unsigned j = 0; j < frames * 8; ++j)
		samples[j] = TAG(id, f + j / 8);
	uint64_t mask = 0;
	for (unsigned r = 0; r < 8; ++r)
		mask |= 1ull << (route == 2 ? scattered[r].out : 8 + r);
	atomic_store_explicit(&admitted[id], 0, memory_order_relaxed);
	gate_loads = next_loads = 0;
	l0 = v0 = 0;
	id_now = id;
	int64_t from = f - 1;
	long w = route == 0 ? playout_write_span(&P, f, 8, 8, 8, samples, frames, &from)
			    : playout_write_routed(&P, f, route == 1 ? adjacent : scattered, 8, 8, samples, frames);
	atomic_fetch_add_explicit(&writes, 1, memory_order_relaxed);
	bool refuse = !(l0 & 1u) || v0 != l0;
	if (gate_loads != (l0 & 1u ? 2u : 1u) || (refuse ? w != -1 || next_loads != 0 || (route == 0 && from != f)
							  : w < 0 || next_loads != 2)) {
		atomic_fetch_add_explicit(&bad_call, 1, memory_order_relaxed);
		return;
	}
	if (refuse) {
		atomic_fetch_add_explicit(&refused, 1, memory_order_relaxed);
		return;
	}
	const int64_t guard = playout_guard(&P.cfg), ring = P.ring_frames, end = f + frames;
	const int64_t h = horizon(l0, mask);
	int64_t lo = N + guard > h ? N + guard : h + 1;
	lo = f > lo ? f : lo < end ? lo : end;
	int64_t hi = end < D + ring ? end : D + ring > lo ? D + ring : lo;
	int64_t first = A > lo ? A : lo;
	int64_t K = hi > first ? hi - first : 0;
	stored(mask, lo, hi);
	if (w != K || (route == 0 && from != (K > 0 ? first : hi)))
		atomic_fetch_add_explicit(&bad_credit, 1, memory_order_relaxed);
	atomic_fetch_add_explicit(&credited, (unsigned long long)w, memory_order_relaxed);
}

static atomic_bool done;
static unsigned long long jumps_made, epipes_made, blips_made;

// `arg`: the run's length, in ns
static void *input_thread(void *arg)
{
	input = true;
	struct media_clock internal;
	media_clock_init(&internal);
	uint64_t rng = 0x9e3779b97f4a7c15u;
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	const int64_t half = ts_ns(&t) + *(const int64_t *)arg / 2;
	bool halfway = false;
	unsigned id = 1;
	while (!atomic_load(&done)) {
		t.tv_nsec += 125000;
		if (t.tv_nsec >= 1000000000) {
			t.tv_nsec -= 1000000000;
			t.tv_sec++;
		}
		clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &t, NULL);
		rng ^= rng << 13;
		rng ^= rng >> 7;
		rng ^= rng << 17;
		struct timespec g;
		stepped_clock_gettime(CLOCK_TAI, &g);
		int64_t f = media_clock_frame_at(&internal, ts_ns(&g) + PTO) - 6;
		write_one(id, f, 6, (int)(rng % 3));
		id = id % 1023 + 1;
		unsigned r = (unsigned)(rng >> 32) % 20000;
		if (!halfway && ts_ns(&t) >= half) {
			halfway = true;
			r = 0;
		}
		if (r < 3) {
			atomic_store(&epipe, true);
			epipes_made++;
		} else if (r < 5) {
			atomic_fetch_add(&step, (r == 3 ? 1 : -1) * 25000000LL);
			jumps_made++;
		} else if (r < 7) {
			playout_want(&P, -1);
			if (r == 5)
				playout_want(&P, 1);
			else {
				struct timespec d = {0, 2000000};
				nanosleep(&d, NULL);
				playout_want(&P, 1);
			}
			blips_made++;
		}
	}
	return NULL;
}

int main(void)
{
	const char *e = getenv("STRESS_SECONDS");
	int seconds = e ? atoi(e) : 2;
	static struct gptp_time clk = {.phc_fd = -1};
	struct playout_cfg cfg = {.channels = CH, .in_flight_ns = 750000, .queue_ns = 2000000, .clk = &clk, .snk = &sink,
				  .cpu = -1};
	if (playout_start(&P, &cfg)) {
		printf("test_playout_stress: FAIL, playout_start\n");
		return 1;
	}
	playout_want(&P, 1);
	pthread_t it;
	int64_t length = seconds * 1000000000LL;
	if (pthread_create(&it, NULL, input_thread, &length)) {
		printf("test_playout_stress: FAIL, pthread_create\n");
		return 1;
	}
	struct timespec d = {seconds, 0};
	nanosleep(&d, NULL);
	atomic_store(&done, true);
	pthread_join(it, NULL);
	struct milan_media_playout rep;
	playout_report(&P, &rep);
	playout_stop(&P);
	bool ok = !violations && !bad_credit && !bad_call && rep.placements > 1 && taken > 0;
	printf("test_playout_stress: %s, %d s: %llu writes (%llu refused, %llu frames credited), %llu frames taken, "
	       "%llu placements, %llu jumps, %llu underruns; injected %llu EPIPE, %llu gPTP steps, %llu demand blips; "
	       "%llu writes off their credit, %llu calls off their gate loads, %llu frames taken outside their generation%s%s\n",
	       ok ? "PASS" : "FAIL", seconds, (unsigned long long)writes, (unsigned long long)refused,
	       (unsigned long long)credited, (unsigned long long)taken, (unsigned long long)rep.placements,
	       (unsigned long long)rep.jumps, (unsigned long long)rep.underruns, epipes_made, jumps_made, blips_made,
	       (unsigned long long)bad_credit, (unsigned long long)bad_call, (unsigned long long)violations, violations ? "; the first: " : "", first);
	return ok ? 0 : 1;
}
