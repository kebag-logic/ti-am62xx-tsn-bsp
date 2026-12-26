// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_media_tm.c - the media telemetry's windows and faults (src/media_tm.h), from the media thread's calls to the
// block: the windows against a plain reference that keeps every sample; the ring full, its serials wrapped and its
// reader late, or gone at the end; the first and last faults; the media clock's error, on made timelines and on the
// real follower's; a name too long; and the two threads at once.

#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "../src/media.h"
#include "../src/media_tm_roll.h"
#include "../src/shmblk.h"

#define MS 1000000LL
#define BUCKET (50 * MS)

static int failures;
#define CHECK(cond, ...) \
	do { \
		bool ok_ = (cond); \
		failures += !ok_; \
		printf("[%s] ", ok_ ? "PASS" : "FAIL"); \
		printf(__VA_ARGS__); \
		printf("\n"); \
	} while (0)

static char media_name[64], tm_name[96];
static const struct media_tm *shm;
static struct media_tm got;
static struct mtm_thread *const t = &mtm_talker;
static int64_t now;                     // the test's CLOCK_MONOTONIC
static unsigned lines;                  // what the log got
static char said[256];                  // the last of it

static void say(int level, const char *fmt, ...)
{
	(void)level;
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(said, sizeof said, fmt, ap);
	va_end(ap);
	lines++;
}

static const struct mtm_settings settings = {.lead_ns = 3000000, .fixed_delay_ns = 125000, .late_ns = 1000000};

static void start(void)
{
	media_tm_remove(media_name);
	if (!media_tm_start(media_name, &settings, say) ||
	    (shm = shmblk_open(tm_name, sizeof *shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION)) == NULL) {
		perror("the block");
		exit(1);
	}
	now = 1000 * MS;
	lines = 0;
	mtm_begin(t, now);
}

// The main thread's tick, and the block after it
static void tick(void)
{
	media_tm_roll(NULL, NULL, now, now + 7);
	if (!shmblk_snapshot(shm, &got, sizeof got)) {
		fprintf(stderr, "no whole copy of the block\n");
		exit(1);
	}
}

// The same after the thread published what it has now
static void roll(void)
{
	mtm_publish(t);
	tick();
}

// Series 0's bucket closed at `now` and in the ring at once
static void close_one(void)
{
	mtm_close(t, 0, now);
	mtm_hand_over(t, 0);
}

// ---- the windows against a reference ----------------------------------------------------------------------------------

#define REF_BUCKETS 4000u
#define REF_SAMPLES 12u
static struct ref_bucket {
	int64_t start, end;
	int64_t v[REF_SAMPLES];
	unsigned n, generation;
} ref[REF_BUCKETS];
static unsigned ref_n;

static bool same_window(const struct mtm_window *w, int64_t length_ns)
{
	const struct ref_bucket *newest = &ref[ref_n - 1u];
	struct mtm_window want = {0};
	unsigned from = ref_n;
	while (from > 0u && ref[from - 1u].generation == newest->generation && newest->end - ref[from - 1u].start < length_ns) {
		from--;
	}
	if (from == 0u || ref[from - 1u].generation != newest->generation) {
		return memcmp(w, &want, sizeof want) == 0;
	}
	from--;
	want.min = INT64_MAX;
	want.max = INT64_MIN;
	for (unsigned b = from; b < ref_n; ++b) {
		for (unsigned k = 0; k < ref[b].n; ++k) {
			want.sum += ref[b].v[k];
			want.samples++;
			want.min = ref[b].v[k] < want.min ? ref[b].v[k] : want.min;
			want.max = ref[b].v[k] > want.max ? ref[b].v[k] : want.max;
		}
	}
	want.length_us = (uint32_t)((newest->end - ref[from].start) / 1000);
	return memcmp(w, &want, sizeof want) == 0;
}

// A report, or a cut at now, and the passes that hand the closed bucket over
static void end_bucket(bool cut)
{
	if (cut) {
		t->series[0].left_out++;
		mtm_restart(t, 0, now);
	} else {
		t->report_ns = now;
		mtm_report(t);
	}
}

static void pass(unsigned times)
{
	while (times-- > 0u) {
		mtm_pass(t);
	}
}

