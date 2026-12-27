// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_media_tm.c - the media telemetry's reports, windows and faults (src/media_tm.h), from what a media thread gives
// to the block: the windows against a plain reference that keeps every sample; what they leave out; the ring with its
// reader late by one place and by seconds; the first and last faults, and those of a report that is left out later; the
// media clock's error, on made timelines and on the real follower's; the loops' work; a name too long; both threads at
// once, no copy of two reports mixed.

#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "../src/media.h"
#include "../src/media_tm_thread.h"

static bool take_and_give(const struct mtm_reports *r, uint64_t serial, void *report, size_t size);
#define mtm_take take_and_give
#include "../src/media_tm.c"
#undef mtm_take

#include "../src/media_tm_roll.h"
#include "../src/shmblk.h"

#define MS 1000000LL
#define REPORT (50 * MS)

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
static int64_t now;                     // the test's CLOCK_MONOTONIC
static uint32_t jumps;                  // gPTP's
static unsigned lines;                  // what the log got
static char said[256];                  // the last of it

static void to_log(int level, const char *fmt, ...)
{
	(void)level;
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(said, sizeof said, fmt, ap);
	va_end(ap);
	lines++;
}

static const struct mtm_settings settings = {.talks = true, .inputs = 2, .lead_ns = 3000000, .fixed_delay_ns = 125000,
					     .late_ns = 1000000};

static struct gptp_reading clock_at(int64_t mono)
{
	return (struct gptp_reading){.gptp = mono + 7, .mono = mono, .jumps = jumps};
}

// ---- a media thread's side -------------------------------------------------------------------------------------------

static struct mtm_listener_report heard;
static struct mtm_talker_report sent;
static struct mtm_quota quota;

static void hear_none(void)
{
	heard.drains = MTM_NO_DRAINS;
	for (unsigned i = 0; i < MTM_INPUTS; ++i) {
		heard.sum[i] = 0;
		heard.min[i] = INT32_MAX;
		heard.max[i] = INT32_MIN;
		heard.n[i] = heard.covers[i] = heard.shorter[i] = 0;
	}
	quota.made = 0;
}

static void hear(uint32_t cuts)
{
	struct gptp_reading r = clock_at(now);
	heard.at = mtm_stamp(&mtm_listener.reports, &r, now, cuts);
	mtm_give(&mtm_listener.reports, &heard, sizeof heard);
	hear_none();
}

static void send(uint32_t cuts)
{
	struct gptp_reading r = clock_at(now);
	sent.at = mtm_stamp(&mtm_talker.reports, &r, now, cuts);
	mtm_give(&mtm_talker.reports, &sent, sizeof sent);
	sent = (struct mtm_talker_report){.slots = MTM_NO_SLOTS};
}

static void pdu(unsigned input, int32_t slack)
{
	struct mtm_sums s = {.sum = heard.sum[input], .n = heard.n[input], .min = heard.min[input], .max = heard.max[input]};
	mtm_pdu(&s, slack);
	heard.sum[input] = s.sum;
	heard.min[input] = s.min;
	heard.max[input] = s.max;
	heard.n[input] = (uint32_t)s.n;
}

static void tick(void)
{
	media_tm_roll(NULL, NULL, now, now + 7);
	if (!shmblk_snapshot(shm, &got, sizeof got)) {
		perror("the block");
		exit(1);
	}
}

static void start(void)
{
	if (!media_tm_start(media_name, &settings, to_log) ||
	    (shm = shmblk_open(tm_name, sizeof *shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION)) == NULL) {
		perror("the block");
		exit(1);
	}
	lines = 0;
	now = milan_mono_ns();
	memset(&heard, 0, sizeof heard);
	hear_none();
	sent = (struct mtm_talker_report){.slots = MTM_NO_SLOTS};
	hear(MTM_BEGINS);
	send(MTM_BEGINS);
}

static const struct mtm_stat *slack0(void)
{
	return &got.stat[MTM_LISTENER_SLACK];
}

// ---- the windows against a reference ----------------------------------------------------------------------------------

#define REF_REPORTS 400u
#define REF_SAMPLES 12u
static struct {
	int64_t from, to;
	int32_t v[REF_SAMPLES];
	unsigned n;
	bool out;
} ref[REF_REPORTS];
static unsigned ref_n;

