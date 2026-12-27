// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_listener_tm.c - what the listener's thread measures of its inputs (media_tm.h), through listener.c's own code as
// listener_tm.c builds it: PDUs go through dispatch(), bindings through follow(), on a clock and with a playout that
// this test sets. Each check reads the block, as the exporter does.
//
//   1. The sequence: missing numbers and steps back, for AAF and for another subtype; none over a stop.
//   2. The slack: of the PDUs the input is placed and steered by, and of no other; its least, mean and most of the same
//      ones, against a plain reference.
//   3. A late PDU: each test that finds it, alone and together, and whether the listener's delay covers it.
//   4. A discontinuity: a step of gPTP time leaves the report of every input out, a new binding or an mr toggle that of
//      its own input only.
//   5. The records: which PDU, one a pass and four a report, one of a stop without a PDU.
//   6. The PDUs that waited over a change of the bindings, and those on the packet socket: no delay is known of them.
//   7. A pass with everything at once, its memory never fetched: it reads no clock but for the report, nor does an input that
//      stops, and no fault is looked into between two PDUs. Past its notes a fault is still counted, and the totals are the
//      listener's own.
//   8. Reports due in passes that follow each other: none is lost, and they keep their order. A fault is of the report that its
//      PDU's samples are in, also when that one closes in the same pass.
//   9. Without a socket the presentation error is absent.

#define _GNU_SOURCE
#include "../src/gptp_time.h"
#include "../src/media.h"
#include "../src/playout.h"

static struct gptp_reading clock_now;   // what the listener's clock reads
static int64_t mono_now;                // and CLOCK_MONOTONIC
static unsigned clock_reads;            // of either
static long write_takes;                // what the playout takes of a PDU's frames, -1: it is idle

static struct gptp_reading test_gptp_read(const struct gptp_time *g)
{
	(void)g;
	clock_reads++;
	return clock_now;
}

static long test_write_map(struct playout *p, unsigned path, int64_t f, const struct playout_map *m, unsigned n,
			   const int32_t *samples, unsigned frames, struct media_trace_record *trace)
{
	(void)p, (void)path, (void)f, (void)m, (void)n, (void)samples, (void)trace;
	return write_takes < (long)frames ? write_takes : (long)frames;
}

#define gptp_read test_gptp_read
#define gptp_now(g) (test_gptp_read(g).gptp)
#define milan_mono_ns() (clock_reads++, mono_now)
#define playout_write_map test_write_map
#define MEDIA_TM 1
#include "../src/listener.c"
#undef milan_mono_ns

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>

#include "../src/media_tm_roll.h"

#define T0 1700000000000000000ll
#define US 1000ll
#define MS 1000000ll
#define TICK 125000ll
#define SID 0x0200000000120000ull
#define DMAC 0x91e0f0000012ull
#define FRAMES 6l
#define AHEAD (1500 * US)               // an ordinary PDU's slack
#define GUARD 20833ll                   // playout_lead_ns of the one frame of the default guard

static int failures;

#define CHECK(cond, ...) do { \
	bool ok_ = (cond); \
	printf("[%s] ", ok_ ? "PASS" : "FAIL"); \
	printf(__VA_ARGS__); \
	printf("\n"); \
	failures += !ok_; \
} while (0)

static struct listener ls;
static struct state st;
static struct milan_dp dpb;
static struct playout out;
static struct media_clock mc;
static char media_name[64];
static struct media_tm got;
static struct media_tm before;          // the block at the last look()

static void say(int level, const char *fmt, ...) { (void)level; (void)fmt; }

static struct mtm_listener_report last_report;

static void look(void)
{
	char name[96];
	before = got;
	tm_pass_begin(&ls.cfg, &st);
	tm_report(&st, &clock_now, 0);
	tm_hand_over(&st);
	assert(mtm_take(&mtm_listener.reports, mtm_serial(&mtm_listener.reports) - 1u, &last_report, sizeof last_report));
	media_tm_roll(NULL, NULL, mono_now, clock_now.gptp);
	snprintf(name, sizeof name, "%s" MEDIA_TM_SUFFIX, media_name);
	const struct media_tm *shm = shmblk_open(name, sizeof *shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION);
	if (shm == NULL || !shmblk_snapshot(shm, &got, sizeof got)) {
		perror("the block");
		exit(1);
	}
	munmap((void *)(uintptr_t)shm, sizeof *shm);
}

static uint64_t added(unsigned i, unsigned count)
{
	return got.input[i][count] - before.input[i][count];
}

static const struct mtm_stat *slack_of(const struct media_tm *b, unsigned i)
{
	return &b->stat[MTM_LISTENER_SLACK + i];
}

// The newest record: the last of last[], or of first[] while there are fewer
static const struct mtm_fault *newest(void)
{
	const struct mtm_side *s = &got.listener;
	uint64_t n = s->delivered < 2u * MTM_KEPT ? s->delivered : 2u * MTM_KEPT;
	return n == 0u ? &s->first[0] : n <= MTM_KEPT ? &s->first[n - 1u] : &s->last[n - 1u - MTM_KEPT];
}

