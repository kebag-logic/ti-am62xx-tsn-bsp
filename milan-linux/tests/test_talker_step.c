// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_talker_step.c - the talker across a step of gPTP time that flexptpd counts (talker.h).
//
// Built twice: as the thread, and as milan-mediad -Z's loop (TALKER_BUSY).
// The talker's own loop, the time model and its wait (gptp_time.c) run on a
// simulated monotonic clock: the build wraps clock_gettime and clock_nanosleep.
// A simulated PHC steps against it, with flexptpd's count, and the model
// measures the PHC as milan-mediad's main loop does: every second, and at the
// next 100 ms tick after a step. Two AAF outputs and the CRF output stream.
// Each case checks every PDU they send:
//
//   a step, 0.01 to 60 ms either way: one mr toggle per output, counted by one
//     MEDIA_RESET; no gap in the sequence numbers; at most 0.5 ms between two
//     AAF PDUs and 4.5 ms between two CRF PDUs; tu from the step until 2 s after;
//     the presentation times on the new time's 125 us grid. The same when the
//     model takes the step while a slot is being sent, and for a step back that
//     flexptpd does not count, from when the model takes it
//   two steps before the model takes the first: one toggle, as no PDU had a
//     time between them. Two that it takes one by one: two toggles
//   another restart within eight PDUs of that toggle: its toggle comes with the
//     output's ninth PDU (IEEE 1722-2016 4.4.4.3), and once for two of them. One
//     that comes before the CRF output, a PDU every 2 ms, has marked the first
//     is marked with it, so that output may toggle once fewer
//   a clean grandmaster handover: no toggle, tu for 0.25 s (Milan v1.2 B.1.1)
//   a PHC that slews, so that the model finds steps flexptpd did not make: no
//     toggle
//
// Each case runs at 16 phases of the 100 ms tick against the slots, and with
// CLOCK_MONOTONIC behind CLOCK_MONOTONIC_RAW, equal to it and ahead of it.
//
// With MEDIA_TM (_tm), the talker is talker_tm.c's and its telemetry is checked in every case (media_tm.h): each slot
// sent is measured or left out, no slack and no wake holds a part of a step, no step makes a fault, and one the talker
// sees starts the windows anew. Then the cases of tm_cases[], where the outputs do not run on undisturbed: another
// destination, a hold, a source that stops, sends that fail, slots with no PDU. The block after each is compared with
// every PDU that was offered.

#define _GNU_SOURCE
#include "../src/talker.h"

#include <arpa/inet.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include "../src/gptp_shm.h"
#include "../src/media.h"
#if MEDIA_TM
#include "../src/media_tm_roll.h"
#endif

static int sim_send(int fd, struct mmsghdr *msgs, unsigned n, int flags);
#define sendmmsg sim_send
#ifdef TALKER_BUSY                      // the loop spins, and sends on an AF_XDP socket
#include "../src/xsk.h"
static unsigned sim_xsk_send(struct xsk *x, const uint8_t *const *ptrs, const size_t *lens, unsigned n);
#define xsk_tx_send(x, p, l, n) sim_xsk_send(x, (const uint8_t *const *)(p), l, n)
#define xsk_tx_poll(x) ((void)(x))
#define xsk_tx_lines(x, l, n, s) ((void)(x), (void)(l))
#endif
#include "../src/talker.c"

#define MS 1000000ll
#define PHC_BASE 1700000000000000000ll
#define OUTPUTS 3u                      // AAF 0, AAF 1 and the CRF output: stream IDs 1 to 3
#define CRF 2u
#define PTO_NS 2000000
#define EVENT_NS (1500 * MS + 40000)    // the event, inside a slot's wait
#define TICK_NS (100 * MS)
#define PHASES 16u
#define RAW_NS 10000000000ll            // CLOCK_MONOTONIC_RAW at the simulation's 0
#define APART_NS (400 * MS)             // CLOCK_MONOTONIC against it: this far behind, equal, or this far ahead
#define PHASE_NS (125000 - 10)          // over two CRF PDUs, and 10 ns nearer to the slots each time
#ifdef TALKER_BUSY
#define READ_NS 250                     // a read of a clock takes this long: a wait is nothing but reads
#else
#define READ_NS 50
#endif
#define GM_A 0x0a00000000000001ull
#define GM_B 0x0a00000000000002ull

struct scenario {
	const char *name;
	int64_t step_ns;                // flexptpd steps the PHC by this, counted
	int64_t again_ns;               // and again by this,
	int64_t again_after;            // so long after
	bool uncounted;                 // flexptpd does not count it: the model takes it at the next second
	int64_t late_ns;                // the run starts this much later, against the slots
	bool slow_send;                 // the slot before a tick is still being sent at the tick
	bool handover;                  // a clean grandmaster handover
	double slew;                    // the PHC runs this much fast from the event on
	unsigned restarts;              // more media clock restarts, one slot apart, from the third PDU with the
	unsigned after;                 // first toggle of this output on
	unsigned toggles[OUTPUTS];      // expected of each output
	int64_t tu_ns;                  // how long the PDUs carry tu
};

static const struct scenario scenarios[] = {
	{.name = "step -0.01 ms", .step_ns = -10000, .toggles = {1, 1, 1}, .tu_ns = 2000 * MS},
	{.name = "step +0.01 ms", .step_ns = 10000, .toggles = {1, 1, 1}, .tu_ns = 2000 * MS},
	{.name = "step -0.15 ms", .step_ns = -150000, .toggles = {1, 1, 1}, .tu_ns = 2000 * MS},
	{.name = "step +0.15 ms", .step_ns = 150000, .toggles = {1, 1, 1}, .tu_ns = 2000 * MS},
	{.name = "step -12 ms", .step_ns = -12 * MS, .toggles = {1, 1, 1}, .tu_ns = 2000 * MS},
	{.name = "step +12 ms", .step_ns = 12 * MS, .toggles = {1, 1, 1}, .tu_ns = 2000 * MS},
	{.name = "step -60 ms", .step_ns = -60 * MS, .toggles = {1, 1, 1}, .tu_ns = 2000 * MS},
	{.name = "step +60 ms", .step_ns = 60 * MS, .toggles = {1, 1, 1}, .tu_ns = 2000 * MS},
	{.name = "step -12 ms, taken during a send", .step_ns = -12 * MS, .slow_send = true, .toggles = {1, 1, 1},
	 .tu_ns = 2000 * MS},
	{.name = "step +12 ms, taken during a send", .step_ns = 12 * MS, .slow_send = true, .toggles = {1, 1, 1},
	 .tu_ns = 2000 * MS},
	{.name = "step -12 ms, not counted", .step_ns = -12 * MS, .uncounted = true, .toggles = {1, 1, 1},
	 .tu_ns = 2500 * MS},
	{.name = "step -12 ms, not counted, taken during a send", .step_ns = -12 * MS, .uncounted = true, .slow_send = true,
	 .toggles = {1, 1, 1}, .tu_ns = 2500 * MS},
	{.name = "step +60 ms, not counted, taken during a send", .step_ns = 60 * MS, .uncounted = true, .slow_send = true,
	 .toggles = {1, 1, 1}, .tu_ns = 2500 * MS},
	{.name = "step -60 ms, not counted, taken during a send", .step_ns = -60 * MS, .uncounted = true, .slow_send = true,
	 .toggles = {1, 1, 1}, .tu_ns = 2500 * MS},
	{.name = "step -2.0001 ms, not counted", .step_ns = -2000100, .uncounted = true, .toggles = {1, 1, 1},
	 .tu_ns = 2500 * MS},
	{.name = "step -2.0001 ms, not counted, taken 150 ns later", .step_ns = -2000100, .uncounted = true, .late_ns = 150,
	 .toggles = {1, 1, 1}, .tu_ns = 2500 * MS},
	{.name = "step -2.01 ms, not counted, taken during a send", .step_ns = -2010000, .uncounted = true, .slow_send = true,
	 .toggles = {1, 1, 1}, .tu_ns = 2500 * MS},
	{.name = "steps +12 and +12 ms within a tick", .step_ns = 12 * MS, .again_ns = 12 * MS, .again_after = 30 * MS,
	 .toggles = {1, 1, 1}, .tu_ns = 2000 * MS},
	{.name = "steps +12 and -12 ms within a tick", .step_ns = 12 * MS, .again_ns = -12 * MS, .again_after = 30 * MS,
	 .toggles = {1, 1, 1}, .tu_ns = 2000 * MS},
	{.name = "steps +12 and -12 ms, 125 ms apart", .step_ns = 12 * MS, .again_ns = -12 * MS, .again_after = 125 * MS,
	 .toggles = {2, 2, 2}, .tu_ns = 2000 * MS},
	{.name = "step +12 ms, a restart 3 AAF PDUs later", .step_ns = 12 * MS, .restarts = 1, .after = 0,
	 .toggles = {2, 2, 2}, .tu_ns = 2000 * MS},
	{.name = "step -12 ms, two restarts 3 AAF PDUs later", .step_ns = -12 * MS, .restarts = 2, .after = 0,
	 .toggles = {2, 2, 2}, .tu_ns = 2000 * MS},
	{.name = "step +12 ms, a restart 3 CRF PDUs later", .step_ns = 12 * MS, .restarts = 1, .after = CRF,
	 .toggles = {2, 2, 2}, .tu_ns = 2000 * MS},
	{.name = "clean handover", .handover = true, .tu_ns = 250 * MS},
	{.name = "slew at +460 ppm", .slew = 460e-6},
	{.name = "slew at -460 ppm", .slew = -460e-6},
};

