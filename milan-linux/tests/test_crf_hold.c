// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_crf_hold.c - the CRF input through a change of the grandmaster (#366,
// #370), as test_listener_hold.c has it for an AAF input: the talker and the
// board take the new gPTP time one after the other, and the talker's PDUs carry
// tu for 2 s from its step. crf_rx.c's own code runs, stepped by the test on a
// time of its own; its PDUs come through the listener's handoff.
//
// The clock domain follows the input, as milan-mediad's main loop has it: every
// 100 ms.
//
// One line a case: how long the input and the domain showed themselves
// unlocked, and the counters from before the change on. `-t` prints the table
// alone.

#define _GNU_SOURCE
#include <time.h>

static int test_clock(clockid_t id, struct timespec *ts);
#define clock_gettime test_clock
#define rxsock_open test_open
#include "../src/crf_rx.c"
#undef rxsock_open
#undef clock_gettime

#include <assert.h>
#include <stdio.h>
#include <string.h>

#define NS_S 1000000000ll
#define NS_MS 1000000ll
#define RATE_PPB 5000                   // 200 ns of jitter over the 50 ms a run takes to lock
#define MONO0 (1000 * NS_S)
#define GPTP0 1700000000000000000ll
#define PTO_NS (2 * NS_MS)
#define SID 1u
#define DMAC 0x91e0f000fe01ull

static int64_t mono_ns = MONO0;

static int test_clock(clockid_t id, struct timespec *ts)
{
	(void)id;
	*ts = ns_ts(mono_ns);
	return 0;
}

static int sock[2];

int test_open(struct rxsock_state *rx, const char *name, int (*filter)(int, uint64_t), int *index)
{
	(void)name;
	(void)filter;
	*index = 0;
	atomic_store(&rx->result, 1);
	return sock[1];
}

static struct crf_rx_others box;
static struct gptp_time clk;
static struct milan_dp dp;
static struct media_ref ref;
static struct media_clock mc;
static struct crf_rx x;

// the board's gPTP time from now on: `ahead` past the true time; a step is a jump of the model (gptp_time.h)
static void board_time(int64_t ahead, bool jump)
{
	for (unsigned k = 0; k < 2u; ++k) {
		clk.model[k].mono_ref = MONO0;
		clk.model[k].phc_ref = GPTP0 + ahead;
		clk.model[k].rate = 1.0;
		clk.model[k].jumps += jump ? 1u : 0u;
		clk.model[k].steps += jump ? 1u : 0u;
	}
}

static void start(void)
{
	memset(&box, 0, sizeof box);
	memset(&dp, 0, sizeof dp);
	memset(&ref, 0, sizeof ref);
	media_clock_init(&mc);
	mono_ns = MONO0;
	assert(socketpair(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK, 0, sock) == 0);
	gptp_time_init(&clk);
	clk.phc_fd = 0;
	clk.calibrated = true;
	board_time(0, false);
	dp.magic = MILAN_DP_MAGIC;
	dp.version = MILAN_DP_VERSION;
	dp.n_sinks = 5;
	dp.sinks[4] = (struct milan_dp_sink){.stream_id = SID, .dest_mac = DMAC, .vlan_id = 2, .listening = 1, .bound = 1,
					     .binds = 1, .format = CRF_MILAN_FORMAT, .started = 1};
	// the windows as milan-mediad sets them (milan_mediad.c crf_early)
	const struct crf_rx_cfg cfg = {.ifname = "fixture", .sink = 4, .early_ns = 8 * NS_MS, .interrupt_ns = 10 * NS_MS,
				       .cpu = -1, .clk = &clk, .dp = &dp, .ref = &ref, .others = &box, .loop = true};
	assert(crf_rx_start(&x, &cfg) == 0);
}

static void stop(void)
{
	crf_rx_stop(&x);
	close(sock[0]);
}

struct step {
	unsigned at_ms, until_ms;       // 0: none; until 0: it stays
	int64_t ns;
};

struct change {
	const char *what;
	unsigned secs;
	unsigned tu_ms[2];
	unsigned tu_again_ms[2];        // and once more, 0: no
	struct step talker, board;
	unsigned lost_ms, lost_n;       // so many PDUs from this time on are lost, 0: one
	int64_t jitter_ns;              // every other stamp is this much late
	unsigned stops_ms;              // the talker's last PDU, 0: it goes on
	unsigned unbound_ms;            // the input unbound, 0: it stays
	unsigned again_ms;              // and bound again, 0: never
	unsigned bound_ms;              // bound only then, and counted from there, 0: from the start
	unsigned gm_ms;                 // another grandmaster then, 0: none
	bool caught;                    // the board steps while a PDU waits in the handoff
	unsigned unlocked, interrupted; // MEDIA_UNLOCKED and STREAM_INTERRUPTED, by the rule of #370
	unsigned domain_ms;             // the clock domain unlocked, at most
};