static bool same_window(const struct mtm_window *w, int64_t length)
{
	int64_t min = INT64_MAX, max = INT64_MIN, sum = 0, covered = 0;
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
			sum += ref[b].v[k];
		}
	}
	bool there = 2 * covered >= length;
	return w->left_out == out && w->covered_us == (there ? (uint32_t)(covered / 1000) : 0u) &&
	       (!there || (w->samples == n && (n == 0u || (w->min == min && w->max == max && w->sum == sum))));
}

// Reports of 30 to 110 ms, some left out, seldom a report without a sample; the main thread takes one to three at once
static void windows(void)
{
	start();
	unsigned seed = 208, wrong = 0, whole = 0, partly = 0, absent = 0;
	ref_n = 0;
	for (unsigned b = 0; b < REF_REPORTS; ++b) {
		int64_t length = (30 + rand_r(&seed) % 80) * MS;
		bool out = b > 100u && (b / 40u % 2u != 0u ? rand_r(&seed) % 3 != 0 : rand_r(&seed) % 16 == 0);
		ref[ref_n].from = now;
		ref[ref_n].to = now += length;
		ref[ref_n].n = rand_r(&seed) % 9 == 0 ? 0u : (unsigned)rand_r(&seed) % REF_SAMPLES;
		ref[ref_n].out = out;
		for (unsigned k = 0; k < ref[ref_n].n; ++k) {
			ref[ref_n].v[k] = rand_r(&seed) % 3000000 - 500000;
			pdu(0, ref[ref_n].v[k]);
		}
		ref_n++;
		hear(out ? MTM_CUT_INPUT(0) : 0u);
		if (rand_r(&seed) % 3 != 0) {
			tick();
			for (unsigned w = 0; w < MTM_WINDOWS; ++w) {
				const struct mtm_window *is = &slack0()->window[w];
				wrong += !same_window(is, w == MTM_1S ? 1000 * MS : 5000 * MS);
				whole += is->covered_us != 0u && is->left_out == 0u;
				partly += is->covered_us != 0u && is->left_out != 0u;
				absent += is->covered_us == 0u;
			}
		}
	}
	CHECK(wrong == 0u && whole > 50u && partly > 50u && absent > 20u, "400 reports: %u windows without one left out, %u with, "
	      "%u absent, %u other than the reference's", whole, partly, absent, wrong);
	uint64_t samples = 0, out = 0;
	tick();
	for (unsigned b = 0; b < ref_n; ++b) {
		samples += ref[b].out ? 0u : ref[b].n;
		out += ref[b].out;
	}
	CHECK(slack0()->samples == samples && slack0()->left_out == out && slack0()->lost == 0u && slack0()->end_ns == now,
	      "and in all %llu samples, %llu reports left out, none lost", (unsigned long long)samples, (unsigned long long)out);
}

// How long a window needs to be there after the start
static void first_window(void)
{
	start();
	unsigned at[MTM_WINDOWS] = {0};
	bool nothing = true;
	for (unsigned k = 1; k <= 120u; ++k) {
		now += REPORT;
		pdu(0, 1000);
		hear(0);
		send(0);
		tick();
		for (unsigned w = 0; w < MTM_WINDOWS; ++w) {
			at[w] = at[w] == 0u && slack0()->window[w].covered_us != 0u ? k : at[w];
			nothing = nothing && got.stat[MTM_TALKER_SLACK].window[w].samples == 0u;
		}
	}
	CHECK(at[MTM_1S] == 10u && at[MTM_5S] == 50u && slack0()->window[MTM_1S].covered_us == 1000000u &&
	      slack0()->window[MTM_5S].covered_us == 5000000u && slack0()->window[MTM_1S].samples == 20u,
	      "after the start a window comes with half of its time, after %u and %u reports, and says how much it covers",
	      at[MTM_1S], at[MTM_5S]);
	mtm_slot(&sent.slots, -7, 3);
	now += REPORT;
	send(0);
	tick();
	const struct mtm_window *w = &got.stat[MTM_TALKER_SLACK].window[MTM_1S];
	CHECK(nothing && w->samples == 1u && w->min == 7 && w->max == 7 && w->sum == 7, "a report without a sample adds none: "
	      "%lld to %lld ns of the one that has", (long long)w->min, (long long)w->max);
}

