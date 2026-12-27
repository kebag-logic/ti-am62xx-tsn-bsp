// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_tm_ring.c - the media telemetry's rings (media_tm_thread.h) between a media thread's side and the main thread's
// (media_tm.c), without a media thread.
//
//   1. A record's words: what the writer puts in, the reader finds, also over the end of the ring, and with a number that
//      goes round at 2^32, and at 2^64.
//   2. A pass's PDUs: the first 4 in its first line, up to 12 in its second, the ones past them counted.
//   3. A reader that stays away: up to the ring's length less one nothing is lost; past it the records written over are
//      counted, and no other.
//   4. A writer that comes round while a record is copied: the record is not taken.
//   5. A record with another number than its place's: counted.
//   6. A record's lines are asked for MTM_AHEAD records before it, so that no pass waits for them.
//   7. Both at once. The reader asks for the oldest record there may still be, where the writer comes round: every one it
//      takes is whole. Built with ThreadSanitizer (test_tm_ring_tsan) it keeps up, and a record's words are plain memory:
//      a word that the head does not order is reported.

#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

#ifdef __SANITIZE_THREAD__
#define MTM_STORE_WORD(to, word) (*(uint64_t *)(uintptr_t)(to) = (word))
#define MTM_LOAD_WORD(from) (*(const uint64_t *)(uintptr_t)(from))
#endif
// The lines the writer asks for
static _Thread_local const void *fetched[2];
static _Thread_local unsigned n_fetched;
#define __builtin_prefetch(at, ...) (fetched[n_fetched++ % 2u] = (at), __builtin_prefetch(at, __VA_ARGS__))
#include "../src/media_tm_thread.h"

static bool take_late(const struct mtm_slots *ring, uint64_t serial, struct mtm_slot *s);
#define mtm_take_slot take_late
#include "../src/media_tm.c"
#undef mtm_take_slot

static int failures;

#define CHECK(cond, ...) do { \
	bool ok_ = (cond); \
	printf("[%s] ", ok_ ? "PASS" : "FAIL"); \
	printf(__VA_ARGS__); \
	printf("\n"); \
	failures += !ok_; \
} while (0)

static char media_name[64];
static struct media_clock no_clock;

// The records are made up, so are the faults in them
static void no_log(int level, const char *fmt, ...)
{
	(void)level, (void)fmt;
}

static void start(void)
{
	const struct mtm_settings set = {.talks = true, .inputs = 4};
	rings_unmap();
	if (!media_tm_start(media_name, &set, no_log)) {
		perror("the rings");
		exit(1);
	}
}

static void roll(void)
{
	media_tm_roll(&(struct mtm_tick){.now = 1, .gptp_now = 1, .clock = &no_clock});
}

// ---- a media thread's side: every field says the record's serial ----------------------------------

static struct mtm_slot slot_of(uint64_t v)
{
	return (struct mtm_slot){.t = (int64_t)v, .woke = (int32_t)v, .work = (int32_t)~v, .level = (uint16_t)v, .skipped = (uint32_t)~v,
				 .pdus = (uint8_t)v, .sent = (uint8_t)(v >> 1), .jumps = (uint8_t)(v >> 2), .flags = (uint8_t)(v >> 3),
				 .pad = (uint16_t)~v};      // its number is the ring's to give
}

static void give_slots(uint64_t n)
{
	for (; n != 0u; --n) {
		mtm_slot_end(mtm_slots, slot_of(atomic_load_explicit(&mtm_slots->head, memory_order_relaxed)));
	}
}

static bool slot_whole(const struct mtm_slot *s, uint64_t serial)
{
	struct mtm_slot is = slot_of(serial);
	is.serial = (uint32_t)serial;
	return memcmp(s, &is, sizeof is) == 0;
}

static struct mtm_pdu pdu_of(uint64_t v, unsigned k)
{
	return (struct mtm_pdu){.margin = (int32_t)(v * 31u + k), .seq = (uint8_t)(v + k), .gap = (uint8_t)k, .written = MTM_NOT_PLAYED,
				.flags = (uint8_t)(k & 3u)};
}

