// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_listener_tm.c - what the listener's thread measures of its inputs (media_tm.h), through listener.c's own code as
// listener_tm.c builds it: PDUs go through dispatch(), bindings through follow(), on a clock and with a playout that
// this test sets. Each check reads the block, as the exporter does.
//
//   1. The sequence: missing numbers and steps back, for AAF and for another subtype; none over a stop.
//   2. The slack: of the PDUs the input is placed and steered by, and of no other.
//   3. A late PDU: each test that finds it, alone and together, and whether the listener's delay covers it.
//   4. A discontinuity: a step of gPTP time cuts every input's windows, a new binding or an mr toggle its own only.
//   5. The records: which PDU, one for a run of late or early ones, two a pass at most, one of a stop without a PDU.
//   6. How many PDUs a pass found.
//   7. The PDUs that waited over a change of the bindings: in no pass, and nothing of the pass before in their records.
//   8. The main thread in the middle of a PDU: it sees all of it later, or nothing yet.
//   9. A burst in one pass costs one reading of the clock and one bucket an input, however long it is.

#define _GNU_SOURCE
#include "../src/gptp_time.h"
#include "../src/media.h"
#include "../src/playout.h"

static struct gptp_reading clock_now;   // what the listener's clock reads
static int64_t mono_now;                // and CLOCK_MONOTONIC
static unsigned mono_reads;
static long write_takes;                // what the playout takes of a PDU's frames, -1: it is idle

