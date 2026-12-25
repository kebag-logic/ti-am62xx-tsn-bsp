// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_media_tm.c - the media telemetry's windows and faults (src/media_tm.h), from the media thread's calls to the
// block: the windows against a plain reference that keeps every sample; the ring full, its serials wrapped and its
// reader late; the first and last faults; the media clock's error; and the two threads at once.

#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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

static void say(int level, const char *fmt, ...)
{
	(void)level;
	(void)fmt;
	lines++;
}

static void start(void)
{
	static const struct mtm_settings set = {.lead_ns = 3000000, .fixed_delay_ns = 125000, .late_ns = 1000000};
	media_tm_remove(media_name);
	if (!media_tm_start(media_name, &set, say) ||
	    (shm = shmblk_open(tm_name, sizeof *shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION)) == NULL) {
		perror("the block");
		exit(1);
	}
	now = 1000 * MS;
	lines = 0;
	mtm_begin(t, now);
}

static void roll(void)
{
	media_tm_roll(NULL, NULL, now, now + 7);
	if (!shmblk_snapshot(shm, &got, sizeof got)) {
		fprintf(stderr, "no whole copy of the block\n");
		exit(1);
	}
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

static void windows(void)
{
	start();
	srand(208);
	unsigned generation = 1, wrong = 0, compared = 0, whole = 0;
	uint64_t samples = 0, left_out = 0;
	int64_t sum = 0;
	ref_n = 0;
	int64_t opened = now;
	while (ref_n < REF_BUCKETS) {
		struct ref_bucket *b = &ref[ref_n++];
		*b = (struct ref_bucket){.start = opened, .n = (unsigned)rand() % (REF_SAMPLES + 1u), .generation = generation};
		if (rand() % 40 == 0) {
			b->n = 0;               // an empty one among them
		}
		for (unsigned k = 0; k < b->n; ++k) {
			b->v[k] = rand() % 2000001 - 1000000;
			mtm_sample(&t->series[0], b->v[k]);
			sum += b->v[k];
		}
		samples += b->n;
		// about 50 ms, or cut short by a discontinuity
		bool cut = rand() % 150 == 0;
		now += cut ? rand() % BUCKET + 1 : BUCKET + rand() % 100001 - 50000;
		b->end = opened = now;
		if (cut) {
			t->series[0].left_out++;
			left_out++;
			mtm_restart(t, 0, now);
			generation++;
		} else {
			t->report_ns = now;
			mtm_report(t);
			for (unsigned p = 0; p < 4u; ++p) {
				mtm_pass(t);
			}
		}
		if (rand() % 2 == 0) {
			roll();
			const struct mtm_stat *s = &got.stat[0];
			compared++;
			whole += s->window[MTM_5S].length_us != 0u;
			// what was left out is in the totals of the bucket that ended there
			wrong += !same_window(&s->window[MTM_1S], 1000 * MS) || !same_window(&s->window[MTM_5S], 5000 * MS) ||
				 s->samples != samples || s->sum != sum || s->left_out != left_out || s->end_ns != now ||
				 s->generation != (cut ? generation - 1u : generation) || s->missed != 0u;
		}
	}
	CHECK(wrong == 0u && compared > 1000u && whole > 500u && whole < compared && generation > 5u,
	      "the 1 s and 5 s windows equal the reference's in %u of %u reports, %u with a whole 5 s, over %u generations",
	      compared - wrong, compared, whole, generation);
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
		(void)mtm_faults(t, 0, f.kinds);
		mtm_fault(t, &f);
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
	(void)mtm_faults(t, 0, 1u << MTM_SKIPPED);
	mtm_fault(t, &(struct mtm_fault){.gptp_ns = 3, .kinds = 1u << MTM_SKIPPED});
	roll();
	CHECK(got.talker.delivered == 2u && got.talker.not_delivered == 1u && got.talker.by_kind[MTM_SKIPPED] == 1u,
	      "a fault that finds the ring full is counted");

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
	roll();
	CHECK(wrong == 0u && before && got.talker.by_kind[MTM_LATE_SEND] == 7u && got.talker.by_kind[MTM_SKIPPED] == 3u,
	      "a run of late slots gets one record, its first; a skip or a send error always one");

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
			mtm_fault(t, &(struct mtm_fault){.gptp_ns = 1 + k, .kinds = 1u << MTM_SKIPPED});
		}
		roll();
		CHECK(got.talker.delivered == 2u * pass && got.talker.not_delivered == pass, "two records a pass at most: %llu of %u",
		      (unsigned long long)got.talker.delivered, 3u * pass);
	}
}

// ---- the media clock --------------------------------------------------------------------------------------------------

static void clock_error(void)
{
	start();
	const struct mtm_stat *s = &got.stat[MTM_CLOCK_ERROR];
	struct media_clock a = {.source = MEDIA_CLOCK_CRF, .following = 1, .ref_source = MEDIA_CLOCK_CRF, .run = 3, .epoch = 5,
				.anchor_f = 48000, .anchor_p = 48000, .anchor_ts = 1000 * MS, .period_ns = 20833.0 + 1.0 / 3.0};
	// steps of 100 ms, each 40 ns later than the timeline had it; the first bucket began at the real clock's start
	for (unsigned k = 0; k < 11u; ++k) {
		struct media_clock b = a;
		b.anchor_f += 4800;
		b.anchor_p += 4800;
		b.anchor_ts += 100 * MS + 40;
		now += 100 * MS;
		media_tm_clock(&a, &b, now);
		roll();
		a = b;
	}
	CHECK(s->samples == 11u && s->window[MTM_1S].min == 40 && s->window[MTM_1S].max == 40 && s->window[MTM_1S].samples == 10u,
	      "the media clock's steps: %llu of %lld ns", (unsigned long long)s->samples, (long long)s->window[MTM_1S].max);
	now += 100 * MS;
	media_tm_clock(&a, &a, now);
	roll();
	CHECK(s->samples == 11u, "no new point of the reference: no sample");
	uint32_t generation = s->generation;
	struct media_clock runs[4] = {a, a, a, a};
	runs[0].run++;
	runs[1].epoch++;
	runs[2].ref_source = MEDIA_CLOCK_AAF0;
	runs[3].following = 0;
	for (unsigned k = 0; k < 4u; ++k) {
		runs[k].anchor_f += 4800;
		runs[k].anchor_p += 4800;
		runs[k].anchor_ts += 500 * MS;
		now += 100 * MS;
		media_tm_clock(&a, &runs[k], now);
		roll();
	}
	CHECK(s->samples == 11u && s->generation == generation + 4u && s->window[MTM_1S].length_us == 0u,
	      "another run, epoch, reference and none: no sample, each a generation of its own");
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
		while (k <= LIVE_BUCKETS / 2u && atomic_load(&t->head) - atomic_load(&t->tail) > MTM_RING / 2u) {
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
		roll();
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
	media_tm_remove(media_name);
	CHECK(shmblk_open(tm_name, sizeof *shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION) == NULL, "removed, there is no block");
}

int main(void)
{
	snprintf(media_name, sizeof media_name, "/milan-test-tm-%d", (int)getpid());
	snprintf(tm_name, sizeof tm_name, "%s" MEDIA_TM_SUFFIX, media_name);
	media_diagnostics = true;
	windows();
	ring_full(127, 0);
	ring_full(128, 0);
	ring_full(129, 1);
	ring_full(400, 272);
	serial_wrap();
	quiet_source();
	faults();
	clock_error();
	live();
	the_block();
	printf("test_media_tm: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