static void bind_input(unsigned i, uint64_t sid)
{
	dpb.sinks[i] = (struct milan_dp_sink){.stream_id = sid, .dest_mac = DMAC, .vlan_id = 2, .listening = 1, .bound = 1,
					      .binds = dpb.sinks[i].binds + 1u, .format = 0x0205022002006000ull, .started = 1};
	follow(&ls, &st);
}

static void setup(unsigned inputs, unsigned guard_frames)
{
	memset(&ls, 0, sizeof ls);
	memset(&st, 0, sizeof st);
	memset(&dpb, 0, sizeof dpb);
	memset(&got, 0, sizeof got);
	dpb.magic = MILAN_DP_MAGIC;
	dpb.version = MILAN_DP_VERSION;
	dpb.n_sinks = inputs;
	out.cfg.channels = 32;
	out.cfg.guard_frames = guard_frames;
	atomic_store(&out.running, false);
	media_clock_init(&mc);
	media_clock_init(&ls.clock);
	ls.cfg = (struct listener_cfg){.n_streams = inputs, .channels = {8, 8, 8, 8}, .pto_ns = 2000000, .interrupt_ns = 10 * MS,
				       .cpu = -1, .xsk_queue = 0, .out = &out, .dp = &dpb, .mc = &mc};
	for (unsigned i = 0; i < inputs; ++i) {
		st.in[i].owner = &st;
		st.in[i].offset = 8u * i;
		milan_counters_zero(&st.in[i].rep.milan, &st.in[i].obs, 0, MILAN_OBS_CLASS_A_NS);
	}
	clock_now = (struct gptp_reading){.gptp = T0, .mono = 5000 * MS, .jumps = 3};
	mono_now = 7000 * MS;
	write_takes = FRAMES;
	struct mtm_settings set = {.inputs = inputs, .guard_ns = playout_lead_ns(&out.cfg), .stop_ns = ls.cfg.interrupt_ns};
	if (!media_tm_start(media_name, &set, say)) {
		perror("the block");
		exit(1);
	}
	tm_begin(&st);
	tm_report(&st, &clock_now, MTM_BEGINS);
	for (unsigned i = 0; i < inputs; ++i) {
		bind_input(i, SID);
	}
	look();
}

static void advance(int64_t ns)
{
	clock_now.gptp += ns;
	clock_now.mono += ns;
	mono_now += ns;
}

// ---- a pass: the tick, `delay` later the ring's first receive stamp

static int64_t stamp, delay;
static unsigned found;

static void pass_begin(int64_t late)
{
	advance(TICK - mono_now % TICK);
	tm_pass_begin(&ls.cfg, &st);
	advance(late);
	stamp = clock_now.gptp;
	st.tm.delay_ns = delay = late;
	found = 0;
}

static void pass_end(void)
{
	mtm_delay(&st.tm.drains, delay);
	mtm_drain(&st.tm.drains, found);
	interruptions(&ls, &st, stamp);
	tm_settle(&ls.cfg, &st);
}

struct pdu {
	uint8_t seq;
	int64_t slack;
	bool tv, tu, mr;
	unsigned channels;
	unsigned stream;                // of SID(0) on
};

static uint8_t seq;
static bool mr;
static uint32_t last_stamp;

static void receive(const struct pdu *p)
{
	static const int32_t samples[FRAMES * 8];
	uint8_t frame[1600];
	struct aaf_params a = {.stream_id = SID + p->stream, .vlan_tci = 3u << 13 | 2u, .mr = p->mr, .tu = p->tu, .channels = p->channels,
			       .frames = FRAMES};
	for (int b = 5; b >= 0; --b) {
		a.dst[5 - b] = (uint8_t)(DMAC >> (8 * b));
	}
	last_stamp = (uint32_t)(stamp + p->slack);
	size_t len = aaf_build(frame, sizeof frame, &a, p->seq, p->tv, last_stamp, samples);
	dispatch(&ls, &st, frame, len, stamp, true);
	found++;
	seq = (uint8_t)(p->seq + 1u);
	mr = p->mr;
}

static struct pdu next(int64_t slack)
{
	return (struct pdu){.seq = seq, .slack = slack, .tv = true, .mr = mr, .channels = 8};
}

static void one_pass(const struct pdu *p, int64_t late)
{
	pass_begin(late);
	receive(p);
	pass_end();
}

// so many ordinary PDUs, each in a pass of its own
static void ordinary(unsigned n)
{
	for (unsigned k = 0; k < n; ++k) {
		struct pdu p = next(AHEAD);
		one_pass(&p, 10 * US);
	}
}

// ---- 1. the sequence -------------------------------------------------------------------------------------------------