static int64_t stepped(const struct step *s, unsigned ms)
{
	return s->at_ms != 0u && ms >= s->at_ms && (s->until_ms == 0u || ms < s->until_ms) ? s->ns : 0;
}

static bool lost(const struct change *c, unsigned ms)
{
	const unsigned n = c->lost_n != 0u ? c->lost_n : 1u;
	return (c->lost_ms != 0u && ms >= c->lost_ms && ms < c->lost_ms + 2u * n) || (c->stops_ms != 0u && ms > c->stops_ms);
}

// the talker's PDU of this moment, handed over 0.2 ms after it left; the board steps by `caught` before it is taken
static void crf_pdu_of(const struct change *c, unsigned ms, uint8_t seq, int64_t caught)
{
	static const uint8_t dst[6] = {0x91, 0xe0, 0xf0, 0, 0xfe, 1}, src[6] = {2, 0, 0, 0, 0, 1};
	struct crf_pdu p = {.sv = true, .stream_id = SID, .seq = seq, .type = CRF_TYPE_AUDIO_SAMPLE, .base_frequency = 48000,
			    .timestamp_interval = 96, .n_timestamps = 1, .vlan_tci = 0x6002,
			    .tu = (ms >= c->tu_ms[0] && ms < c->tu_ms[1]) || (ms >= c->tu_again_ms[0] && ms < c->tu_again_ms[1])};
	p.timestamps[0] = (uint64_t)(GPTP0 + ms * NS_MS + stepped(&c->talker, ms) + PTO_NS) + (uint64_t)(ms % 4u == 0u ? c->jitter_ns : 0);
	uint8_t frame[2048];
	const size_t n = crf_build(frame, sizeof frame, dst, src, &p);
	assert(n != 0u);
	mono_ns += 200000;
	crf_rx_post_frame(&box, frame, n, gptp_now(&clk), mono_ns);
	if (caught != 0) {
		board_time(caught, true);
	}
	crf_rx_step(&x);
	mono_ns -= 200000;
}

struct seen {
	unsigned unlocked_ms;
	uint32_t unlocked, interrupted;
	int64_t rate_ppb;               // the largest rate shown while locked: the talker's clock runs true
	bool locked;                    // at the end
	unsigned domain_unlocked_ms;
	unsigned domain_false_ms;       // locked again after that, before it follows a run
	unsigned clock_held_ms;         // the media clock said it holds
	uint64_t restarts;
	bool domain;                    // at the end
	bool held;                      // at the end a hold still shows: the input's, its reference's or the clock's
};

static struct seen change_run(const struct change *c)
{
	struct seen s = {0};
	const unsigned from = c->bound_ms != 0u ? c->bound_ms : 2000u;
	uint32_t unlocked0 = 0, interrupted0 = 0;
	uint64_t restarts0 = 0;
	bool domain_lost = false;
	const struct milan_media_crf *rep;
	start();
	rep = &x.run->rep;
	for (unsigned ms = 1; ms < c->secs * 1000u; ++ms) {
		mono_ns = MONO0 + ms * NS_MS;
		const int64_t was = stepped(&c->board, ms - 1u), is = stepped(&c->board, ms);
		board_time(c->caught ? was : is, !c->caught && is != was);
		dp.gm_id += ms == c->gm_ms ? 1u : 0u;
		dp.sinks[4].bound = dp.sinks[4].listening = ms >= c->bound_ms && (c->unbound_ms == 0u || ms < c->unbound_ms || (c->again_ms != 0u && ms >= c->again_ms));
		if (ms % 2u == 0u && !lost(c, ms)) {
			crf_pdu_of(c, ms, (uint8_t)(ms / 2u), c->caught && is != was ? is : 0);
		} else {
			crf_rx_step(&x);
		}
		if (ms % 100u == 0u) {
			media_clock_follow(&mc, MEDIA_CLOCK_CRF, &ref, gptp_now(&clk), mono_ns);
		}
		if (ms == from) {
			unlocked0 = rep->milan.value[MILAN_SI_MEDIA_UNLOCKED];
			interrupted0 = rep->milan.value[MILAN_SI_STREAM_INTERRUPTED];
			restarts0 = mc.restarts;
		}
		if (ms >= from && rep->locked) {
			const int64_t rate = rep->rate_ppb < 0 ? -rep->rate_ppb : rep->rate_ppb;
			s.rate_ppb = rate > s.rate_ppb ? rate : s.rate_ppb;
		}
		s.unlocked_ms += ms >= from && !rep->locked ? 1u : 0u;
		s.domain_unlocked_ms += ms >= from && !media_clock_domain_locked(&mc) ? 1u : 0u;
		domain_lost = !mc.locked && (domain_lost || (ms >= from && !media_clock_domain_locked(&mc)));
		s.domain_false_ms += domain_lost && media_clock_domain_locked(&mc) ? 1u : 0u;
		s.clock_held_ms += mc.hold == HOLD_ON ? 1u : 0u;
	}
	s.unlocked = rep->milan.value[MILAN_SI_MEDIA_UNLOCKED] - unlocked0;
	s.interrupted = rep->milan.value[MILAN_SI_STREAM_INTERRUPTED] - interrupted0;
	s.locked = rep->locked;
	s.restarts = mc.restarts - restarts0;
	s.domain = media_clock_domain_locked(&mc);
	s.held = rep->hold != HOLD_NONE || rep->hold_reason != 0u || ref.hold != HOLD_NONE || mc.hold != HOLD_NONE;
	stop();
	return s;
}

