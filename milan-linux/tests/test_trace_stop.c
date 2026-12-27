// SPDX-License-Identifier: Apache-2.0
// A stop does not wait for the receive trace: none is printed at it, and one that was asked for ends. stderr is a pipe with
// a slow reader, so that full rings take many seconds to print, as on a busy board.
#define _GNU_SOURCE
#include "media.h"
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define STOP_MOST_S 1.0         // milan-bridge.sh waits 3 s for the whole daemon
#define READ_OCTETS 4096u
#define READ_EVERY_US 1000u     // 4 MB a second at most: full rings are more than 10 MB

static atomic_ulong octets;
static atomic_bool any_trace;     // the thread may log a line of its own

static void *slow_reader(void *arg)
{
	static char b[READ_OCTETS];
	for (ssize_t n; (n = read(*(int *)arg, b, sizeof b)) > 0;) {
		atomic_fetch_add(&octets, (unsigned long)n);
		if (memmem(b, (size_t)n, "RX_", 3) != NULL) {
			atomic_store(&any_trace, true);
		}
		usleep(READ_EVERY_US);
	}
	return NULL;
}

static double now_s(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return (double)t.tv_sec + (double)t.tv_nsec / 1e9;
}

static void fill_rings(void)
{
	for (unsigned p = 0; p < MILAN_MEDIA_DIAG_PATHS; ++p) {
		for (uint64_t i = 0; i < MEDIA_TRACE_SLOTS; ++i) {
			struct media_trace_record r;
			for (unsigned j = 0; j < MEDIA_TRACE_WORDS; ++j) {
				r.word[j] = i * 1000003u + j;
			}
			media_trace_note(p, &r);
		}
	}
}

static double stop_takes(void)
{
	double from = now_s();
	media_trace_stop();
	return now_s() - from;
}

static bool expect(bool good, const char *what)
{
	printf("%s %s\n", good ? "ok  " : "FAIL", what);
	return good;
}

int main(int argc, char **argv)
{
	const bool asked = argc > 1;    // any argument: the trace is asked for, and still printing at the stop
	(void)argv;
	int fd[2];
	pthread_t reader;
	if (pipe(fd) != 0 || dup2(fd[1], STDERR_FILENO) < 0 || pthread_create(&reader, NULL, slow_reader, &fd[0]) != 0) {
		return 2;
	}
	fill_rings();
	if (media_trace_start(NULL) != 0) {
		return 2;
	}
	bool good = true;
	if (asked) {
		media_trace_request();
		for (unsigned i = 0; i < 5000u && atomic_load(&octets) < 10u * READ_OCTETS; ++i) {
			usleep(1000);
		}
		good = expect(atomic_load(&octets) >= 10u * READ_OCTETS, "a trace that is asked for is printed");
	}
	double took = stop_takes();
	printf("the stop took %.3f s, %lu octets were read\n", took, atomic_load(&octets));
	good = expect(took < STOP_MOST_S, asked ? "the stop ends the print" : "the stop is not held up by full rings") && good;
	if (!asked) {
		good = expect(!atomic_load(&any_trace), "no trace is printed at the stop") && good;
	}
	return good ? EXIT_SUCCESS : EXIT_FAILURE;
}