static struct mtm_pdu played(struct mtm_pdu p, unsigned k)
{
	p.written = (int8_t)(k % 7u);
	p.flags |= MTM_PDU_LATE;
	return p;
}

// Every other PDU is played
static void give_pass(struct mtm_pass_writer *w, unsigned pdus)
{
	const uint64_t v = w->serial;
	mtm_pass_read(w, (int64_t)v, (int64_t)~v, (int64_t)v - 77, (uint32_t)v);
	for (unsigned k = 0; k < pdus; ++k) {
		mtm_pdu_in(w, pdu_of(v, k));
		if (k % 2u == 1u) {
			mtm_pdu_played(w, k % 7u, MTM_PDU_LATE);
		}
	}
	mtm_pass_end(w, (int32_t)(v & 0xFFFFu), MTM_PASS_TICK);
}

static bool pass_whole(const struct mtm_pass *p, const struct mtm_pdu *pdu, uint64_t v, unsigned pdus)
{
	bool same = p->now == (int64_t)v && p->mono == (int64_t)~v && p->wake_late == (int32_t)(v & 0xFFFFu) && p->drained == 77 &&
		    p->serial == (uint32_t)v && p->pdus == pdus && p->jumps == (uint8_t)v && p->flags == MTM_PASS_TICK;
	for (unsigned k = 0; k < pdus && k < MTM_PDUS; ++k) {
		const struct mtm_pdu is = k % 2u == 1u ? played(pdu_of(v, k), k) : pdu_of(v, k);
		same = same && memcmp(&pdu[k], &is, sizeof is) == 0;
	}
	return same;
}

static void begin_at(uint64_t serial)
{
	start();
	atomic_store(&mtm_slots->head, serial);
	atomic_store(&mtm_passes->head, serial);
	talker_feed.next = listener_feed.next = serial;
}

// ---- 1. the words ---------------------------------------------------------------------------------

static void words(void)
{
	static const uint64_t from[] = {0, MTM_RING - 20u, UINT32_MAX - 20ull, UINT64_MAX - 20ull};
	for (unsigned k = 0; k < sizeof from / sizeof from[0]; ++k) {
		begin_at(from[k]);
		struct mtm_pass_writer w;
		mtm_passes_begin(&w, mtm_passes);
		bool same = true;
		for (uint64_t n = 0; n < 40u; ++n) {
			const uint64_t serial = from[k] + n;
			struct mtm_slot s;
			struct mtm_pass p;
			struct mtm_pdu pdu[MTM_PDUS];
			give_slots(1);
			give_pass(&w, (unsigned)n % 15u);
			same = same && mtm_take_slot(mtm_slots, serial, &s) && slot_whole(&s, serial) &&
			       mtm_take_pass(mtm_passes, serial, &p, pdu) && pass_whole(&p, pdu, serial, (unsigned)n % 15u);
		}
		roll();
		CHECK(same && talker_feed.taken == 40u && listener_feed.taken == 40u && talker_feed.wrong + listener_feed.wrong == 0u &&
		      talker_feed.lost + listener_feed.lost == 0u, "40 slots and 40 passes from number %llu on: every field as given",
		      (unsigned long long)from[k]);
	}
}

// ---- 2. a pass's PDUs ------------------------------------------------------------------------------

static void pdus_of_a_pass(void)
{
	static const unsigned n[] = {0, 1, 4, 5, 12, 13, 300, 70000};
	begin_at(0);
	struct mtm_pass_writer w;
	mtm_passes_begin(&w, mtm_passes);
	bool same = true;
	for (unsigned k = 0; k < sizeof n / sizeof n[0]; ++k) {
		struct mtm_pass p;
		struct mtm_pdu pdu[MTM_PDUS];
		give_pass(&w, n[k]);
		same = same && mtm_take_pass(mtm_passes, k, &p, pdu) && pass_whole(&p, pdu, k, n[k] < UINT16_MAX ? n[k] : UINT16_MAX);
	}
	CHECK(same, "0 to 70000 PDUs in a pass: the first 12 as they were, and all counted up to 65535");
	const uint64_t from = w.serial;
	mtm_pdu_in(&w, pdu_of(1, 0));
	mtm_pass_read(&w, 2000, 0, 0, 0);
	mtm_pass_end(&w, 0, 0);
	mtm_pass_read(&w, 3000, 0, 0, 0);
	mtm_pdu_in(&w, pdu_of(1, 0));
	mtm_pass_read_again(&w);
	mtm_pass_end(&w, 0, 0);
	give_pass(&w, 1);
	struct mtm_pass p[3];
	struct mtm_pdu pdu[MTM_PDUS];
	for (unsigned k = 0; k < 3u; ++k) {
		same = same && mtm_take_pass(mtm_passes, from + k, &p[k], pdu) && p[k].pdus == 1u;
	}
	CHECK(same && p[0].flags == MTM_PASS_READS && p[1].flags == MTM_PASS_READS && p[2].flags == MTM_PASS_TICK,
	      "a PDU before the pass's read, or a second read, is told of that pass alone");
}