// ---- the ring ---------------------------------------------------------------------------------------------------------

// The main thread away for `unread` reports, late PDUs in every one: no total suffers, and what was written over is said
static void stalled(unsigned unread, unsigned lost)
{
	start();
	for (unsigned k = 0; k < 20u; ++k) {
		now += REPORT;
		pdu(0, 1000);
		hear(0);
	}
	tick();
	struct media_tm was = got;
	uint32_t covers = 0;
	for (unsigned k = 0; k < unread; ++k) {
		now += REPORT;
		pdu(0, 2000);
		heard.late[0]++;
		heard.covers[0] = 1;
		hear(0);
	}
	tick();
	const struct mtm_stat *s = slack0(), *b = &was.stat[MTM_LISTENER_SLACK];
	covers = (uint32_t)got.input[0][MTM_N_LATE_COVERS];
	unsigned after_gap = lost > 0u ? 1u : 0u;
	CHECK(s->lost == lost && s->left_out - b->left_out == lost + after_gap && s->samples - b->samples == unread - lost - after_gap &&
	      covers == unread - lost - after_gap && covers + got.input[0][MTM_N_LATE_UNKNOWN] == unread &&
	      got.input[0][MTM_N_LATE_SHORT] == 0u && s->end_ns == now,
	      "the main thread away for %u reports: %llu lost, %llu left out, all %u late PDUs counted, %u with a cause", unread,
	      (unsigned long long)s->lost, (unsigned long long)(s->left_out - b->left_out), unread, covers);
	CHECK(s->window[MTM_5S].covered_us == 5000000u && s->window[MTM_5S].min == 2000,
	      "its newest 5 s are whole");
	now += REPORT;
	pdu(0, 3000);
	hear(0);
	tick();
	CHECK(slack0()->lost == lost && slack0()->samples == s->samples + 0u && slack0()->window[MTM_1S].max == 3000,
	      "and the next one follows on");
}

// ---- what a report leaves out ------------------------------------------------------------------------------------------

static void left_out(void)
{
	start();
	for (unsigned k = 0; k < 30u; ++k) {
		now += REPORT;
		mtm_slot(&sent.slots, 100, 10);
		send(MTM_CUT_FIFO);
		mtm_delay(&heard.drains, 5);
		mtm_drain(&heard.drains, 4);
		pdu(1, 9);
		hear(0);
	}
	tick();
	struct media_tm was = got;
	CHECK(got.stat[MTM_TALKER_FIFO].left_out == 30u && got.stat[MTM_TALKER_FIFO].window[MTM_1S].covered_us == 0u &&
	      got.stat[MTM_TALKER_SLACK].window[MTM_1S].min == -100 && got.stat[MTM_TALKER_SLACK].window[MTM_1S].max == -100 &&
	      got.stat[MTM_TALKER_WAKE].window[MTM_1S].max == 10, "the USB host does not play: no FIFO window, the slots' is there");
	jumps++;
	for (unsigned k = 0; k < 30u; ++k) {
		now += REPORT;
		mtm_slot(&sent.slots, 100, 10);
		send(0);
		mtm_delay(&heard.drains, 5);
		mtm_drain(&heard.drains, 4);
		pdu(1, 9);
		hear(0);
	}
	tick();
	const struct mtm_stat *a = got.stat, *b = was.stat;
	CHECK(a[MTM_TALKER_SLACK].left_out - b[MTM_TALKER_SLACK].left_out == 21u && a[MTM_TALKER_WAKE].left_out == 21u &&
	      a[MTM_LISTENER_SLACK + 1u].left_out == 1u && a[MTM_LISTENER_DELAY].left_out == 1u &&
	      a[MTM_LISTENER_DRAIN].left_out == 0u && a[MTM_TALKER_FIFO].left_out == 30u,
	      "gPTP time stepped: the listener's report, the talker's for a second more, no count of frames");
}

// ---- the faults -------------------------------------------------------------------------------------------------------

