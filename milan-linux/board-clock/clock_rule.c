// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// clock_rule.c - see clock_rule.h.

#include "clock_rule.h"

int64_t clock_meant_ns(int64_t utc_s)
{
	return utc_s * CLOCK_NS_PER_S + CLOCK_NS_PER_S / 2;
}

enum clock_verdict clock_decide(int64_t now_ns, int64_t utc_s, int64_t image_s)
{
	if (utc_s < image_s || utc_s >= CLOCK_END_S) {
		return CLOCK_REFUSE;
	}
	// No step of a second or less: flexptpd could take one for the age of a message it is just reading. It drops
	// an age over a second (README.md, "What a step touches")
	int64_t off = clock_meant_ns(utc_s) - now_ns;
	return off > CLOCK_NS_PER_S || off < -CLOCK_NS_PER_S ? CLOCK_SET : CLOCK_KEEP;
}
