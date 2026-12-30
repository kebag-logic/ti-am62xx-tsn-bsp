// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_media_tm.c - what the main thread makes of the media threads' records (src/media_tm.c): the windows against a
// plain reference that keeps every sample; what they leave out and what they do not cover; a slot's slack and a talker's
// faults; a PDU's faults, the tests and the cause of a late one; gPTP time stepping; the first and last faults, and the
// log's limit; the media clock's error, on made timelines and on the real follower's; the loops' work; the rings' and
// the block's names. The rings themselves: test_tm_ring.c.

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

// The kernel's answer to a full memory, when a test asks for it
static bool no_space;
static int fallocate_or_none(int fd, off_t at, off_t size)
{
	return no_space ? ENOSPC : posix_fallocate(fd, at, size);
}
#define posix_fallocate fallocate_or_none
#include "../src/media_tm.c"

#define MS 1000000LL
#define TICK (100 * MS)

static int failures;
#define CHECK(cond, ...) do { \
	bool ok_ = (cond); \
	printf("[%s] ", ok_ ? "PASS" : "FAIL"); \
	printf(__VA_ARGS__); \
	printf("\n"); \
	failures += !ok_; \
} while (0)

static char media_name[64], tm_name[96];
static const struct media_tm *shm;
static struct media_tm got;
static struct media_clock no_clock;
static int64_t now;                     // the test's CLOCK_MONOTONIC; gPTP time is GPTP later
static uint8_t jumps;                   // gPTP's
static unsigned lines;                  // what the log got
static char said[256];                  // the last of it
#define GPTP (1700000000000000000LL)

#define LEAD (3 * MS)
#define LATE_NS (1 * MS)
#define GUARD 20833
#define EARLY (8 * MS)

static void to_log(int level, const char *fmt, ...)
{
	(void)level;
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(said, sizeof said, fmt, ap);
	va_end(ap);
	lines++;
}

static const struct mtm_settings settings = {.talks = true, .inputs = 2, .lead_ns = LEAD, .fixed_delay_ns = 125000,
					     .late_ns = LATE_NS, .guard_ns = GUARD, .early_ns = EARLY, .loops = true};

// ---- a media thread's side ----------------------------------------------------------------------

static struct mtm_pass_writer passes;
static struct mtm_slot slot;            // the next one's record; .t goes on by itself

static struct mtm_pdu pdu_of(unsigned input, int32_t margin)
{
	return (struct mtm_pdu){.margin = margin, .seq = 7, .flags = (uint8_t)(input | MTM_PDU_TV), .written = 6};
}

static void pass_of(const struct mtm_pdu *pdus, unsigned n, int64_t late, uint8_t flags)
{
	mtm_pass_read(&passes, GPTP + now, now, GPTP + now - 1000, jumps);
	for (unsigned k = 0; k < n; ++k) {
		mtm_pdu_in(&passes, pdus[k]);
		if (pdus[k].written != MTM_NOT_PLAYED) {
			mtm_pdu_played(&passes, pdus[k].written, 0);
		}
	}
	mtm_pass_end(&passes, late, flags);
}

static void hear(struct mtm_pdu p)
{
	pass_of(&p, 1, 0, MTM_PASS_TICK | MTM_PASS_LOOPS);
}

static void hear_nothing(void)
{
	pass_of(NULL, 0, 0, MTM_PASS_TICK | MTM_PASS_LOOPS);
}

static const struct mtm_slot sent_well = {.woke = 300, .work = 20000, .level = 96, .pdus = 5, .sent = 5,
					  .flags = MTM_SLOT_LOOPS | MTM_SLOT_OUTPUT | MTM_SLOT_PLAYS};

// The slot after the last one, `skipped` more between them
static void send(struct mtm_slot s, uint32_t skipped)
{
	slot.t += ((int64_t)skipped + 1) * SLOT_NS;
	s.t = slot.t;
	s.skipped = skipped;
	s.jumps = jumps;
	mtm_slot_end(mtm_slots, s);
}

static void see(void)
{
	if (!shmblk_snapshot(shm, &got, sizeof got)) {
		perror("the block");
		exit(1);
	}
}

static void tick_with(const struct media_clock *c)
{
	media_tm_roll(&(struct mtm_tick){.now = now, .gptp_now = GPTP + now, .clock = c});
	see();
}

static void tick(void)
{
	tick_with(&no_clock);
}

static void roll(struct loop *talker_loop, int64_t at)
{
	media_tm_roll(&(struct mtm_tick){.now = at, .gptp_now = GPTP + at, .clock = &no_clock, .talker_loop = talker_loop});
}

static void start(void)
{
	rings_unmap();
	if (!media_tm_start(media_name, &settings, to_log) ||
	    (shm = shmblk_open(tm_name, sizeof *shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION)) == NULL) {
		perror("the telemetry");
		exit(1);
	}
	lines = 0;
	now = milan_mono_ns();
	media_clock_init(&no_clock);
	mtm_passes_begin(&passes, mtm_passes);
	slot = (struct mtm_slot){.t = GPTP + now};
	struct mtm_slot first = sent_well;
	first.flags |= MTM_SLOT_FIRST;
	send(first, 0);                 // the one that the next ones follow
	see();
}

static const struct mtm_stat *slack0(void)
{
	return &got.stat[MTM_LISTENER_SLACK];
}

// ---- the windows against a reference ------------------------------------------------------------

#define REF_TICKS 400u
#define REF_SAMPLES 12u
static struct {
	int64_t from, to;
	int32_t v[REF_SAMPLES];
	unsigned n;
	bool out;
} ref[REF_TICKS];
static unsigned ref_n;

static bool same_window(const struct mtm_window *w, int64_t length)
{
	int64_t min = INT64_MAX, max = INT64_MIN, sum_ = 0, covered = 0;
	uint32_t n = 0, out = 0;
	for (unsigned b = 0; b < ref_n; ++b) {
		if (ref[b].to <= ref[ref_n - 1u].to - length) {
			continue;
		}
		if (ref[b].out) {
			out++;
			continue;
		}
		covered += ref[b].to - ref[b].from;
		for (unsigned k = 0; k < ref[b].n; ++k, ++n) {
			min = ref[b].v[k] < min ? ref[b].v[k] : min;
			max = ref[b].v[k] > max ? ref[b].v[k] : max;
			sum_ += ref[b].v[k];
		}
	}
	bool there = 2 * covered >= length;
	return w->left_out == out && w->covered_us == (there ? (uint32_t)(covered / 1000) : 0u) &&
	       w->samples == n && (n == 0u || (w->min == min && w->max == max && w->sum == sum_));
}