static bool fault(uint8_t seq)
{
	struct mtm_fault *f = mtm_fault_place(&mtm_listener.faults, &quota);
	mtm_count(&mtm_listener.faults.by_kind[MTM_LATE], 1);
	if (f == NULL) {
		return false;
	}
	*f = (struct mtm_fault){.kinds = 1u << MTM_LATE, .seq = seq, .slack_ns = 5, .delay_ns = 6,
				.have = MTM_HAVE_PDU | MTM_HAVE_SLACK | MTM_HAVE_DELAY | MTM_TIME_SURE,
				.report = mtm_serial(&mtm_listener.reports)};
	mtm_fault_done(&mtm_listener.faults);
	return true;
}

static bool pass_fault(uint8_t seq)
{
	quota.pass_has_one = false;
	return fault(seq);
}

static void next_report(void)
{
	now += REPORT;
	hear(0);
}

static void faults(void)
{
	start();
	bool one = pass_fault(1), two = fault(2);
	tick();
	bool waits = got.listener.delivered == 0u && got.listener.by_kind[MTM_LATE] == 2u;
	next_report();
	tick();
	CHECK(one && !two && waits && got.listener.delivered == 1u && got.listener.not_delivered == 1u &&
	      got.listener.first[0].taken_ns == now, "one record a pass; it comes out with its report, its count at once");
	unsigned made = 0;
	for (uint8_t k = 0; k < 9u; ++k) {
		made += pass_fault((uint8_t)(10u + k));
	}
	next_report();
	tick();
	CHECK(made == MTM_FAULTS_A_REPORT && got.listener.delivered == 5u && got.listener.not_delivered == 6u &&
	      got.listener.first[3].seq == 12u && got.listener.last[0].seq == 13u, "four a report: %u of 9", made);

	// the first four and the last four
	for (uint8_t k = 0; k < 10u; ++k) {
		pass_fault((uint8_t)(100u + k));
		next_report();
	}
	tick();
	bool kept = got.listener.first[0].seq == 1u && got.listener.first[1].seq == 10u;
	for (unsigned k = 0; k < MTM_KEPT; ++k) {
		kept = kept && got.listener.last[k].seq == 106u + k;
	}
	CHECK(kept && got.listener.delivered == 15u, "of 15 the first four and the last four are kept");

	// a step that shows only at the report's end
	pass_fault(200);
	next_report();
	pass_fault(201);
	jumps++;
	next_report();
	tick();
	const struct mtm_fault *sure = &got.listener.last[2], *not = &got.listener.last[3];
	const unsigned times = MTM_HAVE_SLACK | MTM_HAVE_DELAY | MTM_TIME_SURE | MTM_AFTER_STEP;
	CHECK(sure->seq == 200u && (sure->have & times) == (times & ~MTM_AFTER_STEP) && not->seq == 201u &&
	      (not->have & (times | MTM_HAVE_PDU)) == (MTM_AFTER_STEP | MTM_HAVE_PDU),
	      "a record whose report has a step loses its times, the one before keeps them");

	// the ring of records full, and its reports written over
	uint64_t delivered = got.listener.delivered, lost = got.listener.not_delivered;
	unsigned given = 0;
	lines = 0;
	for (unsigned r = 0; r < 200u; ++r) {
		for (unsigned k = 0; k < 3u; ++k) {
			given += pass_fault((uint8_t)r);
		}
		next_report();
	}
	tick();
	CHECK(given == MTM_RECORDS && got.listener.delivered - delivered == MTM_RECORDS &&
	      got.listener.not_delivered - lost == 600u - MTM_RECORDS && got.listener.by_kind[MTM_LATE] ==
	      got.listener.delivered + got.listener.not_delivered && (got.listener.last[3].have & MTM_TIME_SURE) == 0u,
	      "the main thread away for 10 s: the first %u records, 600 faults counted", given);
	CHECK(lines > 0u && lines <= 9u, "the log has %u lines of these, the last: %s", lines, said);
}