#define UNCERTAIN .tu_ms = {5000, 7000}
#define UNCERTAIN_LATER .tu_ms = {5500, 7500}
#define BOTH(ns_, talker_ms, board_ms) .talker = {.at_ms = (talker_ms), .ns = (ns_)}, .board = {.at_ms = (board_ms), .ns = (ns_)}
static const struct change changes[] = {
	{.what = "no change", .secs = 12},
	{.what = "tu for 2 s", .secs = 14, UNCERTAIN},
	{.what = "new time +1 s, the talker first, the board 0.5 s later", .secs = 14, UNCERTAIN, BOTH(NS_S, 5000, 5500)},
	{.what = "new time -1 s, the talker first, the board 0.5 s later", .secs = 14, UNCERTAIN, BOTH(-NS_S, 5000, 5500)},
	{.what = "new time +1 s, the board first, the talker 0.5 s later", .secs = 14, UNCERTAIN_LATER, BOTH(NS_S, 5500, 5000)},
	{.what = "new time -1 s, the board first, the talker 0.5 s later", .secs = 14, UNCERTAIN_LATER, BOTH(-NS_S, 5500, 5000)},
	{.what = "new time +1 s, both at once", .secs = 14, UNCERTAIN, BOTH(NS_S, 5000, 5000)},
	{.what = "+1 s, the board first, between two PDUs", .secs = 14, UNCERTAIN_LATER, BOTH(NS_S, 5500, 5001)},
	{.what = "-1 s, the talker first, 200 ns of jitter", .secs = 14, UNCERTAIN, BOTH(-NS_S, 5000, 5500), .jitter_ns = 200},
	{.what = "+1 s, the board first, a PDU in the handoff", .secs = 14, UNCERTAIN_LATER, BOTH(NS_S, 5500, 5000), .caught = true},
	{.what = "-1 s, the board first, a PDU in the handoff", .secs = 14, UNCERTAIN_LATER, BOTH(-NS_S, 5500, 5000), .caught = true},
	{.what = "stamps 1 s ahead", .secs = 12, UNCERTAIN, .talker = {5000, 7000, NS_S}},
	{.what = "stamps 1 s behind", .secs = 12, UNCERTAIN, .talker = {5000, 7000, -NS_S}},
	{.what = "near stamps, 1 PDU lost", .secs = 12, UNCERTAIN, .lost_ms = 6000},
	{.what = "another grandmaster, stamps 1 s ahead without tu", .secs = 14, .gm_ms = 5000, .talker = {5000, 7000, NS_S}},
	{.what = "bound 1.85 s after another grandmaster", .secs = 14, .gm_ms = 4150, .bound_ms = 6000, .domain_ms = 400},
	// a break in the hold does not end it, with tu in the PDUs or without: the domain does not unlock
	{.what = "tu for 2 s, 8 PDUs lost in it", .secs = 14, UNCERTAIN, .lost_ms = 6000, .lost_n = 8, .unlocked = 1, .interrupted = 1},
	{.what = "another grandmaster, stamps 1 s ahead for 3 s, 8 PDUs lost", .secs = 15, .gm_ms = 5000, .talker = {5000, 8000, NS_S}, .lost_ms = 6000, .lost_n = 8, .unlocked = 1, .interrupted = 1},
	// bound in the 2 s after another grandmaster: a step after the lock is another change
	{.what = "-1 s, the board first, bound 1 s after another grandmaster", .secs = 14, .gm_ms = 1000, .bound_ms = 2000, .tu_ms = {3100, 5100}, BOTH(-NS_S, 3100, 2600), .domain_ms = 400},
	{.what = "tu for 20 s", .secs = 35, .tu_ms = {5000, 25000}, .unlocked = 1, .domain_ms = 10500},
	// a new hold right after one that was lost, before the clock follows again: the domain stays unlocked until then
	{.what = "tu for 16 s, again 5.1 s later", .secs = 35, .tu_ms = {1000, 17000}, .tu_again_ms = {22100, 23000}, .unlocked = 1, .domain_ms = 12500},
	{.what = "tu for 16 s, again 5.06 s later for 0.1 s", .secs = 40, .tu_ms = {5000, 21000}, .tu_again_ms = {26060, 26160}, .unlocked = 1, .domain_ms = 11600},
	{.what = "the talker stops in the hold", .secs = 25, UNCERTAIN, .stops_ms = 6000},
	{.what = "the input unbound in the hold", .secs = 25, UNCERTAIN, .unbound_ms = 6000},
	{.what = "unbound in the hold, bound again within 5 s: no hold", .secs = 10, UNCERTAIN, .unbound_ms = 6000, .again_ms = 7500},
};