static void sequence(void)
{
	static const struct {
		uint8_t step;
		unsigned missing, back;
	} steps[] = {{1, 0, 0}, {2, 1, 0}, {10, 9, 0}, {127, 126, 0}, {128, 0, 1}, {255, 0, 1}, {0, 0, 1}};
	setup(2, 0);
	ordinary(3);
	look();
	for (unsigned k = 0; k < sizeof steps / sizeof steps[0]; ++k) {
		struct pdu p = next(AHEAD);
		uint8_t last = (uint8_t)(seq - 1u);
		p.seq = (uint8_t)(last + steps[k].step);
		one_pass(&p, 10 * US);
		look();
		const struct mtm_fault *f = newest();
		bool fault = steps[k].step != 1u;
		bool told = got.listener.delivered - before.listener.delivered == (fault ? 1u : 0u) &&
			    got.listener.not_delivered - before.listener.not_delivered == (fault ? 1u : 0u) &&
			    (!fault || ((f->have & MTM_HAVE_LAST_SEQ) != 0u && f->last_seq == last && f->seq == p.seq &&
					f->missed == steps[k].missing &&
					f->kinds == 1u << (steps[k].missing != 0u ? MTM_MISSING : MTM_BACK)));
		CHECK(added(0, MTM_N_MISSING) == steps[k].missing && added(0, MTM_N_BACK) == steps[k].back &&
		      added(1, MTM_N_MISSING) == steps[k].missing && told,
		      "a step of %u: %llu missing, %llu back, on both inputs; the record of the first says so", steps[k].step,
		      (unsigned long long)added(0, MTM_N_MISSING), (unsigned long long)added(0, MTM_N_BACK));
	}

	// 10, 12, 11, 13
	static const uint8_t reordered[] = {1, 3, 2, 4};
	uint8_t base = seq;
	struct pdu p = next(AHEAD);
	one_pass(&p, 10 * US);
	for (unsigned k = 0; k < 4u; ++k) {
		p.seq = (uint8_t)(base + reordered[k]);
		one_pass(&p, 10 * US);
	}
	look();
	CHECK(added(0, MTM_N_MISSING) == 2u && added(0, MTM_N_BACK) == 1u, "a PDU that changed places with the next: 2 "
	      "missing and 1 back");

	// another subtype of the stream has a sequence number too, and no stamp that is read
	uint8_t frame[64] = {0x91, 0xe0, 0xf0, 0, 0, 0x12, 2, 0, 0, 0, 0, 1, 0x22, 0xf0};
	frame[14] = 0x04;               // CVF
	frame[15] = 0x80;
	frame[16] = (uint8_t)(seq + 4u);
	for (unsigned b = 0; b < 8u; ++b) {
		frame[18 + b] = (uint8_t)(SID >> (56u - 8u * b));
	}
	look();
	pass_begin(10 * US);
	dispatch(&ls, &st, frame, sizeof frame, stamp, false);
	pass_end();
	look();
	const struct mtm_fault *f = newest();
	CHECK(added(0, MTM_N_MISSING) == 4u && f->seq == frame[16] && f->kinds == 1u << MTM_MISSING &&
	      (f->have & (MTM_HAVE_PDU | MTM_HAVE_STAMP | MTM_HAVE_SLACK)) == MTM_HAVE_PDU,
	      "a PDU in another subtype: %llu missing before it, no stamp", (unsigned long long)added(0, MTM_N_MISSING));
	seq = (uint8_t)(frame[16] + 1u);

	// a stop forgets the sequence
	ordinary(2);
	pass_begin(11 * MS);
	pass_end();
	look();
	p = next(AHEAD);
	p.seq = (uint8_t)(p.seq + 80u);
	one_pass(&p, 10 * US);
	look();
	CHECK(added(0, MTM_N_MISSING) == 0u && added(0, MTM_N_BACK) == 0u, "over a stop no number is missing");
}

// ---- 2. the slack ----------------------------------------------------------------------------------------------------

// What the input's slack is made of, kept whole
static struct {
	int64_t v[4096];
	unsigned n;
} ref;

static bool same_as_ref(const struct mtm_window *w)
{
	int64_t min = INT64_MAX, max = INT64_MIN, sum = 0;
	for (unsigned k = 0; k < ref.n; ++k) {
		min = ref.v[k] < min ? ref.v[k] : min;
		max = ref.v[k] > max ? ref.v[k] : max;
		sum += ref.v[k];
	}
	return w->samples == ref.n && w->min == min && w->max == max && w->sum == sum && w->min * (int64_t)ref.n <= sum &&
	       sum <= w->max * (int64_t)ref.n;
}

// A second of every kind of PDU: those with a stamp to steer by are in, and nothing else is
static void slack(void)
{
	setup(2, 0);
	ordinary(1);
	look();
	ref.n = 0;
	const uint64_t out = slack_of(&got, 0)->left_out;        // the binding's own report
	for (unsigned report = 0; report < 20u; ++report) {
		for (unsigned k = 0; k < 400u; ++k) {
			unsigned kind = (k * 7u + report) % 40u;
			struct pdu p = next(AHEAD - 40 * US + (int64_t)((k * 7919u + report * 104729u) % 80000u));
			p.tu = kind == 1u;
			p.tv = kind != 2u;
			p.channels = kind == 3u ? 4 : 8;
			p.slack = kind == 4u ? 9 * MS : kind == 5u ? -30 * US : p.slack;
			if (k % 10u != 0u) {
				pass_begin(10 * US);
				pass_end();
				continue;
			}
			one_pass(&p, 10 * US);
			if (kind == 0u || kind > 4u) {
				ref.v[ref.n++] = p.slack;
			}
		}
		look();
	}
	const struct mtm_stat *s = slack_of(&got, 0);
	CHECK(same_as_ref(&s->window[MTM_1S]) && same_as_ref(&slack_of(&got, 1)->window[MTM_1S]) && s->left_out == out &&
	      s->window[MTM_1S].covered_us == 1000000u && s->window[MTM_1S].min < 0,
	      "a second with PDUs without tv, with tu, in another format, too early and past: %u slacks as the reference has "
	      "them, least %lld, most %lld us", s->window[MTM_1S].samples, (long long)s->window[MTM_1S].min / 1000,
	      (long long)s->window[MTM_1S].max / 1000);
	CHECK(got.stat[MTM_LISTENER_DELAY].window[MTM_1S].samples == 8000u && got.stat[MTM_LISTENER_DELAY].window[MTM_1S].max == 10 * US &&
	      got.stat[MTM_LISTENER_DELAY].window[MTM_1S].sum == 80 * MS && got.stat[MTM_LISTENER_DRAIN].window[MTM_1S].min == 0 &&
	      got.stat[MTM_LISTENER_DRAIN].window[MTM_1S].max == 1 && got.stat[MTM_LISTENER_DRAIN].window[MTM_1S].sum == 800,
	      "its 8000 passes: each one's delay, and 0 to 1 PDUs found");
}