static void windows(void)
{
	start();
	srand(208);
	unsigned generation = 1, wrong = 0, compared = 0, whole = 0, unended = 0, at_reports = 0;
	uint64_t samples = 0, left_out = 0, left_out_open = 0;
	int64_t sum = 0;
	bool closed_since_cut = false;
	ref_n = 0;
	int64_t opened = now;
	while (ref_n < REF_BUCKETS) {
		struct ref_bucket *b = &ref[ref_n];
		*b = (struct ref_bucket){.start = opened, .n = (unsigned)rand() % (REF_SAMPLES + 1u), .generation = generation};
		if (rand() % (closed_since_cut ? 40 : 2) == 0) {
			b->n = 0;               // an empty one among them, and often after a cut
		}
		for (unsigned k = 0; k < b->n; ++k) {
			b->v[k] = rand() % 2000001 - 1000000;
			mtm_sample(&t->series[0], b->v[k]);
			sum += b->v[k];
		}
		samples += b->n;
		// about 50 ms, or cut short by a discontinuity; then often a second one soon after
		bool cut = rand() % (closed_since_cut ? 250 : 3) == 0;
		now += cut ? rand() % BUCKET + 1 : BUCKET + rand() % 100001 - 50000;
		b->end = opened = now;
		left_out_open += cut;
		end_bucket(cut);
		if (cut && b->n == 0u) {
			unended++;              // no sample: no bucket ends, and the next one starts here
			generation += closed_since_cut;
			closed_since_cut = false;
			pass(4);
			continue;
		}
		ref_n++;
		left_out += left_out_open;
		left_out_open = 0;
		generation += cut;
		closed_since_cut = !cut;
		if (!cut && rand() % 400 == 0) {
			// two seen in the report's own slot, after its reading: they close nothing, and what comes next
			// starts at the later one
			uint32_t closed = t->series[0].closed.serial;
			mtm_restart(t, 0, now + 1000);
			mtm_restart(t, 0, now + 1100);
			wrong += t->series[0].closed.serial != closed;
			opened = now += 1100;
			generation++;
			closed_since_cut = false;
			at_reports++;
		}
		pass(4);
		if (rand() % 2 == 0) {
			roll();
			const struct mtm_stat *s = &got.stat[0];
			compared++;
			whole += s->window[MTM_5S].length_us != 0u;
			// what was left out is in the totals of the bucket that ended there
			wrong += !same_window(&s->window[MTM_1S], 1000 * MS) || !same_window(&s->window[MTM_5S], 5000 * MS) ||
				 s->samples != samples || s->sum != sum || s->left_out != left_out || s->end_ns != b->end ||
				 s->generation != b->generation || s->missed != 0u;
		}
	}
	CHECK(wrong == 0u && compared > 1000u && whole > 500u && whole < compared && generation > 20u && unended > 3u &&
	      at_reports > 3u, "the 1 s and 5 s windows equal the reference's in %u of %u reports, %u with a whole 5 s, over "
	      "%u generations; %u cuts in a report's slot, %u with no sample before them", compared - wrong, compared, whole,
	      generation, at_reports, unended);
}

