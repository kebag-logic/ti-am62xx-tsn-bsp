// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// listener_rig.h - listener.c on a bench of its own, for the tests that include
// it: the inputs of a board with its datapath block and media clock, talkers
// whose PDUs go through dispatch(), and a writer that takes the playout's ring
// at the media clock's pace, as playout.c does. Each sample carries its stream,
// channel and number, so the writer sees every lost, repeated or misplaced
// frame. Time is the test's: a tick() is 125 us.

#ifndef TEST_LISTENER_RIG_H
#define TEST_LISTENER_RIG_H

// each test uses its own part of the bench
#pragma GCC diagnostic ignored "-Wunused-function"

#include "../src/listener.c"
#if MEDIA_TM
#include "../src/media_tm_roll.h"
#endif

#include <math.h>
#include <stdio.h>
#include <stdlib.h>

#define T0 1700000000000000000ll        // gPTP ns, a multiple of 125 us
#define TICK 125000ll                   // the listener's AF_XDP tick
#define PTO_NS 2000000ll
#define USB_CH 32u
#define RING_FRAMES 4096u
#define RESET_FRAMES 48                 // playout.c: 1 ms off its time, the playout is placed again,
#define BACKOFF_NS 100000000ll          // after this long idle
#define FMT_4CH 0x0205022001006000ull   // Milan v1.2 Table 6.2
#define FMT_8CH 0x0205022002006000ull
#define REFERENCE_SID 0x0200000000120000ull // the REFERENCE's AAF stream on the reference switch (board test, 19:57)
#define REFERENCE_DMAC 0x91e0f0000012ull
#define REFERENCE_PPM -11.703               // its media clock against gPTP, a faster one positive
#define OTHER_SID 0x0200000000130000ull     // a second talker's stream, for the loopback's crossed source
#define OTHER_DMAC 0x91e0f0000013ull

static int failures;

static void check(const char *what, int ok, const char *detail)
{
	printf("[%s] %s: %s\n", ok ? "PASS" : "FAIL", what, detail);
	if (!ok) {
		failures++;
	}
}

// ---- the board: the listener, its datapath block, the playout ring, the media clock

static struct listener ls;
static struct state st;
static struct milan_dp dpb;
static struct playout pob;
static struct media_ref refs[1 + MILAN_MEDIA_MAX_AAF]; // [0] the CRF input's, [1 + k] AAF input k's
static struct media_clock mc;
static struct gptp_time rig_clk;        // its count of the PHC's steps stays 0: a step is the reading's jump
static uint32_t rig_jumps, rig_steps;      // the discontinuities flexptpd counted, and the model's
static unsigned clock_source;
static int64_t now_ns;

// The writer's view of each USB channel: what it should carry, what it took
struct usb_ch {
	int tag;                        // the stream it plays, -1 for none
	unsigned chan;                  // that stream's channel
	bool started;
	uint32_t last;                  // the last sample number taken
	uint64_t frames;                // non-silent frames taken
	uint64_t holes;                 // silent frames after the first sample
	uint64_t slips;                 // sample numbers out of sequence
	uint64_t wrong;                 // a sample of another stream or channel
};
static struct usb_ch usb[USB_CH];
static int64_t wpos;
static bool wrun;
static int64_t wresume;                 // idle until then

// inputs with these runs of USB channels, as listener_main sets them up
static void setup(unsigned n, const unsigned *runs)
{
	playout_free(&pob);
	memset(&ls, 0, sizeof ls);
	memset(&st, 0, sizeof st);
	memset(&dpb, 0, sizeof dpb);
	memset(&pob, 0, sizeof pob);
	memset(refs, 0, sizeof refs);
#if MEDIA_TM
	mtm_passes_begin(&st.tm, mtm_passes);
#endif
	memset(usb, 0, sizeof usb);
	for (unsigned u = 0; u < USB_CH; ++u) {
		usb[u].tag = -1;
	}
	pob.cfg.channels = USB_CH;
	pob.ring_frames = RING_FRAMES;
	if (playout_alloc(&pob) != 0)
		abort();
	// the USB host settled: the playout's servo holds
	shmblk_begin(&pob.live);
	pob.live.p.active = 1;
	pob.live.p.locked = 1;
	shmblk_end(&pob.live);
	ls.cfg.n_streams = n;
	ls.cfg.pto_ns = (uint32_t)PTO_NS;
	ls.cfg.interrupt_ns = 10000000;
	ls.cfg.cpu = -1;
	ls.cfg.xsk_queue = -1;
	ls.cfg.out = &pob;
	ls.cfg.dp = &dpb;
	ls.cfg.refs = &refs[1];
	ls.cfg.mc = &mc;
	ls.cfg.clk = &rig_clk;
	rig_jumps = rig_steps = 0;
	media_clock_init(&mc);
	media_clock_init(&ls.clock);
	clock_source = MEDIA_CLOCK_INTERNAL;
	for (unsigned i = 0, off = 0; i < n; ++i) {
		ls.cfg.channels[i] = runs[i];
		st.in[i].offset = off;
		st.in[i].owner = &st;
		st.in[i].ch_now = runs[i];
		st.in[i].ref = &refs[1 + i];
		for (unsigned j = 0; j < runs[i]; ++j) {
			add_route(&st.in[i], j, off + j);
		}
		off += runs[i];
		st.in[i].rep.pitch = 1000000;
		milan_counters_zero(&st.in[i].rep.milan, &st.in[i].obs, 0, MILAN_OBS_CLASS_A_NS);
		st.in[i].rep.milan.valid = MILAN_SI_VALID;
	}
	prepare_maps(&ls.cfg, &st, n);
	dpb.n_sinks = n + 1;            // the CRF input after the AAF inputs
	now_ns = T0;
	wrun = false;
	wresume = 0;
}

