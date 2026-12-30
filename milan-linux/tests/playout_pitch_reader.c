// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// The playout's pitch over a window, for playout-pitch.py, 20 times a second.
//
// One process for the whole window: on a machine with much other work the start of a program can take a second, even on
// processors that are free. Started for each reading, milan-dp left gaps in the measurement that way. It waits in the
// kernel as it maps its shared libraries, probably for a lock on them that another program holds.
//
// usage: playout-pitch-reader <media block> <seconds>
// prints "window <start> <end>", then a line "<time> <pitch>" for each reading, or "<time> busy" where the block was
// being written; times in seconds of CLOCK_MONOTONIC. Exits 1 where there is no such block.

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "media.h"

#define PERIOD_S 0.05

static double now_s(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return (double)t.tv_sec + (double)t.tv_nsec * 1e-9;
}

static void sleep_s(double s)
{
	nanosleep(&(struct timespec){.tv_nsec = (long)(s * 1e9)}, NULL);
}

static void print_reading(const struct milan_media *block)
{
	struct milan_media m;
	bool whole = milan_media_snapshot(block, &m);
	printf("%.6f ", now_s());
	if (whole) {
		printf("%u\n", m.playout.pitch);
	} else {
		puts("busy");
	}
}

int main(int argc, char **argv)
{
	if (argc != 3) {
		fprintf(stderr, "usage: playout-pitch-reader <media block> <seconds>\n");
		return 2;
	}
	const struct milan_media *block = milan_media_open(argv[1]);
	if (block == NULL) {
		fprintf(stderr, "playout-pitch-reader: no media block %s\n", argv[1]);
		return 1;
	}
	setvbuf(stdout, NULL, _IOLBF, 0);       // whoever reads on sees when the window has begun
	double start = now_s(), end = start + atof(argv[2]);
	printf("window %.6f %.6f\n", start, end);
	for (double left = end - start; left > 0; left = end - now_s()) {
		print_reading(block);
		sleep_s(left < PERIOD_S ? left : PERIOD_S);
	}
	print_reading(block);
	return 0;
}
