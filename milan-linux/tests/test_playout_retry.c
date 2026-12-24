// SPDX-License-Identifier: Apache-2.0
// The playout's retry after a failure, on a virtual clock in one thread: the
// real playout_main and writers. The simulated host takes one frame every
// 1/48000 s of monotonic time, played or silent, so a gap is measured on its
// own timeline. The feed writes tagged PDUs a PTO ahead of gPTP time, between
// the writer's ticks and during a stall, as the listener does on its own CPU.
// Every tick is checked against the calls it may make (the per-tick rules
// below), in every scenario.
#define _GNU_SOURCE
#include <stdint.h>
#include <time.h>
static int fake_clock_gettime(clockid_t id, struct timespec *ts);
static int fake_clock_nanosleep(clockid_t id, int flags, const struct timespec *t, struct timespec *rem);
#define clock_gettime fake_clock_gettime
#define clock_nanosleep fake_clock_nanosleep
#include "../src/playout.c"
#undef clock_gettime
#undef clock_nanosleep
#include <stdarg.h>
#include <stdio.h>

#define MS 1000000LL
#define TICK ((int64_t)TICK_NS)
#define CH 2
#define PTO (2 * MS)                    // the feed's presentation time offset
#define QUEUE 500000                    // the writer's queue_ns
#define IN_FLIGHT 750000                // 6 IN requests
#define PDU 6                           // frames a PDU
#define QCAP 4096                       // frames the sink's PCM holds
#define SLOTS (1 << 20)                 // the host's timeline: 21 s
#define TAG(f) ((int32_t)((uint64_t)(f) & 0x3fffffff) | 0x40000000)

static unsigned fails;
#define expect(c, ...)                                                                                                 \
	do {                                                                                                           \
		if (!(c)) {                                                                                            \
			if (++fails <= 20) {                                                                           \
				fprintf(stderr, "FAIL %s:%d %s: ", __FILE__, __LINE__, name);                          \
				fprintf(stderr, __VA_ARGS__);                                                          \
				fputc('\n', stderr);                                                                   \
			}                                                                                              \
		}                                                                                                      \
	} while (0)

// media.c's notes, counted here: what the take found missing
bool media_diagnostics;
static uint64_t ring_under[MILAN_MEDIA_MAX_AAF];
void media_diag_note(unsigned path, enum media_diag_kind k, uint64_t c)
{
	if (k == MEDIA_RX_RING_UNDER && path < MILAN_MEDIA_MAX_AAF)
		ring_under[path] += c;
}
void media_trace_note(unsigned path, const struct media_trace_record *r)
{
	(void)path;
	(void)r;
}

static const char *name;
static struct playout P;
static int64_t mono;                    // CLOCK_MONOTONIC (and _RAW)
static int64_t gptp_off;                // gPTP time is mono + gptp_off
static int64_t t_start;                 // mono at the run's start
static void (*events)(void);            // the scenario, at each tick
static unsigned ticks;

static int fake_clock_gettime(clockid_t id, struct timespec *ts)
{
	*ts = ns_ts(id == CLOCK_TAI ? mono + gptp_off : mono);
	return 0;
}

// The host and the sink (its PCM)
static struct host {
	struct audio_sink s;
	bool started, xrun, consuming;
	int32_t q[QCAP];                // the tag of each frame queued
	unsigned head, len;
	int64_t slot;                   // the host's next slot, from t_start
	int32_t *heard;                 // the tag at each slot, 0 for silence
	bool epipe;                     // the next write fails
	int64_t write_delay;            // and takes this long first
	bool xrun_at_stop;              // the next stop finds an xrun (ALSA's XRUN or SUSPENDED state)
	unsigned stops, starts, pitches, servo, writes, delays, fills;
	int64_t start_t[256], stop_t[256];
	unsigned dropped[256];          // frames each stop dropped
	bool stop_running[256];         // the stop came while the sink ran
} h;

static void advance(int64_t to);

static void host_run(void)
{
	while (h.slot < SLOTS && t_start + h.slot * 1000000000 / 48000 <= mono) {
		int32_t v = 0;
		if (h.started && h.consuming) {
			if (h.len) {
				v = h.q[h.head];
				h.head = (h.head + 1) % QCAP;
				h.len--;
			} else if (!h.xrun) {
				h.xrun = true;
				h.s.underruns++;
			}
		}
		h.heard[h.slot++] = v;
	}
}

static long h_delay(struct audio_sink *s)
{
	(void)s;
	h.delays++;
	return h.len;
}

static int64_t prime_first = INT64_MIN; // the first frame of the last placement's prime
static uint64_t under_at_prime;         // ring_under[0] before it

static long h_write(struct audio_sink *s, const int32_t *b, unsigned n)
{
	(void)s;
	h.writes++;
	if (!h.started && prime_first == INT64_MIN) {
		// take() claimed this chunk before it wrote it
		prime_first = atomic_load(&P.next) - n;
	}
	if (h.write_delay) {
		int64_t d = h.write_delay;
		h.write_delay = 0;
		advance(mono + d);
	}
	if (h.epipe || h.xrun) {
		if (!h.xrun)
			h.s.underruns++;        // the sink counts its own xrun, as ALSA's does
		h.epipe = false;
		return -EPIPE;
	}
	unsigned k = 0;
	for (; k < n && h.len < QCAP; ++k) {
		h.q[(h.head + h.len) % QCAP] = b[(size_t)k * CH];
		h.len++;
	}
	return k;
}

static int h_start(struct audio_sink *s);
static void h_stop(struct audio_sink *s)
{
	(void)s;
	expect(h.stops < 256, "more than 256 stops in one run");
	if (h.stops >= 256)
		atomic_store(&P.stop, true);
	else {
		h.stop_t[h.stops] = mono;
		// not the thread's own stop as it exits
		h.stop_running[h.stops] = h.started && !atomic_load(&P.stop);
		h.dropped[h.stops] = h.len;
	}
	h.stops++;
	if (h.xrun_at_stop) {
		h.s.underruns++;
		h.xrun_at_stop = false;
	}
	h.started = h.xrun = false;
	h.len = 0;
	prime_first = INT64_MIN;
	under_at_prime = ring_under[0]; // nothing is taken until the next prime
}

