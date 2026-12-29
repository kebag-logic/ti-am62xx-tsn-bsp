// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_rules.c - what the service takes for a request, and when it sets the date.

#include <stdio.h>
#include <string.h>

#include "clock_request.h"
#include "clock_rule.h"

static unsigned failed;

static void check(int ok, const char *what)
{
	printf("%s %s\n", ok ? "PASS" : "FAIL", what);
	failed += !ok;
}

static enum clock_request parse(const char *text, const char *token, int64_t *utc_s)
{
	*utc_s = -1;
	return clock_request_parse(text, strlen(text), token, utc_s);
}

static void test_request(void)
{
	int64_t t;
	check(parse("PUT /clock/1766829420 HTTP/1.1\r\nHost: b\r\n\r\n", NULL, &t) == CLOCK_REQ_TIME && t == 1766829420,
	      "a time of ten digits");
	check(parse("PUT /clock/1766829420 HTTP/1.1\r\nHost: b\r\n", NULL, &t) == CLOCK_REQ_INCOMPLETE,
	      "not before the blank line");

	static const char *const bad[] = {
		"GET /clock/1766829420 HTTP/1.1\r\n\r\n", "POST /clock/1766829420 HTTP/1.1\r\n\r\n",
		"OPTIONS /clock/1766829420 HTTP/1.1\r\n\r\n", "PUT /clock/ HTTP/1.1\r\n\r\n",
		"PUT /clock/176682942 HTTP/1.1\r\n\r\n", "PUT /clock/17668294200 HTTP/1.1\r\n\r\n",
		"PUT /clock/-766829420 HTTP/1.1\r\n\r\n", "PUT /clock/17668294x0 HTTP/1.1\r\n\r\n",
		"PUT /clock/1766829420/ HTTP/1.1\r\n\r\n", "PUT /clock/1766829420?a HTTP/1.1\r\n\r\n",
		"PUT /other/1766829420 HTTP/1.1\r\n\r\n", "GET /metrics HTTP/1.1\r\n\r\n",
		"PUT /clock/1766829420\r\n\r\n", "\r\n\r\n",
	};
	for (unsigned i = 0; i < sizeof bad / sizeof bad[0]; ++i) {
		char what[96];
		snprintf(what, sizeof what, "refused: %.*s", (int)strcspn(bad[i], "\r"), bad[i]);
		check(parse(bad[i], NULL, &t) == CLOCK_REQ_BAD && t == -1, what);
	}

	check(parse("PUT /clock/1766829420 HTTP/1.1\r\n\r\n", "abc", &t) == CLOCK_REQ_AUTH && t == -1, "a token wanted, none sent");
	check(parse("PUT /clock/1766829420 HTTP/1.1\r\nAuthorization: Bearer abd\r\n\r\n", "abc", &t) == CLOCK_REQ_AUTH,
	      "a wrong token");
	check(parse("PUT /clock/1766829420 HTTP/1.1\r\nAuthorization: Bearer abc\r\n\r\n", "abc", &t) == CLOCK_REQ_TIME,
	      "the right token");
}

static void test_rule(void)
{
	const int64_t image = 1766000000, now_s = 1766829420, now = now_s * CLOCK_NS_PER_S;
	check(clock_decide(200 * CLOCK_NS_PER_S, now_s, image) == CLOCK_SET, "the first contact after a start in 1970");
	check(clock_decide(now, now_s, image) == CLOCK_KEEP, "the same second: no step");
	check(clock_decide(now - CLOCK_NS_PER_S / 2, now_s, image) == CLOCK_KEEP, "exactly 1 s behind: no step");
	check(clock_decide(now - CLOCK_NS_PER_S / 2 - 1, now_s, image) == CLOCK_SET, "a hair over 1 s behind: a step");
	check(clock_decide(now + CLOCK_NS_PER_S * 3 / 2, now_s, image) == CLOCK_KEEP, "exactly 1 s ahead: no step");
	check(clock_decide(now + CLOCK_NS_PER_S * 3 / 2 + 1, now_s, image) == CLOCK_SET, "a hair over 1 s ahead: a step back");
	check(clock_decide(200 * CLOCK_NS_PER_S, image, image) == CLOCK_SET, "the image's own date is taken");
	check(clock_decide(200 * CLOCK_NS_PER_S, image - 1, image) == CLOCK_REFUSE, "a second before the image: refused");
	check(clock_decide(now, image - 1, image) == CLOCK_REFUSE, "refused with the date right, too");
	check(clock_decide(now, CLOCK_END_S - 1, image) == CLOCK_SET, "the last second of 2099 is taken");
	check(clock_decide(now, CLOCK_END_S, image) == CLOCK_REFUSE, "2100 is refused");
	check(clock_decide(now, 9999999999, image) == CLOCK_REFUSE, "the largest request is refused, without an overflow");
}

int main(void)
{
	test_request();
	test_rule();
	printf("test_rules: %u failed\n", failed);
	return failed != 0;
}