// Ticks of 80 to 160 ms, some with a step in them, seldom one without a sample
static void windows(void)
{
	start();
	hear_nothing();
	unsigned seed = 208, wrong = 0, whole = 0, partly = 0, absent = 0;
	uint64_t samples = 0, out = 0;
	ref_n = 0;
	for (unsigned b = 0; b < REF_TICKS; ++b) {
		ref[b].from = now;
		now += (80 + rand_r(&seed) % 80) * MS;
		ref[b].to = now;
		ref[b].n = rand_r(&seed) % 9 == 0 ? 0u : (unsigned)rand_r(&seed) % REF_SAMPLES;
		ref[b].out = ref[b].n != 0u && b > 100u && (b / 40u % 2u != 0u ? rand_r(&seed) % 3 != 0 : rand_r(&seed) % 16 == 0);
		jumps += ref[b].out;
		for (unsigned k = 0; k < ref[b].n; ++k) {
			ref[b].v[k] = rand_r(&seed) % 3000000 - 500000;
			hear(pdu_of(0, ref[b].v[k]));
		}
		if (ref[b].n == 0u) {
			hear_nothing();
		}
		samples += ref[b].out ? 0u : ref[b].n;
		out += ref[b].out;
		ref_n++;
		tick();
		for (unsigned w = 0; w < MTM_WINDOWS; ++w) {
			const struct mtm_window *is = &slack0()->window[w];
			wrong += !same_window(is, window_ns[w]);
			whole += is->covered_us != 0u && is->left_out == 0u;
			partly += is->covered_us != 0u && is->left_out != 0u;
			absent += is->covered_us == 0u;
		}
	}
	CHECK(wrong == 0u && whole > 50u && partly > 50u && absent > 20u, "400 ticks: %u windows without one left out, %u with, "
	      "%u absent, %u other than the reference's", whole, partly, absent, wrong);
	CHECK(slack0()->samples == samples && slack0()->left_out == out && slack0()->lost == 0u && slack0()->end_ns == now,
	      "and in all %llu samples, %llu ticks left out, no record lost", (unsigned long long)samples, (unsigned long long)out);
}

// How long a window needs to be there after the start
static void first_window(void)
{
	start();
	unsigned at[MTM_WINDOWS] = {0};
	now = tick_was;
	hear_nothing();
	for (unsigned k = 1; k <= 60u; ++k) {
		now += TICK;
		hear(pdu_of(0, 1000));
		tick();
		for (unsigned w = 0; w < MTM_WINDOWS; ++w) {
			at[w] = at[w] == 0u && slack0()->window[w].covered_us != 0u ? k : at[w];
		}
	}
	const struct mtm_window *w = slack0()->window;
	CHECK(at[MTM_1S] == 5u && at[MTM_5S] == 25u && w[MTM_1S].covered_us == 1000000u && w[MTM_5S].covered_us == 5000000u &&
	      w[MTM_1S].samples == 10u && got.stat[MTM_LISTENER_SLACK + 1].window[MTM_1S].samples == 0u,
	      "a window comes with half of its time, after %u and %u ticks, and says how much it covers", at[MTM_1S], at[MTM_5S]);
}

// A thread that stands still gives no record: its figures get old, and none of their windows goes on
static void stands_still(void)
{
	start();
	hear_nothing();
	for (unsigned k = 0; k < 6u; ++k) {
		now += TICK;
		hear(pdu_of(0, 1000));
		send(sent_well, 0);
		tick();
	}
	static struct loop loop;
	atomic_store(&loop.bins[20], 800);
	roll(&loop, now);
	const int64_t last = now;
	const struct mtm_window then = slack0()->window[MTM_1S];
	for (unsigned k = 0; k < 30u; ++k) {
		now += TICK;
		roll(&loop, now);
	}
	see();
	CHECK(slack0()->end_ns == last && got.stat[MTM_TALKER_WORK].end_ns == last &&
	      got.stat[MTM_LISTENER_DELAY].end_ns == last && got.stat[MTM_TALKER_SLACK].end_ns == last &&
	      memcmp(&slack0()->window[MTM_1S], &then, sizeof then) == 0 && then.covered_us == 600000u && got.published_ns == now,
	      "no record for 3 s: the newest report is 3 s old, and covers what it did");
}

// The packet socket's passes come as its PDUs do: what is lost of them is known by the times of the others
static void passes_of_any_rate(void)
{
	start();
	const uint32_t given = 2u * MTM_RING;
	for (uint32_t k = 0; k < given; ++k) {
		now += 62500;
		pass_of(NULL, 0, 0, 0);
	}
	tick();
	const uint32_t covered = slack0()->window[MTM_1S].covered_us;
	CHECK(slack0()->lost == MTM_RING + 1u && covered == (MTM_RING - 2u) * 125u / 2u, "a pass every 62.5 us, half of them lost: "
	      "%u us covered", covered);
	now += 3600 * 1000 * MS;
	tick();
	pass_of(NULL, 0, 0, 0);
	now += TICK;
	tick();
	CHECK(slack0()->window[MTM_1S].covered_us == 0u && slack0()->end_ns == now, "and one after an hour covers its own tick alone");
}

// The main thread away for as long as the ring, and longer: a record that is gone takes its 125 us from the window
static void away(void)
{
	start();
	now = tick_was;
	hear_nothing();
	const uint32_t given = MTM_RING + 7999u;
	for (uint32_t k = 0; k < given; ++k) {
		now += SLOT_NS;
		hear(pdu_of(0, 1000));
		send(sent_well, 0);
	}
	tick();
	const struct mtm_stat *in = slack0(), *out = &got.stat[MTM_TALKER_SLACK];
	CHECK(in->lost == 8001u && out->lost == 8001u && in->samples == MTM_RING - 1u && out->samples == MTM_RING - 1u &&
	      in->window[MTM_1S].covered_us == (MTM_RING - 2u) * 125u, "the main thread away for %u passes: %llu lost, the window "
	      "covers the %u us of the others", given, (unsigned long long)in->lost, in->window[MTM_1S].covered_us);
	CHECK(got.talker.found == 0u && got.listener.found == 0u, "and no fault is made of the ones that are gone");
}

// What the first slot after a hold speaks for was no part of its tick, and does not fill in for ticks left out later
static void held_then_stepped(void)
{
	start();
	now = tick_was;
	const uint32_t slots = TICK / SLOT_NS;
	const struct mtm_window *w = &got.stat[MTM_TALKER_SLACK].window[MTM_1S];
	for (unsigned k = 0; k < 9u; ++k) {
		now += k == 0u ? 3000 * MS : 0;
		tick();                         // the main thread was not held
		now += TICK;
		jumps += k == 1u;
		send(sent_well, k == 0u ? 23984 : 0);
		for (uint32_t j = 1; j < slots; ++j) {
			send(sent_well, 0);
		}
		tick();
	}
	CHECK(w->left_out == 8u && w->samples == slots + 1u && w->covered_us == 0u,
	      "held for 3 s, then a gPTP step: 0.1 s of figures make no "
	      "window (%u left out, %u us covered, %u samples)", w->left_out, w->covered_us, w->samples);
}

