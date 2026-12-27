// SPDX-License-Identifier: Apache-2.0
// A frame's publication under ThreadSanitizer (#151): a real input thread
// writes, and another thread runs the real take() and skip(), ordered by
// nothing but the commit records, done and next. The script signals each
// thread with relaxed atomics only, which order nothing: a cell the take reads
// that no acquire of its commit orders after its store, or a cell a write or a
// skip stores while a take may read it, is a data race (exit 66).
//   T1 on time: a write, then the take of its frames.
//   T2 late: the take claims and copies three of a write's frames while the
//      write is paused before its load of `after`.
//   T3 a repeat of committed frames.
//   T4 far: a write a ring ahead while the take is paused at its read of the
//      slot it would reuse.
//   S  a write paused before its load of `after` across a skip of its frames.
//   T5 a write on time, the take of its frames, and a write a ring past them:
//      only the take's release of done orders its read of the slots before
//      the second write's stores.
//   T6 the same for a span.
//   T7 the take claims and copies three frames of a write paused at its
//      release fence (#179's A'), after the run's cells and before its tags:
//      they are silent, and counted late.
//   T8 the same for 8 adjacent outputs (store_adjacent), T9 for a span.
//
// `test_playout_publish control`: the take loads each commit relaxed, so its
// copy is ordered after no write. ThreadSanitizer must report it: the harness
// adds no order of its own.
//
// A step that hangs ends the run after 30 s with exit 67, a thread not created
// with exit 68: neither is a pass nor a race.
#define _GNU_SOURCE
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

static void hook(const volatile void *x);
static void fence_hook(memory_order mo);
static bool weak(const volatile void *x);
static void *h_memcpy(void *d, const void *s, size_t n);

// GCC's own definitions (stdatomic.h), with a hook before the access; in the
// control, the commits' loads relaxed
#undef atomic_load_explicit
#define atomic_load_explicit(PTR, MO)                                                                                  \
	__extension__({                                                                                                \
		__auto_type h_p_ = (PTR);                                                                              \
		__typeof__((void)0, *h_p_) h_v_;                                                                       \
		hook(h_p_);                                                                                            \
		if (weak(h_p_))                                                                                        \
			__atomic_load(h_p_, &h_v_, __ATOMIC_RELAXED);                                                  \
		else                                                                                                   \
			__atomic_load(h_p_, &h_v_, (MO));                                                              \
		h_v_;                                                                                                  \
	})
// the same for the fences, with a hook before each
#undef atomic_thread_fence
#define atomic_thread_fence(MO) (fence_hook(MO), __atomic_thread_fence((MO)))
#define memcpy(d, s, n) h_memcpy((d), (s), (n))
#include "../src/playout.c"
#undef memcpy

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

#define CH 8
#define RING 1024u
#define N0 480000

static struct playout P;
static bool control;

#define GET(x) atomic_load_explicit(&(x), memory_order_relaxed)
#define SET(x, v) atomic_store_explicit(&(x), (v), memory_order_relaxed)

static long k_write(struct audio_sink *s, const int32_t *b, unsigned n)
{
	(void)s;
	(void)b;
	return n;
}
static struct audio_sink sink = {.write = k_write, .channels = CH};

// --- the script: a command for each thread, and the points they park at ---

enum { AT_NONE, AT_AFTER, AT_READ, AT_FENCE };
static _Atomic int w_cmd, t_cmd, w_done, t_done, parked, go;
static _Atomic int arm_after, arm_read, arm_fence;
static _Thread_local bool is_writer;
static _Thread_local unsigned next_loads;

static bool weak(const volatile void *x)
{
	const char *c = (const char *)x, *r = (const char *)P.commits;
	return control && P.commits && c >= r && c < r + sizeof *P.commits * (size_t)PLAYOUT_ROWS * RING;
}

// A waiting thread sleeps, by the raw system call. ThreadSanitizer keeps a short
// history of each thread; a parked writer that spun on sched_yield pushed its
// own stores out of it, and a race with them could go unreported.
static void nap(void)
{
	const struct timespec t = {.tv_nsec = 200000};
	(void)syscall(SYS_nanosleep, &t, NULL);
}