// The main thread away for about as long as the ring lasts, and gPTP time stepped in the first report of that time, which
// has a fault: written over or not, the step is known
static void step_in_a_lost_report(void)
{
	unsigned wrong = 0;
	for (unsigned unread = MTM_REPORTS - 4u; unread < MTM_REPORTS + 5u; ++unread) {
		start();
		for (unsigned k = 0; k < 2u * MTM_REPORTS; ++k) {
			next_report();
			tick();
		}
		pass_fault(11);
		jumps++;
		for (unsigned k = 0; k < unread; ++k) {
			next_report();
		}
		tick();
		const struct mtm_fault *f = &got.listener.first[0];
		const unsigned times = MTM_HAVE_SLACK | MTM_HAVE_DELAY | MTM_TIME_SURE | MTM_AFTER_STEP;
		wrong += got.listener.delivered != 1u || f->seq != 11u || (f->have & times) != MTM_AFTER_STEP;
	}
	CHECK(wrong == 0u, "a fault in the first of %u to %u reports not taken, with a step in it: %u times taken for sure",
	      MTM_REPORTS - 4u, MTM_REPORTS + 4u, wrong);
}

// More late PDUs than the thread's own count holds: at 32000 a second it comes round after 37 hours
// A thread that comes round while the main thread copies its reports
static unsigned give_meanwhile;         // so many more, before the next copy is made

static bool take_and_give(const struct mtm_reports *r, uint64_t serial, void *report_, size_t size)
{
	for (; give_meanwhile != 0u; --give_meanwhile) {
		next_report();
	}
	return mtm_take(r, serial, report_, size);
}

// As above, the step in a report that is refused while it is copied: it is not the ring's length behind, but nothing of
// it is known either
static void step_in_a_refused_report(void)
{
	start();
	for (unsigned k = 0; k < 2u * MTM_REPORTS; ++k) {
		next_report();
		tick();
	}
	pass_fault(12);
	jumps++;
	for (unsigned k = 0; k < MTM_REPORTS - 1u; ++k) {
		next_report();
	}
	give_meanwhile = 1;
	tick();
	const struct mtm_fault *f = &got.listener.first[0];
	const unsigned times = MTM_HAVE_SLACK | MTM_HAVE_DELAY | MTM_TIME_SURE | MTM_AFTER_STEP;
	CHECK(got.listener.delivered == 1u && f->seq == 12u && (f->have & times) == MTM_AFTER_STEP &&
	      got.stat[MTM_LISTENER_DELAY].lost == 1u,
	      "a fault in a report written over while it was copied, with a step in it: not taken for sure");
}

// The last serial there is: the marking ends, and marks its own report alone
static void last_serial(void)
{
	struct feed f = {.next = UINT64_MAX};
	const struct mtm_stamp at = {.serial = UINT64_MAX, .jumps = 1};
	bool stepped;
	alarm(10);                      // it would go round for ever
	(void)part_of(&f, &at, &stepped);
	alarm(0);
	unsigned marked = 0;
	for (unsigned k = 0; k < MTM_REPORTS; ++k) {
		marked += f.unsure[k] != 0u;
	}
	CHECK(stepped && marked == 1u && f.unsure[UINT64_MAX % MTM_REPORTS] == STEPPED, "the last serial there is, with a step: %u report marked",
	      marked);
}

static void late_for_days(void)
{
	start();
	uint64_t is = 0;
	bool whole = true;
	for (unsigned k = 0; k < 5u; ++k) {
		const uint32_t more = k % 2u == 0u ? UINT32_MAX : 1u;
		is += more;
		heard.late[0] += more;
		heard.covers[0] = 1;
		heard.shorter[0] = k == 3u;
		next_report();
		tick();
		const uint64_t *n = got.input[0];
		whole = whole && n[MTM_N_LATE_COVERS] == k + 1u && n[MTM_N_LATE_SHORT] == (k >= 3u) &&
			n[MTM_N_LATE_COVERS] + n[MTM_N_LATE_SHORT] + n[MTM_N_LATE_UNKNOWN] == is;
	}
	CHECK(whole, "%llu late PDUs: every one is in the totals", (unsigned long long)is);
}

// ---- the loops' work ----------------------------------------------------------------------------------------------------

