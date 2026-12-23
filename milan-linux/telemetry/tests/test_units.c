// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_units.c - the exporter's pure parts, without a socket or a fixture:
// the page writer (exact decimals, caps, label text), the identity token, the
// limiter's choices over time and the request parser.

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "tm_body.h"
#include "tm_limit.h"
#include "tm_request.h"
#include "tm_token.h"

static int failures;

#define CHECK(cond)                                                                \
	do {                                                                       \
		if (!(cond)) {                                                     \
			fprintf(stderr, "%s:%d: FAIL %s\n", __FILE__, __LINE__, #cond); \
			++failures;                                                \
		}                                                                  \
	} while (0)

static char buf[4096];

static const char *page_of(void (*fill)(struct tm_body *), size_t cap, unsigned lines, bool *failed)
{
	struct tm_body b;
	tm_body_init(&b, buf, cap, lines);
	fill(&b);
	*failed = b.failed;
	return b.failed ? "" : (buf[b.len] = '\0', buf);
}

static void fill_basic(struct tm_body *b)
{
	tm_family(b, "empty_family", "gauge");          // no sample: no TYPE line
	tm_family(b, "x_total", "counter");
	tm_u64(b, 7, "index=\"%u\"", 3u);
	tm_u64(b, 8, NULL);
	tm_family(b, "y_seconds", "gauge");
	tm_fixed(b, 12000000001LL, 9, NULL);
	tm_fixed(b, -12, 9, "k=\"neg\"");
	tm_fixed(b, 0, 9, "k=\"zero\"");
	tm_fixed(b, 1000020, 6, "k=\"ratio\"");
	tm_fixed(b, INT64_MIN, 9, "k=\"min\"");
	tm_family(b, "z", "gauge");
	tm_f64(b, 3.5, NULL);
	tm_f64(b, 1.0000001, "k=\"r\"");
	tm_i64(b, -77, "k=\"i\"");
}

static void test_body(void)
{
	bool failed;
	const char *p = page_of(fill_basic, sizeof buf, 100, &failed);
	CHECK(!failed);
	CHECK(strstr(p, "empty_family") == NULL);
	CHECK(strncmp(p, "# TYPE x_total counter\nx_total{index=\"3\"} 7\nx_total 8\n", 50) == 0);
	CHECK(strstr(p, "\ny_seconds 12.000000001\n") != NULL);
	CHECK(strstr(p, "y_seconds{k=\"neg\"} -0.000000012\n") != NULL);
	CHECK(strstr(p, "y_seconds{k=\"zero\"} 0\n") != NULL);
	CHECK(strstr(p, "y_seconds{k=\"ratio\"} 1.00002\n") != NULL);
	CHECK(strstr(p, "y_seconds{k=\"min\"} -9223372036.854775808\n") != NULL);
	CHECK(strstr(p, "\nz 3.5\n") != NULL);
	CHECK(strstr(p, "z{k=\"r\"} 1.0000001\n") != NULL);
	CHECK(strstr(p, "z{k=\"i\"} -77\n") != NULL);
	CHECK(strstr(p, "# TYPE y_seconds gauge\n") != NULL);
}

static void fill_ratio(struct tm_body *b)
{
	tm_family(b, "r", "gauge");
	tm_fixed(b, 1000020, 6, NULL);
}

static void fill_many(struct tm_body *b)
{
	tm_family(b, "m", "gauge");
	for (unsigned k = 0; k < 50; ++k) {
		tm_u64(b, k, "k=\"%u\"", k);
	}
}

// A cap is a failed page, never a cut one.
static void test_caps(void)
{
	bool failed;
	CHECK(strcmp(page_of(fill_ratio, sizeof buf, 10, &failed), "# TYPE r gauge\nr 1.00002\n") == 0);
	page_of(fill_many, sizeof buf, 50, &failed);    // 51 lines with the TYPE line
	CHECK(failed);
	page_of(fill_many, sizeof buf, 51, &failed);
	CHECK(!failed);
	page_of(fill_many, 200, 1000, &failed);         // bytes run out first
	CHECK(failed);
}

static void test_label_text(void)
{
	char out[16];
	tm_label_text(out, sizeof out, "bad name\"\\\n");
	CHECK(strcmp(out, "bad_name___") == 0);
	tm_label_text(out, sizeof out, "main0_thermal.x-1:2");
	CHECK(strcmp(out, "main0_thermal.x") == 0);     // cut to the buffer
	tm_label_text(out, 4, "abcdef");
	CHECK(strcmp(out, "abc") == 0);
}

static void test_token(void)
{
	CHECK(tm_crc16((const uint8_t *)"123456789", 9) == 0x29B1u);      // the CCITT-FALSE check value
	char text[TM_IDENTITY_TEXT];
	tm_identity_text(text, 0x0200000000000002ULL, true);
	CHECK(strcmp(text, "0200000000000002") == 0);
	tm_identity_text(text, 0x0200000000000002ULL, false);
	CHECK(strlen(text) == 4 && strspn(text, "0123456789abcdef") == 4);
	char other[TM_IDENTITY_TEXT];
	tm_identity_text(other, 0x0200000000000001ULL, false);
	CHECK(strcmp(text, other) != 0);
}

#define S_NS(s) ((int64_t)((s) * 1e9))

static void test_limiter(void)
{
	struct tm_limiter l;
	tm_limit_init(&l, TM_COST_FACTOR);
	CHECK(tm_limit_choose(&l, S_NS(10)) == TM_BUILD);       // no page yet
	// a build of 10 ms of CPU: its 0.5 s of wait is inside the 1 s rule
	tm_limit_built(&l, S_NS(10), S_NS(10.03), S_NS(0.01), true);
	CHECK(tm_limit_choose(&l, S_NS(10.5)) == TM_SERVE_LAST);
	CHECK(tm_limit_choose(&l, S_NS(11.01)) == TM_BUILD);
	// a build of 40 ms: 50 x 40 ms = 2 s of wait after its end
	tm_limit_built(&l, S_NS(11.01), S_NS(11.06), S_NS(0.04), true);
	CHECK(tm_limit_choose(&l, S_NS(11.9)) == TM_SERVE_LAST);
	CHECK(tm_limit_choose(&l, S_NS(12.5)) == TM_REFUSE);    // page over 1 s old, in the wait
	CHECK(tm_limit_choose(&l, S_NS(13.06)) == TM_BUILD);
	// a failed build keeps the old page and waits too
	tm_limit_built(&l, S_NS(13.06), S_NS(13.07), S_NS(0.001), false);
	CHECK(l.page_ns == S_NS(11.01));
	CHECK(tm_limit_choose(&l, S_NS(13.5)) == TM_REFUSE);
	CHECK(tm_limit_choose(&l, S_NS(14.06)) == TM_BUILD);
}

static enum tm_request parse(const char *text, const char *token)
{
	return tm_request_parse(text, strlen(text), token);
}

static void test_request(void)
{
	CHECK(parse("GET /metrics HTTP/1.1\r\nHost: x\r\n", NULL) == TM_REQ_INCOMPLETE);
	CHECK(parse("GET /metrics HTTP/1.1\r\nHost: x\r\n\r\n", NULL) == TM_REQ_METRICS);
	CHECK(parse("GET /metrics HTTP/1.0\n\n", NULL) == TM_REQ_METRICS);
	CHECK(parse("POST /metrics HTTP/1.1\r\n\r\n", NULL) == TM_REQ_METHOD);
	CHECK(parse("HEAD /metrics HTTP/1.1\r\n\r\n", NULL) == TM_REQ_METHOD);
	CHECK(parse("GET / HTTP/1.1\r\n\r\n", NULL) == TM_REQ_NOT_FOUND);
	CHECK(parse("GET /metrics?x=1 HTTP/1.1\r\n\r\n", NULL) == TM_REQ_NOT_FOUND);
	CHECK(parse("GET /metrics\r\n\r\n", NULL) == TM_REQ_BAD);
	CHECK(parse("GET /metrics HTTP/2.0\r\n\r\n", NULL) == TM_REQ_BAD);
	CHECK(parse("\r\n\r\n", NULL) == TM_REQ_BAD);
	const char *t = "s3cr3t-T0k.en";
	CHECK(parse("GET /metrics HTTP/1.1\r\n\r\n", t) == TM_REQ_AUTH);
	CHECK(parse("GET /metrics HTTP/1.1\r\nAuthorization: Bearer s3cr3t-T0k.en\r\n\r\n", t) == TM_REQ_METRICS);
	CHECK(parse("GET /metrics HTTP/1.1\r\nauthorization:   bearer s3cr3t-T0k.en  \r\n\r\n", t) == TM_REQ_METRICS);
	CHECK(parse("GET /metrics HTTP/1.1\r\nAuthorization: Bearer s3cr3t-T0k.e\r\n\r\n", t) == TM_REQ_AUTH);
	CHECK(parse("GET /metrics HTTP/1.1\r\nAuthorization: Bearer s3cr3t-T0k.enX\r\n\r\n", t) == TM_REQ_AUTH);
	CHECK(parse("GET /metrics HTTP/1.1\r\nAuthorization: Basic s3cr3t-T0k.en\r\n\r\n", t) == TM_REQ_AUTH);
	// the token is checked first: an unauthorised client learns no path
	CHECK(parse("GET /other HTTP/1.1\r\n\r\n", t) == TM_REQ_AUTH);
}

int main(void)
{
	test_body();
	test_caps();
	test_label_text();
	test_token();
	test_limiter();
	test_request();
	if (failures != 0) {
		fprintf(stderr, "test-units: %d failures\n", failures);
		return 1;
	}
	puts("test-units: OK");
	return 0;
}