// ---- 3. a reader that stays away -------------------------------------------------------------------

static void reader_away(void)
{
	static const struct {
		uint64_t given, lost;
	} away[] = {{MTM_RING - 1u, 0}, {MTM_RING, 1}, {MTM_RING + 1000u, 1001}, {3u * MTM_RING + 5u, 2u * MTM_RING + 6u}};
	for (unsigned k = 0; k < sizeof away / sizeof away[0]; ++k) {
		begin_at(UINT32_MAX - 100ull);
		struct mtm_pass_writer w;
		mtm_passes_begin(&w, mtm_passes);
		give_slots(10);
		roll();
		give_slots(away[k].given);
		for (uint64_t n = 0; n < away[k].given; ++n) {
			give_pass(&w, 4);
		}
		roll();
		CHECK(talker_feed.lost == away[k].lost && talker_feed.taken == 10u + away[k].given - away[k].lost && talker_feed.wrong == 0u &&
		      listener_feed.lost == away[k].lost && listener_feed.taken == away[k].given - away[k].lost && listener_feed.wrong == 0u,
		      "%llu records before the reader comes: %llu lost, the others taken in order", (unsigned long long)away[k].given,
		      (unsigned long long)talker_feed.lost);
		give_slots(7);
		roll();
		CHECK(talker_feed.lost == away[k].lost && talker_feed.next == atomic_load(&mtm_slots->head), "and after it none");
	}
}

// ---- 4. the writer comes round ---------------------------------------------------------------------

static uint64_t give_meanwhile;         // so many, before the next record's copy is judged

static bool take_late(const struct mtm_slots *ring, uint64_t serial, struct mtm_slot *s)
{
	mtm_copy(s, ring->slot[serial % MTM_RING], MTM_SLOT_WORDS);
	give_slots(give_meanwhile);
	give_meanwhile = 0;
	return mtm_kept(&ring->head, serial);
}

static void writer_comes_round(void)
{
	static const struct {
		uint64_t meanwhile, lost;
	} round[] = {{MTM_RING - 101u, 0}, {MTM_RING - 100u, 1}, {MTM_RING - 50u, 51}, {2u * MTM_RING, MTM_RING + 101u}};
	for (unsigned k = 0; k < sizeof round / sizeof round[0]; ++k) {
		begin_at(0);
		give_slots(100);
		give_meanwhile = round[k].meanwhile;
		roll();
		roll();
		const uint64_t all = 100u + round[k].meanwhile;
		CHECK(talker_feed.lost == round[k].lost && talker_feed.taken == all - round[k].lost && talker_feed.wrong == 0u,
		      "%llu more while the first of 100 is copied: %llu lost, none taken that was written over",
		      (unsigned long long)round[k].meanwhile, (unsigned long long)talker_feed.lost);
	}
}

// ---- 5. a wrong number ----------------------------------------------------------------------------

// A record that carries another number than its place's: told, and the ones after it are taken
static void wrong_number(void)
{
	begin_at(0);
	give_slots(9);
	((_Atomic uint32_t *)&mtm_slots->slot[4])[offsetof(struct mtm_slot, serial) / sizeof(uint32_t)] = 77;
	roll();
	CHECK(talker_feed.taken == 8u && talker_feed.wrong == 1u && report.stat[MTM_TALKER_SLACK].lost == 1u,
	      "a record with a wrong number: %llu told of 9", (unsigned long long)talker_feed.wrong);
}

