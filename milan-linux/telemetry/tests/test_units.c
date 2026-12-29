// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_units.c - the exporter's pure parts, without a socket or a fixture:
// the page writer (exact decimals, caps, label text), the identity token, the
// limiter's choices over time, the CPU budget's pauses, the request parser,
// and the CRF input's step error over several reports.

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "tm_body.h"
#include "tm_budget.h"
#include "tm_collect.h"
#include "tm_limit.h"
#include "tm_pace.h"
#include "tm_request.h"
#include "tm_server.h"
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

// The pacer: a full burst at first, then the rate; idle time earns no more
// than the burst; the time it names is the first at which the amount goes.
static void test_pace(void)
{
	struct tm_pace p;
	tm_pace_init(&p, 250000, S_NS(0.04));                   // 250000 B/s, 40 ms: 10000 B at once
	CHECK(tm_pace_allowed(&p, S_NS(100)) == 10000);
	tm_pace_spend(&p, S_NS(100), 10000);
	CHECK(tm_pace_allowed(&p, S_NS(100)) == 0);
	CHECK(tm_pace_allowed(&p, S_NS(100.004)) == 1000);      // 4 ms later: 1000 B
	CHECK(tm_pace_ready_ns(&p, S_NS(100), 4096) == S_NS(100) + tm_pace_ns(&p, 4096));
	CHECK(tm_pace_allowed(&p, tm_pace_ready_ns(&p, S_NS(100), 4096)) >= 4096);
	CHECK(tm_pace_allowed(&p, tm_pace_ready_ns(&p, S_NS(100), 4096) - 1) < 4096);
	CHECK(tm_pace_allowed(&p, S_NS(500)) == 10000);         // long idle: the burst, no more
	CHECK(tm_pace_ready_ns(&p, S_NS(500), 100) == S_NS(500));
	// over a whole second of sends as allowed, no more than rate + burst go
	tm_pace_init(&p, 250000, S_NS(0.04));
	uint64_t sent = 0;
	for (int64_t t = S_NS(10); t <= S_NS(11); t += S_NS(0.001)) {
		uint64_t n = tm_pace_allowed(&p, t);
		tm_pace_spend(&p, t, n);
		sent += n;
	}
	CHECK(sent <= 250000 + 10000 && sent >= 250000);
	// the process's CPU budget (tm_server.h): 2 % of a second, 50 ms at once
	tm_pace_init(&p, TM_CPU_NS_PER_S, TM_CPU_BURST_NS);
	CHECK(tm_pace_allowed(&p, S_NS(1)) == 50000000);
	tm_pace_spend(&p, S_NS(1), 60000000);                   // a 60 ms turn: over by 10 ms of CPU
	CHECK(tm_pace_allowed(&p, S_NS(1)) == 0);
	CHECK(tm_pace_ready_ns(&p, S_NS(1), 1) == S_NS(1.5) + 50);      // 10 ms at 2 %: 500 ms, and a unit
}

// A pause keeps the end it was given when it began; CPU spent during it
// moves nothing and is counted. On a clock of the test's own, from origin:
// 90 ms of CPU at once, 40 ms over the 50 ms burst, owes 2 s at 2 %, and
// 50 ms more for the 1 ms a pause earns back.
static void budget_from(int64_t origin)
{
	const int64_t ms = 1000000;
	struct tm_budget b;
	bool began;
	tm_budget_init(&b, TM_CPU_NS_PER_S, TM_CPU_BURST_NS, ms, 0);
	CHECK(tm_budget_resume(&b, origin) == 0);                       // none in progress
	CHECK(tm_budget_pause_until(&b, origin, 40 * ms, &began) == 0 && !began);      // in the burst
	CHECK(!tm_budget_paused(&b));
	int64_t end = tm_budget_pause_until(&b, origin, 90 * ms, &began);
	CHECK(end == origin + 2050 * ms && began);
	CHECK(tm_budget_paused(&b));
	// 2 ms more a second later: the first end kept, one pause
	CHECK(tm_budget_pause_until(&b, origin + S_NS(1), 92 * ms, &began) == end && !began);
	CHECK(tm_budget_pause_until(&b, end - 1, 92 * ms, &began) == end && !began);
	CHECK(tm_budget_pause_until(&b, end, 92 * ms, &began) == 0 && !began);        // over at its end
	CHECK(tm_budget_resume(&b, end) == 2050 * ms);
	CHECK(!tm_budget_paused(&b));
	// all 92 ms counted: the 2 ms are still owed, so the next look pauses again, 100 ms on
	CHECK(tm_budget_pause_until(&b, end, 92 * ms, &began) == end + 100 * ms && began);
}

static void test_budget(void)
{
	budget_from(S_NS(10));
	budget_from(0);                                                 // 0 is a time like any other
}

