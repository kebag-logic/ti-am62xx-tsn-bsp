// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_prof_log.c - milan-mediad -Z's 10 s lines of each loop's record (rtc_poll.c prof_log, loop_prof.h), as the
// main thread says them: the counts' moves since the line before, not their totals; with the loop's stats
// (AVB_LOOP_STATS=1, prof_stats) and the prefetch on, a second line with the lines its prefetches left out since the
// line before; without either, none. Each loop's from its own reading.

#define _GNU_SOURCE
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "../src/rtc_poll.c"

static int failures;

#define CHECK(cond, ...) \
	do { \
		if (!(cond)) { \
			failures++; \
			printf("%s:%d: ", __FILE__, __LINE__); \
			printf(__VA_ARGS__); \
			printf("\n"); \
		} \
	} while (0)

static char said[4][PROF_SAY + 32];
static unsigned n_said;

static void log_line(int level, const char *fmt, ...)
{
	(void)level;
	va_list ap;
	va_start(ap, fmt);
	if (n_said < 4u) {
		vsnprintf(said[n_said], sizeof said[0], fmt, ap);
	}
	n_said++;
	va_end(ap);
}

// the loop's counts moved to these totals, then its 10 s lines said
static void tick(unsigned i, uint64_t passes, uint64_t done, uint64_t cut)
{
	struct loop_prof *p = &S.cfg.loops[i]->prof;
	atomic_store(&p->passes, passes);
	atomic_store(&p->pf_done, done);
	struct prof_stats *st = prof_stats_of(p);
	if (st != NULL) {
		atomic_store(&st->pf_cut, cut);
	}
	n_said = 0;
	prof_log(i);
}

static void loop_ready(struct loop *l, const char *name)
{
	l->name = name;
	l->prof.slow_us = 60;
	l->prof.pf_on = true;
	atomic_store(&l->prof.ready, true);
}

int main(void)
{
	static struct loop talker, listener;
	loop_ready(&talker, "talker");
	loop_ready(&listener, "listener");
	S.cfg.loops[0] = &talker;
	S.cfg.loops[1] = &listener;
	S.cfg.log = log_line;
	(void)prof_stats_attach(&talker.prof);
	(void)prof_stats_attach(&listener.prof);

	// the first 10 s: 5 lines left out in 2 prefetches
	tick(1, 8000, 7000, (UINT64_C(5) << 32) + 2u);
	CHECK(n_said == 2u && strstr(said[0], "rtc-poll: listener prof: 8000 passes") != NULL &&
	      strstr(said[0], "; prefetch 7000 skip 0") != NULL, "%u lines, the first: %s", n_said, said[0]);
	CHECK(n_said == 2u && strcmp(said[1], "rtc-poll: listener prof: prefetch cut 5 lines in 2 prefetches") == 0,
	      "the second: %s", said[1]);
	// the next: what moved since, 3 lines in 1 more
	tick(1, 8100, 7080, (UINT64_C(8) << 32) + 3u);
	CHECK(n_said == 2u && strstr(said[0], "listener prof: 100 passes") != NULL &&
	      strstr(said[0], "; prefetch 80 skip 0") != NULL, "%u lines, the first: %s", n_said, said[0]);
	CHECK(n_said == 2u && strcmp(said[1], "rtc-poll: listener prof: prefetch cut 3 lines in 1 prefetches") == 0,
	      "the second: %s", said[1]);
	// none since: said as none
	tick(1, 8200, 7160, (UINT64_C(8) << 32) + 3u);
	CHECK(n_said == 2u && strcmp(said[1], "rtc-poll: listener prof: prefetch cut 0 lines in 0 prefetches") == 0,
	      "%u lines, the second: %s", n_said, said[1]);
	// the talker's from its own reading
	tick(0, 8000, 8000, (UINT64_C(4) << 32) + 4u);
	CHECK(n_said == 2u && strcmp(said[1], "rtc-poll: talker prof: prefetch cut 4 lines in 4 prefetches") == 0,
	      "%u lines, the talker's second: %s", n_said, said[1]);
	// the prefetch off: no second line
	listener.prof.pf_on = false;
	tick(1, 8300, 7160, (UINT64_C(9) << 32) + 4u);
	CHECK(n_said == 1u && strstr(said[0], "listener prof: 100 passes") != NULL, "prefetch off: %u lines, %s", n_said,
	      said[0]);
	// no stats: no second line
	listener.prof.pf_on = true;
	prof_stats_detach(&listener.prof);
	tick(1, 8400, 7240, 0);
	CHECK(n_said == 1u, "no stats: %u lines", n_said);
	prof_stats_detach(&talker.prof);

	if (failures != 0) {
		printf("test_prof_log: %d FAILED\n", failures);
		return 1;
	}
	printf("test_prof_log: OK\n");
	return 0;
}