static struct {
	const struct scenario *s;
	struct talker *tk;
	struct gptp_shm_block flexptpd;
	struct milan_dp dp;
	struct media_clock mc;
	struct gptp_time clk;
	int64_t mono;                   // the simulated time, which both monotonic clocks follow
	int64_t apart;                  // CLOCK_MONOTONIC less CLOCK_MONOTONIC_RAW
	int64_t next_tick;
	unsigned ticks;
	int64_t measured;               // the model's last measurement
	bool happened;                  // the event
	bool again;                     // the second step
	unsigned restarts_left;
	bool crf_first;                 // the CRF output had not marked the step's restart when another came
	uint64_t failures;
#if MEDIA_TM
	const struct tm_case *c;        // or NULL: a scenario that checks each PDU
	int64_t stall_ns;               // the next clock reading comes this much later: the thread did not run
	long level;                     // frames in the USB host's FIFO, at each look
#endif
} sim;

// What one output sent.
static struct seen {
	unsigned pdus;
	uint8_t seq;
	bool mr;
	unsigned toggles;
	unsigned since_toggle;          // PDUs with mr as it is
	unsigned held;                  // PDUs from the first toggle to the second
	int64_t last_ns;
	int64_t gap_ns;                 // the longest time between two PDUs
} seen[OUTPUTS];

static void fail(const char *what, unsigned output, long long value)
{
	if (sim.failures++ < 10u) {
		printf("  %s: output %u, PDU %u at %.3f ms: %lld\n", what, output, seen[output].pdus,
		       (double)sim.mono / 1e6, value);
	}
}

static int64_t raw_now(void) { return RAW_NS + sim.mono; }
static int64_t mono_now(void) { return raw_now() + sim.apart; }

static int64_t phc(void)
{
	int64_t t = PHC_BASE + sim.mono;
	if (sim.happened) {
		t += sim.s->step_ns + (int64_t)((double)(sim.mono - EVENT_NS) * sim.s->slew);
	}
	if (sim.again) {
		t += sim.s->again_ns;
	}
	return t;
}

#if MEDIA_TM
#define SLOW_NS 260000                  // a slot whose send ends at the next tick, and the slots it makes late
#define NEAR_NS 2100000                 // a step nothing tells of moves a figure by itself: up to the talker's STEP_NS

static struct {
	char name[96];
	const struct media_tm *shm;
	int64_t lowest[2], highest[2];  // of the slack and the wake, in all buckets
	struct media_tm now;
} tm;

static void tm_say(int level, const char *fmt, ...) { (void)level; (void)fmt; }

static void tm_start(void)
{
	char media[64];
	snprintf(media, sizeof media, "/milan-step-%d", (int)getpid());
	snprintf(tm.name, sizeof tm.name, "%s" MEDIA_TM_SUFFIX, media);
	struct mtm_settings set = {.lead_ns = 125000, .fixed_delay_ns = 125000};
	media_diagnostics = true;
	if (!media_tm_start(media, &set, tm_say) ||
	    (tm.shm == NULL && (tm.shm = shmblk_open(tm.name, sizeof *tm.shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION)) == NULL)) {
		perror("the telemetry's block");
		exit(1);
	}
	for (unsigned k = 0; k < 2u; ++k) {
		tm.lowest[k] = INT64_MAX;
		tm.highest[k] = INT64_MIN;
	}
}

static void tm_roll(void)
{
	media_tm_roll(NULL, NULL, mono_now(), phc());
	(void)shmblk_snapshot(tm.shm, &tm.now, sizeof tm.now);
}

// At each send, the thread's own open buckets and the last closed: no window shows the last one before a step. All of
// them are on the report's clock: none starts in the future, or before the one that ended
static void tm_look(void)
{
	for (unsigned k = 0; k < mtm_talker.n_series; ++k) {
		const struct mtm_series *of = &mtm_talker.series[k];
		if (of->start_ns > mono_now() || of->start_ns < of->closed.end_ns || of->closed.end_ns < of->closed.start_ns) {
			fail("a bucket off the report's clock, source", k, of->start_ns - mono_now());
		}
	}
	for (unsigned k = 0; k < 2u; ++k) {
		const struct mtm_series *of = &mtm_talker.series[k == 0 ? MTM_TALKER_SLACK : MTM_TALKER_WAKE];
		int64_t low = of->closed.samples != 0u && of->closed.min < of->min ? of->closed.min : of->min;
		int64_t high = of->closed.samples != 0u && of->closed.max > of->max ? of->closed.max : of->max;
		tm.lowest[k] = low < tm.lowest[k] ? low : tm.lowest[k];
		tm.highest[k] = high > tm.highest[k] ? high : tm.highest[k];
	}
}

static void tm_check(const struct scenario *s)
{
	tm_roll();
	const struct mtm_stat *slack = &tm.now.stat[MTM_TALKER_SLACK], *wake = &tm.now.stat[MTM_TALKER_WAKE];
	unsigned steps = s->toggles[0] - (s->restarts != 0 ? 1u : 0u);
	// each restart of the media clock beside the step starts them anew too
	if (slack->generation != 1u + steps + s->restarts || wake->generation != 1u + steps + s->restarts) {
		fail("the telemetry's generations", 0, slack->generation);
	}
	// AAF output 0 sends in every slot; one step leaves out its wake, and at most the slot it came in
	if (slack->samples + slack->left_out != seen[0].pdus || slack->left_out > steps) {
		fail("slots with no slack", 0, (long long)(seen[0].pdus - slack->samples));
	}
	if (wake->samples != slack->samples || wake->left_out != steps + slack->left_out) {
		fail("wakes left out", 0, (long long)wake->left_out);
	}
	if (slack->missed != 0u || wake->missed != 0u) {
		fail("buckets missed", 0, (long long)slack->missed);
	}
	bool sure = s->slew == 0 && !s->uncounted;
	int64_t most = sure ? SLOW_NS : NEAR_NS;
	if (tm.lowest[0] < -most || tm.highest[0] > 125000 + (sure ? 0 : NEAR_NS)) {
		fail("a slack that holds a step", 0, tm.lowest[0] < -most ? tm.lowest[0] : tm.highest[0]);
	}
	// a slack is the time left: the lead, in every ordinary slot
	if (slack->sum < (int64_t)slack->samples * 60000) {
		fail("the time left, on average", 0, slack->samples != 0u ? slack->sum / (int64_t)slack->samples : 0);
	}
	if (tm.lowest[1] < 0 || tm.highest[1] > most) {
		fail("a wake that holds a step", 0, tm.highest[1]);
	}
	const uint64_t *faults = tm.now.talker.by_kind;
	if (faults[MTM_LATE_SEND] + faults[MTM_SKIPPED] + faults[MTM_SEND_ERROR] != 0u) {
		fail("a step made a fault", 0, (long long)faults[MTM_LATE_SEND]);
	}
	// the run ends 2.5 s after the event
	bool whole = slack->window[MTM_1S].length_us != 0u && slack->window[MTM_5S].length_us == 0u;
	if (!whole) {
		fail("the windows after the event", 0, slack->window[MTM_1S].length_us);
	}
}
#endif