static int h_pitch(struct audio_sink *s, long pitch)
{
	(void)s;
	if (pitch == 1000000)
		h.pitches++;
	else
		h.servo++;
	return 0;
}

// The feed: PDUs of PDU frames, each sent once (a refused one is lost), up
// to its presentation time now + PTO; on a stepped clock it follows the step
static bool feed_on;
static int64_t feed_f;
static unsigned refused;
static int64_t first_new = INT64_MIN;   // the first frame credited since the last placement
static struct media_clock internal;
static const struct playout_route routes[CH] = {{0, 0}, {1, 1}};

static void feed_run(void)
{
	if (!feed_on)
		return;
	int64_t until = media_clock_frame_at(&internal, mono + gptp_off + PTO);
	if (until - feed_f > 48 || feed_f - until > 48)
		feed_f = until - until % PDU - PDU;
	for (; feed_f + PDU <= until; feed_f += PDU) {
		int32_t samples[PDU * CH];
		for (unsigned j = 0; j < PDU * CH; ++j)
			samples[j] = TAG(feed_f + j / CH);
		long w = playout_write_path(&P, 0, feed_f, routes, CH, CH, samples, PDU);
		if (w < 0)
			refused++;
		else if (w > 0 && first_new == INT64_MIN)
			first_new = feed_f + PDU - w;
	}
}

// Time passes: the host plays, the feed sends, a tick's worth at a time
static void advance(int64_t to)
{
	while (mono < to) {
		mono = mono + TICK < to ? mono + TICK : to;
		host_run();
		feed_run();
	}
}

static int h_start(struct audio_sink *s)
{
	(void)s;
	// B5: the placement cleared the ring, and no write came in since
	size_t dirty = 0;
	for (size_t i = 0; i < (size_t)P.ring_frames * CH; ++i)
		dirty += P.ring[i] != 0;
	expect(dirty == 0, "placement %u: %zu ring cells not cleared", h.starts + 1, dirty);
	expect(h.starts < 256, "more than 256 placements in one run");
	if (h.starts >= 256)
		atomic_store(&P.stop, true);
	else
		h.start_t[h.starts] = mono;
	h.starts++;
	h.started = true;
	first_new = INT64_MIN;
	return 0;
}

static int64_t fill_delay;              // the next capture_fill takes this long
static void fill(struct audio_src *s)
{
	(void)s;
	h.fills++;
	if (fill_delay) {
		int64_t d = fill_delay;
		fill_delay = 0;
		advance(mono + d);
	}
}

// The per-tick rules (#125), checked on every tick of every
// scenario: capture_fill once; no sink call on a deferred or an idle tick;
// no pitch post on a failure; one stop and one nominal pitch post a reset
static struct calls {
	unsigned stops, starts, pitches, writes, delays, fills, deferred;
	uint64_t demand;
} before, at_start;
static uint64_t tick_demand;            // the demand the last tick read
static bool tick_idle;                  // the tick before it was idle

static struct calls calls_now(void)
{
	return (struct calls){h.stops,  h.starts, h.pitches, h.writes, h.delays, h.fills,
			      atomic_load(&P.deferred), atomic_load(&P.demand)};
}

static void tick_rules(void)
{
	struct calls c = calls_now();
	unsigned sink = c.stops - before.stops + c.starts - before.starts + c.pitches - before.pitches + c.writes -
			before.writes + c.delays - before.delays;
	bool listening = (int32_t)(uint32_t)tick_demand > 0;
	bool stop_seen = tick_demand >> 32 != before.demand >> 32;
	expect(c.fills - before.fills == 1, "tick %u: capture_fill %u times", ticks, c.fills - before.fills);
	if (c.deferred != before.deferred)
		expect(sink == 0, "tick %u: deferred, and %u sink calls", ticks, sink);
	if (!listening && !stop_seen && tick_idle)
		expect(sink == 0, "tick %u: idle, and %u sink calls", ticks, sink);
	if (c.stops != before.stops && c.starts == before.starts && !stop_seen && listening)
		expect(c.pitches == before.pitches, "tick %u: a failure exit posted the pitch", ticks);
	if (c.starts != before.starts) {
		expect(listening, "tick %u: placed with no input listening", ticks);
		expect(c.stops - at_start.stops == 1 && c.pitches - at_start.pitches == 1,
		       "placement %u: %u stops and %u pitch posts since the last, not 1 and 1", c.starts,
		       c.stops - at_start.stops, c.pitches - at_start.pitches);
		at_start = c;
	}
	tick_idle = !listening;
	before = c;
	before.demand = tick_demand;
}

static int fake_clock_nanosleep(clockid_t id, int flags, const struct timespec *t, struct timespec *rem)
{
	(void)id;
	(void)flags;
	(void)rem;
	if (ticks)
		tick_rules();
	ticks++;
	advance(ts_ns(t));
	if (mono - t_start > 20000 * MS)
		atomic_store(&P.stop, true);
	if (events)
		events();
	tick_demand = atomic_load(&P.demand);
	return 0;
}

static struct milan_media_playout live(void)
{
	struct milan_media_playout r = {0};
	playout_report(&P, &r);
	return r;
}

static void stop_run(void)
{
	atomic_store(&P.stop, true);
}

static int64_t rel(void)
{
	return mono - t_start;
}

// since the first placement (the tick grid's phase is the writer's own)
static int64_t since(void)
{
	return h.starts ? mono - h.start_t[0] : -1;
}

static unsigned fails_at_run;