// Longer than the covered time's field can say: no window, not one of the rest
static void still_for_over_an_hour(void)
{
	start();
	struct mtm_slot first = sent_well;
	first.flags |= MTM_SLOT_FIRST;
	now += 4295100 * MS;
	send(first, 34360783);
	tick();
	CHECK(got.stat[MTM_TALKER_SLACK].window[MTM_1S].covered_us == 0u && got.stat[MTM_TALKER_SLACK].window[MTM_5S].covered_us == 0u,
	      "the program stopped for 4295.1 s: no window");
}

// Slots skipped are time that the talker did not run: the record after them covers it. Lost passes cover nothing, also when
// some were taken before them
static void covers(void)
{
	start();
	now = tick_was;
	for (unsigned k = 0; k < 10u; ++k) {
		now += TICK;
		send(sent_well, TICK / SLOT_NS - 1);
		tick();
	}
	CHECK(got.stat[MTM_TALKER_SLACK].window[MTM_1S].covered_us == 1000000u, "one slot sent of each 800: the whole second is covered");
	start();
	now = tick_was;
	hear_nothing();
	for (uint32_t k = 0; k < 800u; ++k) {
		now += SLOT_NS;
		hear_nothing();
	}
	tick();
	const uint32_t given = MTM_RING + 40000u;
	for (uint32_t k = 0; k < given; ++k) {
		now += SLOT_NS;
		hear_nothing();
	}
	tick();
	const uint32_t covered = got.stat[MTM_LISTENER_DELAY].window[MTM_1S].covered_us;
	CHECK(got.stat[MTM_LISTENER_DELAY].lost == 40001u && covered == (MTM_RING - 2u) * 125u,
	      "passes lost after others were taken: %u us "
	      "covered by those that are left", covered);
}

// ---- the talker ---------------------------------------------------------------------------------

static bool talker_window(enum mtm_source s, int64_t min, int64_t max, uint32_t n)
{
	const struct mtm_window *w = &got.stat[s].window[MTM_1S];
	return w->samples == n && (n == 0u || ((s == MTM_TALKER_WAKE || w->min == min) && w->max == max));
}

static void talker_figures(void)
{
	start();
	struct mtm_slot idle = sent_well, sleeps = sent_well, stopped = sent_well;
	idle.sent = idle.pdus = 0;
	idle.woke = 900000;
	idle.level = 40;
	sleeps.flags &= (uint8_t)~MTM_SLOT_LOOPS;
	sleeps.woke = 70000;
	sleeps.work = 0;
	stopped.flags &= (uint8_t)~MTM_SLOT_PLAYS;
	stopped.level = 0;
	stopped.work = 25000;
	now += TICK;
	send(sent_well, 0);
	send(idle, 0);
	send(sleeps, 0);
	send(stopped, 0);
	now = tick_was + 600 * MS;
	tick();
	CHECK(talker_window(MTM_TALKER_SLACK, LEAD - 25300, LEAD - 20300, 3) && talker_window(MTM_TALKER_WAKE, 0, 70000, 4) &&
	      talker_window(MTM_TALKER_FIFO, 40, 96, 4) && got.talker.found == 0u,
	      "a slot's slack from the loops, the wake of those that sent, the level while the host plays");
}

static void talker_faults(void)
{
	static const struct {
		const char *what;
		int32_t woke, work;
		uint32_t skipped;
		uint8_t sent, flags;
		uint8_t kinds;
		int64_t slack;                  // `woke` is after the time of the slot sent, the skipped ones not in it
	} t[] = {
		{"as late as is allowed", LEAD + LATE_NS - 20000, 20000, 0, 5, MTM_SLOT_LOOPS | MTM_SLOT_OUTPUT, 0, 0},
		{"1 ns later", LEAD + LATE_NS - 19999, 20000, 0, 5, MTM_SLOT_LOOPS | MTM_SLOT_OUTPUT, 1u << MTM_LATE_SEND, -LATE_NS - 1},
		{"a late wake, its slots skipped", 0, 20000, 40, 5, MTM_SLOT_LOOPS | MTM_SLOT_OUTPUT, 1u << MTM_SKIPPED,
		 LEAD - 20000},
		{"more slots skipped than 16 bits count", 0, 20000, 65536, 5, MTM_SLOT_LOOPS | MTM_SLOT_OUTPUT, 1u << MTM_SKIPPED,
		 LEAD - 20000},
		{"slots skipped that no output had", 40 * SLOT_NS, 20000, 40, 0, MTM_SLOT_LOOPS, 0, 0},
		{"a PDU not taken", 300, 20000, 0, 4, MTM_SLOT_LOOPS | MTM_SLOT_OUTPUT, 1u << MTM_SEND_ERROR, LEAD - 20300},
		{"all three", LEAD + LATE_NS, 20000, 2, 4, MTM_SLOT_LOOPS | MTM_SLOT_OUTPUT,
		 1u << MTM_LATE_SEND | 1u << MTM_SKIPPED | 1u << MTM_SEND_ERROR, -LATE_NS - 20000},
	};
	for (unsigned k = 0; k < sizeof t / sizeof t[0]; ++k) {
		start();
		struct mtm_slot s = {.woke = t[k].woke, .work = t[k].work, .pdus = t[k].sent != 0u ? 5 : 0, .sent = t[k].sent,
				     .flags = t[k].flags};
		send(s, t[k].skipped);
		tick();
		const struct mtm_fault *f = &got.talker.first[0];
		const bool none_ = t[k].kinds == 0u, wake = t[k].skipped == 0u;
		CHECK(got.talker.found == !none_ && (none_ || (f->kinds == t[k].kinds && f->missed == t[k].skipped &&
		      f->slack_ns == t[k].slack && (!wake || f->wake_late_ns == t[k].woke) && f->gptp_ns == slot.t - t[k].slack &&
		      f->presentation_ns == slot.t - LEAD + 125000 &&
		      f->have == (MTM_HAVE_STAMP | (wake ? MTM_HAVE_WAKE : 0u) | MTM_HAVE_SLACK | MTM_TIME_SURE))) &&
		      got.stat[MTM_TALKER_WAKE].window[MTM_1S].samples == 1u + (wake && t[k].sent != 0u),
		      "the talker, %s", t[k].what);
	}
}

// The last fault, or none of a kind
static const struct mtm_fault *last_fault(const struct mtm_side *side)
{
	return side->found <= MTM_KEPT ? &side->first[side->found == 0u ? 0u : side->found - 1u]
				       : &side->last[side->found <= 2u * MTM_KEPT ? side->found - MTM_KEPT - 1u : MTM_KEPT - 1u];
}