// Two discontinuities between two reports: each ends a bucket, none is lost, and each goes out in a pass of its own
static void two_cuts(void)
{
	start();
	uint64_t before = t->counts.handed;
	for (unsigned k = 0; k < 2u; ++k) {
		mtm_sample(&t->series[0], 7);
		mtm_sample(&t->series[1], 7);
		now += MS;
		mtm_restart_all(t, now);
		CHECK(t->counts.handed == before, "a cut itself hands nothing over");
		for (unsigned p = 0; p < 2u; ++p) {
			pass(1);
			before++;
			CHECK(t->counts.handed == before, "one bucket a pass");
		}
	}
	pass(3);
	roll();
	CHECK(t->counts.handed == before && got.stat[0].samples == 2u && got.stat[1].samples == 2u &&
	      got.stat[0].missed == 0u && got.stat[0].generation == 2u,
	      "two cuts between two reports: a series without a sample ends no bucket, the others two, none missed");
	// a burst of them in one pass costs what one does
	int64_t first = now + MS;
	before = t->counts.handed;
	uint32_t closed = t->series[0].closed.serial;
	for (unsigned k = 0; k < 300u; ++k) {
		mtm_sample(&t->series[0], 7);
		now += MS;
		mtm_restart_all(t, now);
	}
	CHECK(t->counts.handed == before && t->series[0].closed.serial == closed + 1u,
	      "300 cuts in one pass: one bucket closed, none handed over");
	pass(1);
	roll();
	CHECK(got.stat[0].samples == 3u && got.stat[0].missed == 0u && got.stat[0].end_ns == first && got.stat[0].generation == 3u,
	      "the bucket up to the first of them, and one generation");
	end_bucket(false);
	pass(4);
	roll();
	CHECK(got.stat[0].samples == 3u && got.stat[0].left_out == 299u, "the 299 samples between them are left out, and counted");

	// one reading of the clock up to the next wait: only the first cut knows where its next bucket starts
	mtm_pass(t);
	mtm_cut(t, 0, 2);
	int64_t one = t->cut_ns;
	while (milan_mono_ns() == one) {
	}
	bool sure = t->unsure == 0u;
	mtm_cut(t, 1, 2);
	bool same = t->cut_ns == one && t->unsure == 1u << 1;
	mtm_new_time(t);
	mtm_cut(t, 1, 2);
	CHECK(sure && same && t->cut_ns > one && t->series[1].start_ns == t->cut_ns && t->unsure == 0u,
	      "one reading of the clock for the cuts up to a wait, and the ones after the first know no start");
	mtm_cut(t, 0, 1);
	t->report_ns = milan_mono_ns();
	mtm_report(t);
	CHECK(t->series[0].closed.unsure && !t->series[1].closed.unsure && t->unsure == 0u && t->cut_ns == 0,
	      "a report ends such a bucket, and the next starts at its own reading");
}

// ---- the ring ---------------------------------------------------------------------------------------------------------

static void ring_full(unsigned unread, unsigned missed)
{
	start();
	for (unsigned k = 0; k < unread; ++k) {
		mtm_sample(&t->series[0], 10);
		now += BUCKET;
		close_one();
	}
	roll();
	// the bucket after them shows what the ring lost, and its totals hold it
	mtm_sample(&t->series[0], 10);
	now += BUCKET;
	close_one();
	roll();
	const struct mtm_stat *s = &got.stat[0];
	bool one_s = s->window[MTM_1S].length_us == 1000000u;
	CHECK(s->missed == missed && s->samples == unread + 1u && s->sum == 10 * (int64_t)(unread + 1u) && one_s == (missed == 0u),
	      "%u buckets unread: %llu missed, %llu samples in the totals, the 1 s window %s", unread,
	      (unsigned long long)s->missed, (unsigned long long)s->samples, one_s ? "whole" : "absent");
	for (unsigned k = 0; k < 19u; ++k) {
		now += BUCKET;
		close_one();
	}
	roll();
	CHECK(got.stat[0].window[MTM_1S].length_us == 1000000u && got.stat[0].missed == missed,
	      "and whole again after 1 s of buckets");
}

// The main thread did not run for the last second: what the ring lost at the end is still in the totals
static void ring_full_at_the_end(struct mtm_thread *t, unsigned first)
{
	start();
	mtm_begin(t, now);
	const unsigned n = MTM_RING / t->n_series + 1u;
	for (unsigned k = 0; k < n; ++k) {
		for (unsigned s = 0; s < t->n_series; ++s) {
			mtm_sample(&t->series[s], 10);
		}
		now += BUCKET;
		t->report_ns = now;
		mtm_report(t);
		pass(t->n_series + 1u);
	}
	media_tm_end(NULL, NULL, now, now + 7);
	bool whole = shmblk_snapshot(shm, &got, sizeof got);
	for (unsigned s = first; s < first + t->n_series; ++s) {
		whole = whole && got.stat[s].samples == n && got.stat[s].sum == 10 * (int64_t)n && got.stat[s].end_ns == now &&
			got.stat[s].missed == 0u && got.stat[s].window[MTM_1S].length_us == 1000000u;
	}
	CHECK(whole, "a ring full when the thread ends: bucket %u of each series is taken all the same (%llu samples)",
	      n, (unsigned long long)got.stat[first].samples);
	media_tm_end(NULL, NULL, now, now + 7);
	CHECK(shmblk_snapshot(shm, &got, sizeof got) && got.stat[first].samples == n && got.stat[first].missed == 0u,
	      "and once only");
}

