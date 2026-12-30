// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_listener_hold.c - an AAF input through a change of the grandmaster
// (#370): what is heard, and whether what is shown is true.
//
// The talker and the board each have their own gPTP time. At a change each
// takes the new time when its own gPTP has it, one after the other, and the
// talker's PDUs carry tu for 2 s from its step (IEEE 1722-2016 4.4.4.7). The
// sound itself, the samples and their pace, does not change: the test counts,
// in true time, how long the USB host gets silence, and for how much of that
// the input shows itself locked.
//
// One line a case: the time silent, the time silent and shown locked, the
// counters from before the change on, and the end. `-t` prints the table alone.

#include "listener_rig.h"

#define SEC 8000u                       // ticks, and PDUs, a second
#define MS(t) ((uint64_t)(t) * SEC / 1000u)
#define NS_S 1000000000ll
#define STEADY MS(2000)                 // counted from here on, but for a stream uncertain from its start
#define LOCKED_MS 10u                   // silent and shown locked no longer than an interruption takes to be one
#define PLACED_AGO_NS NS_S              // playout.c: a miss this long after the last placement is placed again at once

// what befalls single PDUs while tu is set, counted from its first
enum oddity {
	NONE,
	LOST_1, LOST_12, LOST_15_APART, LOST_25,
	LOST_AT_BOARD_STEP,             // the 11 around the board's step, 0.5 s after the talker's
	GAP_20_MS,                      // no PDU, longer than an interruption
	REPEATED_1, REPEATED_300,       // each sent twice
	CLEAR_1, CLEAR_24, CLEAR_HALF,  // tu not set on the second, on 24 in a row, on every other one
	MR_TOGGLED, MR_FIRST,           // later on, or at the talker's step, as this board's own talker does
};

struct step {
	unsigned at_ms;                 // 0: none
	int64_t ns;
	unsigned until_ms;              // back then, 0: it stays
};

struct change {
	const char *what;
	unsigned secs;
	unsigned tu_ms[2];              // the talker's PDUs carry tu from .. to
	struct step talker, board;      // of their gPTP times
	double ppm;                     // the board's gPTP runs this much off the talker's meanwhile
	unsigned ppm_ms[2];
	enum oddity oddity;
	unsigned source;                // CLOCK_SOURCE
	// what the rule of #370 allows
	unsigned silent_ms;
	unsigned interrupted;           // exactly: each break is counted, once
	unsigned unlocked, restarts;    // at most
	bool lost;                      // the hold is longer than 15 s: it must show as unlocked, once
};

struct fate {
	bool lost, twice, clear, mr;
};

static struct fate fate_of(enum oddity o, uint64_t k)
{
	struct fate f = {0};
	switch (o) {
	case NONE: break;
	case LOST_1: f.lost = k == 800u; break;
	case LOST_12: f.lost = k >= 800u && k < 812u; break;
	case LOST_15_APART: f.lost = k % 1000u == 7u && k < 15000u; break;
	case LOST_25: f.lost = k >= 800u && k < 825u; break;
	case LOST_AT_BOARD_STEP: f.lost = k >= 3995u && k < 4006u; break;
	case GAP_20_MS: f.lost = k >= 800u && k < 960u; break;
	case REPEATED_1: f.twice = k == 800u; break;
	case REPEATED_300: f.twice = k >= 800u && k < 1100u; break;
	case CLEAR_1: f.clear = k == 1u; break;
	case CLEAR_24: f.clear = k >= 1u && k < 25u; break;
	case CLEAR_HALF: f.clear = k % 2u == 1u; break;
	case MR_TOGGLED: f.mr = k == 800u; break;
	case MR_FIRST: f.mr = k == 0u; break;
	}
	return f;
}

static bool within(uint64_t n, const unsigned ms[2])
{
	return n >= MS(ms[0]) && n < MS(ms[1]);
}