static bool as_ruled(const struct change *c, const struct seen *s)
{
	if (s->domain_false_ms != 0u) {
		return false;
	}
	if (c->again_ms != 0u) {
		return s->locked && !s->held && s->unlocked == 1u;      // the binding before had the hold
	}
	if (c->stops_ms != 0u || c->unbound_ms != 0u) {
		// a hold does not outlive its stream: the reference is lost, and the clock restarts once for it
		return !s->locked && !s->domain && !s->held && s->unlocked == 1u && s->restarts == 1u &&
		       s->interrupted == (c->stops_ms != 0u ? 1u : 0u);
	}
	// one restart for the change, and the first one of an input bound while it is watched
	const unsigned restarts = c->bound_ms != 0u && c->tu_ms[1] != 0u ? 2u : 1u;
	return s->unlocked == c->unlocked && s->interrupted == c->interrupted && s->locked && s->rate_ppb <= RATE_PPB && s->restarts <= restarts &&
	       s->domain && s->domain_unlocked_ms <= c->domain_ms && (!s->held || c->secs < 14u) &&
	       (s->clock_held_ms != 0u) == (c->tu_ms[1] != 0u || (c->gm_ms != 0u && c->bound_ms == 0u));
}

int main(int argc, char **argv)
{
	const bool table = argc > 1 && strcmp(argv[1], "-t") == 0;
	int failures = 0;
	if (table) {
		printf("%-58s %10s  %4s %4s %4s %8s %6s %8s  end\n", "case (CRF input)", "unlocked s", "INT", "UNL", "rst", "domain s", "hold s",
		       "ppb");
	}
	for (unsigned k = 0; k < sizeof changes / sizeof changes[0]; ++k) {
		const struct change *c = &changes[k];
		const struct seen s = change_run(c);
		const bool ok = as_ruled(c, &s);
		failures += ok ? 0 : 1;
		if (table) {
			printf("%-58s %10.3f  %4u %4u %4llu %8.3f %6.1f %8lld  %s%s%s\n", c->what, s.unlocked_ms / 1e3, s.interrupted, s.unlocked,
			       (unsigned long long)s.restarts, s.domain_unlocked_ms / 1e3, s.clock_held_ms / 1e3,
			       (long long)s.rate_ppb, s.locked ? "locked" : "unlocked", s.held ? ", HELD" : "", ok ? "" : "  <- not as ruled");
		} else {
			printf("[%s] %s: unlocked for %.3f s, MEDIA_UNLOCKED %u (%u), STREAM_INTERRUPTED %u (%u), clock restarts %llu, the domain "
			       "unlocked for %.3f s and holding for %.1f s, rate shown at most %lld ppb off, at the end %s, %s\n",
			       ok ? "PASS" : "FAIL", c->what, s.unlocked_ms / 1e3, s.unlocked, c->unlocked, s.interrupted, c->interrupted,
			       (unsigned long long)s.restarts, s.domain_unlocked_ms / 1e3, s.clock_held_ms / 1e3,
			       (long long)s.rate_ppb, s.locked ? "locked" : "unlocked", s.held ? "in a hold" : "in no hold");
		}
	}
	printf("test_crf_hold: %s (%d of %zu cases not as ruled)\n", failures == 0 ? "PASS" : "FAIL", failures,
	       sizeof changes / sizeof changes[0]);
	return failures == 0 ? 0 : 1;
}