// The talker's loop ends when no output streams, and begins again on the same ring
static void talker_runs(void)
{
	start();
	send(sent_well, 805);
	tick();
	const uint64_t skips = got.talker.found;
	struct mtm_slot first = sent_well;
	first.flags |= MTM_SLOT_FIRST;
	slot.t += 150 * MS;
	send(first, 0);
	send(sent_well, 0);
	now += TICK;
	tick();
	CHECK(skips == 1u && got.talker.found == 1u && got.stat[MTM_TALKER_SLACK].left_out == 0u, "a new run of the talker's loop is no "
	      "skip and no step");
	static const uint32_t held[] = {3, 65536, 80000};
	for (unsigned k = 0; k < 3u; ++k) {
		send(first, held[k]);
		tick();
		const struct mtm_fault *f = last_fault(&got.talker);
		CHECK(got.talker.found == 2u + k && f->missed == held[k] && (f->have & MTM_HAVE_WAKE) == 0u,
		      "a run held before its first slot: %u skipped", f->missed);
	}
	send(sent_well, UINT32_MAX);
	tick();
	CHECK(last_fault(&got.talker)->missed == UINT32_MAX && strstr(said, "skipped at least 4294967295 slots") != NULL &&
	      mtm_count(UINT32_MAX - 1u) == UINT32_MAX - 1u && mtm_count((1ull << 32) + 5u) == UINT32_MAX,
	      "a count over its field stays at the field's end: so many or more");
}

// What a record says of itself does not need the one before it
static void refused_alone(void)
{
	struct mtm_slot refused = sent_well, first = sent_well;
	refused.sent = 4;
	first.sent = 0;
	first.flags |= MTM_SLOT_FIRST;
	start();
	now += TICK;
	send(first, 0);
	tick();
	CHECK(got.talker.by_kind[MTM_SEND_ERROR] == 1u, "a refused PDU in a run's first slot is told");
	for (uint32_t k = 0; k < MTM_RING + 2u; ++k) {
		now += SLOT_NS;
		send(k == 3u ? refused : sent_well, k < 3u ? 7 : k == 3u ? 64 : 0);
	}
	tick();
	const struct mtm_fault *f = last_fault(&got.talker);
	CHECK(got.stat[MTM_TALKER_SLACK].lost == 3u && got.talker.found == 2u && f->kinds == (1u << MTM_SEND_ERROR | 1u << MTM_SKIPPED) &&
	      f->missed == 64u && (f->have & MTM_HAVE_WAKE) == 0u,
	      "and in the first one after lost records, with the slots that it skipped itself: %u", f->missed);
}

// The program stopped for seconds: the slots are skipped down to one that is late still, or the wake is over its field
static void talker_stopped(void)
{
	start();
	struct mtm_slot s = sent_well;
	s.woke = LEAD + 1755000;
	send(s, 23984);
	now += 3000 * MS;
	tick();
	const struct mtm_fault *f = last_fault(&got.talker);
	CHECK(got.talker.found == 1u && f->kinds == (1u << MTM_SKIPPED | 1u << MTM_LATE_SEND) && f->slack_ns == -1775000 &&
	      (f->have & MTM_HAVE_WAKE) == 0u && got.stat[MTM_TALKER_WAKE].samples == 1u,
	      "3 s without the talker: late still, by %lld ns", (long long)-f->slack_ns);
	s.woke = INT32_MAX;
	const uint64_t before = got.stat[MTM_TALKER_SLACK].samples;
	send(s, 0);
	tick();
	f = last_fault(&got.talker);
	CHECK(got.talker.found == 2u && f->kinds == 1u << MTM_LATE_SEND && (f->have & (MTM_HAVE_WAKE | MTM_HAVE_SLACK)) == 0u &&
	      got.stat[MTM_TALKER_SLACK].samples == before, "a wake over its field: late, and no time to say how much");
}

// The time of a slot sent with tu is not sure
static void talker_unsure(void)
{
	start();
	struct mtm_slot s = sent_well;
	s.sent = 4;
	s.flags |= MTM_SLOT_TU;
	send(s, 0);
	tick();
	CHECK(got.talker.found == 1u && (got.talker.first[0].have & (MTM_HAVE_STAMP | MTM_TIME_SURE)) == MTM_HAVE_STAMP,
	      "with tu a slot's time is there, and not sure");
}

// ---- the listener -------------------------------------------------------------------------------

static void sequence_steps(void)
{
	static const struct {
		uint8_t gap;
		uint8_t kind;
		uint32_t missing, back;
	} t[] = {{0, 0, 0, 0}, {1, 1u << MTM_MISSING, 1, 0}, {126, 1u << MTM_MISSING, 126, 0}, {127, 1u << MTM_BACK, 0, 1},
		 {254, 1u << MTM_BACK, 0, 1}, {255, 1u << MTM_BACK, 0, 1}};
	for (unsigned k = 0; k < sizeof t / sizeof t[0]; ++k) {
		start();
		struct mtm_pdu p = pdu_of(1, 1000);
		p.gap = t[k].gap;
		hear(p);
		tick();
		const struct mtm_fault *f = &got.listener.first[0];
		CHECK(got.input[1][MTM_N_MISSING] == t[k].missing && got.input[1][MTM_N_BACK] == t[k].back &&
		      got.listener.found == (t[k].kind != 0u) && f->kinds == t[k].kind &&
		      (t[k].kind == 0u || (f->missed == t[k].missing && f->index == 1u && f->seq == 7u &&
					   f->last_seq == (uint8_t)(6u - t[k].gap) && (f->have & MTM_HAVE_LAST_SEQ) != 0u)),
		      "sequence number 7 after %u: %u missing, %u back", (uint8_t)(6u - t[k].gap), t[k].missing, t[k].back);
	}
}

