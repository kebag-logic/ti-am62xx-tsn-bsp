// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// The AECP core's 32-bit millisecond clock against waits that ended long ago
// (patches/milan-fpga/0029; #282). A counters notification keeps a second to the
// last one of its descriptor (Milan v1.2 5.4.5.2, Table 5.22), and a round of
// retries a few ms to the last round. Neither may hold anything back because the
// last one was weeks ago. The firmware's own core, on a clock the test sets.
#include <stdio.h>
#include <string.h>

#include "aecp.h"

enum { ENTITY = 0u, CLOCK_DOMAIN = 36u, REGISTER_UNSOL = 0x24u, GET_COUNTERS = 0x29u, COUNTERS = 8u };
enum { PACE_MS = 4u };           // between two rounds, of the order of aecp_mbx.h's
#define DAY 86400000u
static const uint64_t ENTITY_ID = 0x020000fffe000001u, MAC = 0x020000000001u;

static struct aecp a;
static uint32_t clock_ms, last_cookie;
static bool timer_armed;        // the wake the core last asked for
static uint32_t timer_at;
static unsigned notices;
static bool rounds;             // the passes try what waits, as the daemon's loop does
static bool retry_hold;         // a notice waits for a round, as aecp_mbx sets it; else the poll sends it
static int failures;

static void put(uint8_t *at, uint64_t value, unsigned octets)
{
	for (unsigned k = 0; k < octets; ++k) {
		at[k] = (uint8_t)(value >> (8u * (octets - 1u - k)));
	}
}

// ---- the core's ports: every frame leaves, every counter reads zero -------------

static bool send(void *ctx, unsigned interface, const uint8_t *frame, size_t bytes, uint32_t cookie)
{
	(void)ctx;
	(void)interface;
	(void)bytes;
	notices += (frame[36] & 0x80u) != 0u && frame[37] == GET_COUNTERS;
	last_cookie = cookie;
	return true;
}
static uint32_t now_ms(void *ctx) { (void)ctx; return clock_ms; }
static uint32_t random_word(void *ctx) { (void)ctx; return 0; }
static void timer(void *ctx, bool armed, uint32_t deadline) { (void)ctx; timer_armed = armed; timer_at = deadline; }
static bool applied(void *ctx) { (void)ctx; return true; }
static bool counters(void *ctx, unsigned interface, uint16_t type, uint16_t index, struct aecp_counters *c)
{
	(void)ctx;
	(void)interface;
	(void)type;
	(void)index;
	memset(c, 0, sizeof *c);
	return true;
}

static const struct aecp_ports PORTS = {.send = send, .now_ms = now_ms, .random = random_word, .timer = timer,
					.applied = applied, .counters = counters};

// ---- the entity, its controller and its counters ---------------------------------

// The daemon's passes at this moment, the last frame's completion among them.
// `left_late_ms`: that frame left so much after the time the core last read.
static void passes(uint32_t left_late_ms)
{
	for (unsigned k = 0; k < 4u; ++k) {
		(void)aecp_poll(&a);
		if (rounds && aecp_retry_aged(&a, PACE_MS)) {
			(void)aecp_retry(&a, 1, 1000);
		}
		aecp_tx_complete(&a, last_cookie, clock_ms + left_late_ms);
	}
}

// A controller registers, or registers again: its own monitoring starts anew
static void register_controller(void)
{
	uint8_t f[60] = {0};
	put(f, MAC, 6);
	put(f + 6, 0x020000000081u, 6);
	put(f + 12, 0x22f0u, 2);
	f[14] = 0xfb;
	put(f + 16, 16u, 2);            // control_data_length: to the end of the 4 reserved octets
	put(f + 18, ENTITY_ID, 8);
	put(f + 26, 0x1020304050607080u, 8);
	put(f + 36, REGISTER_UNSOL, 2);
	aecp_rx(&a, 0, f, 42);
	passes(0);
}

// The clock domain's counters change at `at`: how many notifications go then
static unsigned change(uint32_t at, uint32_t left_late_ms)
{
	clock_ms = at;
	register_controller();
	notices = 0;
	aecp_changed(&a, CLOCK_DOMAIN, 0, COUNTERS);
	passes(left_late_ms);
	return notices;
}