static void serial_wrap(void)
{
	start();
	t->series[0].closed.serial = UINT32_MAX - 60u;
	now += BUCKET;
	close_one();
	roll();
	uint64_t missed = got.stat[0].missed;   // of serials the test skipped
	for (unsigned k = 0; k < 110u; ++k) {
		mtm_sample(&t->series[0], 1);
		now += BUCKET;
		close_one();
	}
	roll();
	CHECK(t->series[0].closed.serial < 100u && got.stat[0].missed == missed && got.stat[0].window[MTM_5S].samples == 100u,
	      "the serial wraps: nothing missed, %u samples in 5 s", got.stat[0].window[MTM_5S].samples);
}

// One source stands still while the others go on: only its window ends stay behind
static void quiet_source(void)
{
	start();
	for (unsigned k = 0; k < 30u; ++k) {
		mtm_sample(&t->series[MTM_TALKER_WAKE], 5);
		if (k < 10u) {
			mtm_sample(&t->series[MTM_TALKER_SLACK], 5);
		}
		now += BUCKET;
		t->report_ns = now;
		mtm_report(t);
		while (t->owed != 0u) {
			mtm_pass(t);
		}
	}
	roll();
	const struct mtm_window *slack = &got.stat[MTM_TALKER_SLACK].window[MTM_1S], *wake = &got.stat[MTM_TALKER_WAKE].window[MTM_1S];
	CHECK(slack->length_us == 1000000u && slack->samples == 0u && wake->samples == 20u,
	      "a source with no sample for 1 s: an empty window, the other's holds %u", wake->samples);
}

// ---- the faults -------------------------------------------------------------------------------------------------------