static int64_t stepped(const struct step *s, uint64_t n)
{
	const bool on = s->at_ms != 0u && n >= MS(s->at_ms) && (s->until_ms == 0u || n < MS(s->until_ms));
	return on ? s->ns : 0;
}

// the talker's next PDU, as the change has it
static void changed_pdu(const struct change *c, struct talker *t)
{
	const uint64_t k = t->sent;
	const bool in_tu = within(k, c->tu_ms);
	const struct fate f = in_tu ? fate_of(c->oddity, k - MS(c->tu_ms[0])) : (struct fate){0};
	if (f.lost) {
		t->seq++;
		t->s += 6;
		t->sent++;
		return;
	}
	if (f.mr) {
		t->mr = !t->mr;
	}
	for (unsigned copy = 0; copy < (f.twice ? 2u : 1u); ++copy) {
		if (copy != 0u) {
			t->seq--;
			t->s -= 6;
			t->sent--;
		}
		t->tu_from = k;
		t->tu_to = in_tu && !f.clear ? k + 1u : k;
		t->shift_ns = stepped(&c->talker, k);
		t->shift_n = 1u;
		talker_pdu(t, now_ns);
	}
}

struct heard {
	uint64_t silent, silent_locked; // ticks
	uint32_t interrupted, unlocked;
	uint64_t restarts, slips, wrong;
	bool locked, playing;           // at the end
};

static struct heard change_run(const struct change *c)
{
	const unsigned runs[1] = {8};
	setup(1, runs);
	ls.cfg.early_ns = MILAN_LISTENER_BUFFER_NS;     // as milan-mediad sets it
	reset_talkers();
	clock_source = c->source;
	dpb.clock_source = c->source;
	struct talker *t = &tk[0];
	talker_start(t, 1, REFERENCE_SID, REFERENCE_DMAC, 4, 0.0);
	if (c->source == MEDIA_CLOCK_CRF) {
		crf = (struct crf_ref){.on = true, .of = t};
	}
	sink_set(0, REFERENCE_SID, REFERENCE_DMAC, FMT_4CH);
	expect_usb(0, 4, 1);

	const struct input *in = &st.in[0];
	const uint64_t from = c->tu_ms[0] == 0u && c->tu_ms[1] != 0u ? MS(100) : STEADY;
	struct heard h = {0};
	uint32_t interrupted0 = 0, unlocked0 = 0;
	uint64_t restarts0 = 0;
	int64_t true_ns = now_ns, drift = 0, placed = now_ns;
	for (uint64_t n = 1; n < (uint64_t)c->secs * SEC; ++n) {
		true_ns += TICK;
		if (within(n, c->ppm_ms)) {
			drift = (int64_t)((double)(n - MS(c->ppm_ms[0])) * (double)TICK * c->ppm * 1e-6);
		} else {
			drift = 0;
		}
		now_ns = true_ns + drift + stepped(&c->board, n);
		rig_jumps += stepped(&c->board, n) != stepped(&c->board, n - 1u) ? 1u : 0u;
		rig_pass(true_ns);
		media_clock_read(&mc, &ls.clock);
		crf_send(true_ns);
		for (;;) {
			const uint32_t keep = t->rng;
			const int64_t a = arrival_of(t);
			if (a > true_ns) {
				t->rng = keep;
				break;
			}
			t->last_arrival = a;
			changed_pdu(c, t);
		}
		interruptions(&ls, &st, now_ns);
		const bool ran = wrun;
		const uint64_t frames = usb[0].frames;
		writer(now_ns);
		if (!ran && wrun) {
			placed = true_ns;
		} else if (ran && !wrun && true_ns - placed >= PLACED_AGO_NS) {
			wresume = now_ns;
		}
		if (n == from) {
			interrupted0 = q(0, MILAN_SI_STREAM_INTERRUPTED);
			unlocked0 = q(0, MILAN_SI_MEDIA_UNLOCKED);
			restarts0 = mc.restarts;
			h.slips = usb[0].slips;
		}
		h.playing = usb[0].frames != frames;
		if (n >= from && !h.playing) {
			h.silent++;
			h.silent_locked += in->rep.locked ? 1u : 0u;
		}
		if (n % 80u == 0u) {
			follow(&ls, &st);
		}
		if (n % 400u == 0u) {
			milan_obs_close(&st.in[0].obs, &st.in[0].rep.milan, -1);
			report_interval(&ls, &st);
		}
		if (n % 800u == 0u) {
			media_clock_follow(&mc, clock_source, clock_source == MEDIA_CLOCK_CRF ? &refs[0] :
					   clock_source >= MEDIA_CLOCK_AAF0 ? &refs[1] : NULL, now_ns);
		}
	}
	h.interrupted = q(0, MILAN_SI_STREAM_INTERRUPTED) - interrupted0;
	h.unlocked = q(0, MILAN_SI_MEDIA_UNLOCKED) - unlocked0;
	h.restarts = mc.restarts - restarts0;
	h.slips = usb[0].slips - h.slips;
	h.wrong = usb[0].wrong;
	h.locked = in->rep.locked;
	return h;
}

