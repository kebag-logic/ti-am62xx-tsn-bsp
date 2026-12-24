// SPDX-License-Identifier: Apache-2.0
// The reset's gate under ThreadSanitizer: a real input thread and the real
// playout thread on a virtual clock, with nothing between them but p->gate and
// p->busy. The script signals each thread with relaxed atomics only, which
// order nothing: a store to the ring that the gate does not order before the
// placement's clear is a data race, which ThreadSanitizer reports (exit 66).
// The write's cells lie in slots no take reaches before the failure, so the
// steady state's claim protocol (fences, which ThreadSanitizer does not model)
// is not involved.
//
// Order (a): the write ends before the failure closes the gate. Order (b): the
// failure closes it while the write is paused before its load of `after` (P5)
// and then before its busy = 0 (P6), each across a due tick that defers; with
// a claim forced at P5, so that the write's wipe stores run.
//
// `test_playout_gate_race control`: the input stores to a cell of its write
// after its busy = 0, which nothing orders before the clear. ThreadSanitizer
// must report it: the harness adds no order of its own.
//
// A scenario that hangs (a hook never reached) ends the run after 30 s with
// exit 67, a thread not created with exit 68: neither is a pass nor a race.
#define _GNU_SOURCE
#include <sched.h>
#include <signal.h>
#include <unistd.h>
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

// GCC's own definitions (stdatomic.h), with a hook before the access
#undef atomic_load_explicit
#undef atomic_store_explicit
#define atomic_load_explicit(PTR, MO)                                                                                  \
	__extension__({                                                                                                \
		__auto_type h_p_ = (PTR);                                                                              \
		__typeof__((void)0, *h_p_) h_v_;                                                                       \
		hook(h_p_, 'l', 0);                                                                                    \
		__atomic_load(h_p_, &h_v_, (MO));                                                                      \
		h_v_;                                                                                                  \
	})
#define atomic_store_explicit(PTR, VAL, MO)                                                                            \
	__extension__({                                                                                                \
		__auto_type h_p_ = (PTR);                                                                              \
		__typeof__((void)0, *h_p_) h_v_ = (VAL);                                                               \
		hook(h_p_, 's', h_u64(&h_v_, sizeof h_v_));                                                            \
		__atomic_store(h_p_, &h_v_, (MO));                                                                     \
		(void)0;                                                                                               \
	})

static int fake_clock_gettime(clockid_t id, struct timespec *ts);
static int fake_clock_nanosleep(clockid_t id, int flags, const struct timespec *t, struct timespec *rem);
#define clock_gettime fake_clock_gettime
#define clock_nanosleep fake_clock_nanosleep
#include "../src/playout.c"
#undef clock_gettime
#undef clock_nanosleep

const char *__tsan_default_options(void)
{
	return "halt_on_error=1:exitcode=66";
}

// relaxed: the script's signals, which order nothing
#define GET(x) __atomic_load_n(&(x), __ATOMIC_RELAXED)
#define SET(x, v) __atomic_store_n(&(x), (v), __ATOMIC_RELAXED)

#define MS 1000000LL
#define CH 32
#define RING 1024u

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
static int64_t vmono = 1000 * MS, gptp_off = 1700000000LL * 1000 * MS;
static unsigned waiting, granted;       // the playout's ticks: the one it waits for, the ones granted
static int64_t want_t;                  // the time of the one it waits for

static int fake_clock_gettime(clockid_t id, struct timespec *ts)
{
	*ts = ns_ts(id == CLOCK_TAI ? GET(vmono) + GET(gptp_off) : GET(vmono));
	return 0;
}

static int fake_clock_nanosleep(clockid_t id, int flags, const struct timespec *t, struct timespec *rem)
{
	(void)id;
	(void)flags;
	(void)rem;
	unsigned n = GET(waiting) + 1;
	SET(want_t, ts_ns(t));
	SET(waiting, n);
	while (GET(granted) < n)
		sched_yield();
	return 0;
}