static void work(void)
{
	static struct loop loop;
	start();
	atomic_store(&loop.bins[7], 5);
	media_tm_roll(&loop, NULL, now += 100 * MS, 0);
	for (unsigned k = 0; k < 12u; ++k) {
		loop_work(&loop, 3500);
		loop_work(&loop, 9999);
		media_tm_roll(&loop, NULL, now += 100 * MS, 0);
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
	media_tm_clock(c, now);
	tick();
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
		media_clock_follow(&mc, left && k >= 60u ? MEDIA_CLOCK_AAF0 + 1 : MEDIA_CLOCK_AAF0, &ref, now);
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

// ---- both threads at once ---------------------------------------------------------------------------------------------

#define LIVE_REPORTS 3000000u
#define LIVE_LEAST 100u // reports taken, and refused, before the test has seen both
#define LIVE_LIMIT_S 30
static atomic_bool live_stop;

// Each report's figures say its serial, all over it
static void *live_thread(void *arg)
{
	struct mtm_listener_report r = {0};
	for (uint32_t k = 0; !atomic_load_explicit(&live_stop, memory_order_relaxed); ++k) {
		r.at.serial = atomic_load_explicit(&mtm_listener.reports.head, memory_order_relaxed);
		int64_t v = (int64_t)r.at.serial;
		r.at.end_ns = r.at.gptp = r.at.raw = v;
		r.drains.delay_sum = r.drains.delay_max = v;
		for (unsigned i = 0; i < MTM_INPUTS; ++i) {
			r.sum[i] = v;
			r.min[i] = r.max[i] = (int32_t)v;
			r.n[i] = r.late[i] = (uint32_t)v;
		}
		mtm_give(&mtm_listener.reports, &r, sizeof r);
		// at times the writer lets the reader come close behind
		for (volatile unsigned w = 0; k % 4096u > 2048u && w < 200u; ++w) {
		}
	}
	return arg;
}

static bool whole(const struct mtm_listener_report *r, uint64_t serial)
{
	const int64_t v = (int64_t)serial;
	bool same = r->at.serial == serial && r->at.end_ns == v && r->at.gptp == v && r->at.raw == v && r->drains.delay_max == v;
	for (unsigned i = 0; i < MTM_INPUTS; ++i) {
		same = same && r->sum[i] == v && r->min[i] == (int32_t)v && r->n[i] == (uint32_t)v && r->late[i] == (uint32_t)v;
	}
	return same;
}

// The reader asks for the oldest report that may still be there, where the writer comes round. How often the two meet
// is the machine's affair, so the test runs until they have met often enough
static void live(void)
{
	start();
	pthread_t th;
	atomic_store(&live_stop, false);
	uint64_t next = atomic_load(&mtm_listener.reports.head), taken = 0, refused = 0, mixed = 0;
	const uint64_t enough = next + LIVE_REPORTS;
	const time_t limit = time(NULL) + LIVE_LIMIT_S;
	pthread_create(&th, NULL, live_thread, NULL);
	for (uint64_t head = 0; (head < enough || taken <= LIVE_LEAST || refused <= LIVE_LEAST) && time(NULL) < limit;) {
		head = atomic_load_explicit(&mtm_listener.reports.head, memory_order_acquire);
		if (head < next + MTM_REPORTS - 1u) {
			continue;
		}
		next = head - MTM_REPORTS + 1u;
		struct mtm_listener_report r;
		if (mtm_take(&mtm_listener.reports, next, &r, sizeof r)) {
			taken++;
			mixed += !whole(&r, next);
		} else {
			refused++;
		}
	}
	atomic_store(&live_stop, true);
	pthread_join(th, NULL);
	CHECK(mixed == 0u && taken > LIVE_LEAST && refused > LIVE_LEAST, "the writer coming round while a report is copied: %llu taken, none "
	      "mixed, %llu refused", (unsigned long long)taken, (unsigned long long)refused);
}

// ---- the block --------------------------------------------------------------------------------------------------------

static void the_block(void)
{
	start();
	tick();
	CHECK(got.size == sizeof got && got.version == MEDIA_TM_VERSION && got.writer_pid == (uint32_t)getpid() &&
	      got.lead_ns == 3000000 && got.fixed_delay_ns == 125000 && got.late_ns == 1000000 && got.loops == 0u &&
	      got.published_ns == now && got.published_gptp_ns == now + 7, "the block's head and settings");
	bool empty = true;
	for (unsigned s = 0; s < MTM_SOURCES; ++s) {
		empty = empty && got.stat[s].samples == 0u && got.stat[s].window[MTM_1S].covered_us == 0u && got.stat[s].left_out == 0u;
	}
	CHECK(empty && got.talker.delivered == 0u, "before the first report: no window");

	static struct loop loop = {.prof = {.over_ns = {200000, 500000, 1000000}}};
	static const unsigned over[MTM_OVER] = {30, 20, 10};
	media_tm_roll(&loop, NULL, now, now + 7);
	bool absent = shmblk_snapshot(shm, &got, sizeof got) && got.loop[MTM_LOOP_TALKER].over_ns[0] == 0;
	atomic_store(&loop.prof.passes, 8000);
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		atomic_store(&loop.prof.over[k], over[k]);
	}
	atomic_store(&loop.prof.ready, true);
	media_tm_roll(&loop, NULL, now, now + 7);
	bool counts = shmblk_snapshot(shm, &got, sizeof got) && got.loop[MTM_LOOP_TALKER].passes == 8000u;
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		counts = counts && got.loop[MTM_LOOP_TALKER].over_ns[k] == loop.prof.over_ns[k] &&
			 got.loop[MTM_LOOP_TALKER].passes_over[k] == over[k];
	}
	CHECK(absent && counts, "the loop's passes over each threshold, once the loop has set them");

	setenv("AVB_MEDIA_TELEMETRY", "0", 1);
	bool off = media_tm_requested();
	unsetenv("AVB_MEDIA_TELEMETRY");
	bool unset = media_tm_requested();
	setenv("AVB_MEDIA_TELEMETRY", "", 1);
	bool empty_var = media_tm_requested();
	setenv("AVB_MEDIA_TELEMETRY", "1", 1);
	bool on = media_tm_requested();
	media_diagnostics = false;
	bool without = media_tm_requested();
	media_diagnostics = true;
	CHECK(on && !unset && !empty_var && !off && !without, "asked for with AVB_MEDIA_TELEMETRY=1 and the diagnostics on, not else");
	media_tm_remove(media_name);
	CHECK(shmblk_open(tm_name, sizeof *shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION) == NULL, "removed, there is no block");
}

