// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_listener_tm.c - what the listener's thread keeps of each PDU (media_tm_thread.h), through listener.c's own code as
// listener_tm.c builds it: PDUs go through dispatch(), bindings through follow(), on a clock and with a playout that this
// test sets. What it keeps of the pass itself is test_listener_same.c's.
//
//   1. Every way out of a PDU (another format, too early, no stamp to place the first one by, and the ordinary one with
//      its verdicts: on the clock, held, held and late, late by the guard, the playout idle, placed afresh): each value is
//      the one that the PDU, the playout and the listener's own counters have.
//   2. The sequence number and the gap before it, for steps of 1 to 0.
//   3. One stream on four inputs: an entry each, in the inputs' order.
//   4. Many PDUs in a pass: the first 12 are kept, all are counted, and the entry of none is another's.
//   5. The instructions are the same for each: no clock is read.

#define _GNU_SOURCE
#include "../src/gptp_time.h"
#include "../src/media.h"
#include "../src/playout.h"

static struct gptp_reading clock_now;   // what the listener's clock reads
static unsigned clock_reads;            // of any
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
#define milan_mono_ns() (clock_reads++, 0)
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
#define AHEAD (1500 * US)               // an ordinary PDU's margin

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

static void bind_input(unsigned i)
{
	dpb.sinks[i] = (struct milan_dp_sink){.stream_id = SID, .dest_mac = DMAC, .vlan_id = 2, .listening = 1, .bound = 1,
					      .binds = dpb.sinks[i].binds + 1u, .format = 0x0205022002006000ull, .started = 1};
	follow(&ls, &st);
}

static void setup(unsigned inputs)
{
	static bool mapped;
	if (!mapped) {
		const struct mtm_settings set = {.inputs = MILAN_MEDIA_MAX_AAF};
		if (!media_tm_start(media_name, &set, NULL)) {
			perror("the ring");
			exit(1);
		}
		mapped = true;
	}
	memset(&ls, 0, sizeof ls);
	memset(&st, 0, sizeof st);
	memset(&dpb, 0, sizeof dpb);
	dpb.magic = MILAN_DP_MAGIC;
	dpb.version = MILAN_DP_VERSION;
	dpb.n_sinks = inputs;
	out.cfg.channels = 32;
	atomic_store(&out.running, true);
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
	write_takes = FRAMES;
	mtm_passes_begin(&st.tm, mtm_passes);
	for (unsigned i = 0; i < inputs; ++i) {
		bind_input(i);
	}
}

struct pdu {
	uint8_t seq;
	int64_t margin;
	bool tv, tu, mr;
	unsigned channels;
};

static uint8_t seq;
static bool mr;

static struct pdu next(int64_t margin)
{
	return (struct pdu){.seq = seq, .margin = margin, .tv = true, .mr = mr, .channels = 8};
}

static void receive(const struct pdu *p)
{
	static const int32_t samples[FRAMES * 8];
	uint8_t frame[1600];
	struct aaf_params a = {.stream_id = SID, .vlan_tci = 3u << 13 | 2u, .mr = p->mr, .tu = p->tu, .channels = p->channels,
			       .frames = FRAMES};
	for (int b = 5; b >= 0; --b) {
		a.dst[5 - b] = (uint8_t)(DMAC >> (8 * b));
	}
	const int64_t now = clock_now.gptp;
	atomic_store(&out.next, media_clock_frame_at(&ls.clock, now) + 1);       // the frame of now is gone
	size_t len = aaf_build(frame, sizeof frame, &a, p->seq, p->tv, (uint32_t)(now + p->margin), samples);
	dispatch(&ls, &st, frame, len, now, true);
	seq = (uint8_t)(p->seq + 1u);
	mr = p->mr;
}

static struct mtm_pass got;
static struct mtm_pdu got_pdu[MTM_PDUS];

static void pass_begin(void)
{
	clock_now.gptp += TICK;
	clock_now.mono += TICK;
	mtm_pass_read(&st.tm, clock_now.gptp, clock_now.mono, clock_now.gptp - 700, clock_now.jumps);
}

static void pass_end(void)
{
	const uint64_t serial = st.tm.serial;
	mtm_pass_end(&st.tm, 2, MTM_PASS_TICK);
	assert(mtm_take_pass(mtm_passes, serial, &got, got_pdu));
}