#if MEDIA_TM
#define SHOTS 41u
struct tm_case {
	const char *name;
	struct scenario s;
	bool crf_only;                  // the AAF outputs have no destination
	bool starts_held;               // no output has one at first
	bool loop_later;                // the loop does not own its core yet
	bool ends;                      // with no output left the run ends (no -U), as milan-mediad starts it again
	void (*at)(unsigned tick);      // what changes at a tick, after its roll
	void (*read)(void);             // before a clock is read
	// how many of the n PDUs of a slot, the first one's sequence number seq, the interface takes; NULL: all
	unsigned (*accept)(unsigned n, uint8_t seq);
	bool (*check)(void);
};
static struct media_tm shot[SHOTS];     // the block at each tick, 100 ms apart, and [0] at the end
// Every PDU offered to the interface
static struct offered {
	int64_t gptp;                   // the talker's gPTP time then
	uint32_t stamp;
	uint8_t output, seq;
	bool tu;
	bool taken;
	bool first;                     // of its slot
} offered[3u * 40000u];
static unsigned n_offered;
static void tm_tick(void)
{
	tm_roll();
	if (sim.c != NULL && sim.ticks + 1u < SHOTS) {
		shot[sim.ticks + 1u] = tm.now;
		if (sim.c->at != NULL) {
			sim.c->at(sim.ticks + 1u);
		}
	}
}
#endif

// milan-mediad's main loop: its 100 ms tick.
static void tick(void)
{
#if MEDIA_TM
	tm_tick();
#endif
	if (++sim.ticks % 10u == 0 || gptp_time_step_due(&sim.clk)) {
		gptp_time_feed(&sim.clk, raw_now(), phc(), gptp_phc_steps(&sim.clk));
		sim.measured = sim.mono;
	}
}

// When the PHC or the grandmaster changes next.
static int64_t next_event(void)
{
	if (!sim.happened) {
		return EVENT_NS;
	}
	return sim.s->again_ns != 0 && !sim.again ? EVENT_NS + sim.s->again_after : INT64_MAX;
}

static void event(void)
{
	if (sim.happened) {
		sim.again = true;
		sim.flexptpd.steps += 2u;
		return;
	}
	sim.happened = true;
	if (sim.s->step_ns != 0 && !sim.s->uncounted) {
		sim.flexptpd.steps += 2u;
	}
	if (sim.s->handover) {
		sim.dp.gm_id = GM_B;
		sim.dp.seq += 2u;
	}
}

static void advance(int64_t to)
{
	for (;;) {
		int64_t change = next_event();
		int64_t next = change < sim.next_tick ? change : sim.next_tick;
		if (next > to) {
			sim.mono = to;
			return;
		}
		sim.mono = next;
		if (next == sim.next_tick) {
			tick();
			sim.next_tick += TICK_NS;
		} else {
			event();
		}
	}
}

// The two monotonic clocks run on the simulated time, apart by what the run says. The time model reads no other here.
int __wrap_clock_gettime(clockid_t clock, struct timespec *ts);
int __wrap_clock_gettime(clockid_t clock, struct timespec *ts)
{
#if MEDIA_TM
	if (sim.c != NULL && sim.c->read != NULL) {
		sim.c->read();
	}
#endif
	advance(sim.mono + READ_NS);
#if MEDIA_TM
	int64_t stall = sim.stall_ns;
	sim.stall_ns = 0;
	advance(sim.mono + stall);
#endif
	*ts = ns_ts(clock == CLOCK_MONOTONIC_RAW ? raw_now() : mono_now());
	return 0;
}

int __wrap_clock_nanosleep(clockid_t clock, int flags, const struct timespec *until, struct timespec *left);
int __wrap_clock_nanosleep(clockid_t clock, int flags, const struct timespec *until, struct timespec *left)
{
	(void)clock;
	(void)flags;
	(void)left;
	if (ts_ns(until) > mono_now()) {
		advance(sim.mono + ts_ns(until) - mono_now());
	}
	return 0;
}

static uint64_t be(const uint8_t *p, unsigned bytes)
{
	uint64_t v = 0;
	for (unsigned i = 0; i < bytes; ++i) {
		v = v << 8 | p[i];
	}
	return v;
}

static void check_pdu(const uint8_t *frame)
{
	const uint8_t *p = frame + 18;  // after the MAC addresses, the VLAN tag and the EtherType
	bool crf = p[0] == 4;
	unsigned i = (unsigned)be(p + 4, 8) - 1u;
	struct seen *o = &seen[i];
	bool mr = (p[1] & 8u) != 0;
	bool tu = ((crf ? p[1] : p[3]) & 1u) != 0;
	uint8_t seq = p[2];

	if (o->pdus != 0 && seq != (uint8_t)(o->seq + 1u)) {
		fail("a gap in the sequence numbers", i, (int)seq - o->seq);
	}
	if (o->pdus != 0 && mr != o->mr) {
		if (o->toggles == 1u) {
			o->held = o->since_toggle;
		}
		o->toggles++;
		o->since_toggle = 0;
	}
	if (o->pdus != 0 && sim.mono - o->last_ns > o->gap_ns) {
		o->gap_ns = sim.mono - o->last_ns;
	}

	int64_t since = sim.mono - EVENT_NS;
	// the block is read within 10 ms of a change; a step is measured within a tick, and the hold starts over there
	int64_t late = sim.s->handover ? 11 * MS : sim.s->uncounted ? 500 * MS : 0;
	if (sim.s->tu_ns != 0) {
		if (!tu && sim.happened && since >= late && since < sim.s->tu_ns) {
			fail("tu clear", i, since);
		}
		if (tu && (!sim.happened || since > sim.s->again_after + sim.s->tu_ns + 111 * MS)) {
			fail("tu set", i, since);
		}
	}

	// the presentation time: the fixed delay and the PTO after the PDU's send, on the PHC's 125 us grid, but for
	// the PDUs between the step and its measurement, or in a slot that woke before it, which tu marks
	bool woke_before = sim.mono - sim.measured < 40 * READ_NS;
	if (sim.s->slew == 0 && !gptp_time_step_due(&sim.clk) && !woke_before && (!sim.happened || since >= late)) {
		int64_t due = phc() + 125000 + PTO_NS;
		int64_t stamp = crf ? (int64_t)be(p + 20, 8) : due + (int32_t)((uint32_t)be(p + 12, 4) - (uint32_t)due);
		if (stamp % 125000 != 0) {
			fail("a presentation time off the 125 us grid", i, stamp % 125000);
		}
		if (llabs(stamp - due) > 40 * READ_NS) {
			fail("a presentation time off the new time", i, stamp - due);
		}
	}

	o->seq = seq;
	o->mr = mr;
	o->since_toggle++;
	o->last_ns = sim.mono;
	o->pdus++;
}