// At the limit itself gPTP time did not step, one nanosecond beyond it did: ahead and behind, after a report and after
// a long one, which widens the limit
static void step_limit(void)
{
	static const struct {
		int64_t raw_ns, limit_ns;
	} after[] = {{50 * MS, 1550000}, {1900 * MS, 3400000}};
	const struct gptp_reading from = {.gptp = 5000 * MS, .mono = 1000 * MS, .jumps = 3};
	for (unsigned i = 0; i < sizeof after / sizeof after[0]; ++i) {
		for (int64_t off = -1; off <= 1; ++off) {
			int64_t apart = after[i].limit_ns + off;
			struct gptp_reading ahead = {.gptp = from.gptp + after[i].raw_ns + apart,
						     .mono = from.mono + after[i].raw_ns, .jumps = from.jumps};
			struct gptp_reading behind = ahead;
			behind.gptp -= 2 * apart;
			CHECK(mtm_stepped(&from, &ahead) == (off > 0) && mtm_stepped(&from, &behind) == (off > 0),
			      "%lld ns after %lld ns, ahead or behind: %s", (long long)apart, (long long)after[i].raw_ns,
			      off > 0 ? "a step" : "no step");
		}
	}
	struct gptp_reading counted = from;
	counted.jumps++;
	CHECK(mtm_stepped(&from, &counted), "a step that was counted is one, however small");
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
	media_diagnostics = true;
	windows();
	first_window();
	stalled(127, 0);
	stalled(128, 1);
	stalled(129, 2);
	stalled(140, 13);
	left_out();
	faults();
	step_in_a_lost_report();
	step_in_a_refused_report();
	last_serial();
	late_for_days();
	step_limit();
	clock_error();
	clock_followed(false);
	clock_followed(true);
	work();
	live();
	the_block();
	name_too_long();
	printf("test_media_tm: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