static void one_pass(const struct pdu *p)
{
	pass_begin();
	receive(p);
	pass_end();
}

// so many ordinary PDUs, each in a pass of its own: the input is on the media clock after them
static void ordinary(unsigned n)
{
	for (unsigned k = 0; k < n; ++k) {
		struct pdu p = next(AHEAD);
		one_pass(&p);
	}
}

// ---- 1. every way out --------------------------------------------------------------------------------------------------

struct way {
	const char *what;
	struct pdu p;                   // its seq and mr are the stream's next
	long takes;                     // the playout
	bool waits, toggles;            // the input's first PDU; a toggled mr
	int8_t written;
	uint8_t flags;                  // less tv, tu and the input
	enum { NONE, FORMAT, EARLY, LATE, JUMP } counts;      // what the listener counts of it
};

static uint64_t counted(int kind)
{
	const struct milan_media_listener *r = &st.in[0].rep;
	return kind == FORMAT ? r->unsupported_format : kind == EARLY ? r->early_timestamp : kind == LATE ? r->late_timestamp :
	       kind == JUMP ? r->jumps : 0u;
}

static void ways_out(void)
{
	static const struct way ways[] = {
		{"on the clock", {.margin = AHEAD, .tv = true, .channels = 8}, 6, .written = 6},
		{"with a toggled mr, placed anew", {.margin = AHEAD, .tv = true, .channels = 8}, 6, .toggles = true, .written = 6},
		{"in another format", {.margin = AHEAD, .tv = true, .channels = 4}, 6, .written = MTM_NOT_PLAYED, .counts = FORMAT},
		{"too early", {.margin = 9 * MS, .tv = true, .channels = 8}, 6, .written = MTM_NOT_PLAYED, .counts = EARLY},
		{"too early, with tu, behind the last", {.margin = 9 * MS, .tv = true, .tu = true, .channels = 8}, 6, .written = 6, .counts = EARLY},
		{"the first one, without tv", {.margin = AHEAD, .channels = 8}, 6, .waits = true, .written = MTM_NOT_PLAYED},
		{"the first one, with tu", {.margin = AHEAD, .tv = true, .tu = true, .channels = 8}, 6, .waits = true, .written = MTM_NOT_PLAYED},
		{"without tv, behind the last", {.margin = AHEAD, .channels = 8}, 6, .written = 6},
		{"with tu, behind the last", {.margin = AHEAD, .tv = true, .tu = true, .channels = 8}, 5, .written = 5, .flags = MTM_PDU_SHORT},
		{"off the clock and in time", {.margin = AHEAD - 400 * US, .tv = true, .channels = 8}, 6, .written = 6},
		{"off the clock and past", {.margin = -40 * US, .tv = true, .channels = 8}, 6, .written = 6,
		 .flags = MTM_PDU_HELD_LATE | MTM_PDU_LATE, .counts = LATE},
		{"off the clock, past and cut", {.margin = -40 * US, .tv = true, .channels = 8}, 0, .written = 0,
		 .flags = MTM_PDU_HELD_LATE | MTM_PDU_SHORT | MTM_PDU_LATE, .counts = LATE},
		{"off the clock, within the guard and cut", {.margin = 10 * US, .tv = true, .channels = 8}, 2, .written = 2,
		 .flags = MTM_PDU_SHORT | MTM_PDU_LATE, .counts = LATE},
		{"past, the playout idle", {.margin = -300 * US, .tv = true, .channels = 8}, -1, .written = -1,
		 .flags = MTM_PDU_HELD_LATE | MTM_PDU_LATE, .counts = LATE},
		{"cut, stamped well ahead", {.margin = AHEAD, .tv = true, .channels = 8}, 3, .written = 3, .flags = MTM_PDU_SHORT},
	};
	for (unsigned k = 0; k < sizeof ways / sizeof ways[0]; ++k) {
		const struct way *w = &ways[k];
		setup(1);
		if (!w->waits) {
			ordinary(20);
		}
		struct pdu p = w->p;
		p.seq = seq;
		p.mr = mr != w->toggles;
		write_takes = w->takes;
		const uint64_t before = counted(w->counts);
		clock_reads = 0;
		one_pass(&p);
		const uint8_t flags = (uint8_t)(w->flags | (p.tv ? MTM_PDU_TV : 0u) | (p.tu ? MTM_PDU_TU : 0u));
		const struct mtm_pdu *e = &got_pdu[0];
		CHECK(got.pdus == 1u && e->margin == p.margin && e->seq == p.seq && e->gap == 0u && e->written == w->written && e->flags == flags &&
		      counted(w->counts) == before + (w->counts != NONE) && clock_reads == 0u,
		      "a PDU %s: margin %d us, written %d, flags %02x", w->what, (int)(e->margin / US), e->written, e->flags);
	}
	// the second one off the clock in a row is not held but placed afresh
	setup(1);
	ordinary(20);
	struct pdu p = next(AHEAD - 400 * US);
	one_pass(&p);
	p = next(AHEAD - 400 * US);
	one_pass(&p);
	CHECK(got_pdu[0].written == 6 && counted(JUMP) == 1u, "the second one off the clock: placed "
	      "afresh, not held");
}