#if MEDIA_TM
// A slot of a tm_case: its PDUs noted, those over what the case accepts not taken
static int case_send(const struct mmsghdr *msgs, unsigned n)
{
	tm_look();
	if (sim.s->slow_send && sim.next_tick - sim.mono <= 125000) {
		advance(sim.next_tick);
	}
	unsigned taken = n;
	if (sim.c->accept != NULL && n != 0u) {
		taken = sim.c->accept(n, ((const uint8_t *)msgs[0].msg_hdr.msg_iov[0].iov_base)[18 + 2]);
	}
	for (unsigned i = 0; i < n; ++i) {
		const uint8_t *p = (const uint8_t *)msgs[i].msg_hdr.msg_iov[0].iov_base + 18;
		bool crf = p[0] == 4;
		offered[n_offered++] = (struct offered){.gptp = gptp_at(&sim.clk, raw_now()), .output = (uint8_t)(be(p + 4, 8) - 1u), .seq = p[2],
							.stamp = (uint32_t)(crf ? be(p + 20, 8) : be(p + 12, 4)),
							.tu = ((crf ? p[1] : p[3]) & 1u) != 0u,
							.taken = i < taken, .first = i == 0};
	}
	if (sim.mono >= EVENT_NS + 2500 * MS) {
		atomic_store(&sim.tk->stop, true);
	}
	return taken != 0u || n == 0u ? (int)taken : -1;
}
#endif

static int sim_send(int fd, struct mmsghdr *msgs, unsigned n, int flags)
{
	(void)fd;
	(void)flags;
#if MEDIA_TM
	if (sim.c != NULL) {
		return case_send(msgs, n);
	}
	tm_look();
#endif
	for (unsigned i = 0; i < n; ++i) {
		check_pdu(msgs[i].msg_hdr.msg_iov[0].iov_base);
	}
	// the restarts beside the step's: another epoch of the media clock, as a reference's new run gives it
	const struct seen *after = &seen[sim.s->after];
	if (sim.restarts_left != 0 && after->toggles != 0 && (after->toggles > 1u || after->since_toggle >= 3u)) {
		sim.restarts_left--;
		sim.mc.epoch++;
		sim.crf_first = seen[CRF].toggles == 0;
	}
	if (sim.s->slow_send && sim.next_tick - sim.mono <= 125000) {
		advance(sim.next_tick);
	}
	if (sim.mono >= EVENT_NS + 2500 * MS) {
		atomic_store(&sim.tk->stop, true);
	}
	return (int)n;
}

#ifdef TALKER_BUSY
static struct loop busy = {.mode = LOOP_ON, .busy = LOOP_BUSY_YES};

static unsigned sim_xsk_send(struct xsk *x, const uint8_t *const *ptrs, const size_t *lens, unsigned n)
{
	(void)x;
	struct mmsghdr m[OUTPUTS] = {0};
	struct iovec v[OUTPUTS];
	for (unsigned i = 0; i < n; ++i) {
		v[i] = (struct iovec){.iov_base = (void *)(uintptr_t)ptrs[i], .iov_len = lens[i]};
		m[i].msg_hdr.msg_iov = &v[i];
	}
	int taken = sim_send(-1, m, n, 0);
	return taken > 0 ? (unsigned)taken : 0u;
}
#endif

static long no_frames(struct audio_src *s)
{
	(void)s;
#if MEDIA_TM
	return sim.level;
#else
	return 0;
#endif
}

static long no_read(struct audio_src *s, int32_t *p, unsigned n)
{
	(void)s;
#if MEDIA_TM
	if (sim.level >= (long)n) {
		memset(p, 0, sizeof *p * 2u * n);
		return (long)n;
	}
#endif
	(void)p;
	(void)n;
	return 0;
}

static int no_pitch(struct audio_src *s, long pitch)
{
	(void)s;
	(void)pitch;
	return 0;
}

// A new run of an output holds no toggle of the run before, and owes none.
static bool test_start(void)
{
	struct out o = {.mr = true, .mr_hold = 5, .mr_due = true};
	struct stream s = {.valid = true};
	struct milan_counters c = {0};
	uint64_t starts = 0;
	out_start(&o, &s, &c, &starts);
	bool ok = o.mr_hold == 0 && !o.mr_due;
	printf("%s an output's start: PDUs still to send with a toggled mr %u, a toggle owed %d\n", ok ? "[PASS]" : "[FAIL]",
	       o.mr_hold, o.mr_due);
	return ok;
}

// The talker's run through the simulated time of scenario s, from 1 us on; its report goes to rep. As milan-mediad runs
// it for `c`, a case of tm_cases[], if that is not NULL.
struct tm_case;
static void run_sim(const struct scenario *s, unsigned phase, const struct tm_case *c, struct report *rep)
{
	memset(&sim, 0, sizeof sim);
	memset(seen, 0, sizeof seen);
	sim.s = s;
#if MEDIA_TM
	sim.c = c;
	sim.level = c != NULL ? 100 : 0;
#endif
	sim.mono = 1000 + s->late_ns;
	sim.apart = ((int64_t)(phase % 3u) - 1) * APART_NS;
	sim.next_tick = TICK_NS - (int64_t)phase * PHASE_NS;
	sim.restarts_left = s->restarts;

	memcpy(sim.flexptpd.magic, GPTP_SHM_MAGIC, sizeof GPTP_SHM_MAGIC);
	sim.flexptpd.status.own_identity = 0x0a000000000000ffull;
	gptp_time_init(&sim.clk);
	sim.clk.phc_fd = 0;             // never used: the test reads the PHC
	sim.clk.step_page = &sim.flexptpd;
	gptp_time_feed(&sim.clk, raw_now(), phc(), 0);

	sim.dp.gm_id = GM_A;
	sim.dp.n_sources = OUTPUTS;
	for (unsigned i = 0; i < OUTPUTS; ++i) {
		sim.dp.sources[i].dest_mac_valid = 1;
#if MEDIA_TM
		sim.dp.sources[i].dest_mac_valid = c == NULL || (!c->starts_held && (!c->crf_only || i == CRF));
#endif
		sim.dp.sources[i].dest_mac = 0x91e0f0000001ull + i;
		sim.dp.sources[i].stream_id = i + 1u;
		sim.dp.sources[i].vlan_id = 2;
	}

	struct audio_src src = {.avail = no_frames, .read = no_read, .set_pitch = no_pitch, .channels = 2,
				.pitch_min = 999000, .pitch_max = 1001000};
	struct talker tk = {.cfg = {.src = &src, .dp = &sim.dp, .clk = &sim.clk, .mc = &sim.mc, .crf = true,
				    .n_streams = 2, .channels = {1, 1}, .usb_channels = 2, .frames_per_pdu = 6,
				    .lead_ns = 125000, .fixed_delay_ns = 125000, .pto_ns = PTO_NS,
				    .level_max = 288}};
	memset(rep, 0, sizeof *rep);
	media_clock_init(&sim.mc);
	media_clock_init(&tk.clock);
	sim.tk = &tk;
#if MEDIA_TM
	tk.cfg.late_ns = c != NULL ? 50000 : MS;        // no slot of a scenario is that late: a step makes no fault
	tk.cfg.run_always = c != NULL && !c->ends;
	tm_start();
#else
	(void)c;
#endif
#ifdef TALKER_BUSY
	busy.mode = LOOP_ON;
	busy.busy = LOOP_BUSY_YES;
#if MEDIA_TM
	if (c != NULL && c->loop_later) {
		busy.mode = LOOP_PENDING;
		busy.busy = LOOP_BUSY_NO;
	}
#endif
	tk.cfg.loop = &busy;
	struct xsk *xs = (struct xsk *)rep;     // any socket: sim_xsk_send() takes the PDUs
#else
	struct xsk *xs = NULL;
#endif
	run(&tk, -1, xs, rep);
#if MEDIA_TM
	while (!atomic_load(&tk.stop)) {        // talker_main: a new run once there is an output again
		while (atomic_load(&tk.held)) {
			advance(sim.mono + MS);
		}
		run(&tk, -1, xs, rep);
	}
#endif
}