// ---- 6. the lines asked for -----------------------------------------------------------------------

static void lines_ahead(void)
{
	begin_at(MTM_RING - 20u);       // and over its end
	struct mtm_pass_writer w;
	mtm_passes_begin(&w, mtm_passes);
	bool slots = true, passes = true;
	for (unsigned k = 0; k < 40u; ++k) {
		const uint64_t then = (w.serial + 1u + MTM_AHEAD) % MTM_RING;
		n_fetched = 0;
		give_slots(1);
		slots = slots && n_fetched == 1u && fetched[0] == mtm_slots->slot[then];
		n_fetched = 0;
		give_pass(&w, k % 13u);
		passes = passes && n_fetched == 2u && fetched[0] == mtm_passes->first[then] && fetched[1] == mtm_passes->more[then];
	}
	CHECK(slots && passes, "each record's lines are asked for %u records before it", MTM_AHEAD);
}

// ---- 7. both at once -------------------------------------------------------------------------------

#ifdef __SANITIZE_THREAD__
#define LIVE_RECORDS 200000u
#define KEEPS_UP true                   // the writer waits for the reader, half a ring ahead of it
#else
#define LIVE_RECORDS 20000000u
#define KEEPS_UP false
#endif

static _Atomic uint64_t reader_at;

static void *writer(void *arg)
{
	struct mtm_pass_writer w;
	mtm_passes_begin(&w, mtm_passes);
	for (uint64_t n = 0; n < LIVE_RECORDS; ++n) {
		while (KEEPS_UP && n > atomic_load_explicit(&reader_at, memory_order_relaxed) + MTM_RING / 2u) {
			sched_yield();
		}
		give_slots(1);
		give_pass(&w, (unsigned)(n % 14u));
	}
	return arg;
}

// The record to ask for next, `next` or the oldest there may still be, once this ring's own head says it is there. False
// when the writer is done, for a reader that only follows it
static bool wait_for(const _Atomic uint64_t *head, uint64_t *next)
{
	for (;;) {
		const uint64_t given = atomic_load_explicit(head, memory_order_acquire);
		if (KEEPS_UP && given > *next) {
			return true;
		}
		if (!KEEPS_UP && given >= MTM_RING) {
			*next = given - MTM_RING + 1u;  // where the writer comes round
			return given != LIVE_RECORDS;
		}
		sched_yield();
	}
}

static void live(void)
{
	begin_at(0);
	pthread_t th;
	atomic_store(&reader_at, 0);
	pthread_create(&th, NULL, writer, NULL);
	uint64_t slots = 0, passes = 0, asked = 0, mixed = 0;
	// each ring by its own head: the other's would order its records too
	uint64_t next = 0;
	while (next < LIVE_RECORDS && wait_for(&mtm_slots->head, &next)) {
		asked++;
		struct mtm_slot s;
		struct mtm_pass p;
		struct mtm_pdu pdu[MTM_PDUS];
		if (mtm_take_slot(mtm_slots, next, &s)) {
			slots++;
			mixed += !slot_whole(&s, next);
		}
		if (!wait_for(&mtm_passes->head, &next)) {
			break;
		}
		if (mtm_take_pass(mtm_passes, next, &p, pdu)) {
			passes++;
			mixed += !pass_whole(&p, pdu, next, (unsigned)(next % 14u));
		}
		next++;
		atomic_store_explicit(&reader_at, next, memory_order_relaxed);
	}
	pthread_join(th, NULL);
	CHECK(mixed == 0u && passes > 1000u && slots > 1000u && (passes < asked) == !KEEPS_UP,
	      "both sides at once, %llu records asked for%s: %llu slots and %llu passes taken, none mixed", (unsigned long long)asked,
	      KEEPS_UP ? "" : " where the writer comes round", (unsigned long long)slots, (unsigned long long)passes);
}

int main(void)
{
	snprintf(media_name, sizeof media_name, "/milan-tm-ring-%d", (int)getpid());
	words();
	pdus_of_a_pass();
	reader_away();
	writer_comes_round();
	wrong_number();
	lines_ahead();
	live();
	media_tm_remove(media_name);
	printf("test_tm_ring: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