static bool as_ruled(const struct change *c, const struct heard *h)
{
	return h->silent <= MS(c->silent_ms) && h->silent_locked <= MS(c->silent_ms < LOCKED_MS ? c->silent_ms : LOCKED_MS) && h->interrupted == c->interrupted &&
	       h->unlocked <= c->unlocked && (h->unlocked == 1u || !c->lost) && h->restarts <= c->restarts && h->wrong == 0u && h->locked && h->playing;
}

#define AAF (MEDIA_CLOCK_AAF0)
#define UNCERTAIN .tu_ms = {5000, 7000}         // the talker steps at 5 s
#define UNCERTAIN_LATER .tu_ms = {5500, 7500}   // at 5.5 s
#define AWAY(ns_) .talker = {.at_ms = 5000, .ns = (ns_), .until_ms = 7000}
#define BOTH(ns_, talker_ms, board_ms) .talker = {.at_ms = (talker_ms), .ns = (ns_)}, .board = {.at_ms = (board_ms), .ns = (ns_)}
#define ONE_BREAK .silent_ms = 10, .interrupted = 1
static const struct change changes[] = {
	// 1. a change: both take the new time, one after the other
	{.what = "no change", .secs = 12},
	{.what = "new time +1 s, the talker first, the board 0.5 s later", .secs = 14, UNCERTAIN, BOTH(NS_S, 5000, 5500), ONE_BREAK},
	{.what = "new time -1 s, the talker first, the board 0.5 s later", .secs = 14, UNCERTAIN, BOTH(-NS_S, 5000, 5500), ONE_BREAK},
	{.what = "new time +1 s, the board first, the talker 0.5 s later", .secs = 14, UNCERTAIN_LATER, BOTH(NS_S, 5500, 5000), ONE_BREAK},
	{.what = "new time -1 s, the board first, the talker 0.5 s later", .secs = 14, UNCERTAIN_LATER, BOTH(-NS_S, 5500, 5000), ONE_BREAK},
	{.what = "new time +1 s, both at once", .secs = 14, UNCERTAIN, BOTH(NS_S, 5000, 5000), ONE_BREAK},
	{.what = "new time -1 s, both at once", .secs = 14, UNCERTAIN, BOTH(-NS_S, 5000, 5000), ONE_BREAK},
	{.what = "+1 s, the talker first, its stream the clock source", .secs = 14, UNCERTAIN, BOTH(NS_S, 5000, 5500), .source = AAF, ONE_BREAK, .restarts = 1},
	{.what = "-1 s, the talker first, its stream the clock source", .secs = 14, UNCERTAIN, BOTH(-NS_S, 5000, 5500), .source = AAF, ONE_BREAK, .restarts = 1},
	{.what = "+1 s, the board first, the stream the clock source", .secs = 14, UNCERTAIN_LATER, BOTH(NS_S, 5500, 5000), .source = AAF, ONE_BREAK, .restarts = 1},
	{.what = "-1 s, the board first, the stream the clock source", .secs = 14, UNCERTAIN_LATER, BOTH(-NS_S, 5500, 5000), .source = AAF, ONE_BREAK, .restarts = 1},
	{.what = "+1 s, the talker first, mr toggled at its step", .secs = 14, UNCERTAIN, BOTH(NS_S, 5000, 5500), .oddity = MR_FIRST, ONE_BREAK},
	{.what = "-1 s, the board first, mr toggled at the talker's step", .secs = 14, UNCERTAIN_LATER, BOTH(-NS_S, 5500, 5000), .oddity = MR_FIRST, ONE_BREAK},
	{.what = "+1 s, the talker first, mr, the stream the clock source", .secs = 14, UNCERTAIN, BOTH(NS_S, 5000, 5500), .oddity = MR_FIRST, .source = AAF, ONE_BREAK, .restarts = 1},
	{.what = "+1 s, the talker first, 11 PDUs lost at the board's step", .secs = 14, UNCERTAIN, BOTH(NS_S, 5000, 5500), .oddity = LOST_AT_BOARD_STEP, ONE_BREAK},
	{.what = "the talker's stamps 0.2 ms further ahead from then on", .secs = 14, UNCERTAIN, .talker = {.at_ms = 5000, .ns = 200000}, .silent_ms = 1, .interrupted = 1},
	{.what = "the talker's stamps 0.5 ms less far ahead from then on", .secs = 14, UNCERTAIN, .talker = {.at_ms = 5000, .ns = -500000}, .silent_ms = 1, .interrupted = 1},
	// 2. the talker away from the board's time for 2 s, and back
	{.what = "stamps 1 s ahead", .secs = 12, UNCERTAIN, AWAY(NS_S)},
	{.what = "stamps 1 s behind", .secs = 12, UNCERTAIN, AWAY(-NS_S)},
	{.what = "stamps 2 ms further ahead, just past the window", .secs = 12, UNCERTAIN, AWAY(2000000)},
	{.what = "stamps 2.1 s ahead", .secs = 12, UNCERTAIN, AWAY(2100000000ll)},
	{.what = "1 s ahead, tu not set on the 2nd PDU", .secs = 12, UNCERTAIN, AWAY(NS_S), .oddity = CLEAR_1, .silent_ms = 1},
	{.what = "1 s ahead, tu not set on 24 PDUs", .secs = 12, UNCERTAIN, AWAY(NS_S), .oddity = CLEAR_24, .silent_ms = 4},
	{.what = "1 s ahead, tu on every other PDU", .secs = 12, UNCERTAIN, AWAY(NS_S), .oddity = CLEAR_HALF},
	{.what = "1 s ahead, a gap of 20 ms", .secs = 12, UNCERTAIN, AWAY(NS_S), .oddity = GAP_20_MS, .silent_ms = 25, .interrupted = 1, .unlocked = 1},
	{.what = "1 s ahead, mr toggled", .secs = 12, UNCERTAIN, AWAY(NS_S), .oddity = MR_TOGGLED},
	// 3. PDUs lost and repeated
	{.what = "near stamps, 1 PDU lost", .secs = 12, UNCERTAIN, .oddity = LOST_1, .silent_ms = 1},
	{.what = "near stamps, 12 in a row lost", .secs = 12, UNCERTAIN, .oddity = LOST_12, .silent_ms = 2},
	{.what = "near stamps, 25 in a row lost", .secs = 12, UNCERTAIN, .oddity = LOST_25, .silent_ms = 4},
	{.what = "near stamps, 15 lost one by one", .secs = 12, UNCERTAIN, .oddity = LOST_15_APART, .silent_ms = 2},
	{.what = "1 s ahead, 1 PDU lost", .secs = 12, UNCERTAIN, AWAY(NS_S), .oddity = LOST_1, .silent_ms = 1},
	{.what = "1 s ahead, 25 in a row lost", .secs = 12, UNCERTAIN, AWAY(NS_S), .oddity = LOST_25, .silent_ms = 4},
	{.what = "near stamps, 1 PDU repeated", .secs = 12, UNCERTAIN, .oddity = REPEATED_1},
	{.what = "near stamps, 300 PDUs repeated", .secs = 12, UNCERTAIN, .oddity = REPEATED_300},
	{.what = "1 s ahead, 300 PDUs repeated", .secs = 12, UNCERTAIN, AWAY(NS_S), .oddity = REPEATED_300},
	// 4. tu from the first PDU, and for long
	{.what = "tu from the first PDU for ever, near stamps", .secs = 12, .tu_ms = {0, 12000}},
	{.what = "tu from the first PDU for ever, 40 ppm apart", .secs = 70, .tu_ms = {0, 70000}, .ppm = 40, .ppm_ms = {1, 70000}, .silent_ms = 2, .interrupted = 1},
	{.what = "tu for 20 s", .secs = 35, .tu_ms = {5000, 25000}, .unlocked = 1, .lost = true},
	{.what = "tu for 20 s, the stream the clock source", .secs = 35, .tu_ms = {5000, 25000}, .source = AAF, .unlocked = 1, .lost = true, .restarts = 1},
	{.what = "tu for 5 s, the board 50 ppm off meanwhile", .secs = 20, .tu_ms = {5000, 10000}, .ppm = 50, .ppm_ms = {5000, 10000}, .silent_ms = 1},
};