// The longest pause of the first AAF output and of the CRF output goes to gaps[].
static bool run_phase(const struct scenario *s, unsigned phase, int64_t gaps[2])
{
	struct report rep;
	run_sim(s, phase, NULL, &rep);
#if MEDIA_TM
	tm_check(s);
#endif

	for (unsigned i = 0; i < OUTPUTS; ++i) {
		const struct milan_counters *c = i != CRF ? &rep.t[i].milan : &rep.x.milan;
		const struct seen *o = &seen[i];
		unsigned toggles = s->toggles[i] - (i == CRF && sim.crf_first ? 1u : 0u);
		if (o->toggles != toggles) {
			fail("mr toggles", i, o->toggles);
		}
		if (c->value[MILAN_SO_MEDIA_RESET] != toggles) {
			fail("MEDIA_RESET", i, c->value[MILAN_SO_MEDIA_RESET]);
		}
		if (c->value[MILAN_SO_STREAM_START] != 1u || c->value[MILAN_SO_STREAM_STOP] != 1u) {
			fail("a stream restarted", i, c->value[MILAN_SO_STREAM_START]);
		}
		if (c->value[MILAN_SO_FRAMES_TX] != o->pdus) {
			fail("FRAMES_TX", i, c->value[MILAN_SO_FRAMES_TX]);
		}
		if (s->restarts != 0 && (i == CRF) == (s->after == CRF) && o->held != 8u) {
			fail("PDUs between the two toggles", i, o->held);
		}
		// the slots start over two ahead, so three pass with no PDU at most: four slots between two AAF PDUs.
		// The CRF output sends in one slot of 16: its last was up to 2 ms before them, and its next, on the
		// new time's grid, is up to 2 ms after. A second's slew is taken at once
		int64_t slewed = (int64_t)(fabs(s->slew) * 1000 * MS);
		if (o->gap_ns > (i != CRF ? 4 : 36) * 125000ll + slewed) {
			fail("a pause", i, o->gap_ns);
		}
	}
	gaps[0] = seen[0].gap_ns > gaps[0] ? seen[0].gap_ns : gaps[0];
	gaps[1] = seen[CRF].gap_ns > gaps[1] ? seen[CRF].gap_ns : gaps[1];
	return sim.failures == 0;
}

static bool run_scenario(const struct scenario *s)
{
	int64_t gaps[2] = {0, 0};
	unsigned failed = 0, crf_first = 0;
	for (unsigned phase = 0; phase < PHASES; ++phase) {
		failed += !run_phase(s, phase, gaps);
		crf_first += sim.crf_first;
	}
	// the phases cover both orders
	if (s->restarts != 0 && s->after != CRF && (crf_first == 0 || crf_first == PHASES)) {
		failed++;
	}
	printf("%s %s: mr toggles %u, %u, %u; longest pause %.3f ms, CRF %.3f ms; %u of %u phases failed\n",
	       failed == 0 ? "[PASS]" : "[FAIL]", s->name, seen[0].toggles, seen[1].toggles, seen[2].toggles,
	       (double)gaps[0] / 1e6, (double)gaps[1] / 1e6, failed, PHASES);
	return failed == 0;
}

#if MEDIA_TM
// ---- the cases where the outputs do not run on undisturbed ----------------------------------------

static bool case_ok;

static void expect(bool cond, const char *what, long long value)
{
	if (!cond) {
		printf("  not so: %s: %lld\n", what, value);
		case_ok = false;
	}
}

static const struct mtm_stat *stat_at(unsigned tick, unsigned source)
{
	return &shot[tick].stat[source];
}

static bool whole(unsigned tick, unsigned source)
{
	return stat_at(tick, source)->window[MTM_1S].length_us != 0u;
}

// The sources of the talker's thread that this build measures: the loop's work is the loop's alone
static unsigned sources(void)
{
#ifdef TALKER_BUSY
	return MTM_TALKER_WORK + 1u;
#else
	return MTM_TALKER_WORK;
#endif
}

// Every whole window of source k since the change right after tick `at` starts after it
static void expect_starts_after(unsigned at, unsigned k)
{
	for (unsigned tick = at + 1u; tick < SHOTS && shot[tick].published_ns != 0u; ++tick) {
		const struct mtm_stat *s = stat_at(tick, k);
		int64_t starts = s->end_ns - (int64_t)s->window[MTM_1S].length_us * 1000 - (int64_t)shot[at].published_ns;
		expect(!whole(tick, k) || starts >= 0, "a window starts after the change, ns", starts);
	}
}

// Every source's 1 s window ends with the change at tick `from` and is whole again 1 s after the one at `to`: never
// with a sample from before, though its buckets went on
static void expect_cut(unsigned from, unsigned to, unsigned generations)
{
	for (unsigned k = 0; k < sources(); ++k) {
		expect_starts_after(to, k);
		expect(whole(from, k), "a whole window before the change, source", k);
		for (unsigned tick = from + 1u; tick < to + 10u; ++tick) {
			expect(!whole(tick, k), "no window across the change, source", k);
		}
		expect(whole(to + 11u, k), "a whole window 1 s after it, source", k);
		expect(stat_at(to + 11u, k)->generation == stat_at(from, k)->generation + generations, "its generations",
		       stat_at(to + 11u, k)->generation);
	}
}

static void set_destination(unsigned output, bool valid)
{
	sim.dp.sources[output].dest_mac_valid = valid;
	sim.dp.seq += 2u;
}

static void set_all(bool valid)
{
	for (unsigned i = 0; i < OUTPUTS; ++i) {
		set_destination(i, valid);
	}
}

// Counted from what was offered: slots of which the interface took a PDU over `limit_ns` after the slot's time
static unsigned slots_over(int32_t limit_ns)
{
	unsigned n = 0;
	for (unsigned i = 0; i < n_offered; ++i) {
		const struct offered *o = &offered[i];
		int32_t after = (int32_t)((uint32_t)o->gptp - (o->stamp - (uint32_t)PTO_NS));
		n += o->first && o->taken && after > limit_ns;
	}
	return n;
}

static unsigned slots_sent(bool late_only)
{
	return slots_over(late_only ? 50000 : INT32_MIN);
}

// Whether record f is of PDU o, as that went out
static bool records(const struct mtm_fault *f, const struct offered *o)
{
	bool sure = !o->tu && (f->have & MTM_AFTER_STEP) == 0u;
	return (f->have & MTM_HAVE_PDU) != 0u && ((f->have & MTM_TIME_SURE) != 0u) == sure && f->index == o->output &&
	       f->stream_id == o->output + 1u && f->seq == o->seq && f->stamp == o->stamp &&
	       ((f->have & MTM_SENT) != 0u) == o->taken;
}

// The r-th record the block still has
static const struct mtm_fault *kept(unsigned r)
{
	return r < MTM_KEPT ? &shot[0].talker.first[r] : &shot[0].talker.last[r - MTM_KEPT];
}

// The first record of a skip, with a PDU after the gap or without
static const struct mtm_fault *kept_skip(bool pdu)
{
	for (unsigned r = 0; r < shot[0].talker.delivered && r < 2u * MTM_KEPT; ++r) {
		if ((kept(r)->kinds & 1u << MTM_SKIPPED) != 0u && ((kept(r)->have & MTM_HAVE_PDU) != 0u) == pdu) {
			return kept(r);
		}
	}
	static const struct mtm_fault none;
	return &none;
}