// A charge far past the burst, as the host test's -C can make: 18,447 ms of
// CPU owe 922.35 s at 2 %, less the 2.5 s burst, and 50 ms for the 1 ms a
// pause earns back. The pacer's sums saturate, never wrap to the past.
static void test_large_charges(void)
{
	const int64_t ms = 1000000;
	struct tm_budget b;
	bool began;
	tm_budget_init(&b, TM_CPU_NS_PER_S, TM_CPU_BURST_NS, ms, 0);
	CHECK(tm_budget_pause_until(&b, S_NS(10), 18447 * ms, &began) == S_NS(10) + 919900 * ms && began);
	struct tm_pace p;
	tm_pace_init(&p, TM_CPU_NS_PER_S, TM_CPU_BURST_NS);
	CHECK(tm_pace_ns(&p, UINT64_MAX) == INT64_MAX);
	tm_pace_spend(&p, S_NS(1), UINT64_MAX);
	CHECK(tm_pace_allowed(&p, S_NS(1)) == 0);
	CHECK(tm_pace_ready_ns(&p, S_NS(1), 1) == INT64_MAX - TM_CPU_BURST_NS);
	// at the limit: INT64_MAX / 10^9 whole seconds fit, and with them a rest
	// that stays under INT64_MAX; one more ns of rest is held at INT64_MAX
	const uint64_t whole = (uint64_t)(INT64_MAX / S_NS(1)) * TM_CPU_NS_PER_S;
	CHECK(tm_pace_ns(&p, whole) == INT64_MAX / S_NS(1) * S_NS(1));
	CHECK(tm_pace_ns(&p, whole + 17095516) == INT64_MAX - 7);      // 854,775,800 ns of rest
	CHECK(tm_pace_ns(&p, whole + TM_CPU_NS_PER_S - 1) == INT64_MAX);
	// near the clock's end the room is the burst, with no sum past INT64_MAX
	tm_pace_init(&p, TM_CPU_NS_PER_S, TM_CPU_BURST_NS);
	CHECK(tm_pace_allowed(&p, INT64_MAX - S_NS(1)) == (uint64_t)TM_CPU_BURST_NS * TM_CPU_NS_PER_S / S_NS(1));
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
	// the version, exactly
	CHECK(parse("GET /metrics HTTP/1.X\r\n\r\n", NULL) == TM_REQ_BAD);
	CHECK(parse("GET /metrics HTTP/1.\r\n\r\n", NULL) == TM_REQ_BAD);
	CHECK(parse("GET /metrics HTTP/1.10\r\n\r\n", NULL) == TM_REQ_BAD);
}

// The decision on the first request is made on its own header block: bytes
// after it, a second request carrying the token, cannot change it.
static void test_request_bounds(void)
{
	const char *t = "s3cr3t-T0k.en";
	const char *second = "GET /metrics HTTP/1.1\r\nAuthorization: Bearer s3cr3t-T0k.en\r\n\r\n";
	char two[256];
	snprintf(two, sizeof two, "GET /metrics HTTP/1.1\r\nHost: x\r\n\r\n%s", second);
	CHECK(parse(two, t) == TM_REQ_AUTH);
	snprintf(two, sizeof two, "GET /metrics HTTP/1.1\n\n%s", second);
	CHECK(parse(two, t) == TM_REQ_AUTH);
	// a header in the request line is not a header: a bad request line
	CHECK(parse("GET /metrics HTTP/1.1 Authorization: Bearer s3cr3t-T0k.en\r\n\r\n", t) == TM_REQ_BAD);
	// cut anywhere, the bytes so far give the same decision once whole, and
	// none before
	const char *whole = "GET /metrics HTTP/1.1\r\nAuthorization: Bearer s3cr3t-T0k.en\r\n\r\nGET / HTTP/1.1\r\n\r\n";
	size_t block = strlen(whole) - strlen("GET / HTTP/1.1\r\n\r\n");
	for (size_t cut = 1; cut <= strlen(whole); ++cut) {
		enum tm_request got = tm_request_parse(whole, cut, t);
		CHECK(got == (cut < block ? TM_REQ_INCOMPLETE : TM_REQ_METRICS));
	}
}

// Whether a page shows the CRF input's step error, from the report stamped
// at sample_ns with this many uncertain PDUs in all.
static bool step_shown(uint64_t sample_ns, uint64_t uncertain, int32_t step_ns)
{
	static struct tm_snap s;
	static char page[65536];
	s.up[TM_SRC_MEDIA] = true;
	s.media.crf.active = 1;
	s.media.crf.milan.sample_ns = sample_ns;
	s.media.crf.timestamp_uncertain = uncertain;
	s.media.crf.step_err_max_ns = step_ns;
	struct tm_body b;
	tm_body_init(&b, page, sizeof page, 1000);
	tm_collect_media(&b, &s);
	CHECK(!b.failed);
	page[b.len] = '\0';
	CHECK(strstr(page, "\nmilan_crf_margin_min_seconds ") != NULL);
	return strstr(page, "\nmilan_crf_step_error_max_seconds ") != NULL;
}

// A step error of 0 with uncertain PDUs in its interval measured nothing.
static void test_crf_step_error(void)
{
	CHECK(!step_shown(1, 45, 0));                   // uncertain PDUs before the first page
	CHECK(!step_shown(1, 45, 0));                   // the same report again: the same answer
	CHECK(step_shown(2, 45, 0));                    // none since: a real 0
	CHECK(step_shown(2, 45, 0));
	CHECK(!step_shown(3, 46, 0));
	CHECK(step_shown(4, 47, 7));                    // an error above 0 was measured
	CHECK(step_shown(5, 0, 0));                     // a new milan-mediad, no uncertain PDU yet
	CHECK(!step_shown(6, 50, 0));
	CHECK(!step_shown(7, 3, 0));                    // another one, its count already rising
	CHECK(step_shown(8, 3, 0));
}

int main(void)
{
	test_body();
	test_caps();
	test_crf_step_error();
	test_label_text();
	test_token();
	test_limiter();
	test_pace();
	test_budget();
	test_large_charges();
	test_request();
	test_request_bounds();
	if (failures != 0) {
		fprintf(stderr, "test-units: %d failures\n", failures);
		return 1;
	}
	puts("test-units: OK");
	return 0;
}