static void park(int at)
{
	SET(go, 0);
	SET(parked, at);
	while (!GET(go))
		nap();
	SET(parked, AT_NONE);
}

// the writer at its load of `after`: its second of next in the call
static void hook(const volatile void *x)
{
	if (is_writer && x == &P.next && ++next_loads == 2 && GET(arm_after)) {
		SET(arm_after, 0);
		park(AT_AFTER);
	}
}

// the writer at its release fence, before the fence
static void fence_hook(memory_order mo)
{
	if (is_writer && mo == memory_order_release && GET(arm_fence)) {
		SET(arm_fence, 0);
		park(AT_FENCE);
	}
}

// the take at its read of a cell
static void *h_memcpy(void *d, const void *s, size_t n)
{
	const char *c = s, *r = (const char *)P.ring;
	if (!is_writer && GET(arm_read) && P.ring && c >= r && c < r + sizeof(int32_t) * (size_t)RING * CH) {
		SET(arm_read, 0);
		park(AT_READ);
	}
	return __builtin_memcpy(d, s, n);
}

static void wait_parked(int at)
{
	while (GET(parked) != at)
		nap();
}

static void resume(void)
{
	int at = GET(parked);
	SET(go, 1);
	while (GET(parked) == at)
		nap();
}

// --- the threads ---

static _Atomic int64_t w_f;
static _Atomic int w_row; // a span to outputs 2 and 3 if -1
static _Atomic int w_adjacent; // 8 channels to outputs 0 to 7, not 2 to outputs 0 and 1
static _Atomic long w_ret;
static _Atomic int64_t t_to;
static _Atomic int t_skip;

static void *writer_thread(void *arg)
{
	(void)arg;
	is_writer = true;
	static const struct playout_route routes[8] = {{0, 0}, {1, 1}, {2, 2}, {3, 3}, {4, 4}, {5, 5}, {6, 6}, {7, 7}};
	int32_t s[48];
	for (int cmd = 1;; ++cmd) {
		int c;
		while ((c = GET(w_cmd)) >= 0 && c < cmd)
			nap();
		if (c < 0)
			return NULL;
		int64_t f = GET(w_f);
		const unsigned n = GET(w_adjacent) ? 8 : 2;
		for (unsigned j = 0; j < 6 * n; ++j)
			s[j] = (int32_t)(f + j / n);
		next_loads = 0;
		int64_t from;
		const int row = GET(w_row);
		SET(w_ret, row < 0 ? playout_write_span(&P, f, 2, 2, 2, s, 6, &from)
				   : playout_write_path(&P, (unsigned)row, f, routes, n, n, s, 6));
		SET(w_done, cmd);
	}
}

static void *take_thread(void *arg)
{
	(void)arg;
	for (int cmd = 1;; ++cmd) {
		int c;
		while ((c = GET(t_cmd)) >= 0 && c < cmd)
			nap();
		if (c < 0)
			return NULL;
		if (GET(t_skip)) {
			skip(&P, GET(t_to));
		} else {
			struct milan_media_playout rep = {0};
			(void)take(&P, &sink, atomic_load_explicit(&P.next, memory_order_relaxed), GET(t_to), &rep);
		}
		SET(t_done, cmd);
	}
}

static int w_n, t_n;
static long write_start(int row, int64_t f)
{
	SET(w_row, row);
	SET(w_f, f);
	SET(w_cmd, ++w_n);
	return 0;
}
static long write_wait(void)
{
	while (GET(w_done) != w_n)
		nap();
	return GET(w_ret);
}
// The writer parked at its release fence, or false if it wrote without one
static bool wait_fence(void)
{
	while (GET(parked) != AT_FENCE) {
		if (GET(w_done) == w_n) {
			SET(arm_fence, 0);
			return false;
		}
		nap();
	}
	return true;
}

static void take_start(int64_t to, bool skipping)
{
	SET(t_to, to);
	SET(t_skip, skipping);
	SET(t_cmd, ++t_n);
}
static void take_wait(void)
{
	while (GET(t_done) != t_n)
		nap();
}

static unsigned fails;
static void step(const char *what, bool ok, long w)
{
	printf("[%s] %s: the write credited %ld\n", ok ? "PASS" : "FAIL", what, w);
	fails += !ok;
}