static void faults(void)
{
	start();
	static const unsigned kinds[] = {1u << MTM_LATE_SEND, 1u << MTM_SKIPPED | 1u << MTM_LATE_SEND, 1u << MTM_SEND_ERROR};
	uint64_t want[MTM_FAULT_KINDS] = {0};
	// 6 in each of 5 reports, of which 4 pass the quota
	for (unsigned k = 0; k < 30u; ++k) {
		struct mtm_fault f = {.gptp_ns = k + 1u, .kinds = (uint8_t)kinds[k % 3u], .have = MTM_HAVE_SLACK};
		mtm_pass(t);
		if (mtm_faults(t, 0, f.kinds)) {
			mtm_fault(t, &f);
		}
		for (unsigned b = 0; b < MTM_FAULT_KINDS; ++b) {
			want[b] += kinds[k % 3u] >> b & 1u;
		}
		if (k % 6u == 5u) {
			now += BUCKET;
			t->report_ns = now;
			mtm_report(t);
			roll();
		}
	}
	const struct mtm_side *s = &got.talker;
	bool first = true, last = true;
	static const int64_t kept_last[MTM_KEPT] = {25, 26, 27, 28};
	for (unsigned k = 0; k < MTM_KEPT; ++k) {
		first = first && s->first[k].gptp_ns == k + 1u && s->first[k].taken_ns == 1000 * MS + BUCKET;
		last = last && s->last[k].gptp_ns == kept_last[k] && s->last[k].taken_ns == now;
	}
	CHECK(first && last, "the first 4 faults and the last 4 delivered are kept, in order");
	CHECK(memcmp(s->by_kind, want, sizeof want) == 0 && s->delivered == 20u && s->not_delivered == 10u,
	      "all 30 are counted by kind: %llu delivered, %llu over the quota", (unsigned long long)s->delivered,
	      (unsigned long long)s->not_delivered);
	CHECK(lines == 8u, "and %u of them logged, 8 in 10 s at most", lines);
	now += 11000 * MS;
	mtm_fault(t, &(struct mtm_fault){.gptp_ns = 99, .kinds = 1u << MTM_LATE_SEND});
	roll();
	CHECK(lines == 10u && got.talker.last[3].gptp_ns == 99, "10 s later the next one, after a line with how many were not");

	start();
	mtm_fault(t, &(struct mtm_fault){.gptp_ns = 1, .kinds = 1u << MTM_LATE_SEND});
	mtm_fault(t, &(struct mtm_fault){.gptp_ns = 2, .kinds = 1u << MTM_LATE_SEND});
	roll();
	CHECK(got.talker.delivered == 2u && got.talker.last[0].gptp_ns == 0 && got.talker.first[2].gptp_ns == 0,
	      "two faults only: none is in both lists, nor left from the run before");
	for (unsigned k = 0; k < MTM_RING; ++k) {
		close_one();
	}
	pass(1);
	if (mtm_faults(t, 0, 1u << MTM_SKIPPED)) {
		mtm_fault(t, &(struct mtm_fault){.gptp_ns = 3, .kinds = 1u << MTM_SKIPPED});
	}
	roll();
	CHECK(got.talker.delivered == 2u && got.talker.not_delivered == 1u && got.talker.by_kind[MTM_SKIPPED] == 1u,
	      "a fault that finds the ring full is counted");

	// the log says of a slot what its record has, and no more
	static const struct {
		uint16_t have;
		const char *line;
	} logged[] = {
		{MTM_HAVE_WAKE, "talker: skipped 7 slots; woke 2000 us late;"},
		{MTM_HAVE_WAKE | MTM_HAVE_SLACK | MTM_HAVE_PDU,
		 "talker: skipped 7 slots; woke 2000 us late; done 300 us after the slot's time; output 1 sequence 9;"},
		{MTM_HAVE_PDU | MTM_AFTER_STEP,
		 "talker: skipped 7 slots; output 1 sequence 9; gPTP time stepped just then or shortly before"},
	};
	start();
	for (unsigned k = 0; k < sizeof logged / sizeof logged[0]; ++k) {
		mtm_fault(t, &(struct mtm_fault){.kinds = 1u << MTM_SKIPPED, .have = logged[k].have, .missed = 7, .index = 1,
						 .seq = 9, .wake_late_ns = 2 * MS, .slack_ns = -300000});
		pass(1);
		roll();
		CHECK(strcmp(said, logged[k].line) == 0, "logged: %s", said);
	}

	// slot by slot: which one gets a record
	static const struct {
		unsigned kinds;
		bool record;
	} slots[] = {{0, false}, {1u << MTM_LATE_SEND, true}, {1u << MTM_LATE_SEND, false},
		     {1u << MTM_LATE_SEND | 1u << MTM_SKIPPED, true}, {1u << MTM_LATE_SEND, false},
		     {1u << MTM_SEND_ERROR, true}, {1u << MTM_LATE_SEND, true}, {0, false}, {1u << MTM_LATE_SEND, true},
		     {1u << MTM_SKIPPED, true}, {1u << MTM_SKIPPED, true}};
	start();
	unsigned wrong = 0;
	for (unsigned k = 0; k < sizeof slots / sizeof slots[0]; ++k) {
		wrong += mtm_faults(t, 0, slots[k].kinds) != slots[k].record;
	}
	t->lasting[0] = 1u << MTM_LATE_SEND;
	mtm_begin(t, now);
	bool before = mtm_faults(t, 0, 1u << MTM_LATE_SEND);
	mtm_restart_all(t, now);
	bool after_cut = mtm_faults(t, 0, 1u << MTM_LATE_SEND), again = mtm_faults(t, 0, 1u << MTM_LATE_SEND);
	roll();
	CHECK(wrong == 0u && before && got.talker.by_kind[MTM_LATE_SEND] == 9u && got.talker.by_kind[MTM_SKIPPED] == 3u,
	      "a run of late slots gets one record, its first; a skip or a send error always one");
	CHECK(after_cut && !again, "a cut ends the run: the first late slot after it gets a record");

	// an input's run is its own, and an early PDU after a late one starts another
	start();
	bool runs = mtm_faults(t, 0, 1u << MTM_LATE) && mtm_faults(t, 1, 1u << MTM_LATE) && !mtm_faults(t, 0, 1u << MTM_LATE) &&
		    mtm_faults(t, 0, 1u << MTM_EARLY) && !mtm_faults(t, 0, 1u << MTM_EARLY) &&
		    mtm_faults(t, 0, 1u << MTM_MISSING | 1u << MTM_EARLY) && mtm_faults(t, 0, 1u << MTM_LATE);
	// a good PDU of input 1 ends its run, not input 0's
	runs = runs && !mtm_faults(t, 1, 1u << MTM_LATE) && !mtm_faults(t, 1, 0) && !mtm_faults(t, 0, 1u << MTM_LATE) &&
	       mtm_faults(t, 1, 1u << MTM_LATE);
	CHECK(runs, "each input has runs of its own, a late one and an early one apart");
	CHECK(mtm_faults(t, 0, 1u << MTM_MISSING) && mtm_faults(t, 0, 1u << MTM_MISSING), "a gap right after a gap has its record");

	// two records a pass
	start();
	for (unsigned pass = 1; pass <= 2u; ++pass) {
		mtm_pass(t);
		for (unsigned k = 0; k < 3u; ++k) {
			if (mtm_faults(t, 0, 1u << MTM_SKIPPED)) {
				mtm_fault(t, &(struct mtm_fault){.gptp_ns = 1 + k, .kinds = 1u << MTM_SKIPPED});
			}
		}
		roll();
		CHECK(got.talker.delivered == 2u * pass && got.talker.not_delivered == pass, "two records a pass at most: %llu of %u",
		      (unsigned long long)got.talker.delivered, 3u * pass);
	}
}