#define T(test) (1u << MTM_TEST_##test)
// A late PDU's record: which tests found it, by how much, and whether the pass's delay of `delay` explains it
static void late_pdus(void)
{
	static const struct {
		const char *what;
		int32_t margin;
		int8_t written;
		uint8_t flags;
		int64_t delay;
		uint8_t tests;
		int64_t deficit;
		uint8_t cause;
	} t[] = {
		{"written in part, inside the guard", 5833, 3, MTM_PDU_TV | MTM_PDU_SHORT, 15000, T(SHORT), 15000, MTM_N_LATE_COVERS},
		{"and the delay 1 ns shorter than that", 5833, 3, MTM_PDU_TV | MTM_PDU_SHORT, 14999, T(SHORT), 15000, MTM_N_LATE_UNKNOWN},
		{"the delay as much shorter as it can seem", 5833, 3, MTM_PDU_TV | MTM_PDU_SHORT, 14000, T(SHORT), 15000, MTM_N_LATE_UNKNOWN},
		{"and 1 ns more", 5833, 3, MTM_PDU_TV | MTM_PDU_SHORT, 13999, T(SHORT), 15000, MTM_N_LATE_SHORT},
		{"for an idle playout", -400000, -1, MTM_PDU_TV, 1000, T(IDLE), 150000, MTM_N_LATE_SHORT},
		{"held off the media clock, and all of its 3 frames written", -9000, 3, MTM_PDU_TV | MTM_PDU_HELD_LATE, 9000,
		 T(HELD), 9000, MTM_N_LATE_COVERS},
		{"held, and written in part", -9000, 2, MTM_PDU_TV | MTM_PDU_SHORT | MTM_PDU_HELD_LATE, 1000, T(HELD) | T(SHORT), 29833,
		 MTM_N_LATE_SHORT},
		{"held, for an idle playout", -300000, -1, MTM_PDU_TV | MTM_PDU_HELD_LATE, 1000, T(HELD) | T(IDLE), 300000,
		 MTM_N_LATE_SHORT},
	};
	for (unsigned k = 0; k < sizeof t / sizeof t[0]; ++k) {
		start();
		struct mtm_pdu p = {.margin = t[k].margin, .seq = 7, .written = t[k].written, .flags = t[k].flags | MTM_PDU_LATE};
		pass_of(&p, 1, t[k].delay - 1000, MTM_PASS_TICK);
		tick();
		const struct mtm_fault *f = &got.listener.first[0];
		bool tests = true;
		for (unsigned b = 0; b < MTM_LATE_TESTS; ++b) {
			tests = tests && got.input[0][MTM_N_TEST + b] == (t[k].tests >> b & 1u);
		}
		uint64_t causes = 0;
		for (unsigned b = MTM_N_LATE_COVERS; b <= MTM_N_LATE_UNKNOWN; ++b) {
			causes += got.input[0][b];
		}
		CHECK(tests && causes == 1u && got.input[0][t[k].cause] == 1u && f->kinds == 1u << MTM_LATE && f->tests == t[k].tests &&
		      f->deficit_ns == t[k].deficit && f->written == t[k].written && f->delay_ns == t[k].delay &&
		      f->slack_ns == t[k].margin && f->presentation_ns == GPTP + now + t[k].margin && got.listener.by_kind[MTM_LATE] == 1u,
		      "late, %s: by %lld ns", t[k].what, (long long)f->deficit_ns);
	}
}
#undef T

static void early_pdus(void)
{
	start();
	struct mtm_pdu at = pdu_of(0, EARLY), past = pdu_of(0, EARLY + 1), no_stamp = pdu_of(0, EARLY + 1);
	past.written = MTM_NOT_PLAYED;
	no_stamp.flags = 0;
	hear(at);
	hear(past);
	hear(no_stamp);
	tick();
	CHECK(got.listener.found == 1u && got.listener.by_kind[MTM_EARLY] == 1u && got.listener.first[0].slack_ns == EARLY + 1 &&
	      slack0()->samples == 1u, "early: past the window, with a stamp; only the PDU that was placed has its slack in the window");
}

// Of what the packet socket gave nobody knows how long it waited. In a pass with another read a PDU keeps its margin and
// its sequence number; which read it is of is not in the record, so neither its delay nor its stamp is told
static void unknown_delay(void)
{
	static const struct {
		const char *what;
		unsigned before, again;         // PDUs before the pass's read, and reads after it
		uint8_t flags;
	} t[] = {{"from the packet socket", 0, 0, 0}, {"taken before the pass's read", 1, 0, MTM_PASS_TICK},
		 {"in a pass with a second read", 0, 1, MTM_PASS_TICK}};
	for (unsigned k = 0; k < 3u; ++k) {
		start();
		struct mtm_pdu p = pdu_of(0, 5833);
		p.flags |= MTM_PDU_LATE | MTM_PDU_SHORT;
		if (t[k].before != 0u) {
			mtm_pdu_in(&passes, p);
			mtm_pdu_played(&passes, 3, 0);
		}
		mtm_pass_read(&passes, GPTP + now, now, GPTP + now, jumps);
		if (t[k].again != 0u) {
			mtm_pass_read_again(&passes);
		}
		if (t[k].before == 0u) {
			mtm_pdu_in(&passes, p);
			mtm_pdu_played(&passes, 3, 0);
		}
		mtm_pass_end(&passes, 500000, t[k].flags);
		tick();
		const struct mtm_fault *f = &got.listener.first[0];
		const uint16_t time = k == 0u ? MTM_HAVE_STAMP | MTM_TIME_SURE : 0u;
		CHECK(got.listener.found == 1u && (f->have & (MTM_HAVE_DELAY | MTM_HAVE_STAMP | MTM_TIME_SURE)) == time &&
		      (f->have & MTM_HAVE_SLACK) != 0u && f->slack_ns == 5833 && f->seq == 7u && got.input[0][MTM_N_LATE_UNKNOWN] == 1u &&
		      got.stat[MTM_LISTENER_DELAY].samples == (k != 0u), "%s: late, and no delay to explain it", t[k].what);
	}
}

// The thread held between its wake and its look at the ring, for longer than a step of the clock: no step, but the cause
static void held_before_its_look(void)
{
	start();
	hear(pdu_of(0, 1000));
	now += SLOT_NS + 2 * MS;
	struct mtm_pdu p = pdu_of(0, 5833);
	p.flags |= MTM_PDU_LATE | MTM_PDU_SHORT;
	mtm_pass_read(&passes, GPTP + now, now, GPTP + now - 2 * MS, jumps);
	mtm_pdu_in(&passes, p);
	mtm_pdu_played(&passes, 3, 0);
	mtm_pass_end(&passes, 0, MTM_PASS_TICK);
	tick();
	CHECK(slack0()->left_out == 0u && got.listener.found == 1u && got.listener.first[0].delay_ns == 2 * MS &&
	      got.input[0][MTM_N_LATE_COVERS] == 1u, "a look at the ring 2 ms after the wake is no step, and explains a late PDU");
}

static void listener_figures(void)
{
	start();
	struct mtm_pdu p[15];
	for (unsigned k = 0; k < 15u; ++k) {
		p[k] = pdu_of(k % 2u, (int32_t)k);
	}
	p[1].flags |= MTM_PDU_TU | MTM_PDU_BY_COUNT;
	p[2].flags &= (uint8_t)~MTM_PDU_TV;
	pass_of(p, 15, 4000, MTM_PASS_TICK);
	pass_of(p, 0, 0, MTM_PASS_TICK);
	now = tick_was + 600 * MS;
	tick();
	const struct mtm_window *a = &slack0()->window[MTM_1S], *b = &got.stat[MTM_LISTENER_SLACK + 1].window[MTM_1S];
	const struct mtm_window *delay = &got.stat[MTM_LISTENER_DELAY].window[MTM_1S], *drain = &got.stat[MTM_LISTENER_DRAIN].window[MTM_1S];
	CHECK(a->samples == 5u && a->min == 0 && a->max == 10 && b->samples == 5u && b->min == 3 && b->max == 11 &&
	      delay->samples == 2u && delay->max == 5000 && delay->sum == 6000 && drain->min == 0 && drain->max == 15 && drain->sum == 15 &&
	      got.listener.unseen == 3u, "15 PDUs in a pass: the slack of the 10 whose stamps are sure, and 3 that nobody looked into");
}

