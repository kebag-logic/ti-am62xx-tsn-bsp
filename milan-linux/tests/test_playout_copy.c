// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_playout_copy.c - milan-mediad -Z with AVB_LOOP_STATS=1: the playout's copy out of its ring (loop_prof.h
// prof_copy), timed in the second build of its writer thread (playout_stats.c, PLAYOUT_STATS).
// COPY 1, that thread, run on a virtual clock (as test_playout_sampling.c) against a sink: every call of its take
// counted, with the frames it took, those the sink wrote; each chunk timed from its claim to its last cell copied
// (BASE has no done store), the counter read twice a chunk, so 700 ns a chunk exactly however long the sink's write
// takes (100 us here): the write is not in it. The calls binned, the longest kept.
// COPY 2, playout.c's own build: its start takes that thread (stood in for here) for a playout with the counts, and
// only for one.

#define _GNU_SOURCE
#include <stdint.h>
#include <stdio.h>
#include <time.h>

static int failures;
#define CHECK(cond, ...) \
	do { \
		if (!(cond)) { \
			failures++; \
			printf("%s:%d: ", __FILE__, __LINE__); \
			printf(__VA_ARGS__); \
			printf("\n"); \
		} else { \
			printf("[PASS] "); \
			printf(__VA_ARGS__); \
			printf("\n"); \
		} \
	} while (0)

#if COPY == 1
static int fake_clock_gettime(clockid_t id, struct timespec *ts);
static int fake_clock_nanosleep(clockid_t id, int flags, const struct timespec *t, struct timespec *rem);
#define clock_gettime fake_clock_gettime
#define clock_nanosleep fake_clock_nanosleep
// the counter the copy is timed by, the test's on any host (on the board's CPU prof_ticks reads it directly)
#include "../src/loop_prof.h"
static uint64_t fake_ticks(void);
#define prof_ticks fake_ticks
#define PLAYOUT_STATS 1 // as playout_stats.c builds it
#include "../src/playout.c"
#undef clock_gettime
#undef clock_nanosleep
#undef prof_ticks
// the plain unit's (playout.c without PLAYOUT_STATS), which this test does not link
_Thread_local int32_t playout_take_buf[CHUNK * PLAYOUT_MAX_CHANNELS];

// the playout's clock, which the writer's sleeps move; and the counter the copy is timed by, 700 ticks a read, at 1 ns
// a tick
static int64_t instant, started, written, raw;
static unsigned ticks, writes;
static uint64_t wrote;          // every frame the sink was given
static struct playout *current;
static int fake_clock_gettime(clockid_t id, struct timespec *ts)
{
	(void)id;
	int64_t t = instant;
	ts->tv_sec = t / 1000000000;
	ts->tv_nsec = t % 1000000000;
	return 0;
}
static uint64_t fake_ticks(void)
{
	raw += 700;
	return (uint64_t)raw;
}
static int fake_clock_nanosleep(clockid_t id, int flags, const struct timespec *t, struct timespec *rem)
{
	(void)id;
	(void)flags;
	(void)rem;
	int64_t next = ts_ns(t);
	instant = next > instant ? next : instant;
	if (++ticks == 4000)
		atomic_store(&current->stop, true);
	return 0;
}
static long delay(struct audio_sink *s)
{
	(void)s;
	return written - (instant - started) * 48000 / 1000000000;
}
// a write of 100 us on the counter
static long write_frames(struct audio_sink *s, const int32_t *b, unsigned n)
{
	(void)s;
	(void)b;
	written += n;
	wrote += n;
	writes++;
	raw += 100000;
	return n;
}
static int start(struct audio_sink *s)
{
	(void)s;
	started = instant;
	return 0;
}
static void stop(struct audio_sink *s)
{
	(void)s;
	written = 0;
}
static int pitch(struct audio_sink *s, long p)
{
	(void)s;
	(void)p;
	return 0;
}