// What each record says is of a PDU that was offered, and it has a slack only if its slot sent one
static void check_records(void)
{
	for (unsigned r = 0; r < shot[0].talker.delivered && r < 2u * MTM_KEPT; ++r) {
		const struct mtm_fault *f = kept(r);
		bool found = (f->have & MTM_HAVE_PDU) == 0u;
		for (unsigned i = 0; i < n_offered && !found; ++i) {
			found = records(f, &offered[i]);
		}
		expect(found, "a record's PDU was offered as it says, record", r);
		expect((f->have & MTM_HAVE_PDU) != 0u || (f->have & (MTM_HAVE_SLACK | MTM_SENT)) == 0u,
		       "a slot with no PDU has no slack, record", r);
		expect((f->have & MTM_SENT) == 0u || (f->have & (MTM_HAVE_SLACK | MTM_AFTER_STEP)) != 0u,
		       "one that sent has it, or a step says why not, record", r);
	}
}

static void at_move(unsigned tick)
{
	if (tick == 16u) {
		sim.dp.sources[0].dest_mac++;
		sim.dp.seq += 2u;
	}
}

static void at_one_away(unsigned tick)
{
	if (tick == 16u) {
		set_destination(1, false);
	}
}

static void at_epoch(unsigned tick)
{
	sim.mc.epoch += tick == 16u;
}

static void at_first_output(unsigned tick)
{
	if (tick == 8u) {
		set_all(true);
	}
	sim.stall_ns = tick == 4u ? 2 * MS : 0;
}

static bool check_first_output(void)
{
	const struct mtm_stat *slack = &shot[0].stat[MTM_TALKER_SLACK], *wake = &shot[0].stat[MTM_TALKER_WAKE];
	expect(stat_at(8, MTM_TALKER_WAKE)->samples == 0u && wake->samples == slack->samples, "no wake before the first output",
	       (long long)stat_at(8, MTM_TALKER_WAKE)->samples);
	expect(shot[0].talker.by_kind[MTM_LATE_SEND] + shot[0].talker.by_kind[MTM_SKIPPED] == 0u, "nor a fault",
	       (long long)shot[0].talker.by_kind[MTM_SKIPPED]);
	return case_ok;
}

static bool check_one_cut(void)
{
	expect_cut(16, 16, 1);
	expect(shot[0].talker.delivered == 0u, "no fault", (long long)shot[0].talker.delivered);
	return case_ok;
}

static void at_hold(unsigned tick)
{
	if (tick == 16u || tick == 19u) {
		set_all(tick == 19u);
	}
	sim.stall_ns = tick == 17u ? 2 * MS : 0;
}

// milan-mediad's own hold of the talker, whatever milan-ctrld publishes
static void at_held(unsigned tick)
{
	if (tick == 16u || tick == 19u) {
		talker_hold(sim.tk, tick == 16u);
	}
	sim.stall_ns = tick == 17u ? 2 * MS : 0;
}

static bool check_hold(void)
{
	expect_cut(16, 19, 2);
	for (unsigned k = 0; k < sources(); ++k) {
		expect(stat_at(19, k)->samples == stat_at(17, k)->samples, "no sample while held, source", k);
	}
	expect(shot[0].talker.by_kind[MTM_LATE_SEND] + shot[0].talker.delivered == 0u, "nothing late while held",
	       (long long)shot[0].talker.by_kind[MTM_LATE_SEND]);
	return case_ok;
}

// A step too small for the talker to start its slots anew: it catches up, and the figures leave that out, whether the
// step came in a wait or in a send
static bool check_step_caught_up(void)
{
	const struct mtm_side *f = &shot[0].talker;
	for (unsigned k = 0; k <= MTM_TALKER_WAKE; ++k) {
		expect(stat_at(32, k)->generation == 2u, "one cut, source", k);
		expect_starts_after(20, k);
		expect(whole(20, k), "a whole window before the step, source", k);
		for (unsigned tick = 21; tick < 30u; ++tick) {
			expect(!whole(tick, k), "no window across the step, source", k);
		}
		expect(whole(32, k), "a whole window 1 s after it, source", k);
	}
	// in every bucket of the run; a slow send ends at its slot's time, and the wake after it is on time
	expect(tm.highest[1] < 20 * READ_NS, "no wake holds a part of the step", tm.highest[1]);
	expect(tm.lowest[0] > -20 * READ_NS && tm.highest[0] <= 125000, "nor a slack", tm.lowest[0]);
	expect(whole(32, MTM_TALKER_FIFO) && stat_at(32, MTM_TALKER_FIFO)->generation == 1u, "the FIFO's goes on",
	       stat_at(32, MTM_TALKER_FIFO)->generation);
	expect(f->by_kind[MTM_SKIPPED] == 1u && f->by_kind[MTM_LATE_SEND] > 0u, "what the slots did is counted",
	       (long long)f->by_kind[MTM_SKIPPED]);
	expect(f->delivered > 0u, "and recorded", (long long)f->delivered);
	for (unsigned r = 0; r < f->delivered && r < MTM_KEPT; ++r) {
		expect((f->first[r].have & MTM_AFTER_STEP) != 0u, "each record names the step", r);
	}
	return case_ok;
}

// The n-th slot whose first PDU, or a later one, was not taken: that PDU
static const struct offered *refused(unsigned n)
{
	for (unsigned i = 0; i < n_offered; ++i) {
		if (!offered[i].taken && (offered[i].first || offered[i - 1u].taken) && n-- == 0u) {
			return &offered[i];
		}
	}
	static const struct offered none = {.output = 255};
	return &none;
}

// Of the slot in which the time stepped, the first PDU alone is taken
static unsigned fail_in_step(unsigned n, uint8_t seq)
{
	(void)seq;
	static uint32_t jumps;
	uint32_t before = jumps;
	jumps = gptp_time_jumps(&sim.clk);
	return jumps > before ? 1u : n;
}

static bool check_step_error(void)
{
	const struct mtm_side *f = &shot[0].talker;
	expect(f->by_kind[MTM_SEND_ERROR] == 1u && f->delivered == 1u, "the send error is counted, and recorded",
	       (long long)f->by_kind[MTM_SEND_ERROR]);
	expect(f->first[0].kinds == 1u << MTM_SEND_ERROR && records(&f->first[0], refused(0)), "its PDU", f->first[0].index);
	expect((f->first[0].have & (MTM_HAVE_SLACK | MTM_HAVE_WAKE | MTM_TIME_SURE | MTM_AFTER_STEP)) == MTM_AFTER_STEP,
	       "without the times the step is in", f->first[0].have);
	return case_ok;
}

static unsigned refusals(void)
{
	unsigned n = 0;
	for (unsigned i = 0; i < n_offered; ++i) {
		n += !offered[i].taken && (offered[i].first || offered[i - 1u].taken);
	}
	return n;
}

// Slots of three PDUs, the last the CRF output's, and of two, 50 ms apart; one at the end of the sequence numbers
static const struct {
	unsigned n;                     // the slot's PDUs, 0: any
	int seq;                        // of its first, or -1: any
	unsigned taken;
} parts[] = {{3, -1, 1}, {3, -1, 2}, {3, -1, 0}, {2, -1, 1}, {2, -1, 0}, {0, 255, 1}};
#define PARTS (sizeof parts / sizeof parts[0])

static unsigned accept_part(unsigned n, uint8_t seq)
{
	unsigned k = refusals();
	bool now = k < PARTS && sim.mono > (1600 + 50 * (int64_t)k) * MS && (parts[k].n == 0u || parts[k].n == n) &&
		   (parts[k].seq < 0 || parts[k].seq == seq);
	return now ? parts[k].taken : n;
}