// ---- gPTP time steps ----------------------------------------------------------------------------

static void steps(void)
{
	start();
	hear(pdu_of(0, 1000));
	now += TICK;
	tick();
	jumps++;
	struct mtm_pdu p = pdu_of(0, 5833);
	p.written = 3;
	p.flags |= MTM_PDU_LATE | MTM_PDU_SHORT;
	hear(p);
	struct mtm_slot refused = sent_well;
	refused.sent = 4;
	send(refused, 0);
	const int64_t stepped_at = slot.t;
	now += TICK;
	tick();
	const struct mtm_fault *in = &got.listener.first[0], *out = &got.talker.first[0];
	CHECK(slack0()->left_out == 1u && got.stat[MTM_LISTENER_DELAY].left_out == 1u && got.stat[MTM_LISTENER_DRAIN].left_out == 0u &&
	      got.stat[MTM_TALKER_SLACK].left_out == 1u && got.stat[MTM_TALKER_WAKE].left_out == 1u && got.stat[MTM_TALKER_FIFO].left_out == 0u,
	      "a step: the tick is in no window of times, but in those of frames and PDUs");
	CHECK((in->have & (MTM_AFTER_STEP | MTM_TIME_SURE | MTM_HAVE_DELAY)) == MTM_AFTER_STEP && got.input[0][MTM_N_LATE_UNKNOWN] == 1u &&
	      (out->have & (MTM_AFTER_STEP | MTM_TIME_SURE | MTM_HAVE_SLACK | MTM_HAVE_WAKE)) == MTM_AFTER_STEP,
	      "and a fault in it says so, without the times that the step is in");
	hear(pdu_of(0, 1000));
	unsigned ticks = 0;
	do {
		for (unsigned k = 0; k < 800u; ++k) {
			send(sent_well, 0);
		}
		now += TICK;
		tick();
		ticks++;
	} while (got.stat[MTM_TALKER_SLACK].left_out == ticks + 1u);
	CHECK(slack0()->left_out == 1u && ticks == 11u && slot.t - stepped_at > RECOVERS_NS, "the listener goes on at once, the talker "
	      "after the second that its slots may take to catch up: %u ticks", ticks);
}

// A step that no count tells of shows in the times
static void steps_not_counted(void)
{
	const int64_t off[] = {GPTP_BACK_NS + 100000, GPTP_BACK_NS + 100001, -(GPTP_BACK_NS + 100000), -(GPTP_BACK_NS + 100001)};
	for (unsigned k = 0; k < 4u; ++k) {
		start();
		hear(pdu_of(0, 1000));
		now += TICK;
		mtm_pass_read(&passes, GPTP + now + off[k], now, GPTP + now + off[k], jumps);
		mtm_pass_end(&passes, 0, MTM_PASS_TICK);
		tick();
		CHECK(got.stat[MTM_LISTENER_DELAY].left_out == k % 2u, "gPTP time %lld ns off after 100 ms: %s", (long long)off[k],
		      k % 2u != 0u ? "a step" : "no step");
	}
	// A followed media clock's slots are longer or shorter than 125 us: over many skipped ones that is no step
	start();
	slot.t += 5 * SLOT_NS;
	send(sent_well, 50000);
	tick();
	CHECK(got.stat[MTM_TALKER_SLACK].left_out == 0u && (last_fault(&got.talker)->have & MTM_AFTER_STEP) == 0u,
	      "6 s of slots skipped on a media clock 100 ppm slower: no step");
	static const int64_t moved[] = {SLOT_NS / 2 - 1, -3 * SLOT_NS, 5 * SLOT_NS};
	for (unsigned k = 0; k < 3u; ++k) {
		start();
		slot.t += moved[k];
		send(sent_well, 0);
		tick();
		CHECK(got.stat[MTM_TALKER_SLACK].left_out == (k != 0u) && got.talker.found == 0u, "the talker's slots moved by %lld ns, "
		      "none skipped: %s", (long long)moved[k], k != 0u ? "they started over" : "the media clock's own step");
	}
}

// A slot after skipped ones can carry a counted step as well: its count stands, its time does not
static void step_with_skipped(void)
{
	start();
	send(sent_well, 0);
	now += TICK;
	tick();
	jumps++;
	send(sent_well, 40);
	now += TICK;
	tick();
	const struct mtm_fault *f = &got.talker.first[0];
	CHECK(got.talker.found == 1u && f->missed == 40u && (f->have & (MTM_AFTER_STEP | MTM_TIME_SURE)) == MTM_AFTER_STEP &&
	      got.stat[MTM_TALKER_SLACK].left_out == 1u, "40 slots skipped and a step counted: both told");
}

static void step_among_lost(void)
{
	start();
	hear(pdu_of(0, 1000));
	send(sent_well, 0);
	tick();
	jumps++;
	for (uint32_t k = 0; k < MTM_RING + 10u; ++k) {
		now += SLOT_NS;
		hear(pdu_of(0, 1000));
		send(sent_well, 0);
	}
	tick();
	CHECK(slack0()->left_out == 1u && got.stat[MTM_TALKER_SLACK].left_out == 1u && slack0()->lost == 11u,
	      "a step in a record that is gone is known by the ones after it");
}

// ---- the faults kept ----------------------------------------------------------------------------

static void kept(void)
{
	start();
	for (unsigned k = 0; k < 15u; ++k) {
		struct mtm_pdu p = pdu_of(0, 1000);
		p.gap = 1;
		p.seq = (uint8_t)k;
		hear(p);
		if (k == 2u) {
			tick();
		}
	}
	const int64_t first_at = now;
	now += TICK;
	tick();
	bool same = true;
	for (unsigned k = 0; k < MTM_KEPT; ++k) {
		same = same && got.listener.first[k].seq == k && got.listener.last[k].seq == 11u + k;
	}
	CHECK(same && got.listener.found == 15u && got.listener.first[2].taken_ns == first_at && got.listener.first[3].taken_ns == now,
	      "of 15 faults the first four and the last four are kept, with the tick that took each");
	CHECK(lines == 8u && strstr(said, "input 0: 1 PDUs missing;") != NULL, "the log has %u lines of them, the last: %s", lines, said);
	now += 11000 * MS;
	send(sent_well, 0);
	struct mtm_slot refused = sent_well;
	refused.sent = 4;
	send(refused, 3);
	tick();
	CHECK(lines == 10u && strstr(said, "talker: skipped 3 slots; a PDU not taken;") != NULL, "after 10 s how many it left out, and "
	      "then the next one: %s", said);
}