// Four inputs on four streams: each one's slack is its own
static void slack_of_each(void)
{
	setup(4, 0);
	for (unsigned i = 1; i < 4u; ++i) {
		bind_input(i, SID + i);
	}
	look();
	pass_begin(10 * US);
	for (unsigned i = 0; i < 4u; ++i) {
		struct pdu p = {.seq = 7, .slack = AHEAD + 1000 * i + 7, .tv = true, .channels = 8, .stream = i};
		receive(&p);
	}
	pass_end();
	look();
	bool own = true;
	for (unsigned i = 0; i < 4u; ++i) {
		own = own && slack_of(&got, i)->samples - slack_of(&before, i)->samples == 1u;
	}
	const struct mtm_listener_report *r = &last_report;
	for (unsigned i = 0; i < 4u; ++i) {
		own = own && r->n[i] == 1u && r->sum[i] == AHEAD + 1000 * i + 7 && r->min[i] == r->sum[i] && r->max[i] == r->sum[i];
	}
	CHECK(own, "4 inputs on 4 streams, to the ns: the slack of each is its own PDU's");
}

// ---- 3. a late PDU ---------------------------------------------------------------------------------------------------

struct late_case {
	const char *what;
	bool held, tu;
	int64_t slack, delay;
	long takes;
	unsigned guard;
	unsigned tests;                 // that find it, none: it is not late
	int64_t deficit;
	unsigned by;
};

#define HELD (1u << MTM_TEST_HELD)
#define IDLE (1u << MTM_TEST_IDLE)
#define SHORT (1u << MTM_TEST_SHORT)

static void late_pdu(const struct late_case *c)
{
	setup(1, c->guard);
	ordinary(20);                   // on the media clock, so that one off it is held
	if (c->held) {
		// past the PDU's frames, or idle: then the test of a held one does not ask
		atomic_store(&out.running, (c->tests & HELD) != 0u);
		atomic_store(&out.next, INT64_MAX / 2);
	}
	look();
	struct pdu p = next(c->slack);
	p.tu = c->tu;
	if (!c->held) {
		// placed anew: its own time is where the stream now is
		st.in[0].on_clock = 0;
	}
	write_takes = c->takes;
	one_pass(&p, c->delay);
	look();
	const struct mtm_fault *f = newest();
	uint64_t tests = added(0, MTM_N_TEST) | added(0, MTM_N_TEST + 1u) << 1 | added(0, MTM_N_TEST + 2u) << 2;
	uint64_t by = added(0, MTM_N_LATE_COVERS) + added(0, MTM_N_LATE_SHORT) + added(0, MTM_N_LATE_UNKNOWN);
	bool late = c->tests != 0u;
	bool record = !late || (f->tests == c->tests && f->deficit_ns == c->deficit && f->slack_ns == c->slack &&
				f->delay_ns == c->delay && f->written == (int32_t)c->takes && f->stamp == last_stamp &&
				(f->have & (MTM_HAVE_LATE | MTM_HAVE_DELAY)) == (MTM_HAVE_LATE | MTM_HAVE_DELAY));
	CHECK(tests == c->tests && by == (late ? 1u : 0u) && (!late || added(0, c->by) == 1u) && record &&
	      st.in[0].rep.late_timestamp == by,
	      "%s: tests %llu, short of %lld us, the delay %s", c->what, (unsigned long long)tests,
	      late ? (long long)f->deficit_ns / 1000 : 0ll,
	      added(0, MTM_N_LATE_COVERS) != 0u ? "covers it" : late ? "is shorter" : "not asked");
}

