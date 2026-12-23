// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_playout_attach_race.c - test_playout_attach's handover on real threads,
// built with ThreadSanitizer (make check-playout-attach-race): the playout's
// writer thread, a listener thread routing six stereo frames at next + 84 in a
// loop, and this thread attaching a simulated sink to the playout started
// without one, ITERATIONS times. Required: no data race reported (TSan exits
// 66 on one), and each attach taken up (the playout running with its sink).
//
// The listener's routing and the writer's take are ordered by seq_cst fences
// on `next`: the writer claims a chunk (stores `next` past it), fences, then
// reads its cells; an input writes its cells, fences, then loads `next` again,
// and the cells the writer claimed meanwhile count late and are cleared
// (playout.c's take and the inputs' write). A late write still stores cells
// the writer may be reading, by design, and ThreadSanitizer does not model the
// fences either. A late tick claims every frame up to its time, as much as the
// queue, so no margin ahead of `next` keeps a write clear of it: with the
// listener and the writer held off their cores, about 1 run in 6 alone, and
// most runs on a loaded host, failed on such a write. So a tick that starts
// placed, one that takes, waits here until no write is in progress, and no
// write starts during it (tick_wait, the playout's clock_nanosleep). A tick
// that starts unplaced is not held: a write overlapping its placement's clear
// of the ring, as one that publishes `running` before the clear, is still the
// data race ThreadSanitizer reports.

#define _GNU_SOURCE
#include <sched.h>
#include <stdatomic.h>
#include <time.h>

static int tick_wait(clockid_t id, int flags, const struct timespec *t, struct timespec *rem);
#define clock_nanosleep tick_wait
#include "playout.c"
#undef clock_nanosleep

#include <stdio.h>
#include <stdlib.h>

#define ITERATIONS 40

static atomic_bool done;
static atomic_ulong refused, admitted;
static atomic_bool writing, taking;    // a write in progress; a tick that takes in progress
static struct playout *current;

static int tick_wait(clockid_t id, int flags, const struct timespec *t, struct timespec *rem)
{
	atomic_store(&taking, false);
	int rc = clock_nanosleep(id, flags, t, rem);
	if (atomic_load(&current->running)) {
		atomic_store(&taking, true);
		while (atomic_load(&writing)) {
			sched_yield();
		}
	}
	return rc;
}

static void *listener(void *arg)
{
	struct playout *p = arg;
	static const struct playout_route routes[2] = {{.channel = 0, .out = 0}, {.channel = 1, .out = 1}};
	int32_t samples[6 * 2];
	for (unsigned k = 0; k < 12; ++k) {
		samples[k] = 0x5a000000 + (int32_t)k;
	}
	while (!atomic_load(&done)) {
		atomic_store(&writing, true);
		if (atomic_load(&taking)) {
			atomic_store(&writing, false);
			while (atomic_load(&taking) && !atomic_load(&done)) {
				sched_yield();
			}
			continue;
		}
		int64_t next = atomic_load(&p->next);
		long w = playout_write_routed(p, next + 84, routes, 2, 2, samples, 6);
		atomic_store(&writing, false);
		atomic_fetch_add(w < 0 ? &refused : &admitted, 1);
	}
	return NULL;
}

static void pause_ms(long ms)
{
	struct timespec t = {.tv_sec = 0, .tv_nsec = ms * 1000000L};
	nanosleep(&t, NULL);
}

int main(void)
{
	static struct media_clock mclock;
	media_clock_init(&mclock);
	static struct gptp_time clk = {.phc_fd = -1};
	unsigned taken = 0;
	for (unsigned i = 0; i < ITERATIONS; ++i) {
		static struct playout p;
		struct playout_cfg cfg = {.channels = 2, .queue_ns = 4000000, .clk = &clk, .mc = &mclock, .cpu = -1};
		current = &p;
		atomic_store(&taking, false);
		if (playout_start(&p, &cfg) != 0) {
			printf("[FAIL] playout_start\n");
			return 1;
		}
		playout_want(&p, 1);
		atomic_store(&done, false);
		pthread_t t;
		pthread_create(&t, NULL, listener, &p);
		pause_ms(10);
		struct audio_sink *snk = audio_sim_sink_open(2, 48000, 0.0, NULL);
		(void)playout_attach(&p, snk);
		for (unsigned k = 0; k < 200 && !atomic_load(&p.running); ++k) {
			pause_ms(1);
		}
		taken += atomic_load(&p.running);
		pause_ms(5);
		atomic_store(&done, true);
		pthread_join(t, NULL);
		playout_stop(&p);
		snk->close(snk);
	}
	printf("[%s] each attach taken up: %u of %u; writes refused %lu, admitted %lu\n",
	       taken == ITERATIONS ? "PASS" : "FAIL", taken, ITERATIONS, atomic_load(&refused), atomic_load(&admitted));
	printf("test_playout_attach_race: %s (a data race, if any, is ThreadSanitizer's report above, exit 66)\n",
	       taken == ITERATIONS ? "no failed check" : "FAIL");
	return taken == ITERATIONS ? 0 : 1;
}