static void on_alarm(int sig)
{
	(void)sig;
	static const char m[] = "test_playout_publish: a step did not end in 30 s\n";
	(void)!write(2, m, sizeof m - 1);
	_exit(67);
}

int main(int argc, char **argv)
{
	control = argc > 1 && strcmp(argv[1], "control") == 0;
	signal(SIGALRM, on_alarm);
	alarm(30);
	P.cfg = (struct playout_cfg){.channels = CH, .guard_frames = 1, .snk = &sink};
	P.ring_frames = RING;
	if (playout_alloc(&P) != 0)
		return 2;
	atomic_store(&P.next, N0);
	atomic_store(&P.done, N0);
	atomic_store(&P.gate, 1);
	atomic_store(&P.running, true);
	pthread_t wt, tt;
	if (pthread_create(&wt, NULL, writer_thread, NULL) || pthread_create(&tt, NULL, take_thread, NULL))
		return 68;

	// --- from here to the join, the threads share nothing but atomics ---
	long w;
	write_start(0, N0 + 10);
	w = write_wait();
	take_start(N0 + 16, false);
	take_wait();
	step("T1 a write on time, then the take of its frames", w == 6, w);

	SET(arm_after, 1);
	write_start(0, N0 + 20);
	wait_parked(AT_AFTER);
	take_start(N0 + 23, false);
	take_wait();
	resume();
	w = write_wait();
	step("T2 the take claims and copies three frames of a write paused before `after`", w == 3, w);

	write_start(0, N0 + 20);
	w = write_wait();
	take_start(N0 + 32, false);
	take_wait();
	step("T3 a repeat of committed frames", w == 0, w);

	write_start(1, N0 + 40);
	w = write_wait();
	SET(arm_read, 1);
	take_start(N0 + 46, false);
	wait_parked(AT_READ);
	write_start(2, N0 + 40 + RING);
	long far = write_wait();
	resume();
	take_wait();
	step("T4 a write a ring ahead while the take reads the slot", w == 6 && far == 0, far);

	SET(arm_after, 1);
	write_start(3, N0 + 60);
	wait_parked(AT_AFTER);
	take_start(N0 + 70, true);
	take_wait();
	resume();
	w = write_wait();
	step("S a write paused before `after` across a skip of its frames", w == 0, w);

	SET(arm_fence, 1);
	write_start(0, N0 + 100);
	if (wait_fence()) {
		take_start(N0 + 103, false);
		take_wait();
		resume();
	}
	w = write_wait();
	step("T7 the take claims and copies three frames of a write paused at its release fence", w == 3, w);

	SET(w_adjacent, 1);
	SET(arm_fence, 1);
	write_start(3, N0 + 110);
	if (wait_fence()) {
		take_start(N0 + 113, false);
		take_wait();
		resume();
	}
	w = write_wait();
	SET(w_adjacent, 0);
	step("T8 the same for 8 adjacent outputs", w == 3, w);

	SET(arm_fence, 1);
	write_start(-1, N0 + 120);
	if (wait_fence()) {
		take_start(N0 + 123, false);
		take_wait();
		resume();
	}
	w = write_wait();
	step("T9 the same for a span", w == 3, w);

	write_start(2, N0 + 180);
	w = write_wait();
	take_start(N0 + 186, false);
	take_wait();
	write_start(2, N0 + 180 + RING);
	far = write_wait();
	step("T5 a write a ring past frames the take finished, ordered by done alone", w == 6 && far == 6, far);

	write_start(-1, N0 + 190);
	w = write_wait();
	take_start(N0 + 196, false);
	take_wait();
	write_start(-1, N0 + 190 + RING);
	far = write_wait();
	step("T6 a span a ring past frames the take finished, ordered by done alone", w == 6 && far == 6, far);

	SET(w_cmd, -1);
	SET(t_cmd, -1);
	pthread_join(wt, NULL);
	pthread_join(tt, NULL);
	alarm(0);
	// --- joined ---
	playout_free(&P);
	printf("test_playout_publish%s: %s (a data race, if any, is ThreadSanitizer's report above, exit 66)\n",
	       control ? " control" : "", fails ? "FAIL" : "no failed check");
	return fails ? 1 : 0;
}