int main(int argc, char **argv)
{
	const bool table = argc > 1 && strcmp(argv[1], "-t") == 0;
#if MEDIA_TM
	const struct mtm_settings tm = {.inputs = MILAN_MEDIA_MAX_AAF};
	char tm_name[64];
	snprintf(tm_name, sizeof tm_name, "/milan-listener-hold-%d", (int)getpid());
	if (!media_tm_start(tm_name, &tm, NULL)) {
		perror("the ring");
		return 1;
	}
	media_tm_remove(tm_name);
#endif
	if (table) {
		printf("%-58s %8s %8s  %4s %4s %4s %5s  end\n", "case", "silent s", "locked s", "INT", "UNL", "rst", "slips");
	}
	for (unsigned k = 0; k < sizeof changes / sizeof changes[0]; ++k) {
		const struct change *c = &changes[k];
		const struct heard h = change_run(c);
		const bool ok = as_ruled(c, &h);
		char d[256];
		if (table) {
			printf("%-58s %8.3f %8.3f  %4u %4u %4llu %5llu  %s, %s%s\n", c->what, (double)h.silent / SEC,
			       (double)h.silent_locked / SEC, h.interrupted, h.unlocked, (unsigned long long)h.restarts,
			       (unsigned long long)h.slips, h.playing ? "plays" : "SILENT", h.locked ? "locked" : "unlocked",
			       ok ? "" : "  <- not as ruled");
			failures += ok ? 0 : 1;
			continue;
		}
		snprintf(d, sizeof d, "silent %.3f s (allowed %.3f), of it shown locked %.3f s; STREAM_INTERRUPTED %u (%u), "
			 "MEDIA_UNLOCKED %u (%u), clock restarts %llu (%u), %llu slips; at the end %s, %s", (double)h.silent / SEC,
			 c->silent_ms / 1e3, (double)h.silent_locked / SEC, h.interrupted, c->interrupted, h.unlocked, c->unlocked,
			 (unsigned long long)h.restarts, c->restarts, (unsigned long long)h.slips, h.playing ? "playing" : "silent",
			 h.locked ? "locked" : "unlocked");
		check(c->what, ok, d);
	}
	playout_free(&pob);
	printf("test_listener_hold: %s (%d of %zu cases not as ruled)\n", failures == 0 ? "PASS" : "FAIL", failures,
	       sizeof changes / sizeof changes[0]);
	return failures == 0 ? 0 : 1;
}