static void sink_set(unsigned k, uint64_t sid, uint64_t dmac, uint64_t format)
{
	dpb.sinks[k] = (struct milan_dp_sink){.stream_id = sid, .dest_mac = dmac, .vlan_id = 2, .listening = 1,
					      .bound = 1, .binds = dpb.sinks[k].binds + 1, .format = format, .started = 1};
	follow(&ls, &st);
}

// USB channels off..off+n-1 carry channels 0..n-1 of the stream tagged `tag`
static void expect_usb(unsigned off, unsigned n, int tag)
{
	for (unsigned j = 0; j < n; ++j) {
		usb[off + j] = (struct usb_ch){.tag = tag, .chan = j};
	}
}

// ---- the talkers

// a sample: its stream's tag, its channel, its sample number (24 bits, from 1)
static int32_t sample_of(int tag, unsigned chan, uint64_t s)
{
	return (int32_t)((((uint32_t)(s + 1u) & 0xFFFFFFu) << 8) | ((uint32_t)tag & 0xFu) << 4 | (chan & 0xFu));
}

struct talker {
	bool on;
	int tag;
	uint64_t sid;
	uint64_t dmac;
	unsigned ch;
	uint8_t seq;
	bool mr;
	int64_t t0;                     // the presentation time of sample 0
	long double period;             // ns a sample, on the talker's media clock
	uint64_t s;                     // the next PDU's first sample
	uint64_t sent;
	uint64_t tu_from, tu_to;        // PDUs [tu_from, tu_to) carry tu (the REFERENCE's, around a GM change)
	int64_t shift_ns;               // added to the AVTP timestamp of its next shift_n PDUs (a tester's shifted stamp)
	unsigned shift_n;
	int64_t last_arrival;
	uint32_t rng;
};

static struct talker tk[2];

// a talker whose first PDU leaves now, its media clock `ppm` off gPTP
static void talker_start(struct talker *t, int tag, uint64_t sid, uint64_t dmac, unsigned ch, double ppm)
{
	*t = (struct talker){.on = true, .tag = tag, .sid = sid, .dmac = dmac, .ch = ch, .t0 = now_ns + PTO_NS,
			     .period = 1e9L / 48000.0L / (1.0L + (long double)ppm * 1e-6L), .rng = 12345u + (unsigned)tag};
}

static int64_t pres_of(const struct talker *t, uint64_t s)
{
	return t->t0 + (int64_t)llroundl((long double)s * t->period);
}

// the switch's delay: 150 to 280 us, a stream's PDUs kept in their order
static int64_t arrival_of(struct talker *t)
{
	t->rng = t->rng * 1103515245u + 12345u;
	int64_t a = pres_of(t, t->s) - PTO_NS + 150000 + (int64_t)((t->rng >> 8) % 130000u);
	return a > t->last_arrival ? a : t->last_arrival + 1;
}

// the talker's next PDU, drained by the receive at `now`, through dispatch()
static void talker_pdu(struct talker *t, int64_t now)
{
	int32_t samples[6 * 8];
	for (unsigned i = 0; i < 6; ++i) {
		for (unsigned j = 0; j < t->ch; ++j) {
			samples[i * t->ch + j] = sample_of(t->tag, j, t->s + i);
		}
	}
	struct aaf_params p = {.stream_id = t->sid, .vlan_tci = (3u << 13) | 2u, .mr = t->mr,
			       .tu = t->sent >= t->tu_from && t->sent < t->tu_to, .channels = t->ch, .frames = 6};
	for (int b = 5; b >= 0; --b) {
		p.dst[5 - b] = (uint8_t)(t->dmac >> (8 * b));
	}
	p.src[0] = 0x3c;
	uint8_t frame[1600];
	int64_t stamp = pres_of(t, t->s);
	if (t->shift_n > 0u) {
		stamp += t->shift_ns;
		t->shift_n--;
	}
	size_t len = aaf_build(frame, sizeof frame, &p, t->seq, true, (uint32_t)stamp, samples);
	dispatch(&ls, &st, frame, len, now, true);
	t->seq++;
	t->s += 6;
	t->sent++;
}

// the talker's PDUs that reach the board by now
static void talker_send(struct talker *t, int64_t now)
{
	while (t->on) {
		uint32_t keep = t->rng;
		int64_t a = arrival_of(t);
		if (a > now) {
			t->rng = keep;
			return;
		}
		t->last_arrival = a;
		talker_pdu(t, now);
	}
}

