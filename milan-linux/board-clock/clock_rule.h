// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// clock_rule.h - whether the board takes the computer's date (README.md, "The rules").

#ifndef MILAN_CLOCK_RULE_H
#define MILAN_CLOCK_RULE_H

#include <stdint.h>

#define CLOCK_NS_PER_S 1000000000LL
#define CLOCK_END_S 4102444800LL       // 2100-01-01: from here on a date is taken for a mistake

enum clock_verdict {
	CLOCK_KEEP,                     // the board's date is right already
	CLOCK_SET,                      // off by more than a second
	CLOCK_REFUSE,                   // before the image was made, or past CLOCK_END_S: the computer's clock is wrong
	CLOCK_FAILED                    // the kernel did not set it
};

// The time a computer means that sends whole seconds: it cut the fraction off, so the middle of that second.
int64_t clock_meant_ns(int64_t utc_s);

// now_ns: the board's date; image_s: the date of the image.
enum clock_verdict clock_decide(int64_t now_ns, int64_t utc_s, int64_t image_s);

#endif // MILAN_CLOCK_RULE_H
