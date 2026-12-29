// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_limit.c - see tm_limit.h.

#include "tm_limit.h"

void tm_limit_init(struct tm_limiter *l, unsigned factor)
{
	l->factor = factor;
	l->have_page = false;
	l->page_ns = 0;
	l->next_build_ns = 0;
}

enum tm_choice tm_limit_choose(const struct tm_limiter *l, int64_t now_ns)
{
	if (l->have_page && now_ns - l->page_ns < TM_PAGE_FRESH_NS) {
		return TM_SERVE_LAST;
	}
	return now_ns >= l->next_build_ns ? TM_BUILD : TM_REFUSE;
}

void tm_limit_built(struct tm_limiter *l, int64_t start_ns, int64_t end_ns, int64_t cpu_ns, bool ok)
{
	if (ok) {
		l->have_page = true;
		l->page_ns = start_ns;
	}
	// a failed build waits too: a page that keeps failing must not cost more
	int64_t once_a_second = start_ns + TM_PAGE_FRESH_NS;
	int64_t cost_wait = end_ns + (int64_t)l->factor * (cpu_ns > 0 ? cpu_ns : 0);
	l->next_build_ns = once_a_second > cost_wait ? once_a_second : cost_wait;
}