static bool check_part(void)
{
	const struct mtm_side *f = &shot[0].talker;
	expect(f->by_kind[MTM_SEND_ERROR] == PARTS && f->delivered == PARTS, "each send error once",
	       (long long)f->by_kind[MTM_SEND_ERROR]);
	for (unsigned r = 0; r < PARTS; ++r) {
		expect(kept(r)->kinds == 1u << MTM_SEND_ERROR && records(kept(r), refused(r)),
		       "the record is of the first PDU not taken", kept(r)->index);
		expect(((kept(r)->have & MTM_HAVE_SLACK) != 0u) == (parts[r].taken > 0u), "a slack if another was taken, record", r);
	}
	expect(shot[0].stat[MTM_TALKER_WAKE].samples == shot[0].stat[MTM_TALKER_SLACK].samples + 2u,
	       "a slot that sent nothing has no slack", (long long)shot[0].stat[MTM_TALKER_SLACK].samples);
	return case_ok;
}

static unsigned refuse_one(unsigned n, uint8_t seq)
{
	(void)seq;
	return sim.mono > 1600 * MS && refusals() == 0u ? 0u : n;
}

// The one PDU of a slot; or one while gPTP time has not held for long enough after a step
static bool check_refused(void)
{
	const struct mtm_side *f = &shot[0].talker;
	const struct offered *o = refused(0);
	expect(f->by_kind[MTM_SEND_ERROR] == 1u && f->delivered == 1u && records(&f->first[0], o), "its record",
	       (long long)f->delivered);
	expect(o->output == (sim.c->crf_only ? CRF : 0u) && o->tu == (sim.s->step_ns != 0), "the PDU meant", o->output);
	expect((f->first[0].have & (MTM_HAVE_SLACK | MTM_HAVE_WAKE)) == MTM_HAVE_WAKE, "with its wake; nothing was sent",
	       f->first[0].have);
	return case_ok;
}

// A slot late right before the tick at which the model takes the step, so that the next wake sees it; then the first
// slot on the new time is late too
static unsigned late_around_step(unsigned n, uint8_t seq)
{
	(void)seq;
	static bool before, after;
	bool taken = gptp_time_jumps(&sim.clk) != 0u;
	if (!sim.happened) {
		before = after = false;
	} else if (!taken && !before && sim.next_tick - sim.mono <= 2 * 125000) {
		before = true;
		advance(sim.next_tick - 20000);
	} else if (taken && !after) {
		after = true;
		advance(sim.mono + 300000);
	}
	return n;
}

static void to_the_step(void)
{
	if (sim.happened && mtm_talker.lasting[0] && gptp_time_jumps(&sim.clk) == 0u) {
		advance(sim.next_tick);
	}
}

static bool check_late_around_step(void)
{
	const struct mtm_side *f = &shot[0].talker;
	expect(f->by_kind[MTM_LATE_SEND] == slots_sent(true) && slots_sent(true) >= 2u, "every late slot counted",
	       (long long)f->by_kind[MTM_LATE_SEND]);
	expect(f->delivered == 2u && f->first[0].kinds == 1u << MTM_LATE_SEND && f->first[1].kinds == 1u << MTM_LATE_SEND,
	       "a record for the run of late slots before the rebase, and one for that after it", (long long)f->delivered);
	return case_ok;
}

// From the step on, each slot takes its whole 125 us: the talker never catches up
static unsigned never_ahead(unsigned n, uint8_t seq)
{
	(void)seq;
	static int64_t last;
	if (sim.ticks < 20u) {
		last = 0;
	} else if (last != 0 && sim.mono < last + 125000) {
		advance(last + 125000);
	}
	last = sim.mono;
	return n;
}

static bool check_never_caught_up(void)
{
	const struct mtm_stat *wake = &shot[0].stat[MTM_TALKER_WAKE];
	expect(stat_at(29, MTM_TALKER_WAKE)->samples == stat_at(21, MTM_TALKER_WAKE)->samples,
	       "no sample in the second after the step", (long long)stat_at(29, MTM_TALKER_WAKE)->samples);
	expect(wake->left_out > 7990u && wake->left_out < 8010u, "nor one left out later: the lag is the talker's own then",
	       (long long)wake->left_out);
	// the slot of the step itself is none
	expect(slots_sent(true) > 15000u && shot[0].talker.by_kind[MTM_LATE_SEND] + 1u == slots_sent(true), "it stayed late",
	       slots_sent(true));
	return case_ok;
}

static void at_stall(unsigned tick)
{
	sim.stall_ns = tick == 16u ? 60 * MS : 0;
}

static bool check_long_skip(void)
{
	const struct mtm_side *f = &shot[0].talker;
	const struct offered *last = NULL, *next = NULL;
	for (unsigned i = 0; i < n_offered && next == NULL; ++i) {
		if (offered[i].output != 0u) {
			continue;
		}
		if (last != NULL && offered[i].stamp - last->stamp != 125000u) {
			next = &offered[i];
		} else {
			last = &offered[i];
		}
	}
	expect(f->by_kind[MTM_SKIPPED] == 1u && next != NULL, "one skip", (long long)f->by_kind[MTM_SKIPPED]);
	if (next != NULL) {
		unsigned slots = (next->stamp - last->stamp) / 125000u - 1u;
		expect(slots > 255u && kept_skip(true)->missed == slots, "its slots by the time stamps, more than a sequence number "
		       "counts", kept_skip(true)->missed);
		expect(records(kept_skip(true), next), "its PDU is the first after it", kept_skip(true)->index);
	}
	expect(f->by_kind[MTM_LATE_SEND] == slots_sent(true) && slots_sent(true) > 0u, "every late slot counted",
	       (long long)f->by_kind[MTM_LATE_SEND]);
	return case_ok;
}

// The slot's PDUs were due 125 us before its time: one goes 35 us after it, one 75 us
static void at_two_lates(unsigned tick)
{
	sim.stall_ns = tick == 16u ? 160000 : tick == 20u ? 200000 : 0;
}

static bool check_late_limit(void)
{
	const struct mtm_side *f = &shot[0].talker;
	expect(slots_over(25000) == 2u && slots_sent(true) == 1u, "two slots after their time, one of them over the limit",
	       slots_over(25000));
	expect(f->by_kind[MTM_LATE_SEND] == 1u && f->delivered == 1u, "one late send", (long long)f->by_kind[MTM_LATE_SEND]);
	return case_ok;
}

// A stop of 1.9 s, in which the PHC gains 1.9 ms on the raw clock: a late wake and no step
static void at_long_stop(unsigned tick)
{
	sim.stall_ns = tick == 18u ? 1900 * MS : 0;
}

static bool check_long_stop(void)
{
	const struct mtm_stat *wake = &shot[0].stat[MTM_TALKER_WAKE];
	expect(wake->generation == 1u && wake->left_out == 0u, "a slew is no step, however long the thread was stopped",
	       wake->generation);
	expect(wake->window[MTM_1S].max > 1800 * MS, "the wake is told as it was, ns", wake->window[MTM_1S].max);
	expect((kept_skip(true)->have & (MTM_HAVE_WAKE | MTM_AFTER_STEP)) == MTM_HAVE_WAKE, "and in the record",
	       kept_skip(true)->have);
	return case_ok;
}

static void at_short_stalls(unsigned tick)
{
	sim.stall_ns = tick >= 16u && tick < 24u ? 5 * MS : 0;
}

// Most slots have no PDU: they have a wake, but no slack, and none is a late send
static bool check_crf_only(void)
{
	const struct mtm_stat *slack = &shot[0].stat[MTM_TALKER_SLACK], *wake = &shot[0].stat[MTM_TALKER_WAKE];
	expect(wake->samples > 15u * slack->samples, "a slot with no PDU has a wake and no slack", (long long)slack->samples);
	expect(shot[0].talker.by_kind[MTM_LATE_SEND] == slots_sent(true) && slots_sent(true) > 0u,
	       "only a slot with a PDU is a late send", (long long)shot[0].talker.by_kind[MTM_LATE_SEND]);
	const struct mtm_fault *f = kept_skip(false);
	expect((f->have & MTM_HAVE_WAKE) != 0u && f->wake_late_ns > 4 * MS && f->missed > 0u,
	       "a skip with no PDU after it keeps its wake", f->have);
	return case_ok;
}