// The core as in a daemon that has run for a while: every time it keeps is a day old at `at`
static void start(uint32_t at)
{
	static uint8_t entity[312], domain[80];
	static struct aecp_descriptor descriptors[] = {
		{0, ENTITY, 0, sizeof entity, entity, entity},
		{0, CLOCK_DOMAIN, 0, sizeof domain, domain, domain},
	};
	static struct aecp_model model = {descriptors, 2, 1};
	static struct aecp_event events[2];
	static uint32_t latency[1];
	struct aecp_config cfg = {.entity_id = ENTITY_ID, .mac = {MAC}, .interfaces = 1, .model = &model,
				  .events = events, .latency = latency};
	clock_ms = at - DAY;
	if (!aecp_init(&a, &cfg, &PORTS)) {
		printf("FAIL the core refused its configuration\n");
		failures++;
	}
	a.retry_hold = retry_hold;
	rounds = true;
	aecp_open(&a);
	(void)change(at - DAY, 0);
}

static unsigned later(uint32_t at)
{
	clock_ms = at;
	notices = 0;
	passes(0);
	return notices;
}

static void check(bool ok, const char *what, uint32_t from, uint32_t days)
{
	printf("%s %s (from %u ms, %u days%s)\n", ok ? "ok  " : "FAIL", what, from, days, retry_hold ? ", in rounds" : "");
	failures += !ok;
}

// ---- the checks -----------------------------------------------------------------

// the clock at the last one: also at zero, wrapping within the second after it, and at zero as that second ends
static const uint32_t FROM[] = {5000u, 0u, UINT32_MAX - 400u, 0u - 1000u};

static void test_an_old_notification_holds_nothing_back(uint32_t from)
{
	static const uint32_t DAYS[] = {1, 20, 26, 45, 49, 51};
	for (unsigned k = 0; k < sizeof DAYS / sizeof DAYS[0]; ++k) {
		start(from);
		bool first = change(from, 0) == 1u;
		check(first && change(from + DAYS[k] * DAY, 0) == 1u, "a counters notification so long after the last", from,
		      DAYS[k]);
	}
}

static void test_a_second_between_two(uint32_t from, uint32_t left_late_ms)
{
	start(from);
	bool first = change(from, left_late_ms) == 1u;
	uint32_t second = from + left_late_ms + 1000u;
	bool held = change(from + PACE_MS + 1u, 0) == 0u;
	check(first && held && timer_armed && timer_at == second, "the next one sets the wake to the end of the second",
	      from, 0);
	check(later(second - 1u) == 0u, "it waits until then", from, 0);
	check(later(second) == 1u && later(second + 1u) == 0u, "then it goes, once", from, 0);
}

static void test_an_old_round_holds_no_retry_back(uint32_t from)
{
	static const uint32_t DAYS[] = {0, 26, 45};
	for (unsigned k = 0; k < sizeof DAYS / sizeof DAYS[0]; ++k) {
		start(from);
		rounds = false;                 // the next notice waits, for the calls below
		(void)change(from, 0);
		bool first = aecp_retry_aged(&a, PACE_MS);
		clock_ms = from + PACE_MS - 1u;
		bool paced = !aecp_retry_aged(&a, PACE_MS);
		clock_ms = from + PACE_MS + DAYS[k] * DAY;
		check(first && paced && aecp_retry_aged(&a, PACE_MS), "a round of retries once the last one's pace is over",
		      from, DAYS[k]);
	}
}

int main(void)
{
	for (unsigned k = 0; k < sizeof FROM / sizeof FROM[0]; ++k) {
		for (unsigned hold = 0; hold < 2u; ++hold) {
			retry_hold = hold != 0u;
			test_an_old_notification_holds_nothing_back(FROM[k]);
			test_a_second_between_two(FROM[k], 0);
			test_a_second_between_two(FROM[k], 7);
		}
		test_an_old_round_holds_no_retry_back(FROM[k]);
	}
	printf("test_aecp_notice_clock: %s\n", failures != 0 ? "FAILED" : "all passed");
	return failures != 0;
}
