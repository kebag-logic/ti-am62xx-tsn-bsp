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
// Each case runs at 16 phases of the 100 ms tick against the slots.
//
// With MEDIA_TM (_tm), the talker is talker_tm.c's and its telemetry is checked in every case (media_tm.h): each slot
// sent is measured or left out, no slack and no wake holds a part of a step, no step makes a fault, and one the talker
// sees starts the windows anew.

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
	int64_t mono;
	int64_t next_tick;
	unsigned ticks;
	int64_t measured;               // the model's last measurement
	bool happened;                  // the event
	bool again;                     // the second step
	unsigned restarts_left;
	bool crf_first;                 // the CRF output had not marked the step's restart when another came
	uint64_t failures;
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
	media_tm_roll(NULL, NULL, sim.mono, phc());
	(void)shmblk_snapshot(tm.shm, &tm.now, sizeof tm.now);
}

// At each send, the thread's own open buckets and the last closed: no window shows the last one before a step
static void tm_look(void)
{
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
	if (slack->generation != 1u + steps || wake->generation != 1u + steps) {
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

// milan-mediad's main loop: its 100 ms tick.
static void tick(void)
{
#if MEDIA_TM
	tm_roll();
#endif
	if (++sim.ticks % 10u == 0 || gptp_time_step_due(&sim.clk)) {
		gptp_time_feed(&sim.clk, sim.mono, phc(), gptp_phc_steps(&sim.clk));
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

// Every clock is the simulated one. The time model never reads another than the monotonic ones here.
int __wrap_clock_gettime(clockid_t clock, struct timespec *ts);
int __wrap_clock_gettime(clockid_t clock, struct timespec *ts)
{
	(void)clock;
	advance(sim.mono + READ_NS);
	*ts = ns_ts(sim.mono);
	return 0;
}

int __wrap_clock_nanosleep(clockid_t clock, int flags, const struct timespec *until, struct timespec *left);
int __wrap_clock_nanosleep(clockid_t clock, int flags, const struct timespec *until, struct timespec *left)
{
	(void)clock;
	(void)flags;
	(void)left;
	if (ts_ns(until) > sim.mono) {
		advance(ts_ns(until));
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

static int sim_send(int fd, struct mmsghdr *msgs, unsigned n, int flags)
{
	(void)fd;
	(void)flags;
#if MEDIA_TM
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
	return (unsigned)sim_send(-1, m, n, 0);
}
#endif

static long no_frames(struct audio_src *s)
{
	(void)s;
	return 0;
}

static long no_read(struct audio_src *s, int32_t *p, unsigned n)
{
	(void)s;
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

// The longest pause of the first AAF output and of the CRF output goes to gaps[].
static bool run_phase(const struct scenario *s, unsigned phase, int64_t gaps[2])
{
	memset(&sim, 0, sizeof sim);
	memset(seen, 0, sizeof seen);
	sim.s = s;
	sim.mono = 1000 + s->late_ns;
	sim.next_tick = TICK_NS - (int64_t)phase * PHASE_NS;
	sim.restarts_left = s->restarts;

	memcpy(sim.flexptpd.magic, GPTP_SHM_MAGIC, sizeof GPTP_SHM_MAGIC);
	sim.flexptpd.status.own_identity = 0x0a000000000000ffull;
	gptp_time_init(&sim.clk);
	sim.clk.phc_fd = 0;             // never used: the test reads the PHC
	sim.clk.step_page = &sim.flexptpd;
	gptp_time_feed(&sim.clk, sim.mono, phc(), 0);

	sim.dp.gm_id = GM_A;
	sim.dp.n_sources = OUTPUTS;
	for (unsigned i = 0; i < OUTPUTS; ++i) {
		sim.dp.sources[i].dest_mac_valid = 1;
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
	struct report rep;
	memset(&rep, 0, sizeof rep);
	media_clock_init(&sim.mc);
	media_clock_init(&tk.clock);
	sim.tk = &tk;
#if MEDIA_TM
	tk.cfg.late_ns = MS;            // no slot is that late: a step makes no fault
	tm_start();
#endif
#ifdef TALKER_BUSY
	tk.cfg.loop = &busy;
	run(&tk, -1, (struct xsk *)&rep, &rep);  // any socket: sim_xsk_send() takes the PDUs
#else
	run(&tk, -1, NULL, &rep);
#endif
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

int main(void)
{
	bool ok = test_start();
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