// ---- the loops' work ----------------------------------------------------------------------------

static void work(void)
{
	static struct loop loop;
	start();
	atomic_store(&loop.bins[7], 5);
	roll(&loop, now += 100 * MS);
	for (unsigned k = 0; k < 12u; ++k) {
		loop_work(&loop, 3500);
		loop_work(&loop, 9999);
		roll(&loop, now += 100 * MS);
	}
	bool ok = shmblk_snapshot(shm, &got, sizeof got);
	const struct mtm_window *w = &got.stat[MTM_TALKER_WORK].window[MTM_1S];
	CHECK(ok && w->samples == 20u && w->min == 3000 && w->max == 10000 && w->sum == 10 * (3500 + 9500) &&
	      got.stat[MTM_TALKER_WORK].samples == 29u && got.stat[MTM_LISTENER_WORK].end_ns == 0,
	      "a loop's work from its bins of 1 us: %u passes, %lld to %lld ns", w->samples, (long long)w->min, (long long)w->max);
}

// ---- the media clock --------------------------------------------------------------------------------------------------

// The clock's next step of 100 ms, `off` ns later than its timeline had it
static struct media_clock clock_step(struct media_clock c, int64_t off)
{
	c.anchor_f += 4800;
	c.anchor_p += 4800;
	c.anchor_ts += 100 * MS + off;
	return c;
}

static void clock_tick(const struct media_clock *c)
{
	now += 100 * MS;
	tick_with(c);
}

static void clock_error(void)
{
	start();
	const struct mtm_stat *s = &got.stat[MTM_CLOCK_ERROR];
	struct media_clock a = {.source = MEDIA_CLOCK_CRF, .following = 1, .locked = 1, .ref_source = MEDIA_CLOCK_CRF, .run = 3,
				.epoch = 5, .anchor_f = 48000, .anchor_p = 48000, .anchor_ts = 1000 * MS,
				.period_ns = 20833.0 + 1.0 / 3.0};
	clock_tick(&a);
	CHECK(s->samples == 0u, "the first sight of a followed clock: no sample");
	for (unsigned k = 0; k < 11u; ++k) {
		a = clock_step(a, 40);
		clock_tick(&a);
	}
	CHECK(s->samples == 11u && s->window[MTM_1S].min == 40 && s->window[MTM_1S].max == 40 && s->window[MTM_1S].samples == 10u,
	      "the media clock's steps: %llu of %lld ns", (unsigned long long)s->samples, (long long)s->window[MTM_1S].max);
	clock_tick(&a);
	CHECK(s->samples == 11u, "no new point of the reference: no sample");
	static const char *const names[] = {"another run", "an epoch", "another reference", "no reference", "a lost reference",
					    "another source set", "another source followed"};
	for (unsigned k = 0; k < sizeof names / sizeof names[0]; ++k) {
		struct media_clock other = clock_step(a, 400 * MS);
		other.run += k == 0u;
		other.epoch += k == 1u;
		other.ref_source = k == 2u || k == 6u ? MEDIA_CLOCK_AAF0 : other.ref_source;
		other.following = k != 3u;
		other.locked = k != 4u;
		other.source = k >= 5u ? MEDIA_CLOCK_AAF0 : other.source;
		uint64_t out = s->left_out;
		clock_tick(&other);
		bool there = s->left_out == out + 1u;
		clock_tick(&a);
		CHECK(there && s->left_out == out + 2u && s->samples == 11u,
		      "%s, and back: no sample, and each of the two ticks left out", names[k]);
	}
	// held over, the timeline is nobody's: a point that moves then is no step
	a.locked = 0;
	for (unsigned k = 0; k < 3u; ++k) {
		a = clock_step(a, 40);
		clock_tick(&a);
	}
	CHECK(s->samples == 11u, "while it holds over: no sample");
}

// The real follower on an input whose stamps step once by 700 ns, then lost, or left for an input that is not there
static void clock_followed(bool left)
{
	start();
	const struct mtm_stat *s = &got.stat[MTM_CLOCK_ERROR];
	struct media_clock mc;
	struct media_ref ref = {0};
	media_clock_init(&mc);
	uint64_t samples = 0;
	uint64_t out = 0;
	for (unsigned k = 0; k < 80u; ++k) {
		if (k < 60u) {
			media_ref_point(&ref, k == 0u, true, now + (k >= 50u ? 700 : 0), (uint64_t)k * 4800u);
		} else {
			media_ref_unlock(&ref);
		}
		media_clock_follow(&mc, left && k >= 60u ? MEDIA_CLOCK_AAF0 + 1 : MEDIA_CLOCK_AAF0, &ref, now, now);
		clock_tick(&mc);
		if (k == 49u) {
			CHECK(s->window[MTM_1S].samples > 5u && s->window[MTM_1S].max == 0 && s->window[MTM_1S].min == 0,
			      "followed: an input that keeps its rate shows no error");
		} else if (k == 59u) {
			const struct mtm_window *w = &s->window[MTM_5S];
			CHECK(w->samples > 40u && w->max == 700 && w->min >= -20 && w->sum - w->max <= 0 && w->sum - w->max > -200,
			      "and a step of 700 ns of the input shows as %lld ns, once", (long long)w->max);
			samples = s->samples;
			out = s->left_out;
		} else if (k == 60u) {
			CHECK(s->left_out == out + 1u, "%s: that tick is left out",
			      left ? "another input set" : "the input lost");
		}
	}
	CHECK(s->samples == samples && s->window[MTM_1S].samples == 0u && s->left_out == out + 1u,
	      "and held over for 2 s: no sample, no window with an old one");
}

// ---- the block and the rings --------------------------------------------------------------------