// The REFERENCE's CRF, as the CRF input's receive path publishes it (crf_rx.c
// ref_point): one point every 96 samples of its media clock, locked after 25
struct crf_ref {
	bool on;
	struct talker *of;              // the AAF talker whose media clock it carries
	uint64_t events;
};
static struct crf_ref crf;

static void crf_send(int64_t now)
{
	while (crf.on) {
		int64_t ts = pres_of(crf.of, crf.events * 96u);
		if (ts - PTO_NS + 200000 > now) {
			return;
		}
		media_ref_point(&refs[0], crf.events == 0u, crf.events >= 25u, ts, crf.events * 96u);
		crf.events++;
	}
}

// ---- the playout's writer, as playout.c takes the ring: a frame at its
// presentation time, none presented after the listener's last drain

static void take_cell(const int32_t *cell)
{
	for (unsigned u = 0; u < USB_CH; ++u) {
		struct usb_ch *c = &usb[u];
		uint32_t v = (uint32_t)cell[u];
		if (v == 0u) {
			c->holes += c->started ? 1u : 0u;
			continue;
		}
		if (c->tag < 0 || (int)((v >> 4) & 0xFu) != c->tag || (v & 0xFu) != c->chan) {
			c->wrong++;
			continue;
		}
		uint32_t s = v >> 8;
		if (c->started && s != ((c->last + 1u) & 0xFFFFFFu)) {
			c->slips++;
		}
		c->started = true;
		c->last = s;
		c->frames++;
	}
}

// the USB host stops taking frames: the playout is idle, then placed again
static void writer_stop(int64_t now)
{
	atomic_store(&pob.running, false);
	atomic_store(&pob.gate, atomic_load(&pob.gate) + 1); // closed: writes refused
	wrun = false;
	wresume = now + BACKOFF_NS;
}

// just after a drain at `now`
static void writer(int64_t now)
{
	if (!wrun && now < wresume) {
		return;
	}
	if (!wrun) {
		memset(pob.ring, 0, sizeof(int32_t) * RING_FRAMES * USB_CH);
		wpos = media_clock_frame_at(&ls.clock, now) + 1;
		atomic_store(&pob.next, wpos);
		atomic_store(&pob.done, wpos);
		atomic_store(&pob.gate, atomic_load(&pob.gate) + 1); // open, the next generation
		atomic_store(&pob.running, true);
		wrun = true;
		return;
	}
	int64_t end = media_clock_frame_at(&ls.clock, now);
	if (end - wpos > RESET_FRAMES || wpos - end > RESET_FRAMES) {
		writer_stop(now);
		return;
	}
	for (; wpos < end; ++wpos) {
		int32_t *cell = &pob.ring[(size_t)((uint64_t)wpos & (RING_FRAMES - 1u)) * USB_CH];
		take_cell(cell);
		memset(cell, 0, sizeof(int32_t) * USB_CH);
		atomic_store(&pob.next, wpos + 1);
		atomic_store(&pob.done, wpos + 1);
	}
}

// ---- the board's threads, tick by tick

// the listener's pass at now_ns, `mono_ns` on the monotonic clock
static void rig_pass(int64_t mono_ns)
{
	pass_time(&ls, &st, &(struct gptp_reading){.gptp = now_ns, .mono = mono_ns, .jumps = rig_jumps, .steps = rig_steps});
}

static void tick(void)
{
	now_ns += TICK;
	rig_pass(now_ns);
	media_clock_read(&mc, &ls.clock);
	crf_send(now_ns);
	for (unsigned i = 0; i < 2; ++i) {
		talker_send(&tk[i], now_ns);
	}
	interruptions(&ls, &st, now_ns);
	writer(now_ns);
	if ((now_ns - T0) % 10000000 == 0) {
		follow(&ls, &st);
	}
	if ((now_ns - T0) % 50000000 == 0) {
		for (unsigned i = 0; i < ls.cfg.n_streams; ++i) {
			milan_obs_close(&st.in[i].obs, &st.in[i].rep.milan, -1);
		}
		report_interval(&ls, &st);
	}
	if ((now_ns - T0) % 100000000 == 0) {
		// milan-mediad's main loop (follow_clock_source)
		const struct media_ref *ref = clock_source == MEDIA_CLOCK_CRF ? &refs[0]
					      : clock_source >= MEDIA_CLOCK_AAF0 ? &refs[1 + clock_source - MEDIA_CLOCK_AAF0]
					      : NULL;
		media_clock_follow(&mc, clock_source, ref, now_ns, now_ns);
	}
}

static void run_ms(unsigned ms)
{
	for (unsigned n = 0; n < ms * 8u; ++n) {
		tick();
	}
}

static uint32_t q(unsigned k, unsigned quadlet)
{
	return st.in[k].rep.milan.value[quadlet];
}

static void reset_talkers(void)
{
	memset(tk, 0, sizeof tk);
	memset(&crf, 0, sizeof crf);
}

#endif // TEST_LISTENER_RIG_H