// The sink: what the playout did, for the script (relaxed)
static unsigned starts, stops;
static bool epipe;
static long k_delay(struct audio_sink *s)
{
	(void)s;
	return 24;
}
static long k_write(struct audio_sink *s, const int32_t *b, unsigned n)
{
	(void)s;
	(void)b;
	return GET(epipe) ? (SET(epipe, false), -EPIPE) : (long)n;
}
static int k_start(struct audio_sink *s)
{
	(void)s;
	SET(starts, GET(starts) + 1);
	return 0;
}
static void k_stop(struct audio_sink *s)
{
	(void)s;
	SET(stops, GET(stops) + 1);
}
static int k_pitch(struct audio_sink *s, long pitch)
{
	(void)s;
	(void)pitch;
	return 0;
}
static struct audio_sink sink = {.delay = k_delay, .write = k_write, .start = k_start, .stop = k_stop,
				 .set_pitch = k_pitch, .channels = CH, .pitch_min = 999000, .pitch_max = 1001000};

// The input: its write, paused before its second load of next (P5) and
// before its busy = 0 (P6), each where armed
enum { P5 = 1, P6 = 2 };
enum route { SPAN, ADJACENT, SCATTERED };
static const struct playout_route adjacent[8] = {{0, 8}, {1, 9}, {2, 10}, {3, 11}, {4, 12}, {5, 13}, {6, 14}, {7, 15}};
static const struct playout_route scattered[8] = {{0, 3}, {1, 17}, {2, 5}, {3, 30}, {4, 0}, {5, 12}, {6, 21}, {7, 9}};
static int arm, at, go;                 // armed points, where it waits, released
static int cmd, done;                   // the write asked for, and done
static int64_t write_f;
static int write_route;
static long write_ret;
static bool control;
static _Thread_local bool input;
static _Thread_local unsigned next_loads;

static void wait_here(int point)
{
	SET(arm, GET(arm) & ~point);
	SET(at, point);
	while (!GET(go))
		sched_yield();
	SET(go, 0);
	SET(at, 0);
}

static void hook(const volatile void *x, char op, uint64_t v)
{
	if (!input)
		return;
	if (x == &P.busy && op == 's' && v == 1)
		next_loads = 0;
	else if (x == &P.next && op == 'l' && ++next_loads == 2 && (GET(arm) & P5))
		wait_here(P5);
	else if (x == &P.busy && op == 's' && v == 0 && next_loads && (GET(arm) & P6))
		wait_here(P6);
}

static void *input_thread(void *arg)
{
	(void)arg;
	input = true;
	int32_t samples[6 * 8];
	while (!GET(cmd))
		sched_yield();
	int64_t f = GET(write_f), from;
	for (unsigned j = 0; j < 6 * 8; ++j)
		samples[j] = (int32_t)(0x40000000 | (uint32_t)(f + j / 8));
	int r = GET(write_route);
	long w = r == SPAN ? playout_write_span(&P, f, 8, 8, 8, samples, 6, &from)
			   : playout_write_routed(&P, f, r == ADJACENT ? adjacent : scattered, 8, 8, samples, 6);
	if (control)
		P.ring[((uint64_t)f & (RING - 1)) * CH + 8] = 1; // after its busy = 0: ordered by nothing
	SET(write_ret, w);
	SET(done, 1);
	return NULL;
}

static void *playout_thread(void *arg)
{
	(void)arg;
	playout_main(&P);
	return NULL;
}

// One tick: the clock at its time (or at `t`, if later), and the playout until
// it waits for the next
static void tick_at(int64_t t)
{
	while (GET(waiting) != GET(granted) + 1)
		sched_yield();
	int64_t w = GET(want_t);
	SET(vmono, t > w ? t : w);
	SET(granted, GET(granted) + 1);
	while (GET(waiting) != GET(granted) + 1)
		sched_yield();
}

static void tick(void)
{
	tick_at(0);
}

static void wait_at(int point)
{
	while (GET(at) != point)
		sched_yield();
}

static void wait_done(void)
{
	while (!GET(done))
		sched_yield();
}

static unsigned fails;
static const char *const routes[] = {"span", "adjacent", "scattered"};

static void hung(int sig)
{
	(void)sig;
	static const char m[] = "test_playout_gate_race: FAIL, a scenario still waiting after 30 s\n";
	(void)!write(2, m, sizeof m - 1);
	_exit(67);
}