static void late(void)
{
	static const struct late_case cases[] = {
		{"held, its time past by 40 us, a wake 30 us late", true, false, -40 * US, 30 * US, FRAMES, 0, HELD, 40 * US,
		 MTM_N_LATE_SHORT},
		{"held, and a wake 40 us late", true, false, -40 * US, 40 * US, FRAMES, 0, HELD, 40 * US, MTM_N_LATE_COVERS},
		{"held, not all of it taken: the guard on top", true, false, -40 * US, 50 * US, 2, 0, HELD | SHORT, 40 * US + GUARD,
		 MTM_N_LATE_SHORT},
		{"a short write within the guard", false, false, 10 * US, 11 * US, 0, 0, SHORT, GUARD - 10 * US, MTM_N_LATE_COVERS},
		{"a short write within a guard of 4 frames", false, false, 70 * US, 12 * US, 5, 4, SHORT, 4000000000ll / 48000 - 70 * US,
		 MTM_N_LATE_SHORT},
		{"a short write, stamped with tu", false, true, 10 * US, 5 * US, 3, 0, SHORT, GUARD - 10 * US, MTM_N_LATE_SHORT},
		{"a short write past the guard", false, false, 30 * US, 5 * US, 3, 0, 0, 0, 0},
		{"the playout idle, its time past by 260 us", false, false, -260 * US, 8 * US, -1, 0, IDLE, 10 * US, MTM_N_LATE_SHORT},
		{"the playout idle, past by 250 us", false, false, -250 * US, 9 * US, -1, 0, 0, 0, 0},
		{"held and idle: the time past is more", true, false, -300 * US, 300 * US, -1, 0, HELD | IDLE, 300 * US,
		 MTM_N_LATE_COVERS},
		{"held on an idle playout: late by the idle's test alone", true, false, -260 * US, 8 * US, -1, 0, IDLE, 10 * US,
		 MTM_N_LATE_SHORT},
	};
	for (unsigned k = 0; k < sizeof cases / sizeof cases[0]; ++k) {
		late_pdu(&cases[k]);
	}

	// between the two there is no answer: the delay can be measured up to 1 us short
	static const struct { int64_t delay; unsigned by; } near[] = {
		{10 * US, MTM_N_LATE_COVERS}, {10 * US - 1, MTM_N_LATE_UNKNOWN}, {9 * US, MTM_N_LATE_UNKNOWN},
		{9 * US - 1, MTM_N_LATE_SHORT}};
	for (unsigned k = 0; k < 4u; ++k) {
		setup(1, 0);
		ordinary(20);
		look();
		st.in[0].on_clock = 0;
		write_takes = 0;
		struct pdu p = next(GUARD - 10 * US);
		one_pass(&p, near[k].delay);
		look();
		CHECK(added(0, near[k].by) == 1u && added(0, MTM_N_LATE_COVERS) + added(0, MTM_N_LATE_SHORT) +
		      added(0, MTM_N_LATE_UNKNOWN) == 1u, "short of 10 us with a delay of %lld ns: count %u", (long long)near[k].delay,
		      near[k].by);
	}

	// whose delay is not known
	setup(1, 0);
	ordinary(20);
	look();
	write_takes = 0;
	struct pdu p = next(10 * US);
	pass_begin(50 * US);
	receive(&p);
	st.tm.delay_ns = TM_NO_DELAY;   // a second look into the ring
	p.seq = seq;
	receive(&p);
	pass_end();
	look();
	CHECK(added(0, MTM_N_LATE_COVERS) == 1u && added(0, MTM_N_LATE_UNKNOWN) == 1u, "a second drain in one pass: unknown");
	clock_now.jumps++;
	p.seq = seq;
	one_pass(&p, 50 * US);
	look();
	CHECK(added(0, MTM_N_LATE_UNKNOWN) == 1u && added(0, MTM_N_LATE_COVERS) == 0u && newest()->seq == p.seq &&
	      (newest()->have & (MTM_HAVE_STAMP | MTM_HAVE_DELAY | MTM_HAVE_SLACK | MTM_TIME_SURE | MTM_AFTER_STEP)) ==
		      (MTM_HAVE_STAMP | MTM_AFTER_STEP),
	      "nor when gPTP time stepped in its report: unknown, and its record holds no time but the stamp");
	write_takes = FRAMES;
}

// ---- 4. a discontinuity ----------------------------------------------------------------------------------------------

static bool left_out(unsigned source, unsigned reports)
{
	return got.stat[source].left_out - before.stat[source].left_out == reports;
}