static void the_block(void)
{
	start();
	CHECK(got.size == 0u, "before the first tick the block is empty");
	mtm_slots->head = 0;            // not even the first slot
	tick();
	CHECK(got.size == sizeof got && got.version == MEDIA_TM_VERSION && got.writer_pid == (uint32_t)getpid() &&
	      got.lead_ns == LEAD && got.fixed_delay_ns == 125000 && got.late_ns == LATE_NS && got.guard_ns == GUARD &&
	      got.early_ns == EARLY && got.loops == 1u && got.talks == 1u && got.inputs == 2u && got.published_ns == now &&
	      got.published_gptp_ns == GPTP + now, "the block's head and settings");
	bool empty = true;
	for (unsigned s = 0; s < MTM_SOURCES; ++s) {
		empty = empty && got.stat[s].samples == 0u && got.stat[s].window[MTM_1S].covered_us == 0u && got.stat[s].left_out == 0u;
	}
	CHECK(empty && got.talker.found == 0u && got.listener.found == 0u, "without a record: no window, no fault");

	static struct loop loop = {.prof = {.over_ns = {200000, 500000, 1000000}}};
	static const unsigned over[MTM_OVER] = {30, 20, 10};
	roll(&loop, now);
	see();
	const bool absent = got.loop[MTM_LOOP_TALKER].over_ns[0] == 0;
	atomic_store(&loop.prof.passes, 8000);
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		atomic_store(&loop.prof.over[k], over[k]);
	}
	atomic_store(&loop.prof.ready, true);
	roll(&loop, now);
	see();
	bool counts = got.loop[MTM_LOOP_TALKER].passes == 8000u;
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		counts = counts && got.loop[MTM_LOOP_TALKER].over_ns[k] == loop.prof.over_ns[k] &&
			 got.loop[MTM_LOOP_TALKER].passes_over[k] == over[k];
	}
	CHECK(absent && counts, "the loop's passes over each threshold, once the loop has set them");
}

static void requested(void)
{
	static const char *const values[] = {"1", "0", "", "11"};
	unsigned on = 0;
	unsetenv("AVB_MEDIA_TELEMETRY");
	const bool unset = media_tm_requested();
	for (unsigned k = 0; k < 4u; ++k) {
		setenv("AVB_MEDIA_TELEMETRY", values[k], 1);
		on |= (unsigned)media_tm_requested() << k;
	}
	CHECK(!unset && on == 1u, "asked for with AVB_MEDIA_TELEMETRY=1, not else");
}

// A page fault at a thread's first store to a page would be in its pass
static void no_page_fault(void)
{
	start();
	struct rusage was, is;
	const size_t page = (size_t)sysconf(_SC_PAGESIZE);
	getrusage(RUSAGE_THREAD, &was);
	for (size_t at = 0; at < sizeof *mtm_passes; at += page) {
		atomic_fetch_or_explicit((_Atomic uint64_t *)((char *)mtm_passes + at), 0u, memory_order_relaxed);
	}
	for (size_t at = 0; at < sizeof *mtm_slots; at += page) {
		atomic_fetch_or_explicit((_Atomic uint64_t *)((char *)mtm_slots + at), 0u, memory_order_relaxed);
	}
	getrusage(RUSAGE_THREAD, &is);
	const long faults = is.ru_minflt - was.ru_minflt;
	CHECK(faults < 16, "a store to each of the rings' %zu pages: %ld page faults", (sizeof *mtm_passes + sizeof *mtm_slots) / page, faults);
}

static int ring_open(const char *suffix, struct stat *st)
{
	char name[96];
	snprintf(name, sizeof name, "%s%s", media_name, suffix);
	const int fd = shm_open(name, O_RDONLY, 0);
	if (fd >= 0 && fstat(fd, st) != 0) {
		perror(name);
		exit(1);
	}
	return fd;
}

// Memory that is not there now would be missed in a pass: at the start it is an answer
static void no_memory(void)
{
	struct stat st;
	media_tm_remove(media_name);
	rings_unmap();
	no_space = true;
	errno = 0;
	const bool started = media_tm_start(media_name, &settings, to_log);
	const int why = errno;
	no_space = false;
	CHECK(!started && why == ENOSPC && ring_open(MTM_TALKER_RING, &st) < 0 && ring_open(MTM_LISTENER_RING, &st) < 0,
	      "without the memory for the rings it does not start, and leaves none: %s", strerror(why));
}

// A tool that copies a ring has a whole one, also when milan-mediad starts again meanwhile
static void rings(void)
{
	struct stat slots, all, again;
	start();
	const int fd = ring_open(MTM_TALKER_RING, &slots), other = ring_open(MTM_LISTENER_RING, &all);
	struct mtm_slots head;
	CHECK(fd >= 0 && other >= 0 && slots.st_size == sizeof *mtm_slots && all.st_size == sizeof *mtm_passes &&
	      (slots.st_mode & 0777) == 0600 && (all.st_mode & 0777) == 0600, "both rings are there, for the owner alone");
	const size_t line = offsetof(struct mtm_slots, slot);
	CHECK(pread(fd, &head, line, 0) == (ssize_t)line && head.head == 1u && head.is.magic == MTM_SLOTS_MAGIC &&
	      head.is.records == MTM_RING && mtm_passes->is.magic == MTM_PASSES_MAGIC, "and say what they are");
	start();
	const int now_ = ring_open(MTM_TALKER_RING, &again);
	CHECK(again.st_ino != slots.st_ino && fstat(fd, &slots) == 0 && slots.st_size == sizeof *mtm_slots,
	      "the next start makes new ones; one that is open stays whole");
	media_tm_remove(media_name);
	const int gone = ring_open(MTM_TALKER_RING, &again);
	CHECK(gone < 0 && ring_open(MTM_LISTENER_RING, &again) < 0 &&
	      shmblk_open(tm_name, sizeof *shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION) == NULL, "removed, there is no ring and no block");
	close(fd);
	close(other);
	close(now_);
}

// A name that leaves no room for the suffix: cut short, it would be the media block's own
static void name_too_long(void)
{
	char name[96];
	memset(name, 'n', sizeof name);
	name[0] = '/';
	name[sizeof name - 1u] = '\0';
	int *media = shmblk_create(name, 4096, 1, 1);
	if (media == NULL) {
		perror("a block with a long name");
		exit(1);
	}
	media[1000] = 208;
	media_tm_remove(name);
	const int *kept = shmblk_open(name, 4096, 1, 1);
	CHECK(kept != NULL, "a name too long for the suffix: removing its telemetry leaves the media block");
	errno = 0;
	bool started = media_tm_start(name, &settings, to_log);
	CHECK(!started && errno == ENAMETOOLONG && kept != NULL && kept[1000] == 208,
	      "and there is no telemetry with it, the media block untouched");
	shm_unlink(name);
}

int main(void)
{
	snprintf(media_name, sizeof media_name, "/milan-test-tm-%d", (int)getpid());
	snprintf(tm_name, sizeof tm_name, "%s" MEDIA_TM_SUFFIX, media_name);
	windows();
	first_window();
	stands_still();
	passes_of_any_rate();
	away();
	still_for_over_an_hour();
	held_then_stepped();
	covers();
	talker_figures();
	talker_faults();
	talker_runs();
	refused_alone();
	talker_stopped();
	talker_unsure();
	sequence_steps();
	late_pdus();
	early_pdus();
	unknown_delay();
	held_before_its_look();
	listener_figures();
	steps();
	steps_not_counted();
	step_with_skipped();
	step_among_lost();
	kept();
	work();
	clock_error();
	clock_followed(false);
	clock_followed(true);
	the_block();
	requested();
	no_page_fault();
	no_memory();
	rings();
	name_too_long();
	printf("test_media_tm: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