static void start_thread(pthread_t *t, void *(*fn)(void *))
{
	if (pthread_create(t, NULL, fn, NULL)) {
		fprintf(stderr, "test_playout_gate_race: FAIL, pthread_create\n");
		exit(68);
	}
}

// One scenario: order 'a' or 'b', the claim forced or not, the exit EPIPE or a jump
static void scenario(enum route route, char order, bool claim, bool jump)
{
	static struct gptp_time clk = {.phc_fd = -1};
	memset(&P, 0, sizeof P);
	P.cfg = (struct playout_cfg){.channels = CH, .in_flight_ns = 750000, .queue_ns = 500000, .clk = &clk,
				     .snk = &sink};
	P.cfg.post_ns = P.cfg.in_flight_ns + P.cfg.queue_ns;
	P.cfg.guard_frames = playout_guard(&P.cfg);
	P.ring_frames = RING;
	P.ring = calloc((size_t)RING * CH, sizeof(int32_t));
	playout_want(&P, 1);
	SET(waiting, 0);
	SET(granted, 0);
	SET(starts, 0);
	SET(stops, 0);
	SET(cmd, 0);
	SET(done, 0);
	SET(at, 0);
	SET(go, 0);
	pthread_t pt, it;
	alarm(30);
	start_thread(&pt, playout_thread);
	start_thread(&it, input_thread);

	// --- from here to the join, the threads share nothing but atomics ---
	for (int i = 0; i < 40; ++i)
		tick();
	int64_t f = GET(P.next) + 300;
	SET(write_f, f);
	SET(write_route, (int)route);
	SET(arm, order == 'b' ? P5 | P6 : 0);
	SET(cmd, 1);
	if (order == 'a')
		wait_done();
	else
		wait_at(P5);
	if (jump)
		SET(gptp_off, GET(gptp_off) + 25 * MS);
	else
		SET(epipe, true);
	tick();                         // the failure: the gate closes
	int64_t failed = GET(vmono);
	tick_at(failed + BACKOFF_NS);   // the placement due
	if (order == 'b') {
		if (claim)
			SET(P.next, f + 3); // the playout claimed three of its frames meanwhile
		SET(go, 1);
		wait_at(P6);
		tick();                 // still due, still deferred
		SET(go, 1);
		wait_done();
		tick();                 // placed
	}
	for (int i = 0; i < 5; ++i)
		tick();
	unsigned placed = GET(starts), deferred = GET(P.deferred);
	long w = GET(write_ret);
	atomic_store(&P.stop, true);
	SET(granted, GET(granted) + 1);
	pthread_join(pt, NULL);
	pthread_join(it, NULL);
	alarm(0);
	// --- joined ---

	bool ok = placed == 2 && w == (claim ? 3 : 6) && deferred == (order == 'b' ? 2u : 0u);
	printf("[%s] order (%c)%s, the %s write, %s: placed again %s, write returned %ld, %u deferred ticks\n",
	       ok ? "PASS" : "FAIL", order, claim ? " with a claim forced at P5" : "", routes[route],
	       jump ? "a jump" : "EPIPE", placed == 2 ? "once" : "not once", w, deferred);
	fails += !ok;
	free(P.ring);
	P.ring = NULL;
}

int main(int argc, char **argv)
{
	control = argc > 1 && strcmp(argv[1], "control") == 0;
	signal(SIGALRM, hung);
	if (control) {
		scenario(ADJACENT, 'b', false, false);
		printf("test_playout_gate_race control: FAIL, the unordered store was not reported\n");
		return 1;
	}
	for (enum route r = SPAN; r <= SCATTERED; ++r) {
		scenario(r, 'a', false, r == ADJACENT);
		scenario(r, 'b', false, r != ADJACENT);
		scenario(r, 'b', true, r == SCATTERED);
	}
	printf("test_playout_gate_race: %s (a data race, if any, is ThreadSanitizer's report above, exit 66)\n",
	       fails ? "FAIL" : "no failed check");
	return fails ? 1 : 0;
}