static void cuts(void)
{
	setup(3, 0);
	const struct {
		const char *what;
		int64_t gptp;
		uint32_t jumps;
		unsigned out;
	} steps[] = {{"a step that was counted", 30 * US, 1, 1}, {"one of +1.7 ms, not counted", 1700 * US, 0, 1},
		     {"one of -1.7 ms, not counted", -1700 * US, 0, 1}, {"a slew of 1.4 ms", 1400 * US, 0, 0}};
	for (unsigned k = 0; k < 4u; ++k) {
		ordinary(5);
		look();
		ordinary(1);
		clock_now.gptp += steps[k].gptp;
		clock_now.jumps += steps[k].jumps;
		ordinary(2);
		look();
		bool every = left_out(MTM_LISTENER_DELAY, steps[k].out) && left_out(MTM_LISTENER_DRAIN, 0);
		for (unsigned i = 0; i < 3u; ++i) {
			every = every && left_out(MTM_LISTENER_SLACK + i, steps[k].out) &&
				slack_of(&got, i)->samples - slack_of(&before, i)->samples == (steps[k].out ? 0u : 3u);
		}
		ordinary(2);
		look();
		every = every && left_out(MTM_LISTENER_SLACK, 0) && left_out(MTM_LISTENER_DELAY, 0);
		CHECK(every, "%s: the report it is in is left out %u times, on every input and of the delay, and the next is in",
		      steps[k].what, steps[k].out);
	}

	bind_input(1, SID);
	ordinary(2);
	look();
	CHECK(left_out(MTM_LISTENER_SLACK, 0) && left_out(MTM_LISTENER_SLACK + 1u, 1) && left_out(MTM_LISTENER_SLACK + 2u, 0) &&
	      left_out(MTM_LISTENER_DELAY, 0), "input 1 bound again: its report is left out, the others' are in");
	bind_input(2, SID + 1u);        // another stream, which does not come
	look();
	struct pdu p = next(AHEAD);
	p.mr = !p.mr;
	one_pass(&p, 10 * US);
	look();
	CHECK(left_out(MTM_LISTENER_SLACK, 1) && left_out(MTM_LISTENER_SLACK + 1u, 1) && left_out(MTM_LISTENER_SLACK + 2u, 0),
	      "an mr toggle: the report of the inputs it reaches");
	st.tm.cuts |= MTM_CUT_ALL;
	ordinary(1);
	look();
	CHECK(left_out(MTM_LISTENER_SLACK, 1) && left_out(MTM_LISTENER_DELAY, 1) && left_out(MTM_LISTENER_DRAIN, 1),
	      "the loop takes its core: all of the report");
}

// ---- 5. the records --------------------------------------------------------------------------------------------------

static void records(void)
{
	setup(1, 0);
	ordinary(20);
	look();
	write_takes = 0;
	for (unsigned k = 0; k < 7u; ++k) {
		struct pdu p = next(10 * US);
		one_pass(&p, 10 * US);
	}
	look();
	CHECK(got.listener.by_kind[MTM_LATE] == 7u && got.listener.delivered == MTM_FAULTS_A_REPORT &&
	      got.listener.not_delivered == 3u && got.listener.first[0].seq == (uint8_t)(seq - 7u),
	      "7 late PDUs in a report: 7 counted, the first %llu in records", (unsigned long long)got.listener.delivered);
	struct pdu p = next(10 * US);
	p.seq += 2u;
	one_pass(&p, 10 * US);
	look();
	const struct mtm_fault *f = newest();
	CHECK(got.listener.delivered == 5u && f->kinds == 1u << MTM_MISSING && f->missed == 2u &&
	      got.listener.by_kind[MTM_LATE] == 8u && got.listener.not_delivered == 4u && added(0, MTM_N_LATE_SHORT) +
	      added(0, MTM_N_LATE_COVERS) + added(0, MTM_N_LATE_UNKNOWN) == 1u,
	      "one more, with 2 missing before it: a record of the gap, the late PDU only counted");
	write_takes = FRAMES;
	p = next(9 * MS);
	one_pass(&p, 10 * US);
	look();
	CHECK(got.listener.by_kind[MTM_EARLY] == 1u && newest()->kinds == 1u << MTM_EARLY &&
	      newest()->presentation_ns == stamp + 9 * MS, "an early one leaves its record");

	setup(4, 0);
	ordinary(20);
	pass_begin(20 * US);
	p = next(AHEAD);
	p.seq = (uint8_t)(seq + 1u);
	receive(&p);
	pass_end();
	look();
	f = &got.listener.first[0];
	CHECK(got.listener.delivered == 1u && got.listener.not_delivered == 3u && got.listener.by_kind[MTM_MISSING] == 4u,
	      "a loss on 4 inputs at once: one record, 3 more only counted");
	CHECK(f->stream_id == SID && f->index == 0u && f->seq == (uint8_t)(seq - 1u) && f->stamp == last_stamp &&
	      f->presentation_ns == stamp + AHEAD && f->gptp_ns == stamp && f->slack_ns == AHEAD && f->delay_ns == 20 * US &&
	      (f->have & MTM_TIME_SURE) != 0u && (f->have & (MTM_HAVE_LATE | MTM_HAVE_WAKE)) == 0u,
	      "a record says which PDU: input %u, sequence %u", f->index, f->seq);

	setup(1, 0);
	ordinary(20);
	look();
	pass_begin(11 * MS);
	pass_end();
	look();
	f = newest();
	CHECK(got.listener.by_kind[MTM_STOPPED] == 1u && got.listener.delivered == 1u && f->kinds == 1u << MTM_STOPPED &&
	      f->stream_id == SID && f->gptp_ns == stamp &&
	      (f->have & (MTM_HAVE_STREAM | MTM_HAVE_PDU | MTM_HAVE_STAMP | MTM_HAVE_SLACK)) == MTM_HAVE_STREAM,
	      "an input that stops leaves a record without a PDU");
	pass_begin(10 * US);
	pass_end();
	look();
	CHECK(got.listener.by_kind[MTM_STOPPED] == 1u && got.listener.delivered == 1u, "and one only");

	ordinary(1);
	p = next(AHEAD);
	p.tu = true;
	p.seq = (uint8_t)(seq + 5u);
	one_pass(&p, 10 * US);
	look();
	CHECK((newest()->have & (MTM_HAVE_STAMP | MTM_TIME_SURE)) == MTM_HAVE_STAMP, "a PDU with tu: its time is not sure");
	p.tu = false;
	p.tv = false;
	p.seq = (uint8_t)(seq + 9u);
	one_pass(&p, 10 * US);
	look();
	CHECK(newest()->seq == p.seq &&
	      (newest()->have & (MTM_HAVE_PDU | MTM_HAVE_STAMP | MTM_HAVE_SLACK | MTM_TIME_SURE)) == MTM_HAVE_PDU,
	      "and one without tv has no time at all");
}