// ---- 2. the sequence ---------------------------------------------------------------------------------------------------

static void sequence(void)
{
	static const uint8_t steps[] = {1, 2, 10, 127, 128, 255, 0};
	setup(1);
	struct pdu first = next(AHEAD);
	first.seq = 77;
	one_pass(&first);
	CHECK(got_pdu[0].seq == 77u && got_pdu[0].gap == 0u, "the first number of a stream has no gap before it");
	for (unsigned k = 0; k < sizeof steps; ++k) {
		struct pdu p = next(AHEAD);
		const uint8_t last = (uint8_t)(seq - 1u);
		p.seq = (uint8_t)(last + steps[k]);
		const uint64_t before = st.in[0].rep.seq_mismatch;
		one_pass(&p);
		CHECK(got_pdu[0].seq == p.seq && got_pdu[0].gap == (uint8_t)(steps[k] - 1u) &&
		      st.in[0].rep.seq_mismatch - before == (steps[k] != 1u), "a step of %u: a gap of %u", steps[k], got_pdu[0].gap);
	}
}

// ---- 3. and 4. many entries --------------------------------------------------------------------------------------------

static void four_inputs(void)
{
	setup(4);
	ordinary(5);
	bool own = got.pdus == 4u;
	for (unsigned i = 0; i < 4u; ++i) {
		own = own && (got_pdu[i].flags & MTM_PDU_INPUT) == i && got_pdu[i].margin == AHEAD && got_pdu[i].written == FRAMES;
	}
	CHECK(own, "one stream on 4 inputs: 4 entries, each input's own");
}

// PDUs of every kind in turn, so that an entry in another's place shows
static void many(unsigned n)
{
	setup(1);
	ordinary(20);
	pass_begin();
	const uint8_t from = seq;
	for (unsigned k = 0; k < n; ++k) {
		struct pdu p = next(k % 3u == 2u ? 9 * MS : AHEAD);
		write_takes = (long)(k % 7u);
		receive(&p);
	}
	pass_end();
	bool own = got.pdus == n;
	for (unsigned k = 0; k < n && k < MTM_PDUS; ++k) {
		const bool early = k % 3u == 2u;
		own = own && got_pdu[k].seq == (uint8_t)(from + k) && got_pdu[k].margin == (early ? 9 * MS : AHEAD) &&
		      got_pdu[k].written == (early ? MTM_NOT_PLAYED : (int8_t)(k % 7u));
	}
	ordinary(1);
	CHECK(own && got.pdus == 1u && got_pdu[0].seq == (uint8_t)(from + n), "%u PDUs in a pass: the first %u as they came, all counted, and "
	      "the next pass starts anew", n, n < MTM_PDUS ? n : MTM_PDUS);
}

int main(void)
{
	snprintf(media_name, sizeof media_name, "/milan-listener-tm-%d", (int)getpid());
	ways_out();
	sequence();
	four_inputs();
	static const unsigned n[] = {0, 1, 4, 5, 11, 12, 13, 300};
	for (unsigned k = 0; k < sizeof n / sizeof n[0]; ++k) {
		many(n[k]);
	}
	media_tm_remove(media_name);
	printf("test_listener_tm: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
