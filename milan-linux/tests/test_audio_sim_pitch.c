// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_audio_sim_pitch.c - the simulated USB host (audio_src.h audio_sim_open) as milan-mediad's loops use it: one
// thread sets the pitch, another asks how many frames came.
//
//   - each time it is asked, the host has sent what its clock and pitch say: no more, and no less;
//   - the pitch that was set is the one it then sends at.
//
// Built twice: under ThreadSanitizer the two threads' memory is judged as well (exit 66).

#define _GNU_SOURCE
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "audio_src.h"
#include "gptp_time.h"

#define RATE 48000
#define PITCH_STEPS 2000                // one each millisecond
#define STEP_NS 1000000
#define NOMINAL 1000000
#define PACKET 6                        // frames in one microframe: what a count may differ by, twice, for the two readings
#define FAST_NS 500000000               // 120 frames more than at the nominal pitch

static int failures;
static struct audio_src *host;
static atomic_bool done;
static int64_t before_open, after_open;
static long wrong, most_ahead, most_behind, looks;      // of the asking thread, read once it ended

static void check(const char *what, int ok, const char *detail)
{
	printf("[%s] %s: %s\n", ok ? "PASS" : "FAIL", what, detail);
	failures += ok ? 0 : 1;
}

// The simulated host's own clock
static int64_t now_ns(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_TAI, &ts);
	return ts_ns(&ts);
}

static double nominal_in(int64_t ns)
{
	return (double)ns * RATE / 1e9;
}

static long larger(long a, long b)
{
	return a > b ? a : b;
}

// Nothing is taken, so avail is every frame the host has sent. The pitch differs from the nominal one by 1e-6: no frame here.
// The clock is read on each side of the look and of the start, so a busy PC widens what is allowed and fails nothing
static void *ask(void *arg)
{
	(void)arg;
	while (!atomic_load(&done)) {
		int64_t before = now_ns();
		long sent = host->avail(host);
		long ahead = sent - (long)nominal_in(now_ns() - before_open), behind = (long)nominal_in(before - after_open) - sent;
		looks++;
		wrong += ahead > 2 * PACKET || behind > 2 * PACKET ? 1 : 0;
		most_ahead = larger(most_ahead, ahead);
		most_behind = larger(most_behind, behind);
	}
	return NULL;
}

static void pitch_set_while_asked(void)
{
	pthread_t asking;
	if (pthread_create(&asking, NULL, ask, NULL) != 0) {
		fprintf(stderr, "no thread\n");
		exit(2);
	}
	const struct timespec step = {.tv_nsec = STEP_NS};
	for (int i = 0; i < PITCH_STEPS; ++i) {
		host->set_pitch(host, NOMINAL + (i & 1));
		nanosleep(&step, NULL);
	}
	atomic_store(&done, true);
	pthread_join(asking, NULL);
	char d[128];
	snprintf(d, sizeof d, "%ld of %ld times off its clock, at most %ld frames ahead and %ld behind", wrong, looks, most_ahead, most_behind);
	check("the pitch set while another thread asks: the count is right", looks > 0 && wrong == 0, d);
}

static double frames_in(int64_t ns)
{
	return nominal_in(ns) * (double)host->pitch_max / NOMINAL;
}

// The host at its fastest: more frames than the nominal rate gives, by the pitch. A clock reading on each side of both
// looks, so a busy PC widens what is allowed and fails nothing
static void pitch_is_followed(void)
{
	host->set_pitch(host, host->pitch_max);
	int64_t before_first = now_ns();
	long first = host->avail(host);
	int64_t after_first = now_ns();
	double due = nominal_in(before_first - after_open) - 2 * PACKET, due_most = nominal_in(after_first - before_open) + 2 * PACKET;
	const struct timespec span = {.tv_nsec = FAST_NS};
	nanosleep(&span, NULL);
	int64_t before_last = now_ns();
	long sent = host->avail(host) - first;
	double least = frames_in(before_last - after_first) - 2 * PACKET, most = frames_in(now_ns() - before_first) + 2 * PACKET;
	char d[128];
	snprintf(d, sizeof d, "%ld frames, %.0f to %.0f due", first, due, due_most);
	check("a new pitch leaves the frames before it as they were", first > due && first < due_most, d);
	snprintf(d, sizeof d, "%ld frames, %.0f to %.0f due at a pitch of %ld", sent, least, most, host->pitch_max);
	check("the pitch set is the one it sends at", sent > least && sent < most, d);
}

int main(void)
{
	before_open = now_ns();
	host = audio_sim_open(2, RATE, 0.0);
	after_open = now_ns();
	if (host == NULL) {
		fprintf(stderr, "no simulated host\n");
		return 2;
	}
	pitch_set_while_asked();
	pitch_is_followed();
	host->close(host);
	printf("test_audio_sim_pitch: %s\n", failures == 0 ? "PASS" : "FAIL");
	return failures == 0 ? 0 : 1;
}