static void at_level(unsigned tick)
{
	sim.level = tick == 16u ? 60 : tick == 25u || tick == 26u ? 0 : 100;
}

static bool check_fifo(void)
{
	const struct mtm_window *steady = &stat_at(16, MTM_TALKER_FIFO)->window[MTM_1S];
	const struct mtm_window *dip = &stat_at(17, MTM_TALKER_FIFO)->window[MTM_1S];
	expect(steady->samples > 7900u && steady->min == 100 && steady->max == 100 && steady->sum == 100 * (int64_t)steady->samples,
	       "the level the source had, frames", steady->min);
	expect(dip->min == 60 && dip->max == 100 && dip->sum < 100 * (int64_t)dip->samples, "and its lowest", dip->min);
	for (unsigned tick = 26; tick < 37u; ++tick) {
		expect(!whole(tick, MTM_TALKER_FIFO) || stat_at(tick, MTM_TALKER_FIFO)->window[MTM_1S].samples == 0u,
		       "no window across the host's stop, tick", tick);
	}
	expect(whole(39, MTM_TALKER_FIFO) && stat_at(39, MTM_TALKER_FIFO)->generation == 3u, "a stop and a start",
	       stat_at(39, MTM_TALKER_FIFO)->generation);
	expect(whole(26, MTM_TALKER_WAKE), "the host's stop is none of the slots' own", 0);
	return case_ok;
}

#ifdef TALKER_BUSY
static void at_loop(unsigned tick)
{
	if (tick == 16u) {
		busy.mode = LOOP_ON;
		busy.busy = LOOP_BUSY_YES;
	}
}

static bool check_loop(void)
{
	for (unsigned k = 0; k < MTM_TALKER_WORK; ++k) {
		expect(whole(16, k) && !whole(17, k) && !whole(25, k) && whole(27, k), "a window of one kind of wait only, source", k);
	}
	expect(stat_at(16, MTM_TALKER_WORK)->samples == 0u, "no work before the loop runs",
	       (long long)stat_at(16, MTM_TALKER_WORK)->samples);
	expect(stat_at(27, MTM_TALKER_WORK)->window[MTM_1S].samples > 7900u, "then one of each pass",
	       stat_at(27, MTM_TALKER_WORK)->window[MTM_1S].samples);
	return case_ok;
}
#endif

static const struct tm_case tm_cases[] = {
	{.name = "no output for the first 0.8 s", .starts_held = true, .at = at_first_output, .check = check_first_output},
	{.name = "a destination moves", .at = at_move, .check = check_one_cut},
	{.name = "one output's destination away", .at = at_one_away, .check = check_one_cut},
	{.name = "a new media clock epoch", .at = at_epoch, .check = check_one_cut},
	{.name = "no destination for 0.3 s, the thread stopped 2 ms in it", .at = at_hold, .check = check_hold},
	{.name = "held for 0.3 s, the slots running on", .at = at_held, .check = check_hold},
	{.name = "held for 0.3 s, a new run after it", .ends = true, .at = at_held, .check = check_hold},
	{.name = "a step +12 ms not counted, first seen after a send",
	 .s = {.step_ns = 12 * MS, .uncounted = true, .slow_send = true}, .check = check_step_caught_up},
	{.name = "a step +12 ms not counted, first seen at a wake", .s = {.step_ns = 12 * MS, .uncounted = true},
	 .check = check_step_caught_up},
	{.name = "a step +12 ms not counted, and never caught up with", .s = {.step_ns = 12 * MS, .uncounted = true},
	 .accept = never_ahead, .check = check_never_caught_up},
	{.name = "a slot late right before a step of +12 ms, and one right after", .s = {.step_ns = 12 * MS},
	 .accept = late_around_step, .read = to_the_step, .check = check_late_around_step},
	{.name = "a step +12 ms during a send that fails in part", .s = {.step_ns = 12 * MS, .slow_send = true},
	 .accept = fail_in_step, .check = check_step_error},
	{.name = "slots taken in part", .accept = accept_part, .check = check_part},
	{.name = "a CRF PDU not taken, the slot's only one", .crf_only = true, .accept = refuse_one, .check = check_refused},
	{.name = "a send error after a step of +12 ms, before the time is certain again", .s = {.step_ns = 12 * MS},
	 .accept = refuse_one, .check = check_refused},
	{.name = "a send 35 us after its slot's time, and one 75 us", .at = at_two_lates, .check = check_late_limit},
	{.name = "the thread stopped for 60 ms", .at = at_stall, .check = check_long_skip},
	{.name = "the thread stopped for 1.9 s while the PHC slews at +1000 ppm", .s = {.slew = 1000e-6}, .at = at_long_stop,
	 .check = check_long_stop},
	{.name = "the CRF output alone, the thread stopped for 5 ms", .crf_only = true, .at = at_short_stalls,
	 .check = check_crf_only},
	{.name = "the USB host's FIFO", .at = at_level, .check = check_fifo},
#ifdef TALKER_BUSY
	{.name = "the loop owns its core from 1.6 s on", .loop_later = true, .at = at_loop, .check = check_loop},
#endif
};

static bool run_case(const struct tm_case *c, unsigned phase)
{
	struct report rep;
	n_offered = 0;
	memset(shot, 0, sizeof shot);
	case_ok = true;
	run_sim(&c->s, phase, c, &rep);
	media_tm_end(NULL, NULL, mono_now(), phc());
	(void)shmblk_snapshot(tm.shm, &shot[0], sizeof shot[0]);

	const struct mtm_stat *slack = &shot[0].stat[MTM_TALKER_SLACK];
	expect(slack->samples + slack->left_out == slots_sent(false), "a slack, or one left out, for each slot that sent",
	       (long long)(slack->samples + slack->left_out));
	uint64_t missed = 0;
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		missed += shot[0].stat[k].missed;
	}
	expect(missed == 0u, "no bucket missed", (long long)missed);
	for (unsigned tick = 5; tick <= 16u; ++tick) {
		// a closed bucket leaves the thread in the next slots, not with the next report
		int64_t behind = shot[tick].published_ns - stat_at(tick, MTM_TALKER_WAKE)->end_ns;
		expect(behind < 52 * MS, "the newest bucket is the last report's, ns", behind);
	}
	check_records();
	bool ok = c->check() && case_ok && sim.failures == 0u;
	printf("%s telemetry, %s, the clocks %lld ms apart: %u slots sent, %llu late, %llu skips, %llu send errors\n",
	       ok ? "[PASS]" : "[FAIL]", c->name, (long long)(sim.apart / MS), slots_sent(false), (unsigned long long)shot[0].talker.by_kind[MTM_LATE_SEND],
	       (unsigned long long)shot[0].talker.by_kind[MTM_SKIPPED],
	       (unsigned long long)shot[0].talker.by_kind[MTM_SEND_ERROR]);
	return ok;
}
#endif

int main(void)
{
	bool ok = test_start();
#if MEDIA_TM
	for (unsigned i = 0; i < sizeof tm_cases / sizeof tm_cases[0]; ++i) {
		for (unsigned phase = 0; phase < 3u; ++phase) {
			ok = run_case(&tm_cases[i], phase) && ok;
		}
	}
#endif
	for (unsigned i = 0; i < sizeof scenarios / sizeof scenarios[0]; ++i) {
		ok = run_scenario(&scenarios[i]) && ok;
	}
#ifdef TALKER_BUSY
	ok = ok && busy.passes != 0;
	printf("busy passes %llu\n", (unsigned long long)busy.passes);
#endif
#if MEDIA_TM
	shm_unlink(tm.name);
#endif
	return ok ? 0 : 1;
}