// The counts and the records that belong to them come out together, once a report, in a pass of their own
static void one_set(void)
{
	start();
	pass(1);
	tick();
	(void)mtm_faults(t, 0, 1u << MTM_SKIPPED);
	mtm_fault(t, &(struct mtm_fault){.gptp_ns = 1, .kinds = 1u << MTM_SKIPPED});
	mtm_sample(&t->series[0], 7);
	pass(5);
	tick();
	CHECK(got.talker.by_kind[MTM_SKIPPED] == 0u && got.talker.delivered == 0u, "before a report neither the count nor its record");
	now += BUCKET;
	end_bucket(false);
	pass(t->n_series);
	tick();
	CHECK(got.talker.by_kind[MTM_SKIPPED] == 0u && got.talker.delivered == 0u && got.stat[0].samples == 0u,
	      "nor while the buckets go out");
	pass(1);
	tick();
	CHECK(got.talker.by_kind[MTM_SKIPPED] == 1u && got.talker.delivered == 1u && got.stat[0].samples == 1u,
	      "then the buckets, the count and the record at once");

	// a cut in each pass takes every pass's turn
	for (unsigned k = 0; k < 20u; ++k) {
		pass(1);
		mtm_sample(&t->series[1], 7);
		mtm_restart(t, 1, ++now);
		if (k == 2u) {
			(void)mtm_faults(t, 0, 1u << MTM_SEND_ERROR);
			end_bucket(false);
		}
	}
	tick();
	bool held = got.talker.by_kind[MTM_SEND_ERROR] == 0u;
	end_bucket(false);
	tick();
	CHECK(held && got.talker.by_kind[MTM_SEND_ERROR] == 1u, "with a cut in every pass the next report sends them");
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
	roll();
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
	// the first bucket began at the real clock's start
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
		uint32_t generation = s->generation;
		clock_tick(&other);
		bool there = s->generation == generation + 1u;
		clock_tick(&a);
		CHECK(there && s->generation == generation + 2u && s->samples == 11u && s->window[MTM_1S].length_us == 0u,
		      "%s, and back: no sample, each a generation of its own", names[k]);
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
	uint32_t generation = 0;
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
			generation = s->generation;
		} else if (k == 60u) {
			CHECK(s->generation == generation + 1u && s->window[MTM_1S].length_us == 0u, "%s: its windows end there",
			      left ? "another input set" : "the input lost");
		}
	}
	CHECK(s->samples == samples && s->window[MTM_1S].samples == 0u && s->generation == generation + 1u,
	      "and held over for 2 s: no sample, no window with an old one");
}

// ---- both threads at once ---------------------------------------------------------------------------------------------

#define LIVE_BUCKETS 200000u
static atomic_bool live_done;
static unsigned live_windows;           // whole ones among the reports