int main(void)
{
	instant = 1000000000;
	struct audio_sink sink = {.delay = delay,
				  .write = write_frames,
				  .start = start,
				  .stop = stop,
				  .set_pitch = pitch,
				  .pitch_min = 1000000,
				  .pitch_max = 1000000};
	struct gptp_time clk = {.phc_fd = -1};
	static struct playout p = {.cfg = {.channels = 1, .queue_ns = 20000000, .snk = NULL}, .ring_frames = 8192};
	p.cfg.clk = &clk;
	p.cfg.snk = &sink;
	// the ring as playout_start allocates it, without its thread (diagnostics off: no tags)
	p.ring = calloc((size_t)p.ring_frames * p.cfg.channels, sizeof(int32_t));
	if (p.ring == NULL)
		abort();
	current = &p;
	struct prof_copy *c = prof_copy_attach(&p);
	CHECK(c != NULL, "the counts");
	if (c == NULL)
		return 1;
	c->ns_q32 = 1ull << 32;         // the test's counter: 1 ns a tick, whatever the host's is
	playout_want(&p, 1);
	playout_main_stats(&p);
	struct milan_media_playout rep = p.live.p;
	uint64_t calls = atomic_load(&c->calls), frames = atomic_load(&c->frames), t = atomic_load(&c->ticks), binned = 0;
	for (unsigned b = 0; b < PROF_COPY_BINS; ++b)
		binned += atomic_load(&c->bins[b]);
	CHECK(calls > 1000u && binned == calls, "%llu calls of take, each binned", (unsigned long long)calls);
	CHECK(frames == wrote && rep.frames > 0u, "the frames they took, %llu, those the sink was given, %llu",
	      (unsigned long long)frames, (unsigned long long)wrote);
	// at most CHUNK frames a sink write, one write a chunk
	CHECK(t == 700u * writes && atomic_load(&c->max_ticks) % 700u == 0u && atomic_load(&c->bins[2]) > 0u,
	      "700 ns a chunk, %u chunks: %llu ns, the sink's %u writes of 100 us not in it; the longest call %llu ns",
	      writes, (unsigned long long)t, writes, (unsigned long long)atomic_load(&c->max_ticks));
	prof_copy_detach(&p);
	free(p.ring);
	p.ring = NULL;
	printf("test_playout_copy, the stats' thread: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}

#elif COPY == 2
#include <unistd.h>
#include "../src/playout.c"

// playout_stats.c's thread and loop_prof.c's table, stood in for
static atomic_int stats_runs;
void *playout_main_stats(void *arg)
{
	(void)arg;
	atomic_fetch_add(&stats_runs, 1);
	return NULL;
}
static const void *with;
static struct prof_copy counts;
struct prof_copy *prof_copy_of(const void *owner)
{
	return owner != NULL && owner == with ? &counts : NULL;
}

static long delay(struct audio_sink *s)
{
	(void)s;
	return 0;
}
static long write_frames(struct audio_sink *s, const int32_t *b, unsigned n)
{
	(void)s;
	(void)b;
	return n;
}
static int start(struct audio_sink *s)
{
	(void)s;
	return 0;
}
static void stop(struct audio_sink *s)
{
	(void)s;
}
static int pitch(struct audio_sink *s, long p)
{
	(void)s;
	(void)p;
	return 0;
}

int main(void)
{
	struct audio_sink sink = {.delay = delay,
				  .write = write_frames,
				  .start = start,
				  .stop = stop,
				  .set_pitch = pitch,
				  .pitch_min = 1000000,
				  .pitch_max = 1000000};
	struct gptp_time clk = {.phc_fd = -1};
	const struct playout_cfg cfg = {.channels = 2, .queue_ns = 2000000, .ahead_ns = 2000000, .clk = &clk, .snk = &sink,
					.cpu = -1};
	static struct playout a, b;
	with = &a;
	CHECK(playout_start(&a, &cfg) == 0, "a playout with the counts started");
	playout_stop(&a);
	CHECK(atomic_load(&stats_runs) == 1, "its start took the thread that keeps them: %d runs",
	      atomic_load(&stats_runs));
	CHECK(playout_start(&b, &cfg) == 0, "a playout without started");
	usleep(20000);
	playout_stop(&b);
	CHECK(atomic_load(&stats_runs) == 1, "its start took its own thread: still %d", atomic_load(&stats_runs));
	printf("test_playout_copy, the start: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
#endif