// A case's line: PASS only if none of its checks failed
static void verdict(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void verdict(const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	printf(fails == fails_at_run ? "[PASS] " : "[FAIL] ");
	vprintf(fmt, ap);
	va_end(ap);
	putchar('\n');
}

// One run of playout_main with `ev` at each tick
static void run(const char *what, void (*ev)(void), bool listen, bool diag)
{
	name = what;
	fails_at_run = fails;
	fill_delay = 0;
	int32_t *heard = h.heard;
	memset(&h, 0, sizeof h);
	h.heard = heard;
	memset(heard, 0, sizeof(int32_t) * SLOTS);
	h.consuming = true;
	h.s = (struct audio_sink){.delay = h_delay, .write = h_write, .start = h_start, .stop = h_stop,
				  .set_pitch = h_pitch, .channels = CH, .pitch_min = 999000, .pitch_max = 1001000};
	mono = t_start = 1000 * MS;
	gptp_off = 1700000000LL * 1000 * MS;
	ticks = 0;
	feed_on = true;
	feed_f = 0;
	refused = 0;
	first_new = prime_first = INT64_MIN;
	memset(ring_under, 0, sizeof ring_under);
	media_clock_init(&internal);
	media_diagnostics = diag;

	static struct gptp_time clk = {.phc_fd = -1};
	memset(&P, 0, sizeof P);
	P.cfg = (struct playout_cfg){.channels = CH, .in_flight_ns = IN_FLIGHT, .queue_ns = QUEUE, .clk = &clk,
				     .snk = &h.s, .capture_fill = fill};
	P.cfg.post_ns = IN_FLIGHT + QUEUE;
	P.cfg.guard_frames = playout_guard(&P.cfg);
	P.ring_frames = PLAYOUT_MIN_RING;
	P.ring = calloc((size_t)P.ring_frames * CH, sizeof(int32_t));
	if (diag) {
		P.diag_tags = calloc((size_t)P.ring_frames * MILAN_MEDIA_MAX_AAF, sizeof *P.diag_tags);
		for (unsigned i = 0; i < P.ring_frames * MILAN_MEDIA_MAX_AAF; ++i)
			atomic_init(&P.diag_tags[i], INT64_MIN);
		for (unsigned i = 0; i < MILAN_MEDIA_MAX_AAF; ++i)
			playout_diag_bind(&P, i);
	}
	before = at_start = calls_now();
	tick_idle = !listen;
	if (listen)
		playout_want(&P, 1);
	tick_demand = atomic_load(&P.demand);
	events = ev;
	playout_main(&P);
	free(P.ring);
	free(P.diag_tags);
	P.ring = NULL;
	P.diag_tags = NULL;
}

// The host's timeline around slot k: the last slot of the run of good tags
// that k is in, and the first slot from which 96 good tags follow. A good tag
// is the one after its slot's predecessor. Nothing is heard between them.
struct gap {
	int64_t last, first, slots;
	bool stray;                     // a tag heard inside the gap
};

static bool good(int64_t k)
{
	return h.heard[k] != 0 && h.heard[k] == (int32_t)(((uint32_t)h.heard[k - 1] + 1) & 0x3fffffff) + 0x40000000;
}

static struct gap gap_at(int64_t t)
{
	struct gap g = {0};
	int64_t k = (t - t_start) * 48000 / 1000000000 - 48;
	while (k + 1 < h.slot && good(k + 1))
		k++;
	g.last = k;
	for (k = g.last + 1; k + 96 < h.slot; ++k) {
		bool run = true;
		for (int64_t j = k + 1; run && j < k + 96; ++j)
			run = good(j);
		if (run && h.heard[k] != 0)
			break;
		if (h.heard[k] != 0)
			g.stray = true;
	}
	g.first = k;
	g.slots = g.first - g.last - 1;
	return g;
}

static int64_t slots_ns(int64_t n)
{
	return n * 1000000000 / 48000;
}


// The failures the sink saw: its stops while it ran
static unsigned failures(void)
{
	unsigned n = 0;
	for (unsigned i = 0; i < h.stops && i < 256; ++i)
		n += h.stop_running[i];
	return n;
}

static int64_t last_stop(void)
{
	return h.stop_t[(h.stops < 256 ? h.stops : 256) - 1];
}

static int64_t last_start(void)
{
	return h.start_t[(h.starts < 256 ? h.starts : 256) - 1];
}

// The frame a heard tag names, the nearest to `near` with that tag
static int64_t frame_of(int32_t tag, int64_t near)
{
	int64_t d = (int64_t)(((uint32_t)tag - (uint32_t)TAG(near)) & 0x3fffffff);
	return near + (d >= 0x20000000 ? d - 0x40000000 : d);
}

// How late the host hears slot k after the presentation time of its frame
// (on CLOCK_MONOTONIC, with gPTP time at mono + off)
static int64_t heard_late(int64_t k, int64_t frame, int64_t off)
{
	return t_start + slots_ns(k) - (media_clock_time_of(&internal, frame) - off);
}

// --- S1, S1c, S1d: the gap of a failure that has ended when it is detected ---

enum stall { HELD_OFF, SLOW_FILL, EPIPE_WRITE, GPTP_STEP };
static enum stall s_kind;
static int64_t s_h;                     // the stall's elapsed time, or the step
static struct milan_media_playout s_before;
static int64_t s_event;                 // when it came
static int64_t s_off;                   // gPTP's offset before it

static void ev_stall(void)
{
	if (since() == 1500 * MS) {
		s_before = live();
		s_event = mono;
		s_off = gptp_off;
		if (s_kind == HELD_OFF)
			advance(mono + s_h);
		else if (s_kind == SLOW_FILL)
			fill_delay = s_h;
		else if (s_kind == EPIPE_WRITE) {
			h.epipe = true;
			h.write_delay = s_h;
		} else
			gptp_off += s_h;
	}
	if (since() >= 1900 * MS || rel() > 3000 * MS)
		stop_run();
}

static void stall(enum stall kind, int64_t hold_off)
{
	static const char *kinds[] = {"S1 the writer held off", "S1 a slow capture_fill", "S1c EPIPE after the delay check",
				      "S1d gPTP step"};
	char what[96];
	snprintf(what, sizeof what, "%s, %+lld ms", kinds[kind], (long long)(hold_off / MS));
	s_kind = kind;
	s_h = hold_off;
	run(what, ev_stall, true, false);
	struct milan_media_playout r = live();
	expect(h.starts == 2, "%u placements, not 2", h.starts);
	expect(failures() == 1, "%u failures, not 1", failures());
	if (kind == EPIPE_WRITE)
		expect(r.underruns == s_before.underruns + 1 && r.jumps == s_before.jumps,
		       "the EPIPE exit: underruns %llu jumps %llu", (unsigned long long)r.underruns,
		       (unsigned long long)r.jumps);
	else
		expect(r.jumps == s_before.jumps + 1, "the jump exit: jumps %llu", (unsigned long long)r.jumps);
	if (h.starts != 2 || failures() != 1)
		return;
	// the retry deadline: the failure's own tick, so placed at the next
	int64_t retry = h.start_t[1] - h.stop_t[1];
	expect(retry >= 0 && retry <= TICK, "placed %lld ns after the failure", (long long)retry);
	// the gap on the host's timeline, within a tick: the stall; the retry; the
	// frames the PCM held at the failure, which its stop drops unplayed (at
	// most its queue, post_ns); and the feed's lead (the PTO), written ahead
	// and cleared by the placement
	struct gap g = gap_at(s_event);
	int64_t stalled = kind == GPTP_STEP ? 0 : s_h;
	int64_t want = stalled + retry + PTO + slots_ns(h.dropped[1]);
	expect(!g.stray, "a tag heard inside the gap");
	expect(slots_ns(h.dropped[1]) <= QUEUE + IN_FLIGHT, "the stop dropped %u frames, more than the queue",
	       h.dropped[1]);
	expect(llabs(slots_ns(g.slots) - want) <= TICK, "gap %lld us, not %lld us within a tick",
	       (long long)slots_ns(g.slots) / 1000, (long long)want / 1000);
	// what is heard after it: from the first frame credited since the
	// placement, each at its presentation time as before the failure. This
	// host has the PCM's queue but no IN requests: the playout takes a frame
	// at its presentation time, and the host hears it queue_ns later
	int64_t first = first_new != INT64_MIN ? first_new : feed_f;
	expect(first_new != INT64_MIN && h.heard[g.first] == TAG(first), "heard %#x first, not frame %lld's tag",
	       (unsigned)h.heard[g.first], (long long)first);
	int64_t late_before = heard_late(g.last, frame_of(h.heard[g.last], first), s_off);
	int64_t late_after = heard_late(g.first, first, gptp_off);
	expect(llabs(late_after - late_before) <= TICK && llabs(late_after - QUEUE) <= TICK,
	       "heard %lld us after its presentation time, %lld us before, not %lld", (long long)late_after / 1000,
	       (long long)late_before / 1000, (long long)QUEUE / 1000);
	verdict("%s: gap %lld us = %lld stalled + %lld retry + %lld PTO + %lld dropped (+- 125); heard %lld us after "
		"its time (%lld before)",
		what, (long long)slots_ns(g.slots) / 1000, (long long)stalled / 1000, (long long)retry / 1000,
		(long long)PTO / 1000, (long long)slots_ns(h.dropped[1]) / 1000, (long long)late_after / 1000,
		(long long)late_before / 1000);
}

// --- S1b, S5: the host stops taking frames while the writer runs ---

static int64_t s_off_from, s_off_for;
static unsigned s_hold_fails;           // live block checks failed during a hold

static void ev_host_off(void)
{
	if (since() == s_off_from)
		h.consuming = false;
	if (since() == s_off_from + s_off_for)
		h.consuming = true;
	// the live block shows each failure as it happens
	if (!atomic_load(&P.running) && h.starts > 0 && since() > s_off_from) {
		struct milan_media_playout r = live();
		if (r.jumps + r.underruns != failures() || r.locked || !r.active)
			s_hold_fails++;
	}
	if (since() >= s_off_from + s_off_for + 400 * MS || rel() > 9000 * MS)
		stop_run();
}

static void host_off(const char *what, int64_t off)
{
	s_off_from = 1500 * MS;
	s_off_for = off;
	s_hold_fails = 0;
	run(what, ev_host_off, true, false);
	unsigned n = failures();
	expect(n >= 2 && h.starts == n + 1, "%u failures, %u placements", n, h.starts);
	expect(s_hold_fails == 0, "%u ticks of a hold whose live block was stale", s_hold_fails);
	if (n < 2 || h.starts != n + 1)
		return;
	// at most one immediate retry, then at least BACKOFF_NS each
	expect(h.start_t[1] - h.stop_t[1] <= TICK, "the first retry %lld ns late",
	       (long long)(h.start_t[1] - h.stop_t[1]));
	unsigned quick = 0;
	for (unsigned i = 2; i <= n && i < 256; ++i) {
		int64_t wait = h.start_t[i] - h.stop_t[i];
		quick += wait < BACKOFF_NS;
	}
	expect(quick == 0, "%u placements sooner than 100 ms after a failure", quick);
	expect(mono - last_start() > 300 * MS, "not recovered");
	struct gap g = gap_at(last_start() + 50 * MS);
	expect(g.last >= h.slot - 2, "the end of the run not heard whole");
	verdict("%s: %u failures, placed again after %lld us, then %s 100 ms; recovered", what, n,
	       (long long)(h.start_t[1] - h.stop_t[1]) / 1000, n > 2 ? "each at least" : "after");
}

// --- S2, S3, S4, S6, S8: the failure clock ---

// A failure `dt` after the last placement (or the last failure), and the next
// placement `want` after it
struct inj {
	bool after_failure;
	int64_t dt, want;
};
static const struct inj *s_inj;
static unsigned s_n, s_i;
static bool s_pending;
static unsigned s_fails_at, s_starts_at;

static void ev_spacing(void)
{
	if (s_i < s_n && !s_pending && h.starts > 0) {
		int64_t base = s_inj[s_i].after_failure ? last_stop() : last_start();
		if (mono == base + s_inj[s_i].dt) {
			h.epipe = true;
			s_pending = true;
			s_fails_at = failures();
			s_starts_at = h.starts;
		}
	} else if (s_pending && h.starts > s_starts_at) {
		int64_t wait = last_start() - last_stop();
		expect(failures() == s_fails_at + 1 && wait == s_inj[s_i].want,
		       "failure %u at %lld ms: placed again %lld us after, not %lld", s_i + 1,
		       (long long)s_inj[s_i].dt / MS, (long long)wait / 1000, (long long)s_inj[s_i].want / 1000);
		s_pending = false;
		s_i++;
	}
	if (s_i == s_n || rel() > 10000 * MS)
		stop_run();
}

static void spacing(const char *what, const struct inj *inj, unsigned n)
{
	s_inj = inj;
	s_n = n;
	s_i = 0;
	s_pending = false;
	run(what, ev_spacing, true, false);
	expect(s_i == n, "%u of %u failures placed again", s_i, n);
	char waits[128] = "";
	for (unsigned i = 0, k = 0; i < n; ++i)
		k += snprintf(waits + k, sizeof waits - k, " %lld us", (long long)inj[i].want / 1000);
	verdict("%s: placed again%s after", what, waits);
}

// S3: a stop during a hold, and a start 10 ms later: placed at once, the
// counters kept; then the rule from that placement. S8: the stop on the
// hold's last tick, the start later. S6: gPTP steps during the hold
static int s_case;
static int64_t s_f;                     // the failure
static unsigned s_step, s_pitches, s_stops;
static int64_t s_place[4];

static void ev_hold(void)
{
	int64_t t = mono;
	switch (s_step) {
	case 0:                         // a failure 10 ms into the session
		if (h.starts == 1 && t == h.start_t[0] + 10 * MS) {
			h.epipe = true;
			s_step = 1;
		}
		break;
	case 1:
		if (failures() == 1) {
			s_f = last_stop();
			struct milan_media_playout r = live();
			expect(r.underruns == 1 && !r.locked && r.active, "the failure not published: underruns %llu locked %u",
			       (unsigned long long)r.underruns, r.locked);
			s_step = 2;
		}
		break;
	case 2:
		if (s_case == 3 && t == s_f + 20 * MS) {
			playout_want(&P, -1);
			s_pitches = h.pitches;
			s_step = 3;
		} else if (s_case == 8 && t == s_f + BACKOFF_NS) {
			playout_want(&P, -1);   // seen on the hold's last tick
			s_step = 3;
		} else if (s_case == 6 && t == s_f + 20 * MS) {
			gptp_off += s_h;
			s_step = 4;
		}
		break;
	case 3:
		if (s_case == 3 && t == s_f + 20 * MS + TICK) {
			expect(h.pitches == s_pitches + 1, "the stop's tick posted %u pitches", h.pitches - s_pitches);
			struct milan_media_playout r = live();
			expect(!r.active && r.underruns == 1, "after the stop: active %u underruns %llu", r.active,
			       (unsigned long long)r.underruns);
		}
		if (t == s_f + (s_case == 3 ? 30 : 150) * MS) {
			playout_want(&P, 1);
			s_step = 4;
		}
		expect(h.starts == 1, "placed at %lld ms with no input", (long long)(t - s_f) / MS);
		break;
	case 4:
		if (h.starts == 2) {
			s_place[1] = last_start();
			struct milan_media_playout r = live();
			expect(r.active && r.underruns == 1 && r.placements == 2, "placed: active %u underruns %llu", r.active,
			       (unsigned long long)r.underruns);
			s_step = s_case == 3 ? 5 : 9;
		}
		break;
	case 5:                         // S3: 0.5 s after that placement: 100 ms
		if (t == s_place[1] + 500 * MS) {
			h.epipe = true;
			s_step = 6;
		}
		break;
	case 6:
		if (h.starts == 3) {
			expect(last_start() - last_stop() == BACKOFF_NS, "0.5 s after a placement: %lld us",
			       (long long)(last_start() - last_stop()) / 1000);
			s_place[2] = last_start();
			s_step = 7;
		}
		break;
	case 7:                         // and 1 s after the next: at once
		if (t == s_place[2] + 1000 * MS) {
			h.epipe = true;
			s_step = 8;
		}
		break;
	case 8:
		if (h.starts == 4) {
			expect(last_start() - last_stop() == TICK, "1 s after a placement: %lld us",
			       (long long)(last_start() - last_stop()) / 1000);
			s_step = 9;
		}
		break;
	case 9:
		stop_run();
		break;
	}
	if (rel() > 5000 * MS)
		stop_run();
}

static void hold(int which, int64_t step)
{
	static const char *names[] = {[3] = "S3 a stop during the hold, a start 10 ms later",
				      [6] = "S6 gPTP steps during the hold",
				      [8] = "S8 a stop on the hold's last tick"};
	char what[96];
	snprintf(what, sizeof what, "%s%s", names[which],
		 which == 6 ? (step > 0 ? ", forward 2 s" : ", back 2 s") : "");
	s_case = which;
	s_h = step;
	s_step = 0;
	run(what, ev_hold, true, false);
	expect(s_step == 9, "stopped at step %u", s_step);
	if (which == 3) {
		expect(s_place[1] - s_f == 30 * MS, "placed %lld us after the failure",
		       (long long)(s_place[1] - s_f) / 1000);
		verdict("%s: placed %lld ms after the failure, at the start's tick; then 100 ms, then at once", what,
		       (long long)(s_place[1] - s_f) / MS);
	} else if (which == 8) {
		expect(s_place[1] - s_f == 150 * MS && h.stops == 3, "placed at %lld ms, %u stops",
		       (long long)(s_place[1] - s_f) / MS, h.stops);
		verdict("%s: placed once, at the start %lld ms after the failure; %u stops", what,
		       (long long)(s_place[1] - s_f) / MS, h.stops);
	} else {
		expect(s_place[1] - s_f == BACKOFF_NS, "the hold %lld us", (long long)(s_place[1] - s_f) / 1000);
		verdict("%s: the hold %lld ms", what, (long long)(s_place[1] - s_f) / MS);
	}
}

// S4: a restart after an isolated failure: the rule runs from the restart's
// own placement
static void ev_restart(void)
{
	int64_t t = mono;
	if (s_step == 0 && t == h.start_t[0] + 1500 * MS) {
		h.epipe = true;
		s_step = 1;
	} else if (s_step == 1 && h.starts == 2) {
		expect(last_start() - last_stop() == TICK, "an isolated failure: %lld us",
		       (long long)(last_start() - last_stop()) / 1000);
		s_step = 2;
	} else if (s_step == 2 && t == last_start() + 20 * MS) {
		playout_want(&P, -1);
		s_step = 3;
	} else if (s_step == 3 && t == h.start_t[1] + 30 * MS) {
		playout_want(&P, 1);
		s_step = 4;
	} else if (s_step == 4 && h.starts == 3 && t == last_start() + 999875000) {
		h.epipe = true;
		s_step = 5;
	} else if (s_step == 5 && h.starts == 4) {
		expect(last_start() - last_stop() == BACKOFF_NS, "999.875 ms after the restart: %lld us",
		       (long long)(last_start() - last_stop()) / 1000);
		s_step = 6;
		stop_run();
	}
	if (rel() > 5000 * MS)
		stop_run();
}

// S9: the placement deferred (a call admitted before the close still in
// progress), a stop and a start meanwhile; then playout_stop while deferred
static unsigned s_deferred;

static void ev_deferred(void)
{
	int64_t t = mono;
	switch (s_step) {
	case 0:
		if (h.starts == 1 && t == h.start_t[0] + 10 * MS) {
			h.epipe = true;
			s_step = 1;
		}
		break;
	case 1:
		if (failures() == 1) {
			s_f = last_stop();
			s_step = 2;
		}
		break;
	case 2:
		if (t == s_f + 50 * MS)
			atomic_store(&P.busy, 1);
		if (t == s_f + 120 * MS)
			playout_want(&P, -1);
		if (t == s_f + 130 * MS)
			playout_want(&P, 1);
		if (t == s_f + 140 * MS) {
			s_deferred = atomic_load(&P.deferred);
			atomic_store(&P.busy, 0);
			s_step = 3;
		}
		expect(h.starts == 1, "placed at %lld ms, while a call is in progress", (long long)(t - s_f) / MS);
		break;
	case 3:
		expect(h.starts == 2 && last_start() == s_f + 140 * MS, "not placed once quiet");
		expect(s_deferred == 240, "%u ticks deferred, not 240", s_deferred);
		s_step = 4;
		break;
	case 4:
		if (t == last_start() + 10 * MS) {
			h.epipe = true;
			s_step = 5;
		}
		break;
	case 5:
		if (failures() == 2) {
			s_f = last_stop();
			atomic_store(&P.busy, 1);
			s_step = 6;
		}
		break;
	case 6:
		if (t == s_f + 150 * MS) {
			s_stops = h.stops;
			stop_run();
		}
		break;
	}
	if (rel() > 5000 * MS)
		stop_run();
}

// S10: a demand stop while running, and a start later; S12: idle ticks at
// startup, and after a stop during a hold
static void ev_stop_running(void)
{
	int64_t t = mono;
	if (s_step == 0 && t == h.start_t[0] + 50 * MS) {
		playout_want(&P, -1);
		s_step = 1;
	} else if (s_step == 1 && t == h.start_t[0] + 60 * MS) {
		expect(h.stops == 2 && h.pitches == 2 && h.starts == 1, "the stop: %u stops %u pitches", h.stops,
		       h.pitches);
		playout_want(&P, 1);
		s_step = 2;
	} else if (s_step == 2 && h.starts == 2) {
		expect(last_start() == h.start_t[0] + 60 * MS, "placed again at %lld us",
		       (long long)(last_start() - h.start_t[0]) / 1000);
		s_step = 3;
		stop_run();
	}
	if (rel() > 2000 * MS)
		stop_run();
}

static void ev_idle(void)
{
	int64_t t = mono;
	if (s_step == 0 || s_step == 4) {
		expect(!(atomic_load(&P.gate) & 1) && !live().active, "idle tick %u: gate %llu, active %u", s_i,
		       (unsigned long long)atomic_load(&P.gate), live().active);
		if (++s_i == 51) {             // 50 idle ticks completed, each checked by the rules
			if (s_step == 0) {
				playout_want(&P, 1);
				s_step = 1;
			} else {
				s_step = 5;
				stop_run();
			}
		}
	} else if (s_step == 1 && h.starts == 1 && t == last_start() + 10 * MS) {
		h.epipe = true;
		s_step = 2;
	} else if (s_step == 2 && failures() == 1 && t == last_stop() + 20 * MS) {
		playout_want(&P, -1);
		s_step = 3;
	} else if (s_step == 3) {
		s_i = 0;
		s_step = 4;
	}
}

// B5: cells written before a stop stay until the placement clears them
// (h_start checks the clear). B2: the rebind between ticks, two of them, a
// blip during a hold, and 2 -> 1 -> 2
static int64_t s_cell;                  // a sentinel frame
static long s_credit;

static void ev_demand(void)
{
	int64_t t = mono;
	int32_t s[PDU * CH];
	switch (s_case) {
	case 5:                         // B5
		if (s_step == 0 && t == h.start_t[0] + 50 * MS) {
			for (unsigned j = 0; j < PDU * CH; ++j)
				s[j] = 0x5e5e5e5e;
			s_cell = atomic_load(&P.next) + 512;
			int64_t from;
			s_credit = playout_write_span(&P, s_cell, 0, CH, CH, s, PDU, &from);
			expect(s_credit == PDU, "the sentinel: %ld frames", s_credit);
			playout_want(&P, -1);
			s_step = 1;
		} else if (s_step == 1) {
			unsigned kept = 0;
			for (unsigned j = 0; j < PDU; ++j)
				kept += P.ring[((uint64_t)(s_cell + j) & (P.ring_frames - 1)) * CH] == 0x5e5e5e5e;
			expect(kept == PDU, "tick %u after the stop: %u of 6 sentinel frames kept", s_i, kept);
			if (++s_i == 160) {
				playout_want(&P, 1);
				s_step = 2;
			}
		} else if (s_step == 2 && h.starts == 2) {
			stop_run();
		}
		break;
	case 1:                         // B2 rebind: 1 -> 0 -> 1 between ticks
	case 2:                         // two of them
		if (s_step == 0 && t == h.start_t[0] + 100 * MS) {
			for (int k = 0; k < s_case; ++k) {
				playout_want(&P, -1);
				playout_want(&P, 1);
			}
			// the new stream's first PDU, over frames the old one wrote
			s_cell = feed_f - 4 * PDU;
			for (unsigned j = 0; j < PDU * CH; ++j)
				s[j] = 0x2d2d2d2d;
			s_credit = playout_write_path(&P, 0, s_cell, routes, CH, CH, s, PDU);
			expect(s_credit == PDU, "the new stream's PDU: %ld frames, not full credit", s_credit);
			s_step = 1;
		} else if (s_step == 1) {
			expect(h.starts == 2 && last_start() == t - TICK && h.stops == 2,
			       "the rebind: %u placements, %u stops", h.starts, h.stops);
			s_step = 2;
		} else if (s_step == 2 && t == last_start() + 50 * MS) {
			unsigned heard = 0;
			for (int64_t k = 0; k < h.slot; ++k)
				heard += h.heard[k] == 0x2d2d2d2d;
			expect(heard == 0, "%u of the cleared frames heard", heard);
			stop_run();
		}
		break;
	case 3:                         // a blip during the hold
		if (s_step == 0 && t == h.start_t[0] + 10 * MS) {
			h.epipe = true;
			s_step = 1;
		} else if (s_step == 1 && failures() == 1 && t == last_stop() + 50 * MS) {
			playout_want(&P, -1);
			playout_want(&P, 1);
			s_step = 2;
		} else if (s_step == 2) {
			expect(h.starts == 2 && last_start() == t - TICK, "the blip: not placed at its tick");
			stop_run();
		}
		break;
	case 4:                         // 2 -> 1 -> 2: no stop
		if (s_step == 0 && t == h.start_t[0] + 10 * MS) {
			playout_want(&P, 1);
			s_step = 1;
		} else if (s_step == 1 && t == h.start_t[0] + 50 * MS) {
			playout_want(&P, -1);
			playout_want(&P, 1);
			s_step = 2;
		} else if (s_step == 2 && t == h.start_t[0] + 100 * MS) {
			expect(h.starts == 1 && h.stops == 1, "2 -> 1 -> 2: %u placements, %u stops", h.starts, h.stops);
			stop_run();
		}
		break;
	}
	if (rel() > 2000 * MS)
		stop_run();
}

static void demand(int which, const char *what)
{
	s_case = which;
	s_step = 0;
	s_i = 0;
	run(what, ev_demand, true, false);
	verdict("%s", what);
}

// B6: with diagnostics, the frames the placement cleared are missing to the
// take, though their old tags matched: an isolated failure, placed again at
// the next tick over frames the feed had written
static void ev_diag(void)
{
	int64_t t = mono;
	if (s_step == 0 && t == h.start_t[0] + 1500 * MS) {
		expect(ring_under[0] == 0, "%llu frames missing before the failure", (unsigned long long)ring_under[0]);
		h.epipe = true;
		s_step = 1;
	} else if (s_step == 1 && h.starts == 2 && t == last_start() + 20 * MS) {
		uint64_t under = ring_under[0] - under_at_prime;
		expect(first_new != INT64_MIN && under == (uint64_t)(first_new - prime_first),
		       "%llu frames missing, not the %lld cleared", (unsigned long long)under,
		       (long long)(first_new - prime_first));
		verdict("B6 diagnostics: the %llu frames the placement cleared counted missing",
		       (unsigned long long)under);
		stop_run();
	}
	if (rel() > 3000 * MS)
		stop_run();
}

// S0: a failure exit called directly, at controlled times. The next
// placement is due at the failure's own time if the last one held at least
// ISOLATED_NS, else BACKOFF_NS after it; the exit closes the gate, halts the
// PCM once (its count taken after the stop), posts no pitch and publishes
static unsigned s0_stops, s0_pitches;
static void s0_stop(struct audio_sink *s)
{
	s0_stops++;
	s->underruns += 2;              // one met by the failed write, one found by the stop
}

static int s0_pitch(struct audio_sink *s, long pitch)
{
	(void)s;
	(void)pitch;
	s0_pitches++;
	return 0;
}

static void failure_clock(void)
{
	name = "S0 the failure clock";
	fails_at_run = fails;
	static const struct {
		int64_t held;           // since the last placement
		bool jump;
		int64_t wait;           // the next placement after the failure
	} cases[] = {{ISOLATED_NS, false, 0},      {ISOLATED_NS + 1, true, 0},       {5 * (int64_t)ISOLATED_NS, false, 0},
		     {ISOLATED_NS - 1, false, BACKOFF_NS}, {ISOLATED_NS - TICK, true, BACKOFF_NS}, {0, false, BACKOFF_NS}};
	for (unsigned i = 0; i < sizeof cases / sizeof *cases; ++i) {
		memset(&P, 0, sizeof P);
		uint64_t gen = 7;
		atomic_store(&P.gate, gen);
		atomic_store(&P.running, true);
		struct audio_sink k = {.stop = s0_stop, .set_pitch = s0_pitch, .underruns = 3};
		struct milan_media_playout r = {.active = 1, .locked = 1, .jumps = 4, .underruns = 1};
		bool halted = false;
		int64_t hold = -1, t = 7000 * MS + (int64_t)i;
		s0_stops = s0_pitches = 0;
		failed(&P, &k, &gen, &r, &halted, cases[i].jump, t, t - cases[i].held, &hold);
		expect(hold == t + cases[i].wait, "held %lld ns: the next placement %lld ns after, not %lld",
		       (long long)cases[i].held, (long long)(hold - t), (long long)cases[i].wait);
		expect(gen == 8 && atomic_load(&P.gate) == 8 && !atomic_load(&P.running), "case %u: gate %llu running %d", i,
		       (unsigned long long)atomic_load(&P.gate), atomic_load(&P.running));
		expect(halted && s0_stops == 1 && s0_pitches == 0 && r.underruns == 5 && r.jumps == 4u + cases[i].jump && !r.locked,
		       "case %u: %u stops, %u pitch posts, underruns %llu jumps %llu locked %u", i, s0_stops, s0_pitches,
		       (unsigned long long)r.underruns, (unsigned long long)r.jumps, r.locked);
		struct milan_media_playout pub = live();
		expect(pub.underruns == 5 && pub.jumps == r.jumps && !pub.locked && pub.active,
		       "case %u: published underruns %llu locked %u", i, (unsigned long long)pub.underruns, pub.locked);
	}
	verdict("S0 the failure clock: at once from 1 s after the placement, else 100 ms; closed, halted once, no "
		"pitch post, published");
}

// S13: the live block's underruns are the sink's after every stop: an xrun
// the demand stop itself finds, and one the sink counted unreported before a
// failed write
static void ev_counted(void)
{
	int64_t t = mono;
	if (s_step == 0 && h.starts == 1 && t == h.start_t[0] + 50 * MS) {
		if (s_case == 0) {
			h.xrun_at_stop = true;
			playout_want(&P, -1);
		} else {
			h.s.underruns++;
			h.epipe = true;
		}
		s_step = 1;
	} else if (s_step == 1) {
		struct milan_media_playout r = live();
		expect(h.stops == 2 && r.underruns == h.s.underruns && h.s.underruns == (s_case == 0 ? 1u : 2u),
		       "after the %s: %u stops, published %llu underruns, the sink %lu", s_case ? "failure" : "stop",
		       h.stops, (unsigned long long)r.underruns, h.s.underruns);
		s_step = 2;
		stop_run();
	}
	if (rel() > 2000 * MS)
		stop_run();
}

int main(void)
{
	h.heard = calloc(SLOTS, sizeof(int32_t));

	failure_clock();

	for (int64_t s = 3; s <= 50; s = s == 3 ? 10 : s == 10 ? 25 : 50) {
		stall(HELD_OFF, s * MS);
		stall(SLOW_FILL, s * MS);
		if (s == 50)
			break;
	}
	stall(EPIPE_WRITE, 0);
	stall(EPIPE_WRITE, 2 * MS);
	stall(GPTP_STEP, 25 * MS);
	stall(GPTP_STEP, -25 * MS);

	host_off("S1b the host stops taking frames for 3 ms", 3 * MS);
	host_off("S1b the host stops taking frames for 25 ms", 25 * MS);
	host_off("S5 the host's capture closed for 5 s", 5000 * MS);

	static const struct inj before_1s[] = {{false, 999875000, BACKOFF_NS}};
	static const struct inj at_1s[] = {{false, 1000 * MS, TICK}};
	static const struct inj after_1s[] = {{false, 1000125000, TICK}};
	static const struct inj pair[] = {{false, 1000 * MS, TICK}, {true, 1000 * MS, BACKOFF_NS}};
	static const struct inj early[] = {{false, 10 * MS, BACKOFF_NS}};
	static const struct inj burst[] = {{false, 300 * MS, BACKOFF_NS},
					   {true, 300 * MS, BACKOFF_NS},
					   {true, 300 * MS, BACKOFF_NS},
					   {true, 300 * MS, BACKOFF_NS}};
	spacing("S2 a failure 999.875 ms after the placement", before_1s, 1);
	spacing("S2 a failure 1000 ms after the placement", at_1s, 1);
	spacing("S2 a failure 1000.125 ms after the placement", after_1s, 1);
	spacing("S2 two failures 1 s apart", pair, 2);
	spacing("S2 a failure 10 ms into the session", early, 1);
	spacing("S2 a failure every 300 ms", burst, 4);

	hold(3, 0);
	hold(8, 0);
	hold(6, 2000 * MS);
	hold(6, -2000 * MS);

	s_step = 0;
	run("S4 a restart after an isolated failure", ev_restart, true, false);
	expect(s_step == 6, "stopped at step %u", s_step);
	verdict("S4 a restart after an isolated failure: 100 ms, 999.875 ms after the restart's placement");

	s_step = 0;
	run("S9 a stop and a start while the placement is deferred", ev_deferred, true, false);
	expect(s_step == 6 && h.stops == s_stops + 1 && failures() == 2, "stopped at step %u; %u stops", s_step,
	       h.stops);
	verdict("S9 deferred 240 ticks, a stop and a start meanwhile, no halt beyond the failure's; the thread "
	       "exits while deferred");

	s_step = 0;
	run("S10 a demand stop while running", ev_stop_running, true, false);
	expect(s_step == 3, "stopped at step %u", s_step);
	verdict("S10 a demand stop while running: one stop and one pitch post, placed again at the start");

	for (s_case = 0; s_case < 2; ++s_case) {
		s_step = 0;
		run(s_case ? "S13 a count unreported before a failed write" : "S13 an xrun found by the demand stop",
		    ev_counted, true, false);
		expect(s_step == 2, "stopped at step %u", s_step);
		verdict("%s: published at the stop's tick", name);
	}

	s_step = 0;
	s_i = 0;
	run("S12 idle ticks", ev_idle, false, false);
	expect(s_step == 5, "stopped at step %u", s_step);
	verdict("S12 50 idle ticks at startup and after a stop during a hold: gate closed, active 0, no sink "
	       "call");

	demand(5, "B5 cells written before a stop are kept until the placement clears them");
	demand(1, "B2 a rebind between ticks: one stop, one placement, the new stream's early PDU credited and cleared");
	demand(2, "B2 two rebinds between ticks: handled once");
	demand(3, "B2 a completed blip during the hold: placed at its tick");
	demand(4, "B2 2 -> 1 -> 2: no stop");

	s_step = 0;
	run("B6 diagnostics", ev_diag, true, true);
	expect(s_step == 1 && h.starts == 2, "stopped at step %u", s_step);

	free(h.heard);
	if (fails) {
		printf("test_playout_retry: FAIL (%u failed checks)\n", fails);
		return 1;
	}
	printf("test_playout_retry: PASS (every tick checked: capture_fill once, no sink call deferred or idle, no "
	       "pitch post on a failure, one stop and one pitch post a reset)\n");
	return 0;
}