static void *live_thread(void *arg)
{
	(void)arg;
	int64_t at = 1000 * MS;
	for (uint32_t k = 1; k <= LIVE_BUCKETS; ++k) {
		// the first half at the reader's pace, so that its windows are whole; the rest as fast as it goes
		while (k <= LIVE_BUCKETS / 2u && t->counts.handed - atomic_load(&t->tail) > MTM_RING / 2u) {
			sched_yield();
		}
		// bucket k holds one sample, its own number: a torn copy cannot add up
		mtm_sample(&t->series[0], k);
		at += BUCKET;
		mtm_close(t, 0, at);
		mtm_hand_over(t, 0);
		if (k % 16u == 0u) {
			t->faults = 0;
			mtm_pass(t);
			(void)mtm_faults(t, 0, 1u << MTM_LATE_SEND);
			mtm_fault(t, &(struct mtm_fault){.gptp_ns = k, .slack_ns = -(int64_t)k, .kinds = 1u << MTM_LATE_SEND});
		}
		mtm_publish(t);
	}
	atomic_store(&live_done, true);
	return NULL;
}

static bool live_whole(void)
{
	const struct mtm_stat *s = &got.stat[0];
	const struct mtm_window *w = &s->window[MTM_1S];
	int64_t n = (int64_t)s->samples;
	bool ok = s->sum == n * (n + 1) / 2 && (n == 0 || s->end_ns == 1000 * MS + n * BUCKET);
	if (w->length_us != 0u) {
		live_windows++;
		ok = ok && w->samples == 20u && w->max == n && w->min == n - 19 && w->sum == 20 * n - 190;
	}
	// each fault is one of its kind, and its record is here or counted as lost; it came with the bucket before it
	const struct mtm_side *f = &got.talker;
	ok = ok && f->by_kind[MTM_LATE_SEND] == f->delivered + f->not_delivered && f->by_kind[MTM_LATE_SEND] >= s->samples / 16u;
	for (unsigned k = 0; k < MTM_KEPT; ++k) {
		ok = ok && got.talker.first[k].gptp_ns == -got.talker.first[k].slack_ns &&
		     got.talker.last[k].gptp_ns == -got.talker.last[k].slack_ns;
	}
	return ok;
}

static void live(void)
{
	start();
	pthread_t th;
	if (pthread_create(&th, NULL, live_thread, NULL) != 0) {
		exit(1);
	}
	unsigned reports = 0, wrong = 0;
	live_windows = 0;
	while (!atomic_load(&live_done)) {
		tick();
		reports++;
		wrong += !live_whole();
	}
	pthread_join(th, NULL);
	roll();
	wrong += !live_whole();
	mtm_close(t, 0, now);
	mtm_hand_over(t, 0);
	roll();
	const struct mtm_side *f = &got.talker;
	CHECK(wrong == 0u && live_windows > 100u && got.stat[0].samples == LIVE_BUCKETS && f->delivered + f->not_delivered == LIVE_BUCKETS / 16u &&
	      f->by_kind[MTM_LATE_SEND] == LIVE_BUCKETS / 16u,
	      "both threads at once: %u reports of %u buckets, %u with a whole 1 s, %llu missed, %u wrong", reports,
	      LIVE_BUCKETS, live_windows, (unsigned long long)got.stat[0].missed, wrong);
}

// Publishes and does nothing else, every kind's count the same each time
static void *publishing_thread(void *arg)
{
	(void)arg;
	while (!atomic_load(&live_done)) {
		for (unsigned k = 0; k < MTM_FAULT_KINDS; ++k) {
			t->counts.by_kind[k]++;
		}
		mtm_publish(t);
		for (unsigned k = 0; k < 20u; ++k) {
			atomic_signal_fence(memory_order_seq_cst);      // time for the reader to get a copy in
		}
	}
	return NULL;
}

static void half_written(void)
{
	start();
	t->counts.by_kind[MTM_SKIPPED] = 5;
	mtm_publish(t);
	atomic_fetch_add(&t->seq, 1u);
	tick();
	bool held = got.talker.by_kind[MTM_SKIPPED] == 0u;
	atomic_fetch_add(&t->seq, 1u);
	tick();
	CHECK(held && got.talker.by_kind[MTM_SKIPPED] == 5u, "counts still being written are not taken, but at the next tick");

	start();
	atomic_store(&live_done, false);
	pthread_t th;
	if (pthread_create(&th, NULL, publishing_thread, NULL) != 0) {
		exit(1);
	}
	unsigned mixed = 0;
	for (unsigned n = 0; n < 200000u; ++n) {
		tick();
		for (unsigned k = 1; k < MTM_FAULT_KINDS; ++k) {
			mixed += got.talker.by_kind[k] != got.talker.by_kind[0];
		}
	}
	atomic_store(&live_done, true);
	pthread_join(th, NULL);
	CHECK(mixed == 0u && got.talker.by_kind[0] > 0u, "nor counts written during the copy: %u mixed of 200000 ticks", mixed);
}