// ---- 6. no delay ------------------------------------------------------------------------------------------------------

static void no_delay(void)
{
	setup(2, 0);
	ordinary(20);
	look();
	st.in[0].on_clock = st.in[1].on_clock = 0;
	write_takes = 0;
	advance(TICK);
	tm_pass_begin(&ls.cfg, &st);          // and no drain of the ring: a change of the bindings, or the packet socket
	stamp = clock_now.gptp;
	struct pdu p = next(10 * US);
	receive(&p);
	look();
	CHECK(added(0, MTM_N_LATE_UNKNOWN) == 1u && added(1, MTM_N_LATE_UNKNOWN) == 1u &&
	      (newest()->have & (MTM_HAVE_LATE | MTM_HAVE_DELAY | MTM_HAVE_SLACK)) == (MTM_HAVE_LATE | MTM_HAVE_SLACK) &&
	      got.stat[MTM_LISTENER_DELAY].samples == before.stat[MTM_LISTENER_DELAY].samples,
	      "a late PDU outside a drain: unknown, its record without a delay, and no pass is measured");
	write_takes = FRAMES;
}

// ---- 7. everything at once ---------------------------------------------------------------------------------------------

static void worst_pass(void)
{
	setup(4, 0);
	ordinary(20);
	look();
	write_takes = 0;
	pass_begin(20 * US);            // longer than what the PDUs are short of
	clock_reads = 0;
	const uint64_t records = atomic_load(&mtm_listener.faults.head);
	for (unsigned k = 0; k < 300u; ++k) {
		struct pdu p = next(10 * US);
		p.mr = !p.mr;
		p.seq = (uint8_t)(p.seq + 1u);
		receive(&p);
	}
	const bool settled = atomic_load(&mtm_listener.faults.head) != records || st.tm.notes != TM_NOTES;
	pass_end();
	unsigned pass_reads = clock_reads;
	look();
	write_takes = FRAMES;
	CHECK(pass_reads == 0u && got.listener.by_kind[MTM_LATE] == 1200u && got.listener.by_kind[MTM_MISSING] == 1200u &&
	      got.listener.delivered == 1u && got.listener.not_delivered == 2399u && left_out(MTM_LISTENER_SLACK, 1),
	      "300 PDUs of 4 inputs in a pass, each with a gap, an mr toggle and late: no clock read, one record, %llu counted",
	      (unsigned long long)got.listener.not_delivered);
	CHECK(!settled, "and none of them was looked into before the last PDU");
	bool own = true;
	uint64_t looked_into = 0;
	for (unsigned i = 0; i < 4u; ++i) {
		uint64_t why = added(i, MTM_N_LATE_COVERS) + added(i, MTM_N_LATE_SHORT);
		own = own && why + added(i, MTM_N_LATE_UNKNOWN) == st.in[i].rep.late_timestamp && added(i, MTM_N_MISSING) == 300u &&
		      st.in[i].rep.seq_mismatch == 300u;
		looked_into += why;
	}
	CHECK(own && looked_into == TM_NOTES / 2u && st.tm.notes == 0u,
	      "every input's totals are the listener's own; of its 1200 late PDUs the cause of the first %llu is known",
	      (unsigned long long)looked_into);
}

// Inputs that stop, by each way to it: the record has the reading that the pass took anyway
static void stops(void)
{
	setup(4, 0);
	ordinary(20);
	look();
	pass_begin(12 * MS);
	clock_reads = 0;
	pass_end();
	unsigned reads = clock_reads;
	look();
	CHECK(reads == 0u && got.listener.by_kind[MTM_STOPPED] == 4u && newest()->gptp_ns == stamp,
	      "4 inputs stop in a pass: %u clock readings", reads);

	for (unsigned way = 0; way < 2u; ++way) {
		setup(1, 0);
		ordinary(20);
		look();
		pass_begin(12 * MS);
		clock_reads = 0;
		struct pdu p = next(way == 0u ? AHEAD : 9 * MS);
		p.channels = way == 0u ? 4 : 8;
		receive(&p);
		reads = clock_reads;
		pass_end();
		look();
		CHECK(reads == 0u && got.listener.by_kind[MTM_STOPPED] == 1u,
		      "an input stops at a PDU %s: %u clock readings", way == 0u ? "of another format" : "too early", reads);
	}
}

