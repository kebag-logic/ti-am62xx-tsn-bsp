// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// fifo-burst: a SCHED_FIFO busy spin on one CPU, BURST_MS once a second.
// On the bridge's CPU 1 at FIFO 65 it holds off everything below 65 there
// for that long. The USB controller's interrupt threads (FIFO 68 and 67 on
// this BSP) and the playout (69) still run.
//
//   fifo-burst BURST_MS SECONDS [CPU=1] [PRIO=65]
//
// Prints a line a minute (bursts done, the longest actually spun) and one at
// the end. SIGTERM and SIGINT end it at the next burst. It refuses a burst
// over 5 ms and a priority outside 1 to 68.
#define _GNU_SOURCE
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static volatile sig_atomic_t stop;

static void on_signal(int s)
{
	(void)s;
	stop = 1;
}

static double now(void)
{
	struct timespec t;

	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec + t.tv_nsec * 1e-9;
}

int main(int argc, char **argv)
{
	if (argc < 3) {
		fprintf(stderr, "usage: fifo-burst BURST_MS SECONDS [CPU=1] [PRIO=65]\n");
		return 2;
	}
	double burst = atof(argv[1]) / 1e3, secs = atof(argv[2]);
	int cpu = argc > 3 ? atoi(argv[3]) : 1, prio = argc > 4 ? atoi(argv[4]) : 65;

	if (burst <= 0 || burst > 0.005 || secs <= 0 || prio < 1 || prio > 68) {
		fprintf(stderr, "refused: a burst in (0, 5] ms, a priority in 1 to 68\n");
		return 2;
	}
	signal(SIGTERM, on_signal);
	signal(SIGINT, on_signal);

	cpu_set_t set;
	struct sched_param sp = { .sched_priority = prio };

	CPU_ZERO(&set);
	CPU_SET(cpu, &set);
	if (sched_setaffinity(0, sizeof(set), &set)) {
		perror("sched_setaffinity");
		return 1;
	}
	if (sched_setscheduler(0, SCHED_FIFO, &sp)) {
		perror("sched_setscheduler");
		return 1;
	}
	printf("fifo-burst: %.3f ms every 1 s for %.0f s on CPU %d SCHED_FIFO %d\n", burst * 1e3, secs, cpu, prio);
	fflush(stdout);

	double t0 = now(), next = t0 + 1.0, longest = 0, minute = t0 + 60;
	long n = 0;

	while (!stop && now() - t0 < secs) {
		struct timespec at = { (time_t)next, (long)((next - (time_t)next) * 1e9) };

		clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &at, NULL);
		if (stop)
			break;
		double a = now(), b;

		/* the spin: nothing below this priority runs on the CPU meanwhile */
		while ((b = now()) - a < burst)
			;
		if (b - a > longest)
			longest = b - a;
		n++;
		next += 1.0;
		if (b >= minute) {
			printf("fifo-burst: %ld bursts, longest %.3f ms\n", n, longest * 1e3);
			fflush(stdout);
			minute += 60;
		}
	}
	printf("fifo-burst: end, %ld bursts, longest %.3f ms, %.0f s\n", n, longest * 1e3, now() - t0);
	return 0;
}
