// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_limit.h - when a request gets a fresh page, the last one, or a refusal
// (design 3.1).
//
// A page is built at most once a second; a request within a second of the
// last page gets that page, whose age the page itself states. After a build
// that cost c seconds of CPU the next one waits 50 x c, so the exporter's own
// work stays under 2 % of CPU 0 however often it is asked. A request in that
// wait, once the last page is over a second old, is refused with 429.
//
// The decision is a pure function of the times it is given, so the host test
// drives it with any clock it likes.

#ifndef MILAN_TM_LIMIT_H
#define MILAN_TM_LIMIT_H

#include <stdbool.h>
#include <stdint.h>

#define TM_PAGE_FRESH_NS 1000000000LL   // a page this young is served again
#define TM_COST_FACTOR 50u              // wait 50 x the build's CPU time: at most 1/51 of a CPU

enum tm_choice {
	TM_SERVE_LAST,                  // the last page is under a second old
	TM_BUILD,                       // build a new page, then serve it
	TM_REFUSE,                      // 429: inside the limiter's wait
};

struct tm_limiter {
	unsigned factor;                // TM_COST_FACTOR; a host test may raise it
	bool have_page;
	int64_t page_ns;                // CLOCK_MONOTONIC when the page was built
	int64_t next_build_ns;          // no build before this time
};

void tm_limit_init(struct tm_limiter *l, unsigned factor);
enum tm_choice tm_limit_choose(const struct tm_limiter *l, int64_t now_ns);
// A build ran from start_ns to end_ns of wall time and cost cpu_ns of CPU;
// ok tells whether it produced a page.
void tm_limit_built(struct tm_limiter *l, int64_t start_ns, int64_t end_ns, int64_t cpu_ns, bool ok);

#endif // MILAN_TM_LIMIT_H