// Past the notes: each kind of fault by itself, and the totals still the listener's own
static void full_notes(void)
{
	setup(1, 0);
	ordinary(20);
	look();
	const uint64_t mismatch = st.in[0].rep.seq_mismatch, late_is = st.in[0].rep.late_timestamp;
	write_takes = 0;
	pass_begin(10 * US);
	for (unsigned k = 0; k < 40u; ++k) {
		struct pdu p = next(k % 4u == 3u ? 9 * MS : 10 * US);
		p.seq = (uint8_t)(p.seq + (k % 4u == 1u ? 3u : k % 4u == 2u ? 200u : 0u));
		receive(&p);
	}
	pass_end();
	look();
	write_takes = FRAMES;
	const uint64_t *kind = got.listener.by_kind;
	CHECK(kind[MTM_LATE] == 30u && kind[MTM_LATE] == st.in[0].rep.late_timestamp - late_is && kind[MTM_EARLY] == 10u &&
	      kind[MTM_MISSING] == 10u && kind[MTM_BACK] == 10u && kind[MTM_MISSING] + kind[MTM_BACK] == st.in[0].rep.seq_mismatch - mismatch &&
	      added(0, MTM_N_MISSING) == 30u && added(0, MTM_N_BACK) == 10u && got.listener.delivered == 1u &&
	      got.listener.not_delivered == 59u,
	      "60 faults of every kind in a pass, over its %u notes: all counted, %llu without a record", TM_NOTES,
	      (unsigned long long)got.listener.not_delivered);
}

// ---- 8. reports in passes that follow each other ------------------------------------------------------------------------

// As the loop's top does it: what waits is handed over, then the next is made. A clock step makes one due at any time
static void reports_in_a_row(void)
{
	setup(1, 0);
	ordinary(20);
	look();
	const uint32_t from = mtm_serial(&mtm_listener.reports);
	for (unsigned k = 0; k < 5u; ++k) {
		pass_begin(10 * US);
		for (unsigned j = 0; j <= k; ++j) {
			struct pdu p = next(AHEAD + (int64_t)k);
			receive(&p);
		}
		mtm_delay(&st.tm.drains, delay);
		mtm_drain(&st.tm.drains, found);
		clock_now.jumps++;
		tm_pass_begin(&ls.cfg, &st);
		tm_report(&st, &clock_now, 0);
	}
	bool one_waits = st.tm.made && mtm_serial(&mtm_listener.reports) == from + 4u;
	tm_pass_begin(&ls.cfg, &st);
	bool own = mtm_serial(&mtm_listener.reports) == from + 5u && !st.tm.made;
	for (unsigned k = 0; k < 5u; ++k) {
		struct mtm_listener_report r;
		own = own && mtm_take(&mtm_listener.reports, from + k, &r, sizeof r) && r.at.serial == from + k && r.n[0] == k + 1u &&
		      r.min[0] == AHEAD + (int64_t)k && r.max[0] == r.min[0] && r.at.jumps == clock_now.jumps - 4u + k;
	}
	CHECK(one_waits && own, "5 reports made in 5 passes that follow each other: none lost, each with its own pass, in order");
	look();
	CHECK(got.stat[MTM_LISTENER_SLACK].lost == 0u, "and the main thread misses none");
}

// A pass in which a report closes, after gPTP time stepped: a PDU that waited over a change of the bindings comes before
// the report is made, any other one after it
static void at_a_report(bool before_it)
{
	setup(2, 0);
	ordinary(20);
	look();
	advance(TICK - mono_now % TICK);
	tm_pass_begin(&ls.cfg, &st);
	clock_now.jumps++;
	if (!before_it) {
		tm_report(&st, &clock_now, 0);
	}
	stamp = clock_now.gptp;
	struct pdu p = next(AHEAD);
	p.seq = (uint8_t)(p.seq + 2u);
	receive(&p);
	if (before_it) {
		tm_report(&st, &clock_now, 0);
	}
	pass_end();
	ordinary(2);
	look();
	const unsigned times = MTM_HAVE_SLACK | MTM_TIME_SURE | MTM_AFTER_STEP;
	CHECK(newest()->seq == p.seq && (newest()->have & times) == (before_it ? MTM_AFTER_STEP : MTM_HAVE_SLACK | MTM_TIME_SURE),
	      "a fault %s the report with the step is made: its times are %s", before_it ? "before" : "after",
	      before_it ? "gone" : "sure");
}

// ---- 9. no socket ---------------------------------------------------------------------------------------------------------

static void no_socket(void)
{
	setup(4, 0);
	ls.cfg.ifname = "none such";
	struct milan_media_listener l[MILAN_MEDIA_MAX_AAF];
	memset(l, 0, sizeof l);
	(void)listener_main(&ls);
	listener_report(&ls, l);
	bool absent = true;
	for (unsigned i = 0; i < 4u; ++i) {
		absent = absent && l[i].align_min_ns == INT32_MAX && l[i].align_max_ns == INT32_MIN;
	}
	CHECK(absent, "without a socket no input has a presentation error, not one of 0");
}

int main(void)
{
	media_diagnostics = true;
	snprintf(media_name, sizeof media_name, "/milan-listener-tm-%d", (int)getpid());
	sequence();
	slack();
	slack_of_each();
	late();
	cuts();
	records();
	no_delay();
	worst_pass();
	stops();
	full_notes();
	reports_in_a_row();
	at_a_report(true);
	at_a_report(false);
	no_socket();
	media_tm_remove(media_name);
	printf("test_listener_tm: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