static struct gptp_reading test_gptp_read(const struct gptp_time *g)
{
	(void)g;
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
#define milan_mono_ns() (mono_reads++, mono_now)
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

static void look(void)
{
	char name[96];
	before = got;
	mtm_listener.report_ns = mono_now;
	mtm_end(&mtm_listener);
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
	clock_now = (struct gptp_reading){.gptp = T0, .mono_raw = 5000 * MS, .jumps = 3};
	mono_now = 7000 * MS;
	write_takes = FRAMES;
	struct mtm_settings set = {.inputs = inputs, .guard_ns = playout_lead_ns(&out.cfg), .stop_ns = ls.cfg.interrupt_ns};
	if (!media_tm_start(media_name, &set, say)) {
		perror("the block");
		exit(1);
	}
	st.tm.stamp = clock_now;
	mtm_begin(&mtm_listener, mono_now);
	for (unsigned i = 0; i < inputs; ++i) {
		bind_input(i, SID);
	}
	look();
}

static void advance(int64_t ns)
{
	clock_now.gptp += ns;
	clock_now.mono_raw += ns;
	mono_now += ns;
}

// ---- a pass: the tick, `delay` later the ring's first receive stamp

static int64_t stamp;

static void pass_begin(int64_t delay)
{
	advance(TICK - mono_now % TICK);
	mtm_pass(&mtm_listener);
	int64_t due = mono_now;
	tm_pass_begin(&ls.cfg, &st);
	advance(delay);
	stamp = tm_stamp(&ls.cfg, &st);
	tm_drain(&st, due);
}

static void pass_end(void)
{
	interruptions(&ls, &st, stamp);
	tm_pass_end(&ls.cfg, &st, stamp, true);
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
	seq = (uint8_t)(p->seq + 1u);
	mr = p->mr;
}

static struct pdu next(int64_t slack)
{
	return (struct pdu){.seq = seq, .slack = slack, .tv = true, .mr = mr, .channels = 8};
}

static void one_pass(const struct pdu *p, int64_t delay)
{
	pass_begin(delay);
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
		bool told = got.listener.delivered - before.listener.delivered == (fault ? 2u : 0u) &&
			    (!fault || ((f->have & MTM_HAVE_LAST_SEQ) != 0u && f->last_seq == last && f->seq == p.seq &&
					f->missed == steps[k].missing &&
					f->kinds == 1u << (steps[k].missing != 0u ? MTM_MISSING : MTM_BACK)));
		CHECK(added(0, MTM_N_MISSING) == steps[k].missing && added(0, MTM_N_BACK) == steps[k].back &&
		      added(1, MTM_N_MISSING) == steps[k].missing && told,
		      "a step of %u: %llu missing, %llu back, on both inputs; its records say so", steps[k].step,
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

static void slack(void)
{
	static const int64_t v[] = {1500 * US, 1480 * US, -30 * US, 0, 1999 * US};
	int64_t sum = 0;
	setup(2, 0);
	ordinary(1);
	look();
	for (unsigned k = 0; k < sizeof v / sizeof v[0]; ++k) {
		struct pdu p = next(v[k]);
		one_pass(&p, 10 * US);
		sum += v[k];
	}
	look();
	const struct mtm_stat *s = slack_of(&got, 0), *was = slack_of(&before, 0);
	CHECK(s->samples - was->samples == 5u && s->sum - was->sum == sum && s->left_out == 0u &&
	      memcmp(&got.stat[MTM_LISTENER_SLACK + 1u].samples, &s->samples, 3u * sizeof s->samples) == 0,
	      "each PDU's slack, its sign too, on both inputs: %llu, %lld ns together",
	      (unsigned long long)(s->samples - was->samples), (long long)(s->sum - was->sum));

	struct pdu not[] = {next(AHEAD), next(AHEAD), next(AHEAD), next(9 * MS)};
	not[0].tv = false;
	not[1].tu = true;
	not[2].channels = 4;
	uint64_t early = got.listener.by_kind[MTM_EARLY];
	uint64_t rx = st.in[0].rep.frames_rx;
	look();
	for (unsigned k = 0; k < 4u; ++k) {
		not[k].seq = seq;
		one_pass(&not[k], 10 * US);
	}
	look();
	CHECK(slack_of(&got, 0)->samples == slack_of(&before, 0)->samples && st.in[0].rep.frames_rx - rx == 2u &&
	      got.listener.by_kind[MTM_EARLY] - early == 2u && added(0, MTM_N_MISSING) == 0u,
	      "none of a PDU without tv, with tu, in another format, or too early, which is a fault of its own");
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
		const struct mtm_stat *s = slack_of(&got, i), *b = slack_of(&before, i);
		own = own && s->samples - b->samples == 1u && s->sum - b->sum == AHEAD + 1000 * i + 7;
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
		atomic_store(&out.running, true);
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
		{"a short write within a guard of 4 frames", false, false, 70 * US, 13 * US, 5, 4, SHORT, 4000000000ll / 48000 - 70 * US,
		 MTM_N_LATE_SHORT},
		{"a short write, stamped with tu", false, true, 10 * US, 5 * US, 3, 0, SHORT, GUARD - 10 * US, MTM_N_LATE_SHORT},
		{"a short write past the guard", false, false, 30 * US, 5 * US, 3, 0, 0, 0, 0},
		{"the playout idle, its time past by 260 us", false, false, -260 * US, 9 * US, -1, 0, IDLE, 10 * US, MTM_N_LATE_SHORT},
		{"the playout idle, past by 250 us", false, false, -250 * US, 9 * US, -1, 0, 0, 0, 0},
		{"held and idle: the time past is more", true, false, -300 * US, 300 * US, -1, 0, HELD | IDLE, 300 * US,
		 MTM_N_LATE_COVERS},
	};
	for (unsigned k = 0; k < sizeof cases / sizeof cases[0]; ++k) {
		late_pdu(&cases[k]);
	}

	// whose delay is not known
	setup(1, 0);
	ordinary(20);
	look();
	write_takes = 0;
	struct pdu p = next(10 * US);
	pass_begin(50 * US);
	receive(&p);
	stamp = tm_stamp(&ls.cfg, &st);
	tm_drain(&st, mono_now - 50 * US);
	p.seq = seq;
	receive(&p);
	pass_end();
	look();
	CHECK(added(0, MTM_N_LATE_COVERS) == 1u && added(0, MTM_N_LATE_UNKNOWN) == 1u &&
	      got.stat[MTM_LISTENER_DELAY].samples - before.stat[MTM_LISTENER_DELAY].samples == 1u,
	      "a second drain in one pass: its delay is not known, and not measured");
	tm_backlog(&ls.cfg, &st);       // no tick drains these
	p.seq = seq;
	receive(&p);
	clock_now.jumps++;
	p.seq = (uint8_t)(p.seq + 2u);  // a loss before it: it leaves a record, though the one before was late too
	one_pass(&p, 50 * US);
	look();
	CHECK(added(0, MTM_N_LATE_UNKNOWN) == 2u, "nor over a change of the bindings, nor when gPTP time stepped in it");
	CHECK(newest()->seq == p.seq && (newest()->have & (MTM_HAVE_STAMP | MTM_TIME_SURE)) == MTM_HAVE_STAMP,
	      "and that one's time is not sure");
}

// ---- 4. a discontinuity ----------------------------------------------------------------------------------------------

static void cuts(void)
{
	setup(3, 0);
	uint32_t was[MTM_SOURCES], is[MTM_SOURCES];
	const struct {
		const char *what;
		int64_t gptp;
		uint32_t jumps;
		bool cut;
	} steps[] = {{"a step that was counted", 30 * US, 1, true}, {"one of +1.6 ms, not counted", 1600 * US, 0, true},
		     {"one of -1.6 ms, not counted", -1600 * US, 0, true}, {"a slew of 1.4 ms", 1400 * US, 0, false}};
	for (unsigned k = 0; k < 4u; ++k) {
		ordinary(5);
		look();
		clock_now.gptp += steps[k].gptp;
		clock_now.jumps += steps[k].jumps;
		ordinary(1);            // the pass that sees it
		ordinary(1);
		look();
		bool every = true;
		uint64_t out_of = 0;
		for (unsigned i = 0; i < 3u; ++i) {
			const struct mtm_stat *s = slack_of(&got, i), *b = slack_of(&before, i);
			every = every && s->generation - b->generation == (steps[k].cut ? 1u : 0u) &&
				s->left_out - b->left_out == (steps[k].cut ? 1u : 0u) &&
				s->samples - b->samples == (steps[k].cut ? 1u : 2u);
			out_of += s->left_out - b->left_out;
		}
		CHECK(every && got.stat[MTM_LISTENER_DELAY].generation == before.stat[MTM_LISTENER_DELAY].generation,
		      "%s: %llu slacks left out, the inputs' windows %s, the delay's go on", steps[k].what,
		      (unsigned long long)out_of, steps[k].cut ? "cut" : "go on");
	}

	// a full read of the ring, a step, and the next read in the same pass
	look();
	pass_begin(10 * US);
	struct pdu full = next(AHEAD);
	for (unsigned k = 0; k < 64u; ++k) {
		receive(&full);
		full.seq = seq;
	}
	clock_now.gptp += 30 * US;
	clock_now.jumps++;
	stamp = tm_stamp(&ls.cfg, &st);
	tm_drain(&st, mono_now);
	receive(&full);
	pass_end();
	look();
	CHECK(slack_of(&got, 0)->samples - slack_of(&before, 0)->samples == 64u &&
	      slack_of(&got, 0)->left_out - slack_of(&before, 0)->left_out == 1u &&
	      slack_of(&got, 0)->generation - slack_of(&before, 0)->generation == 1u,
	      "a step between two reads of one pass: the 64 slacks before it stay, the one after it is left out");

	ordinary(3);
	look();
	for (unsigned s = 0; s < MTM_SOURCES; ++s) {
		was[s] = got.stat[s].generation;
	}
	tm_loop(&st, true);
	ordinary(1);
	tm_loop(&st, true);     // each pass asks
	ordinary(1);
	look();
	bool all = true;
	for (unsigned s = MTM_LISTENER_SLACK; s < MTM_CLOCK_ERROR; ++s) {
		all = all && got.stat[s].generation - was[s] == 1u;
		was[s] = got.stat[s].generation;
	}
	CHECK(all, "the loop takes its core: every window of the listener starts anew, once");
	bind_input(1, SID);
	ordinary(2);
	look();
	bool own = true;
	for (unsigned s = 0; s < MTM_SOURCES; ++s) {
		is[s] = got.stat[s].generation;
		own = own && is[s] - was[s] == (s == MTM_LISTENER_SLACK + 1u ? 1u : 0u);
	}
	CHECK(own, "input 1 bound again: its windows start anew, the others' go on");

	bind_input(2, SID + 1u);        // another stream, which does not come
	look();
	struct pdu p = next(AHEAD);
	p.mr = !p.mr;
	one_pass(&p, 10 * US);
	look();
	CHECK(slack_of(&got, 0)->generation - slack_of(&before, 0)->generation == 1u &&
	      slack_of(&got, 1)->generation - slack_of(&before, 1)->generation == 1u &&
	      slack_of(&got, 2)->generation == slack_of(&before, 2)->generation &&
	      slack_of(&got, 0)->samples - slack_of(&before, 0)->samples == 1u,
	      "an mr toggle: the windows of the inputs it reaches start anew, with its own PDU");
}

// ---- 5. the records --------------------------------------------------------------------------------------------------

static void records(void)
{
	setup(1, 0);
	ordinary(20);
	look();
	write_takes = 0;
	for (unsigned k = 0; k < 5u; ++k) {
		struct pdu p = next(10 * US);
		one_pass(&p, 10 * US);
	}
	look();
	CHECK(got.listener.by_kind[MTM_LATE] == 5u && got.listener.delivered == 1u, "5 late PDUs in a row: %llu counted, one "
	      "record", (unsigned long long)got.listener.by_kind[MTM_LATE]);
	struct pdu p = next(10 * US);
	p.seq += 2u;
	one_pass(&p, 10 * US);
	look();
	const struct mtm_fault *f = newest();
	CHECK(got.listener.delivered == 2u && f->kinds == (1u << MTM_MISSING | 1u << MTM_LATE) && f->missed == 2u,
	      "one more, with 2 missing before it: one record, of both");
	write_takes = FRAMES;
	for (unsigned k = 0; k < 4u; ++k) {
		p = next(9 * MS);
		one_pass(&p, 10 * US);
	}
	look();
	CHECK(got.listener.by_kind[MTM_EARLY] == 4u && got.listener.delivered == 3u &&
	      newest()->presentation_ns == stamp - 3 * TICK + 9 * MS, "4 early ones: one record, of the first");

	setup(4, 0);
	ordinary(20);
	pass_begin(20 * US);
	p = next(AHEAD);
	receive(&p);
	p.seq = (uint8_t)(seq + 1u);
	receive(&p);
	pass_end();
	look();
	f = &got.listener.first[1];
	CHECK(got.listener.delivered == 2u && got.listener.not_delivered == 2u && got.listener.by_kind[MTM_MISSING] == 4u,
	      "a loss on 4 inputs at once: %llu records, %llu more only counted", (unsigned long long)got.listener.delivered,
	      (unsigned long long)got.listener.not_delivered);
	CHECK(f->stream_id == SID && f->index == 1u && f->seq == (uint8_t)(seq - 1u) && f->stamp == last_stamp &&
	      f->presentation_ns == stamp + AHEAD && f->gptp_ns == stamp && f->slack_ns == AHEAD && f->delay_ns == 20 * US &&
	      f->pass_pdus == 2u && (f->have & MTM_TIME_SURE) != 0u && (f->have & (MTM_HAVE_LATE | MTM_HAVE_WAKE)) == 0u,
	      "a record says which PDU: input %u, sequence %u, the 2nd of its pass", f->index, f->seq);

	setup(1, 0);
	ordinary(20);
	look();
	pass_begin(11 * MS);
	pass_end();
	look();
	f = newest();
	CHECK(got.listener.by_kind[MTM_STOPPED] == 1u && got.listener.delivered == 1u && f->kinds == 1u << MTM_STOPPED &&
	      f->stream_id == SID && f->gptp_ns == stamp && f->pass_pdus == 0u &&
	      (f->have & (MTM_HAVE_STREAM | MTM_HAVE_PDU | MTM_HAVE_STAMP | MTM_HAVE_SLACK)) == MTM_HAVE_STREAM,
	      "an input that stops leaves a record without a PDU");
	pass_begin(10 * US);
	pass_end();
	look();
	CHECK(got.listener.by_kind[MTM_STOPPED] == 1u && got.listener.delivered == 1u, "and one only");

	p = next(AHEAD);
	p.tu = true;
	p.seq += 5u;
	ordinary(1);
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

	// a run of late ones, and a new binding in it
	setup(1, 0);
	ordinary(20);
	write_takes = 0;
	for (unsigned k = 0; k < 4u; ++k) {
		if (k == 2u) {
			bind_input(0, SID);
		}
		p = next(10 * US);
		one_pass(&p, 10 * US);
		look();
		CHECK(got.listener.by_kind[MTM_LATE] == k + 1u && got.listener.delivered == 1u + k / 2u,
		      "late PDU %u, %s binding: %llu records", k + 1u, k < 2u ? "one" : "a new", (unsigned long long)got.listener.delivered);
	}

	// and a clock step in it, seen by the next pass
	clock_now.gptp += 5 * MS;
	p = next(10 * US);
	one_pass(&p, 10 * US);
	look();
	CHECK(got.listener.delivered == 3u &&
	      (newest()->have & (MTM_AFTER_STEP | MTM_HAVE_SLACK | MTM_TIME_SURE)) == MTM_AFTER_STEP,
	      "a late PDU after a step starts a new run; its record says so and holds no slack");
	p = next(10 * US);
	one_pass(&p, 10 * US);
	look();
	CHECK(got.listener.delivered == 3u && got.listener.by_kind[MTM_LATE] == 6u, "the next one belongs to that run");
	write_takes = FRAMES;
}

// ---- 6. the PDUs of a pass -------------------------------------------------------------------------------------------

static void pass_pdus(void)
{
	static const unsigned n[] = {0, 1, 2, 3, 7, 300};
	setup(2, 0);
	bind_input(1, 0);
	dpb.sinks[1].listening = 0;
	dpb.sinks[1].bound = 0;
	dpb.sinks[1].binds++;
	follow(&ls, &st);
	ordinary(1);
	look();
	for (unsigned k = 0; k < sizeof n / sizeof n[0]; ++k) {
		pass_begin(10 * US);
		for (unsigned j = 0; j < n[k]; ++j) {
			struct pdu p = next(AHEAD);
			receive(&p);
		}
		pass_end();
	}
	pass_begin(10 * US);
	tm_pass_end(&ls.cfg, &st, stamp, false);        // the packet socket's: no tick, not counted
	look();
	CHECK(added(0, MTM_N_PASS) == 1u && added(0, MTM_N_PASS + 1u) == 1u && added(0, MTM_N_PASS + 2u) == 1u &&
	      added(0, MTM_N_PASS + 3u) == 3u, "passes with 0, 1, 2 and 3 or more PDUs of an input: %llu, %llu, %llu, %llu",
	      (unsigned long long)added(0, MTM_N_PASS), (unsigned long long)added(0, MTM_N_PASS + 1u),
	      (unsigned long long)added(0, MTM_N_PASS + 2u), (unsigned long long)added(0, MTM_N_PASS + 3u));
	CHECK(added(1, MTM_N_PASS) + added(1, MTM_N_PASS + 1u) == 0u, "none for an input that is not bound");
}

// ---- 7. over a change of the bindings ---------------------------------------------------------------------------------

static void backlog(void)
{
	static const char *const steps[] = {"no step since", "a step since"};
	for (unsigned step = 0; step < 2u; ++step) {
		setup(2, 0);
		ordinary(3);
		clock_now.jumps++;
		ordinary(1);            // in the pass before, gPTP time stepped
		look();
		mtm_pass(&mtm_listener);
		stamp = clock_now.gptp; // the loop's own reading, by which the thread judges what waited
		bind_input(1, SID);
		advance(10 * US);
		clock_now.jumps += step;
		tm_backlog(&ls.cfg, &st);
		struct pdu p = next(AHEAD);
		p.seq += 2u;
		receive(&p);
		look();
		const struct mtm_fault *f = newest();
		const unsigned of_time = MTM_HAVE_SLACK | MTM_TIME_SURE | MTM_AFTER_STEP;
		bool bins = true;
		for (unsigned k = 0; k < 4u; ++k) {
			bins = bins && added(0, MTM_N_PASS + k) == 0u;
		}
		CHECK(got.listener.by_kind[MTM_MISSING] == 1u && f->pass_pdus == 1u && (f->have & MTM_HAVE_DELAY) == 0u && bins &&
		      (f->have & of_time) == (step != 0u ? MTM_AFTER_STEP : MTM_HAVE_SLACK | MTM_TIME_SURE) &&
		      f->gptp_ns == clock_now.gptp - 10 * US && slack_of(&got, 0)->left_out - slack_of(&before, 0)->left_out == step,
		      "a PDU that waited over a change of the bindings, %s: the first of no pass, its times %s", steps[step],
		      step != 0u ? "not sure" : "its own");
	}
}

// ---- 8. the main thread in the middle of a PDU -------------------------------------------------------------------------

static void roll_only(void)
{
	media_tm_roll(NULL, NULL, mono_now, clock_now.gptp);
	char name[96];
	snprintf(name, sizeof name, "%s" MEDIA_TM_SUFFIX, media_name);
	assert(shmblk_read(name, &got, sizeof got, MEDIA_TM_MAGIC, MEDIA_TM_VERSION));
}

static bool late_nowhere(void)
{
	return added(0, MTM_N_LATE_COVERS) == 0u && added(0, MTM_N_TEST + MTM_TEST_SHORT) == 0u &&
	       got.listener.by_kind[MTM_LATE] == before.listener.by_kind[MTM_LATE] &&
	       got.listener.delivered == before.listener.delivered;
}

static void in_the_middle(void)
{
	setup(1, 0);
	ordinary(20);
	look();
	before = got;
	st.in[0].on_clock = 0;
	write_takes = 0;
	pass_begin(50 * US);
	static const int32_t samples[FRAMES * 8];
	struct aaf_pdu pdu = {.stream_id = SID, .seq = seq, .tv = true, .avtp_timestamp = (uint32_t)(stamp + 10 * US),
			      .format = AAF_FORMAT_INT_32BIT, .nsr = AAF_NSR_48KHZ, .channels = 8, .data_len = sizeof samples,
			      .data = (const uint8_t *)samples};
	pdu_in(&ls, &st.in[0], &pdu, stamp);
	roll_only();
	bool nothing = late_nowhere();
	tm_pdu_done(&st.in[0], &pdu, pdu.seq, stamp);
	roll_only();
	nothing = nothing && late_nowhere();
	pass_end();
	mtm_end(&mtm_listener);
	roll_only();
	write_takes = FRAMES;
	CHECK(nothing && added(0, MTM_N_LATE_COVERS) == 1u && added(0, MTM_N_TEST + MTM_TEST_SHORT) == 1u &&
	      got.listener.by_kind[MTM_LATE] == 1u && got.listener.delivered == 1u,
	      "a late PDU, looked for twice in its midst and after the report: nothing of it, then its test, its kind and its "
	      "record together");
}

// ---- 9. a burst -------------------------------------------------------------------------------------------------------

static void burst(bool full)
{
	setup(4, 0);
	ordinary(20);
	look();
	for (unsigned k = 0; full && k < MTM_RING; ++k) {
		ordinary(1);            // the main thread takes nothing in all these reports
		mtm_listener.report_ns = mono_now;
		mtm_report(&mtm_listener);
	}
	ordinary(12);
	ordinary(1);                    // in the open buckets
	uint64_t handed = mtm_listener.counts.handed;
	uint64_t lost = mtm_listener.counts.not_delivered;
	uint32_t closed = 0;
	for (unsigned i = 0; i < 4u; ++i) {
		closed -= mtm_listener.series[i].closed.serial;
	}
	write_takes = 0;
	pass_begin(10 * US);
	mono_reads = 0;
	for (unsigned k = 0; k < 300u; ++k) {
		struct pdu p = next(10 * US);
		p.mr = !p.mr;
		p.seq = (uint8_t)(p.seq + 1u);
		if (k % 64u == 63u) {
			clock_now.jumps++;
			stamp = tm_stamp(&ls.cfg, &st);
		}
		receive(&p);
	}
	pass_end();
	write_takes = FRAMES;
	for (unsigned i = 0; i < 4u; ++i) {
		closed += mtm_listener.series[i].closed.serial;
	}
	unsigned reads = mono_reads, made = mtm_listener.pass_faults;
	handed = mtm_listener.counts.handed - handed;
	lost = mtm_listener.counts.not_delivered - lost;
	look();
	CHECK(reads == 1u && closed == 4u && made == MTM_FAULTS_A_PASS && handed == (full ? 0u : MTM_FAULTS_A_PASS) &&
	      lost == 1200u - handed && got.listener.by_kind[MTM_LATE] == 1200u,
	      "300 PDUs of 4 inputs in a pass, each with a gap, an mr toggle and late, and 4 steps, the ring %s: %u reading of the "
	      "clock, %u records made, %llu entries in the ring, %u buckets closed", full ? "full" : "free", reads, made,
	      (unsigned long long)handed, closed);
}

// ---- 10. where a window starts ----------------------------------------------------------------------------------------

// Passes up to `until`, of one PDU each, then the report that is due there
static void up_to(int64_t until)
{
	while (mono_now + TICK <= until) {
		ordinary(1);
	}
	advance(until - mono_now);
	mtm_listener.report_ns = mono_now;
	mtm_report(&mtm_listener);
	for (unsigned k = 0; k < mtm_listener.n_series + 1u; ++k) {
		mtm_pass(&mtm_listener);
	}
	look();
}

// Input 1 is bound anew, and 4 ms later input 0's sender restarts its media clock: `waited`, the thread waited in
// between; else both are of one drain. Then 20 reports.
static void window_start(bool waited, int64_t every)
{
	setup(2, 0);
	ordinary(80);
	mtm_pass(&mtm_listener);
	int64_t bound = mono_now;
	if (waited) {
		bind_input(1, SID);
		advance(4 * MS);
		tm_pass_begin(&ls.cfg, &st);
		stamp = tm_stamp(&ls.cfg, &st);
	} else {
		pass_begin(0);
		bind_input(1, SID);
		advance(4 * MS);
	}
	int64_t restart = mono_now;
	struct pdu p = next(AHEAD);
	p.mr = !p.mr;
	receive(&p);
	pass_end();
	for (int64_t k = 1; k <= 20; ++k) {
		up_to(bound + k * every);
	}
	uint32_t since = (uint32_t)((mono_now - restart) / 1000), length = slack_of(&got, 0)->window[MTM_1S].length_us;
	CHECK(length == (waited && since >= 1000000u ? since : 0u), "%u us after a restart that came 4 ms after another input's, %s: "
	      "a 1 s window of %u us", since, waited ? "and after a wait" : "in one drain", length);
}

// Just after a report and in one drain, input 1 is bound anew, a PDU comes with little slack, and then the sender's media
// clock restarts: the bucket that ends there has the PDU, which came after the end it says.
static void window_end(void)
{
	setup(2, 0);
	int64_t from = mono_now;
	for (int64_t k = 1; k <= 20; ++k) {
		up_to(from + k * 50 * MS);
	}
	struct mtm_stat was = *slack_of(&got, 0);
	ordinary(1);
	mtm_listener.report_ns = mono_now;
	mtm_report(&mtm_listener);
	pass_begin(0);
	bind_input(1, SID);
	advance(2 * US);
	struct pdu p = next(300 * US);
	receive(&p);
	advance(2 * US);
	p = next(AHEAD);
	p.mr = !p.mr;
	receive(&p);
	pass_end();
	for (unsigned k = 0; k < mtm_listener.n_series + 1u; ++k) {
		mtm_pass(&mtm_listener);
	}
	roll_only();
	struct mtm_stat is = *slack_of(&got, 0);
	CHECK(was.window[MTM_1S].length_us == 1000000u && is.samples == was.samples + 2u && is.window[MTM_1S].length_us == 0u &&
	      is.end_ns == 0, "a PDU after the end that its bucket says, %u us of slack: counted, in no window, and no age (%u us, end "
	      "%lld)", 300u, is.window[MTM_1S].length_us, (long long)is.end_ns);
	from = mono_now;
	for (int64_t k = 1; k <= 21; ++k) {
		up_to(from + k * 50 * MS);
	}
	is = *slack_of(&got, 0);
	CHECK(is.window[MTM_1S].length_us == 1000000u && is.window[MTM_1S].min > 1 * MS && is.end_ns == mono_now,
	      "a second after the next report it has both again, without that PDU: a least slack of %lld us",
	      (long long)is.window[MTM_1S].min / 1000);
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
	pass_pdus();
	backlog();
	in_the_middle();
	burst(false);
	burst(true);
	window_start(true, 50 * MS);
	window_start(true, 52 * MS);
	window_start(false, 52 * MS);
	window_end();
	media_tm_remove(media_name);
	printf("test_listener_tm: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