// ---- the block --------------------------------------------------------------------------------------------------------

static void the_block(void)
{
	start();
	roll();
	CHECK(got.size == sizeof got && got.version == MEDIA_TM_VERSION && got.writer_pid == (uint32_t)getpid() &&
	      got.lead_ns == 3000000 && got.fixed_delay_ns == 125000 && got.late_ns == 1000000 && got.loops == 0u &&
	      got.published_ns == now && got.published_gptp_ns == now + 7, "the block's head and settings");
	bool empty = true;
	for (unsigned s = 0; s < MTM_SOURCES; ++s) {
		empty = empty && got.stat[s].samples == 0u && got.stat[s].window[MTM_1S].length_us == 0u;
	}
	CHECK(empty && got.talker.delivered == 0u, "before the first bucket: no window");

	static struct loop_prof loop = {.over_ns = {200000, 500000, 1000000}};
	static const unsigned over[MTM_OVER] = {30, 20, 10};
	media_tm_roll(&loop, NULL, now, now + 7);
	bool absent = shmblk_snapshot(shm, &got, sizeof got) && got.loop[MTM_LOOP_TALKER].over_ns[0] == 0;
	atomic_store(&loop.passes, 8000);
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		atomic_store(&loop.over[k], over[k]);
	}
	atomic_store(&loop.ready, true);
	media_tm_roll(&loop, NULL, now, now + 7);
	bool counts = shmblk_snapshot(shm, &got, sizeof got) && got.loop[MTM_LOOP_TALKER].passes == 8000u;
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		counts = counts && got.loop[MTM_LOOP_TALKER].over_ns[k] == loop.over_ns[k] && got.loop[MTM_LOOP_TALKER].passes_over[k] == over[k];
	}
	CHECK(absent && counts, "the loop's passes over each threshold, once the loop has set them");

	setenv("AVB_MEDIA_TELEMETRY", "0", 1);
	bool off = media_tm_requested();
	unsetenv("AVB_MEDIA_TELEMETRY");
	bool on = media_tm_requested();
	setenv("AVB_MEDIA_TELEMETRY", "", 1);
	bool empty_var = media_tm_requested();
	media_diagnostics = false;
	bool without = media_tm_requested();
	media_diagnostics = true;
	CHECK(on && empty_var && !off && !without, "asked for with the diagnostics on, unless AVB_MEDIA_TELEMETRY=0");
	media_tm_end(NULL, NULL, now, now);
	media_tm_remove(media_name);
	CHECK(shmblk_open(tm_name, sizeof *shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION) == NULL, "removed, there is no block");
}

// At the limit itself gPTP time did not step, one nanosecond beyond it did: ahead and behind, after a slot and after a
// long stop, which widens the limit
static void step_limit(void)
{
	static const struct {
		int64_t raw_ns, limit_ns;
	} after[] = {{125000, 1500125}, {1900 * MS, 3400000}};
	const struct gptp_reading from = {.gptp = 5000 * MS, .mono_raw = 1000 * MS, .jumps = 3};
	for (unsigned i = 0; i < sizeof after / sizeof after[0]; ++i) {
		for (int64_t off = -1; off <= 1; ++off) {
			int64_t apart = after[i].limit_ns + off;
			struct gptp_reading ahead = {.gptp = from.gptp + after[i].raw_ns + apart,
						     .mono_raw = from.mono_raw + after[i].raw_ns, .jumps = from.jumps};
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
	bool started = media_tm_start(name, &settings, say);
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
	two_cuts();
	ring_full(127, 0);
	ring_full(128, 0);
	ring_full(129, 1);
	ring_full(400, 272);
	ring_full_at_the_end(&mtm_talker, MTM_TALKER_SLACK);
	ring_full_at_the_end(&mtm_listener, MTM_LISTENER_SLACK);
	serial_wrap();
	quiet_source();
	faults();
	one_set();
	step_limit();
	clock_error();
	clock_followed(false);
	clock_followed(true);
	live();
	half_written();
	the_block();
	name_too_long();
	printf("test_media_tm: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
