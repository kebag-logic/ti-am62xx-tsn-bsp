// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_loop_prof.c - milan-mediad -Z's per-pass record (loop_prof.h), what a host can run:
//   - prof_pmc_count: a user-space counter read, a 32-bit counter's wrap folded into the event's offset;
//   - prof_account: a pass under the slow threshold counted only; a slow one (counted from when its spin was due)
//     with its phases, its counter deltas and the spin's before it; the counts over the threshold, 100 and 150 us;
//     the core's cycles over its ticks; phases not marked; a pass without counts;
//   - the ring: PROF_RING held, the rest dropped and counted, taken in order; a loop thread and a main thread at once,
//     every record in order and none lost but those counted;
//   - prof_format: the file's line, exactly, and the longest a real one is within PROF_LINE; the syslog lines for
//     each mode, whole under busybox syslogd's 256 bytes;
//   - the counters other than the cycles, read as 32 bits: a pass and a spin across their wrap;
//   - the system calls counted, and an idle wait, which leaves the next pass without a spin before it;
//   - the file: lines appended, a second run after the first's, the turn-over at its size, an error told and
//     recovered from;
//   - the prefetch's part (loop_prefetch.h): made only with pf_min_us of the spin left, a skip counted and
//     recorded, its cost in the next pass's record and line, and gone from the one after;
//   - the loops' stats (AVB_LOOP_STATS, prof_stats): the switch, which AVB_DIAGNOSTICS does not change; a stats
//     for each of two loops; the lines sets filled by pf_add left out, each prefetch's count in one store, so that
//     no reading between two stores has part of it; the readings' differences, across both parts' wraps; the line;
//   - with stats, every pass in a bank (#179 R3): binned at 0.25 us by its total and its ring, those over 30 us in
//     total by their ring, the last bin for 255.75 us and more, the maxima exact, the table by PDUs; the handoff
//     after the pass that sees the request, a spike just before it and just after it each in its own bank; the bank
//     taken cleared and handed back; housekeeping late, the request missed, the bank kept and marked, its line
//     invalid; requests with no pass between them in one bank; the line exactly, and the longest whole; a loop
//     thread and a main thread at once, every pass in exactly one bank, each bank whole (and under ThreadSanitizer,
//     test_loop_prof_race);
//   - with stats, the slow passes in the stats' ring with what each did, the record's ring left empty, PROF_STATS_RING
//     held and the rest counted dropped; a line written whole past PROF_LINE; the playouts' copy counts and line;
//   - prof_open on this host: AVB_LOOP_SLOW_US, AVB_LOOP_PREFETCH, AVB_LOOP_PREFETCH_MIN_US and AVB_LOOP_PROF, and
//     no counters, with the reason: the Cortex-A53's events and the user-space read need an arm64 kernel.

#define _GNU_SOURCE
#include <errno.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "../src/loop_prefetch.h"
#include "../src/loop_prof.h"

static int failures;

#define CHECK(cond, ...) \
	do { \
		if (!(cond)) { \
			failures++; \
			printf("%s:%d: ", __FILE__, __LINE__); \
			printf(__VA_ARGS__); \
			printf("\n"); \
		} \
	} while (0)

static const char *const PHASES[PROF_PHASES] = {"pmu", "ring", "build", "pace", "send", "count"};

// a loop_prof as prof_open leaves it, on a 200 MHz arch counter (5 ns a tick), four counters, slow over 60 us
static void setup(struct loop_prof *p)
{
	memset(p, 0, sizeof *p);
	p->names = PHASES;
	p->hz = 200000000u;
	p->ns_q32 = (1000000000ull << 32) / p->hz;
	p->slow_us = 60;
	p->over_ns[0] = 60000;
	p->over_ns[1] = 100000;
	p->over_ns[2] = 150000;
	p->n_ev = PROF_EV;
	p->pmu_on = true;
	atomic_store(&p->mode, PROF_RDPMC);
	atomic_store(&p->ready, true);
}

// one pass as prof_begin, prof_when, prof_mark and prof_end make it: from t0, the phases' ticks (n of them
// marked, the last to the end), the counters at its start and end
static void pass(struct loop_prof *p, uint64_t t0, int64_t gptp, int64_t late, const uint32_t *ph, unsigned marks,
		 const uint64_t *c0, const uint64_t *c1)
{
	p->t0 = t0;
	p->c0_ok = c0 != NULL;
	if (c0 != NULL) {
		memcpy(p->c0, c0, sizeof p->c0);
	}
	p->gptp_ns = gptp;
	p->late_ns = late;
	uint64_t t = t0;
	p->np = 0;
	for (unsigned i = 0; i < marks; ++i) {
		t += ph[i];
		p->stamp[p->np++] = t;
	}
	t += ph[marks];
	prof_account(p, t, c1, c1 != NULL);
}

static void pmc(void)
{
	CHECK(prof_pmc_count(1000, 5, 32) == 1005, "a counter's value");
	CHECK(prof_pmc_count(1000, 0xffffffffu, 32) == 999, "32 bits: sign-extended");
	CHECK(prof_pmc_count(1000, 0x1ffffffffull, 32) == 999, "32 bits: the bits above them ignored");
	CHECK(prof_pmc_count(-5, 0x100000000ull, 64) == 0xfffffffbull, "64 bits: as it is");
}

static void account(void)
{
	static struct loop_prof p;
	setup(&p);
	const uint32_t quick[PROF_PHASES] = {200, 800, 2000, 0, 6000, 1000};       // 50 us
	const uint64_t e1[PROF_EV] = {10000, 5000, 10, 1000};
	pass(&p, 0, 1, 0, quick, 5, NULL, e1);
	struct prof_rec r;
	CHECK(atomic_load(&p.passes) == 1 && atomic_load(&p.over[0]) == 0 && !prof_take(&p, &r), "50 us: counted only");
	CHECK(atomic_load(&p.cycle_ticks) == 0, "the first pass: no cycles over a spin yet");

	// 100 us of spin (20000 ticks) after the first pass's end (10000), then 105 us of pass, its spin 2 us late
	const uint32_t slow[PROF_PHASES] = {200, 800, 2000, 0, 17000, 1000};
	const uint64_t c0[PROF_EV] = {150000, 30000, 10, 1100};
	const uint64_t c1[PROF_EV] = {297000, 60000, 13, 9100};
	pass(&p, 30000, 1797614557590123456ll, 2000, slow, 5, c0, c1);
	CHECK(atomic_load(&p.passes) == 2, "passes %" PRIu64, (uint64_t)atomic_load(&p.passes));
	CHECK(atomic_load(&p.over[0]) == 1 && atomic_load(&p.over[1]) == 1 && atomic_load(&p.over[2]) == 0,
	      "107 us: over 60 and 100, not 150");
	CHECK(atomic_load(&p.cycles) == 287000 && atomic_load(&p.cycle_ticks) == 41000, "cycles %" PRIu64 " ticks %" PRIu64,
	      (uint64_t)atomic_load(&p.cycles), (uint64_t)atomic_load(&p.cycle_ticks));
	CHECK(prof_take(&p, &r), "the slow pass recorded");
	CHECK(r.pass == 2 && r.gptp_ns == 1797614557590123456ll && r.late_ns == 2000 && r.spin_ticks == 20000 &&
	      r.have == 3u, "pass %" PRIu64 " spin %u have %u", r.pass, r.spin_ticks, r.have);
	for (unsigned i = 0; i < PROF_PHASES; ++i) {
		CHECK(r.phase[i] == slow[i], "phase %u: %u", i, r.phase[i]);
	}
	CHECK(r.work[0] == 147000 && r.work[3] == 8000 && r.spin[0] == 140000 && r.spin[1] == 25000, "deltas");
	char b[480];
	prof_format(&p, "talker", &r, b, sizeof b);
	const char *want = "talker slow pass 2 at gPTP 1797614557.590123456: 107.0 us = late 2.0 + pmu 1.0 ring 4.0 "
			   "build 10.0 pace 0.0 send 85.0 count 5.0; work 105.0 us: cycles 147000 (1400/us) inst 30000 "
			   "(IPC 0.20) L2D-refill 3 ld-stall 8000; spin before 100.0 us: cycles "
			   "140000 (1400/us) inst 25000 (IPC 0.18) L2D-refill 0 ld-stall 100";
	CHECK(strcmp(b, want) == 0, "\n got  %s\n want %s", b, want);
	CHECK(!prof_take(&p, &r), "taken once");

	// the thresholds themselves are not over: 60 us to the tick counts in none, one tick more does
	const uint32_t at[PROF_PHASES] = {200, 800, 2000, 0, 8000, 1000};
	const uint32_t past[PROF_PHASES] = {200, 800, 2000, 0, 8001, 1000};
	static struct loop_prof q;
	setup(&q);
	pass(&q, 0, 1, 0, at, 5, NULL, e1);
	CHECK(atomic_load(&q.passes) == 1 && atomic_load(&q.over[0]) == 0 && !prof_take(&q, &r), "60 us: not slow");
	pass(&q, 30000, 1, 0, past, 5, NULL, e1);
	CHECK(atomic_load(&q.over[0]) == 1 && prof_take(&q, &r), "60 us and a tick: slow");

	// slow from the spin alone: a pass of 20 us whose spin ended 45 us late; two marks only, no counts at its end
	const uint32_t two[PROF_PHASES] = {200, 1800, 2000};
	pass(&p, 100000, 5, 45000, two, 2, c1, NULL);
	CHECK(atomic_load(&p.over[0]) == 2 && prof_take(&p, &r), "late 45 + 20 us: slow");
	CHECK(r.phase[0] == 200 && r.phase[1] == 1800 && r.phase[2] == 2000 && r.phase[3] == 0 && r.phase[5] == 0,
	      "phases not marked: the rest to the last, then 0");
	CHECK(r.have == 2u, "no counts at its end: the spin's only (have %u)", r.have);
	prof_format(&p, "listener", &r, b, sizeof b);
	CHECK(strstr(b, "; work 20.0 us: no counts; spin before ") != NULL, "%s", b);
	// the next pass: no counts at the previous end, so none for its spin
	pass(&p, 200000, 6, 70000, two, 2, c0, c1);
	CHECK(prof_take(&p, &r) && r.have == 1u, "after a pass without counts: the spin has none (have %u)", r.have);
	CHECK(r.late_ns == 70000, "late");
	// a spin that ended early counts as on time
	pass(&p, 300000, 7, -3000, quick, 5, c0, c1);
	CHECK(atomic_load(&p.over[0]) == 3, "early: 50 us, not slow");
}

static void ring_full(void)
{
	static struct loop_prof p;
	setup(&p);
	const uint32_t slow[PROF_PHASES] = {200, 800, 2000, 0, 17000, 1000};
	const uint64_t c[PROF_EV] = {0};
	for (unsigned i = 0; i < PROF_RING + 6u; ++i) {
		pass(&p, 100000u * (i + 1u), i, 0, slow, 5, c, c);
	}
	CHECK(atomic_load(&p.drops) == 6, "drops %" PRIu64, (uint64_t)atomic_load(&p.drops));
	struct prof_rec r;
	unsigned n = 0;
	while (prof_take(&p, &r)) {
		CHECK(r.pass == n + 1u, "in order: %" PRIu64 " at %u", r.pass, n);
		n++;
	}
	CHECK(n == PROF_RING, "held %u", n);
	pass(&p, 100000u * 100u, 0, 0, slow, 5, c, c);
	CHECK(prof_take(&p, &r) && r.pass == PROF_RING + 7u, "room again after the take");
}

// the loop thread and the main thread at once
#define MANY 200000u
static struct loop_prof shared;
static void *producer(void *arg)
{
	(void)arg;
	const uint32_t slow[PROF_PHASES] = {200, 800, 2000, 0, 17000, 1000};
	const uint64_t c[PROF_EV] = {0};
	for (unsigned i = 0; i < MANY; ++i) {
		pass(&shared, 100000u * (i + 1u), (int64_t)i, 0, slow, 5, c, c);
	}
	return NULL;
}

static void ring_threads(void)
{
	setup(&shared);
	pthread_t t;
	CHECK(pthread_create(&t, NULL, producer, NULL) == 0, "thread");
	uint64_t last = 0, got = 0;
	bool done = false;
	while (!done) {
		done = atomic_load(&shared.passes) == MANY;
		struct prof_rec r;
		while (prof_take(&shared, &r)) {
			CHECK(r.pass > last && r.gptp_ns == (int64_t)r.pass - 1, "record %" PRIu64 " after %" PRIu64, r.pass,
			      last);
			last = r.pass;
			got++;
		}
	}
	pthread_join(t, NULL);
	struct prof_rec r;
	while (prof_take(&shared, &r)) {
		got++;
	}
	CHECK(got + atomic_load(&shared.drops) == MANY, "taken %" PRIu64 " + dropped %" PRIu64 " of %u", got,
	      (uint64_t)atomic_load(&shared.drops), MANY);
	CHECK(got >= PROF_RING, "taken %" PRIu64, got);
}

static void longest(void)
{
	static struct loop_prof p;
	setup(&p);
	struct prof_rec r;
	memset(&r, 0, sizeof r);
	r.pass = UINT64_MAX;
	r.gptp_ns = INT64_MAX;
	r.late_ns = 999999999;
	r.have = 3;
	for (unsigned i = 0; i < PROF_PHASES; ++i) {
		r.phase[i] = UINT32_MAX;
	}
	r.spin_ticks = UINT32_MAX;
	for (unsigned i = 0; i < PROF_EV; ++i) {
		r.work[i] = r.spin[i] = 99999999999ull;
	}
	// out of range values: the line is cut at the buffer, ended, and its length is what is in it
	r.pf = PROF_PF_DONE;
	r.pf_ticks = UINT32_MAX;
	r.pf_lines = UINT16_MAX;
	r.pf_cycles = UINT64_MAX;
	r.have = 7;
	char cut[480];
	size_t n = prof_format(&p, "listener", &r, cut, sizeof cut);
	CHECK(n == strlen(cut) && n == sizeof cut - 1u &&
	      strncmp(cut, "listener slow pass 18446744073709551615 at", 42) == 0, "%zu: %s", n, cut);
	char b[PROF_LINE];
	// the longest a real one is: a 10 ms pass (each phase and the spin 10 ms) at 1.25 GHz, every count 8 digits;
	// and its prefetch 10 us, 256 lines, 8 digits of cycles: it fits whole in rtc_poll's PROF_LINE
	r.pass = 999999999;
	r.gptp_ns = 1797614557590123456;
	r.late_ns = 9999999;
	for (unsigned i = 0; i < PROF_PHASES; ++i) {
		r.phase[i] = 2000000;
	}
	r.spin_ticks = 2000000;
	for (unsigned i = 0; i < PROF_EV; ++i) {
		r.work[i] = r.spin[i] = 99999999ull;
	}
	r.pf_ticks = 2000;
	r.pf_lines = 256;
	r.pf_cycles = 99999999ull;
	n = prof_format(&p, "listener", &r, b, sizeof b);
	const char *end = "; prefetch in it 10.00 us, 256 lines, 99999999 cycles";
	CHECK(n == strlen(b) && n < sizeof b - 1u && strcmp(b + n - strlen(end), end) == 0, "%zu: %s", n, b);
}

// the prefetch's part: due only with pf_min_us of the spin left, a skip counted; the next pass's record holds it
static void prefetch(void)
{
	static struct loop_prof p;
	setup(&p);
	p.pf_on = true;
	p.pf_min_us = 20;
	CHECK(!prof_pf_due(NULL, 100000), "no loop: none");
	CHECK(!prof_pf_due(&p, 19999) && p.pf == PROF_PF_SKIPPED && atomic_load(&p.pf_skipped) == 1u &&
	      atomic_load(&p.pf_done) == 0u, "19.999 us left: skipped");
	const uint32_t ph[PROF_PHASES] = {200, 2000, 2000, 2000, 2000, 6000}; // 71 us: slow
	pass(&p, 1000, 5, 0, ph, 5, NULL, NULL);
	struct prof_rec r;
	char b[PROF_LINE];
	CHECK(prof_take(&p, &r) && r.pf == PROF_PF_SKIPPED, "the skip, recorded");
	prof_format(&p, "talker", &r, b, sizeof b);
	CHECK(strstr(b, "; prefetch skipped (under 20 us left)") != NULL, "%s", b);
	CHECK(p.pf == PROF_PF_OFF, "the pass took it");

	CHECK(prof_pf_due(&p, 20000), "20 us left: due");
	struct prof_pf m;
	prof_pf_begin(&p, &m);
	prof_pf_end(&p, &m, 42);
	CHECK(atomic_load(&p.pf_done) == 1u && p.pf == PROF_PF_DONE && p.pf_lines == 42u && !p.pf_cycles_ok,
	      "made, 42 lines, no cycles on this host");
	// as the board's user-space read leaves it: 0.5 us, 1234 cycles
	p.pf_ticks = 100;
	p.pf_cycles = 1234;
	p.pf_cycles_ok = true;
	pass(&p, 100000, 5, 0, ph, 5, NULL, NULL);
	CHECK(prof_take(&p, &r) && r.pf == PROF_PF_DONE && r.pf_lines == 42u && r.pf_ticks == 100u &&
	      r.pf_cycles == 1234u && (r.have & 4u), "the prefetch, recorded");
	size_t n = prof_format(&p, "talker", &r, b, sizeof b);
	const char *want = "; spin before 424.0 us: no counts; prefetch in it 0.50 us, 42 lines, 1234 cycles";
	CHECK(n > strlen(want) && strcmp(b + n - strlen(want), want) == 0, "%s", b);
	p.pf_ticks = 100;
	prof_pf_begin(&p, &m);
	prof_pf_end(&p, &m, 7);
	pass(&p, 200000, 5, 0, ph, 5, NULL, NULL);
	CHECK(prof_take(&p, &r) && r.pf == PROF_PF_DONE && !(r.have & 4u) && r.pf_cycles == 0u, "no cycles: none");
	n = prof_format(&p, "talker", &r, b, sizeof b);
	CHECK(strstr(b, " 7 lines") != NULL && strstr(b, "cycles\0") == NULL && strcmp(b + n - 7, "7 lines") == 0,
	      "%s", b);
	// a pass with none before it: nothing in its line
	pass(&p, 300000, 5, 0, ph, 5, NULL, NULL);
	CHECK(prof_take(&p, &r) && r.pf == PROF_PF_OFF, "none");
	prof_format(&p, "talker", &r, b, sizeof b);
	CHECK(strstr(b, "prefetch") == NULL, "%s", b);
	// off (AVB_LOOP_PREFETCH=0): never due, nothing counted
	p.pf_on = false;
	CHECK(!prof_pf_due(&p, 100000) && !prof_pf_due(&p, 0) && atomic_load(&p.pf_skipped) == 1u &&
	      atomic_load(&p.pf_done) == 2u, "off");
}

// the pairs' lower counters (loop_prof.h): 32 bits each, read as they are, so a pass or a spin may see them wrap; the
// cycles are 64 bits wide and do not
static void wrap(void)
{
	static struct loop_prof p;
	setup(&p);
	const uint32_t slow[PROF_PHASES] = {200, 800, 2000, 0, 17000, 1000};
	const uint64_t end0[PROF_EV] = {0xfffffff0ull, 0xfffffff0ull, 0xffffffffull, 5};
	pass(&p, 0, 1, 0, slow, 5, NULL, end0);
	struct prof_rec r;
	CHECK(prof_take(&p, &r), "slow");
	// the spin takes inst past its wrap, the pass ld-stall
	const uint64_t c0[PROF_EV] = {0x100000010ull, 0x10, 0xffffffffull, 0xfffffffeull};
	const uint64_t c1[PROF_EV] = {0x100000110ull, 0x20, 0, 2};
	pass(&p, 30000, 1, 0, slow, 5, c0, c1);
	CHECK(prof_take(&p, &r) && r.have == 3u, "slow, with counts");
	CHECK(r.spin[0] == 0x20u && r.spin[1] == 0x20u && r.spin[2] == 0u && r.spin[3] == 0xfffffff9u,
	      "the spin: %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64, r.spin[0], r.spin[1], r.spin[2], r.spin[3]);
	CHECK(r.work[0] == 0x100u && r.work[1] == 0x10u && r.work[2] == 1u && r.work[3] == 4u,
	      "the pass: %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64, r.work[0], r.work[1], r.work[2], r.work[3]);
	CHECK(prof_since(0, 5, 0x100000000ull) == 0xffffffff00000005ull, "the cycles: 64 bits");
}

static void calls(void)
{
	static struct loop_prof p;
	setup(&p);
	prof_syscalls(NULL, 3);
	prof_syscalls(&p, 1);
	prof_syscalls(&p, 6);
	CHECK(atomic_load(&p.syscalls) == 7u, "counted: %" PRIu64, (uint64_t)atomic_load(&p.syscalls));
	// an idle wait: the next pass has no spin before it, nor its time in the core's clock
	const uint32_t slow[PROF_PHASES] = {200, 800, 2000, 0, 17000, 1000};
	const uint64_t c[PROF_EV] = {1000, 1, 1, 1};
	pass(&p, 1000, 1, 0, slow, 5, c, c);
	prof_idle(&p);
	uint64_t ticks = atomic_load(&p.cycle_ticks);
	pass(&p, 900000000, 1, 0, slow, 5, c, c);
	struct prof_rec r;
	CHECK(prof_take(&p, &r) && prof_take(&p, &r) && r.have == 1u && r.spin_ticks == 0u &&
	      atomic_load(&p.cycle_ticks) == ticks, "after an idle wait: no spin (have %u, %u ticks)", r.have, r.spin_ticks);
}

// each syslog line whole: in PROF_SAY, which with the header busybox syslogd puts on stays under its 256 bytes
static void describe(void)
{
	static struct loop_prof p;
	setup(&p);
	p.read_ns = 250;
	char b[PROF_SAY];
	prof_describe(&p, "talker", b, sizeof b);
	CHECK(strcmp(b, "talker loop PMU: cycles inst L2D-refill ld-stall, read in user space (perf_user_access 1), "
			"0.25 us a read; 64 bits wide: no overflow interrupt, no re-arm") == 0, "%s", b);
	prof_settings(&p, "talker", b, sizeof b);
	CHECK(strcmp(b, "talker loop: passes over 60 us go to /run/avb/loop-slow.log; prefetch off (AVB_LOOP_PREFETCH=0)")
	      == 0, "%s", b);
	p.pf_on = true;
	p.pf_min_us = 1000;
	p.slow_us = 100000;
	size_t n = prof_settings(&p, "listener", b, sizeof b);
	CHECK(n < sizeof b - 1u && strstr(b, "; prefetch on (AVB_LOOP_PREFETCH=1), with 1000 us or more of the spin left")
	      != NULL, "%zu: %s", n, b);
	p.read_ns = 99380;
	n = prof_describe(&p, "listener", b, sizeof b);
	CHECK(n < sizeof b - 1u && strstr(b, ", 99.38 us a read; ") != NULL, "%zu: %s", n, b);
	atomic_store(&p.mode, PROF_NONE);
	p.err = EACCES;
	n = prof_describe(&p, "listener", b, sizeof b);
	CHECK(n < sizeof b - 1u && strcmp(b, "listener loop PMU: no counters (Permission denied; they need sysctl "
					     "kernel.perf_user_access=1): the passes are timed only") == 0, "%zu: %s", n, b);
	p.err = ENXIO;
	prof_describe(&p, "listener", b, sizeof b);
	CHECK(strstr(b, "no counters (No such device or address): the passes") != NULL, "%s", b);
	p.err = 0;
	p.pmu_on = false;
	prof_describe(&p, "listener", b, sizeof b);
	CHECK(strstr(b, "no counters (AVB_LOOP_PROF=0): the passes are timed only") != NULL, "%s", b);

	setup(&p);
	p.pf_on = true;
	struct prof_sum s = {.passes = 80000, .over = {111, 3, 1}, .cycles = 14000000, .cycle_ticks = 2000000,
			     .pf_done = 79990, .pf_skipped = 10, .written = 111};
	prof_summary(&p, "talker", &s, b, sizeof b);
	CHECK(strcmp(b, "talker prof: 80000 passes, over 60 us 111, 100 us 3, 150 us 1; 1400 cycles/us; prefetch 79990 skip "
			"10; other syscalls 0; file +111 lost 0") == 0, "%s", b);
	// the longest real one: every pass of 10 s slow, and none written, and two system calls in each
	s = (struct prof_sum){.passes = 80000, .over = {80000, 80000, 80000}, .cycles = 14000000, .cycle_ticks = 2000000,
			      .pf_done = 40000, .pf_skipped = 40000, .syscalls = 160000, .lost = 80000,
			      .file_err = ENOSPC};
	n = prof_summary(&p, "listener", &s, b, sizeof b);
	CHECK(n == strlen(b) && n < sizeof b - 1u && strstr(b, "; other syscalls 160000; file +0 lost 80000 (No space left on "
							       "device)") != NULL, "%zu: %s", n, b);
	// no counters, no prefetch: neither is mentioned
	p.pf_on = false;
	s = (struct prof_sum){.passes = 5};
	prof_summary(&p, "talker", &s, b, sizeof b);
	CHECK(strcmp(b, "talker prof: 5 passes, over 60 us 0, 100 us 0, 150 us 0; other syscalls 0; file +0 lost 0") == 0, "%s", b);
}

static size_t slurp(const char *path, char *b, size_t len)
{
	FILE *f = fopen(path, "r");
	size_t n = f != NULL ? fread(b, 1, len - 1u, f) : 0u;
	b[n] = '\0';
	if (f != NULL) {
		fclose(f);
	}
	return n;
}

static void file(void)
{
	char dir[] = "/tmp/test_loop_prof.XXXXXX", path[64], old[72], b[256];
	CHECK(mkdtemp(dir) != NULL, "mkdtemp");
	snprintf(path, sizeof path, "%s/run/slow.log", dir);
	snprintf(old, sizeof old, "%s.1", path);
	struct prof_file f = {.path = path, .max = 32, .fd = -1};
	CHECK(!prof_file_line(&f, "lost") && f.err == ENOENT && f.fd == -1, "no folder: told (%d)", f.err);
	char run[64];
	snprintf(run, sizeof run, "%s/run", dir);
	CHECK(mkdir(run, 0755) == 0, "mkdir");
	CHECK(prof_file_line(&f, "first") && f.err == 0, "then written (%d)", f.err);
	CHECK(prof_file_line(&f, "second"), "appended");
	prof_file_close(&f);
	CHECK(prof_file_line(&f, "next run") && slurp(path, b, sizeof b) == 22u && strcmp(b, "first\nsecond\nnext run\n") == 0,
	      "a second run appends: %s", b);
	CHECK(prof_file_line(&f, "123456789") && f.size == 32u, "to its size exactly: %" PRIu64, f.size);
	CHECK(prof_file_line(&f, "over") && slurp(path, b, sizeof b) == 5u && strcmp(b, "over\n") == 0, "a new file: %s", b);
	CHECK(slurp(old, b, sizeof b) == 32u && strncmp(b, "first\n", 6) == 0, "the old one kept whole: %s", b);
	CHECK(prof_file_line(&f, "a line of thirty characters...") && slurp(old, b, sizeof b) == 5u, "and again: %s", b);
	prof_file_close(&f);
	prof_file_close(&f);
	unlink(path);
	unlink(old);
	rmdir(run);
	CHECK(rmdir(dir) == 0, "nothing else left");
}

static void open_here(void)
{
	static struct loop_prof p;
	memset(&p, 0, sizeof p);
	p.names = PHASES;
	CHECK(setenv("AVB_LOOP_SLOW_US", "75", 1) == 0, "setenv");
	prof_open(&p);
	CHECK(p.slow_us == 75 && p.over_ns[0] == 75000 && p.over_ns[2] == 150000, "AVB_LOOP_SLOW_US 75: %u", p.slow_us);
	CHECK(atomic_load(&p.ready), "ready");
	char b[PROF_SAY];
	prof_describe(&p, "host", b, sizeof b);
	printf("test_loop_prof: %s\n", b);
	CHECK(atomic_load(&p.mode) == PROF_NONE && p.err != 0 && p.n_ev == 0u, "no counters: a reason (%d)", p.err);
	// three passes of about 20 us: timed all the same
	for (unsigned i = 0; i < 3u; ++i) {
		prof_begin(&p);
		prof_when(&p, 1, 0);
		uint64_t until = prof_ticks() + 20000u;
		while (prof_ticks() < until) {
		}
		prof_mark(&p);
		prof_end(&p);
	}
	CHECK(atomic_load(&p.passes) == 3 && atomic_load(&p.cycle_ticks) == 0, "timed: passes %" PRIu64,
	      (uint64_t)atomic_load(&p.passes));
	prof_close(&p);
	CHECK(p.fd[0] == -1 && p.n_ev == 0, "closed");
	for (const char *bad = "abc"; bad != NULL; bad = strcmp(bad, "abc") == 0 ? "0" : strcmp(bad, "0") == 0 ? "" : NULL) {
		static struct loop_prof q;
		memset(&q, 0, sizeof q);
		setenv("AVB_LOOP_SLOW_US", bad, 1);
		prof_open(&q);
		CHECK(q.slow_us == PROF_SLOW_US, "AVB_LOOP_SLOW_US \"%s\": the default (%u)", bad, q.slow_us);
		prof_close(&q);
	}
	unsetenv("AVB_LOOP_SLOW_US");
	// AVB_LOOP_PREFETCH: on unless "0"; AVB_LOOP_PREFETCH_MIN_US: 0 to 1000, else 20
	static const struct {
		const char *on, *min;
		bool pf_on;
		unsigned min_us;
	} env[] = {
		{NULL, NULL, true, 20}, {"1", "35", true, 35}, {"0", NULL, false, 20}, {"", "x", true, 20},
		{"1", "1001", true, 20}, {"1", "0", true, 0},
	};
	for (unsigned i = 0; i < sizeof env / sizeof env[0]; ++i) {
		static struct loop_prof q;
		memset(&q, 0, sizeof q);
		if (env[i].on != NULL) {
			setenv("AVB_LOOP_PREFETCH", env[i].on, 1);
		} else {
			unsetenv("AVB_LOOP_PREFETCH");
		}
		if (env[i].min != NULL) {
			setenv("AVB_LOOP_PREFETCH_MIN_US", env[i].min, 1);
		} else {
			unsetenv("AVB_LOOP_PREFETCH_MIN_US");
		}
		prof_open(&q);
		CHECK(q.pf_on == env[i].pf_on && q.pf_min_us == env[i].min_us, "AVB_LOOP_PREFETCH %s, _MIN_US %s: %d %u",
		      env[i].on ? env[i].on : "unset", env[i].min ? env[i].min : "unset", q.pf_on, q.pf_min_us);
		prof_close(&q);
	}
	unsetenv("AVB_LOOP_PREFETCH");
	unsetenv("AVB_LOOP_PREFETCH_MIN_US");
	// AVB_LOOP_PROF=0: no counter opened, the passes timed and the slow ones recorded all the same; on otherwise
	static struct loop_prof t;
	setenv("AVB_LOOP_PROF", "0", 1);
	setenv("AVB_LOOP_SLOW_US", "1", 1);
	prof_open(&t);
	CHECK(!t.pmu_on && atomic_load(&t.mode) == PROF_NONE && t.err == 0 && t.n_ev == 0u && t.fd[0] == -1 &&
	      t.page == NULL, "AVB_LOOP_PROF=0: no PMU");
	prof_begin(&t);
	for (uint64_t until = prof_ticks() + 5000u; prof_ticks() < until;) {
	}
	prof_end(&t);
	struct prof_rec r;
	CHECK(atomic_load(&t.passes) == 1u && prof_take(&t, &r) && r.have == 0u && r.phase[1] >= 5000u, "timed");
	prof_close(&t);
	unsetenv("AVB_LOOP_SLOW_US");
	const char *const on[] = {"1", "", NULL};
	for (unsigned i = 0; i < 3u; ++i) {
		static struct loop_prof q;
		memset(&q, 0, sizeof q);
		if (on[i] != NULL) {
			setenv("AVB_LOOP_PROF", on[i], 1);
		} else {
			unsetenv("AVB_LOOP_PROF");
		}
		prof_open(&q);
		CHECK(q.pmu_on, "AVB_LOOP_PROF %s: on", on[i] ? on[i] : "unset");
		prof_close(&q);
	}
	// not in busy mode: a no-op
	prof_begin(NULL);
	prof_when(NULL, 1, 2);
	prof_mark(NULL);
	prof_end(NULL);
}

// Every store of a count (loop_prof.c PROF_PUBLISH, as this test builds it). While `watch` is set, each store to its
// word is followed by a reading, as a main thread running just then would take it: one prefetch more, with all of
// its cut, `want`.
// While `bank_watch` is set, each store is followed by a take of its bank, as housekeeping running just then would
// make it: `bank_early` counts those that got one.
static struct prof_stats *watch, *bank_watch;
static uint64_t watch_was, want;
static unsigned stores, partial, bank_early;
void publish_seen(_Atomic uint64_t *v, uint64_t x);
void publish_seen(_Atomic uint64_t *v, uint64_t x)
{
	atomic_store_explicit(v, x, memory_order_relaxed);
	static struct prof_bank early;
	if (bank_watch != NULL && prof_bank_take(bank_watch, &early)) {
		bank_early++;
	}
	if (watch != NULL && v == &watch->pf_cut) {
		uint64_t lines, made;
		prof_cut_take(watch, &watch_was, &lines, &made);
		stores++;
		partial += lines != want || made != 1u;
	}
}

static void cut(struct prof_stats *st, const struct pf_set *s, unsigned lines)
{
	CHECK(s->cut == lines, "the set left out %u lines, not %u", s->cut, lines);
	want = s->cut;
	prof_pf_cut(st, s);
}

static void stats(void)
{
	// the switch: "1", and only it, whatever AVB_DIAGNOSTICS is
	const struct {
		const char *stats, *diag;
		bool on;
	} env[] = {{"1", NULL, true}, {"1", "0", true}, {NULL, "1", false}, {"0", "1", false}, {"", NULL, false},
		   {"yes", NULL, false}, {"11", NULL, false}};
	for (unsigned i = 0; i < sizeof env / sizeof env[0]; ++i) {
		if (env[i].stats != NULL) {
			setenv("AVB_LOOP_STATS", env[i].stats, 1);
		} else {
			unsetenv("AVB_LOOP_STATS");
		}
		if (env[i].diag != NULL) {
			setenv("AVB_DIAGNOSTICS", env[i].diag, 1);
		} else {
			unsetenv("AVB_DIAGNOSTICS");
		}
		CHECK(prof_stats_requested() == env[i].on, "AVB_LOOP_STATS %s, AVB_DIAGNOSTICS %s: %s",
		      env[i].stats ? env[i].stats : "unset", env[i].diag ? env[i].diag : "unset", env[i].on ? "on" : "off");
	}
	unsetenv("AVB_LOOP_STATS");
	unsetenv("AVB_DIAGNOSTICS");

	// a stats for each of two loops, none for a third; the same loop's again, zeroed
	static struct loop_prof a, b, c;
	struct prof_stats *sa = prof_stats_attach(&a), *sb = prof_stats_attach(&b);
	CHECK(sa != NULL && sb != NULL && sa != sb && prof_stats_attach(&c) == NULL, "two loops' stats, not a third's");
	CHECK(prof_stats_of(&a) == sa && prof_stats_of(&b) == sb && prof_stats_of(&c) == NULL && prof_stats_of(NULL) == NULL,
	      "each loop's found");
	atomic_store(&sa->pf_cut, 99u);
	CHECK(prof_stats_attach(&a) == sa && atomic_load(&sa->pf_cut) == 0u, "attached again: the same, zeroed");

	// sets filled as the loops fill theirs: past PF_MAX_LINES, past PF_SPANS (spans a line apart), by exactly one
	// line, and within both; each prefetch's count published in one store
	static _Alignas(64) char buf[PF_LINE * 300u];
	struct pf_set s;
	watch = sa;
	watch_was = 0;
	pf_reset(&s);
	pf_add(&s, buf, PF_LINE * 300u, false);
	cut(sa, &s, 300u - PF_MAX_LINES);
	pf_reset(&s);
	for (unsigned k = 0; k < PF_SPANS + 3u; ++k) {
		pf_add(&s, buf + 2u * k * PF_LINE, PF_LINE, true);
	}
	cut(sa, &s, 3u);
	pf_reset(&s);
	pf_add(&s, buf, PF_LINE * (PF_MAX_LINES + 1u), false);
	cut(sa, &s, 1u);
	pf_reset(&s);
	pf_add(&s, buf, PF_LINE * 10u, false);
	cut(sa, &s, 0u);
	watch = NULL;
	CHECK(stores == 3u && partial == 0u, "3 prefetches that left lines out, each in one store: %u stores, %u readings "
	      "with part of one", stores, partial);

	// the readings: what moved since the one before
	uint64_t was = 0, lines, made;
	prof_cut_take(sa, &was, &lines, &made);
	CHECK(lines == 48u && made == 3u, "48 lines in 3 prefetches: %" PRIu64 " in %" PRIu64, lines, made);
	pf_reset(&s);
	pf_add(&s, buf, PF_LINE * (PF_MAX_LINES + 1u), false);
	prof_pf_cut(sa, &s);
	prof_cut_take(sa, &was, &lines, &made);
	CHECK(lines == 1u && made == 1u, "then 1 line in 1: %" PRIu64 " in %" PRIu64, lines, made);
	prof_cut_take(sa, &was, &lines, &made);
	CHECK(lines == 0u && made == 0u, "then none: %" PRIu64 " in %" PRIu64, lines, made);
	// the prefetches' part past 2^32 (into the lines'), and the whole word past 2^64, between two readings
	pf_reset(&s);
	pf_add(&s, buf, PF_LINE * (PF_MAX_LINES + 2u), false);
	const uint64_t from[] = {UINT32_MAX, UINT64_MAX, (UINT64_C(7) << 32) + UINT32_MAX};
	for (unsigned i = 0; i < 3u; ++i) {
		atomic_store(&sb->pf_cut, from[i]);
		was = from[i];
		prof_pf_cut(sb, &s);
		prof_cut_take(sb, &was, &lines, &made);
		CHECK(lines == 2u && made == 1u, "from %#" PRIx64 ": 2 lines in 1, %" PRIu64 " in %" PRIu64, from[i], lines,
		      made);
	}

	// the line, the longest whole under PROF_SAY
	char line[PROF_SAY];
	size_t n = prof_cut("listener", 48, 3, line, sizeof line);
	CHECK(n == strlen(line) && strcmp(line, "listener prof: prefetch cut 48 lines in 3 prefetches") == 0, "%s", line);
	n = prof_cut("listener", UINT32_MAX, UINT32_MAX, line, sizeof line);
	CHECK(n == strlen(line) && n < sizeof line - 1u, "%zu: %s", n, line);
	CHECK(prof_cut("listener", 1, 1, line, 0) == 0u, "no room: nothing");

	// the settings line says it, for a loop with stats, and the diagnostics' setting with it (#179 R1)
	setup(&a);
	setup(&c);
	char b2[PROF_SAY];
	const char *diag = getenv("AVB_DIAGNOSTICS");
	char *diag_was = diag != NULL ? strdup(diag) : NULL;
	unsetenv("AVB_DIAGNOSTICS");
	prof_settings(&a, "talker", b2, sizeof b2);
	CHECK(strstr(b2, "; stats on (AVB_LOOP_STATS=1), diagnostics off (AVB_DIAGNOSTICS not 1)") != NULL, "%s", b2);
	setenv("AVB_DIAGNOSTICS", "1", 1);
	prof_settings(&a, "talker", b2, sizeof b2);
	CHECK(strstr(b2, "; stats on (AVB_LOOP_STATS=1), diagnostics on (AVB_DIAGNOSTICS=1)") != NULL, "%s", b2);
	prof_settings(&c, "talker", b2, sizeof b2);
	CHECK(strstr(b2, "stats") == NULL && strstr(b2, "diagnostics") == NULL, "%s", b2);
	if (diag_was != NULL) {
		setenv("AVB_DIAGNOSTICS", diag_was, 1);
		free(diag_was);
	} else {
		unsetenv("AVB_DIAGNOSTICS");
	}

	// detached: none, and room for another
	prof_stats_detach(&a);
	CHECK(prof_stats_of(&a) == NULL && prof_stats_attach(&c) != NULL, "detached: none, room for another");
	prof_stats_detach(&b);
	prof_stats_detach(&c);
}

// With stats (prof_account_stats): one pass as pass() makes it, which did `pdus` of what sorts the passes (did[0]);
// no counters
static void pass_st(struct loop_prof *p, struct prof_stats *st, uint64_t t0, int64_t late, const uint32_t *ph,
		    uint32_t pdus)
{
	p->t0 = t0;
	p->c0_ok = false;
	p->late_ns = late;
	uint64_t t = t0;
	p->np = 0;
	for (unsigned i = 0; i < 5u; ++i) {
		t += ph[i];
		p->stamp[p->np++] = t;
	}
	prof_did_clear(st);
	prof_did(st, 0, pdus);
	prof_did(st, 1, 1u);
	prof_account_stats(p, st, t + ph[5], NULL, false);
}

static uint64_t binned(const struct prof_bank *b, unsigned set)
{
	uint64_t n = 0;
	for (unsigned k = 0; k < PROF_BINS; ++k) {
		n += b->bins[set][k];
	}
	return n;
}

static const char *const DID[PROF_DID] = {"pdus", "other", NULL};

// a loop's stats as the listener sets them: its "ring" binned (PHASES[1]), the passes sorted by did[0]
static struct prof_stats *stats_for(struct loop_prof *p)
{
	setup(p);
	struct prof_stats *st = prof_stats_attach(p);
	if (st != NULL) {
		st->ring_phase = 1;
		st->did_names = DID;
		st->pdu_key = 0;
	}
	return st;
}

// 5 ns ticks: a pass of 1 us, `ring` ticks in the ring, 0.5 us after it, `late` late
static void quick(struct loop_prof *p, struct prof_stats *st, uint64_t *t, uint32_t ring, int64_t late, uint32_t pdus)
{
	const uint32_t ph[PROF_PHASES] = {200, ring, 0, 0, 0, 100};
	pass_st(p, st, *t, late, ph, pdus);
	*t += 100000u;
}

static void banks(void)
{
	static struct loop_prof p;
	struct prof_stats *st = stats_for(&p);
	CHECK(st != NULL, "stats");
	if (st == NULL) {
		return;
	}
	uint64_t t = 1000000u;
	// the bins, the maxima and the table: 14.25 us in the ring and 15.75 in all, 3 PDUs; 35 us of 46 us, 12 PDUs (9
	// or more); a ring of 300 us, 300 us late, none
	quick(&p, st, &t, 2850, 0, 3);
	const uint32_t slow[PROF_PHASES] = {200, 7000, 0, 0, 0, 2000};
	pass_st(&p, st, t, 0, slow, 12);
	t += 100000u;
	quick(&p, st, &t, 60000, 300000, 0);
	const struct prof_bank *b = &st->bank[st->cur];
	CHECK(b->passes == 3u && binned(b, PROF_BIN_TOTAL) == 3u && binned(b, PROF_BIN_PHASE) == 3u &&
	      binned(b, PROF_BIN_SUBSET) == 2u, "3 passes, 3 binned in all and by the ring, 2 over 30 us: %" PRIu64 " %" PRIu64
	      " %" PRIu64 " %" PRIu64, b->passes, binned(b, PROF_BIN_TOTAL), binned(b, PROF_BIN_PHASE),
	      binned(b, PROF_BIN_SUBSET));
	CHECK(b->bins[PROF_BIN_TOTAL][63] == 1u && b->bins[PROF_BIN_PHASE][57] == 1u && b->bins[PROF_BIN_TOTAL][184] == 1u &&
	      b->bins[PROF_BIN_PHASE][140] == 1u && b->bins[PROF_BIN_SUBSET][140] == 1u &&
	      b->bins[PROF_BIN_TOTAL][PROF_BINS - 1u] == 1u && b->bins[PROF_BIN_PHASE][PROF_BINS - 1u] == 1u &&
	      b->bins[PROF_BIN_SUBSET][PROF_BINS - 1u] == 1u, "each in its 0.25 us bin, the last for 255.75 us and more");
	CHECK(b->max_ns[PROF_BIN_TOTAL] == 601500u && b->max_ns[PROF_BIN_PHASE] == 300000u &&
	      b->max_ns[PROF_BIN_SUBSET] == 300000u, "the maxima, exact: %" PRIu64 " %" PRIu64 " %" PRIu64,
	      b->max_ns[PROF_BIN_TOTAL], b->max_ns[PROF_BIN_PHASE], b->max_ns[PROF_BIN_SUBSET]);
	CHECK(b->n[3] == 1u && b->ticks[3] == 2850u && b->sq[3] == 2850u * 2850u && b->n[PROF_PDUS - 1u] == 1u &&
	      b->ticks[PROF_PDUS - 1u] == 7000u && b->sq[PROF_PDUS - 1u] == 49000000u && b->n[0] == 1u &&
	      b->ticks[0] == 60000u && b->sq[0] == 3600000000u, "the table: passes, ring ticks and their squares by PDUs");
	CHECK(b->over[0] == 1u && b->over[1] == 1u && b->over[2] == 1u && b->seq == 0u && b->missed == 0u,
	      "over 60, 100, 150 us: one each, of 15.75, 46 and 601.5 us");

	// the passes over 30 us in total are binned by their ring, whatever the ring took: 40 us with 5 us of ring
	const uint32_t long_short[PROF_PHASES] = {200, 1000, 0, 0, 0, 6800};
	static struct loop_prof r;
	struct prof_stats *sr = stats_for(&r);
	CHECK(sr != NULL, "a second loop's stats");
	if (sr != NULL) {
		pass_st(&r, sr, 1000000u, 0, long_short, 1);
		CHECK(sr->bank[sr->cur].bins[PROF_BIN_SUBSET][20] == 1u && binned(&sr->bank[sr->cur], PROF_BIN_SUBSET) == 1u,
		      "40 us in all, 5 us of ring: in the bins of those over 30 us, at 5.00");
		// a bin holds from its lower end to the next one's: 14.255 us of ring in 14.25's
		const uint32_t inside[PROF_PHASES] = {200, 2851, 0, 0, 0, 100};
		pass_st(&r, sr, 2000000u, 0, inside, 1);
		CHECK(sr->bank[sr->cur].bins[PROF_BIN_PHASE][57] == 1u && sr->bank[sr->cur].bins[PROF_BIN_PHASE][58] == 0u,
		      "14.255 us in the bin of 14.25");
		prof_stats_detach(&r);
	}

	// the handoff: the pass that sees the request is the last of its bank, the spike in it; the next is in the next
	struct prof_bank out;
	CHECK(!prof_bank_take(st, &out), "none completed before a request");
	prof_bank_request(st);
	CHECK(!prof_bank_take(st, &out), "none completed before the next pass");
	quick(&p, st, &t, 40000, 0, 1);
	quick(&p, st, &t, 100, 0, 1);
	CHECK(prof_bank_take(st, &out) && out.seq == 1u && out.passes == 4u && out.max_ns[PROF_BIN_PHASE] == 300000u &&
	      out.n[1] == 1u, "the bank of request 1: the 3 passes and the one that saw it, %" PRIu64 " passes",
	      out.passes);
	CHECK(st->bank[st->cur].passes == 1u && st->bank[st->cur].max_ns[PROF_BIN_PHASE] == 500u,
	      "the pass after it in the next bank, alone");
	CHECK(!prof_bank_take(st, &out), "taken once");
	const struct prof_bank *spare = &st->bank[st->cur ^ 1u];
	CHECK(spare->passes == 0u && binned(spare, PROF_BIN_TOTAL) == 0u && atomic_load(&st->spare_back),
	      "the bank taken: cleared and handed back");
	// a spike just after the boundary: in the next bank, not in the one requested
	prof_bank_request(st);
	quick(&p, st, &t, 100, 0, 1);
	quick(&p, st, &t, 50000, 0, 1);
	CHECK(prof_bank_take(st, &out) && out.seq == 2u && out.passes == 2u && out.max_ns[PROF_BIN_PHASE] == 500u,
	      "request 2's bank: no spike, %" PRIu64 " ns", out.max_ns[PROF_BIN_PHASE]);
	CHECK(st->bank[st->cur].max_ns[PROF_BIN_PHASE] == 250000u, "the spike after it in the next");

	// housekeeping late: a request while the spare is not back is missed, and the loop keeps its bank; that bank
	// spans two windows, and its line says so
	prof_bank_request(st);
	quick(&p, st, &t, 100, 0, 1);   // hands over request 3's
	prof_bank_request(st);
	quick(&p, st, &t, 100, 0, 1);   // request 4: the spare not taken yet
	quick(&p, st, &t, 100, 0, 1);
	CHECK(st->bank[st->cur].missed == 1u && st->bank[st->cur].passes == 2u, "request 4 missed, the bank kept: %" PRIu64
	      " missed, %" PRIu64 " passes", st->bank[st->cur].missed, st->bank[st->cur].passes);
	CHECK(prof_bank_take(st, &out) && out.seq == 3u && out.missed == 0u && out.passes == 2u && out.requests == 1u,
	      "request 3's bank, late: whole, %" PRIu64 " passes", out.passes);
	// the spare back, no request since: the first pass that finds it hands request 4's over, marked
	CHECK(!prof_bank_take(st, &out), "request 4's not before a pass");
	quick(&p, st, &t, 100, 0, 1);
	CHECK(prof_bank_take(st, &out) && out.seq == 4u && out.missed == 1u && out.passes == 3u && out.requests == 1u &&
	      out.pass_end == atomic_load(&p.passes), "request 4's bank, at the pass after the spare is back: the "
	      "passes until then, marked, to pass %" PRIu64 " of %" PRIu64, out.pass_end, atomic_load(&p.passes));
	static char line[PROF_STATS_LINE + 1u];
	prof_bank_line(&p, st, "listener", &out, line, PROF_STATS_LINE);
	CHECK(strstr(line, "listener 10 s #4: 3 passes, 3 binned; ") == line &&
	      strstr(line, "handoffs missed 1 (the window is invalid); requests 1; to pass ") != NULL, "%s", line);
	// handed over once: the next pass counts into the next bank
	quick(&p, st, &t, 100, 0, 1);
	CHECK(!prof_bank_take(st, &out) && st->bank[st->cur].passes == 1u && st->bank[st->cur].missed == 0u,
	      "request 4's handed over once");

	// requests with no pass between them (the loop idle): one bank, numbered by the last, counting them
	prof_bank_request(st);
	prof_bank_request(st);
	quick(&p, st, &t, 100, 0, 1);
	CHECK(prof_bank_take(st, &out) && out.seq == 6u && out.missed == 0u && out.passes == 2u && out.requests == 2u,
	      "requests 5 and 6 idle: one bank, #%" PRIu64 ", %" PRIu64 " requests", out.seq, out.requests);
	prof_bank_line(&p, st, "listener", &out, line, PROF_STATS_LINE);
	CHECK(strstr(line, "; requests 2 (no pass between them: the window is longer); to pass ") != NULL, "%s", line);
	// the loop stopped: its own bank closed by housekeeping, the teardown's, its line marked so
	quick(&p, st, &t, 100, 0, 1);
	prof_bank_final(&p, st, &out);
	prof_bank_line(&p, st, "listener", &out, line, PROF_STATS_LINE);
	CHECK(out.teardown && out.seq == 7u && out.passes == 1u &&
	      strstr(line, "listener 10 s teardown #7: 1 passes, ") == line && !st->bank[st->cur].teardown,
	      "the last bank, closed after the loop: the teardown's, %s", line);
	// the loop stopped with a request it saw while the spare was out: the last bank closes that one, not one more
	prof_bank_request(st);
	quick(&p, st, &t, 100, 0, 1);   // hands over request 8's
	prof_bank_request(st);
	quick(&p, st, &t, 100, 0, 1);   // request 9: the spare not taken yet
	CHECK(prof_bank_take(st, &out) && out.seq == 8u, "request 8's bank");
	prof_bank_final(&p, st, &out);
	CHECK(out.teardown && out.seq == 9u && out.requests == 1u && out.missed == 1u && out.passes == 1u,
	      "the last bank, closing request 9 seen with the spare out: #%" PRIu64 ", %" PRIu64 " requests", out.seq,
	      out.requests);

	// the line: every bin that holds any, by its lower end, the table in ticks at the counter's rate; the records by
	// kind, and the late PDUs by input (keep_key "late")
	static struct loop_prof q;
	struct prof_stats *sq = stats_for(&q);
	CHECK(sq != NULL && sq != st, "a second loop's stats");
	if (sq == NULL) {
		return;
	}
	static const char *const did_late[PROF_DID] = {"pdus", "other", "late", NULL};
	sq->did_names = did_late;
	sq->keep_key = 2;
	t = 1000000u;
	quick(&q, sq, &t, 2850, 0, 3);
	pass_st(&q, sq, t, 0, slow, 12);
	t += 100000u;
	quick(&q, sq, &t, 60000, 300000, 0);
	prof_bank_request(sq);
	quick(&q, sq, &t, 2850, 0, 3);
	CHECK(prof_bank_take(sq, &out), "taken");
	size_t n = prof_bank_line(&q, sq, "listener", &out, line, PROF_STATS_LINE);
	const char *want_line = "listener 10 s #1: 4 passes, 4 binned; over 60 us 1, 100 us 1, 150 us 1; handoffs missed 0; "
				"requests 1; to pass 4; max total 601500 ns, ring 300000 ns, ring over 30 us 300000 ns; total us 15.75:2 46.00:1 "
				"255.75+:1; ring us 14.25:2 35.00:1 255.75+:1; ring over 30 us, us 35.00:1 255.75+:1; ring by pdus, "
				"ticks at 200000000 Hz: 0 n 1 sum 60000 sq 3600000000 3 n 2 sum 5700 sq 16245000 9+ n 1 sum 7000 sq "
				"49000000; records slow 1, kept 0, rebind 0, untimed 0; dropped slow 0, kept 0, rebind 0, untimed 0; "
				"late by input counted 0,0,0,0,0,0,0,0, recorded 0,0,0,0,0,0,0,0, dropped 0,0,0,0,0,0,0,0";
	CHECK(n == strlen(line) && strcmp(line, want_line) == 0, "the line:\n%s\n%s", line, want_line);

	// the longest line: every bin and count at its widest, with keep_key by input, whole in PROF_STATS_LINE
	memset(&out, 0xff, sizeof out);
	n = prof_bank_line(&q, sq, "listener", &out, line, PROF_STATS_LINE);
	const char *table = " 9+ n 18446744073709551615 sum 18446744073709551615 sq 18446744073709551615; records slow ";
	const char *end = ", dropped 18446744073709551615,18446744073709551615,18446744073709551615,18446744073709551615,"
			  "18446744073709551615,18446744073709551615,18446744073709551615,18446744073709551615";
	CHECK(n == strlen(line) && n < PROF_STATS_LINE - 1u && strstr(line, table) != NULL &&
	      strstr(line, "; late by input counted 18446744073709551615,") != NULL &&
	      strcmp(line + n - strlen(end), end) == 0, "the longest line whole: %zu bytes of %u", n, PROF_STATS_LINE);
	prof_stats_detach(&p);
}

// the bank's counts over each threshold are the loop's own (prof_account's, strictly over), each apart: totals on both
// sides of 30, 100 and 150 us, one over 100 us by its lateness alone. With AVB_LOOP_SLOW_US=30 the passes binned by
// their ring over PROF_SUBSET_NS are the loop's over 30 us (#179 R2, R3)
static void edges(void)
{
	static struct loop_prof p;
	struct prof_stats *st = stats_for(&p);
	CHECK(st != NULL, "stats");
	if (st == NULL) {
		return;
	}
	p.slow_us = 30;
	p.over_ns[0] = 30000;
	// the work in 5 ns ticks, ring and the rest, and the lateness in ns: 30.000, 30.001, 100.000 us; 99.000 us and
	// 1.001 late; 100.001, 150.000, 150.001 us
	static const struct {
		uint32_t ring, rest;
		int64_t late;
	} pass[] = {
		{1000, 5000, 0}, {1000, 5000, 1}, {1000, 19000, 0}, {1000, 18800, 1001},
		{1000, 19000, 1}, {1000, 29000, 0}, {1000, 29000, 1},
	};
	uint64_t t = 1000000u;
	for (unsigned i = 0; i < sizeof pass / sizeof pass[0]; ++i) {
		const uint32_t ph[PROF_PHASES] = {0, pass[i].ring, 0, 0, 0, pass[i].rest};
		pass_st(&p, st, t, pass[i].late, ph, 1);
		t += 100000u;
	}
	const struct prof_bank *b = &st->bank[st->cur];
	CHECK(b->over[0] == 6u && b->over[1] == 4u && b->over[2] == 1u, "over 30, 100 and 150 us: %" PRIu64 " %" PRIu64
	      " %" PRIu64 ", want 6 4 1", b->over[0], b->over[1], b->over[2]);
	uint64_t own[PROF_OVER];
	for (unsigned k = 0; k < PROF_OVER; ++k) {
		own[k] = atomic_load(&p.over[k]);
	}
	CHECK(b->over[0] == own[0] && b->over[1] == own[1] && b->over[2] == own[2], "the loop's own: %" PRIu64 " %" PRIu64
	      " %" PRIu64, own[0], own[1], own[2]);
	CHECK(binned(b, PROF_BIN_SUBSET) == b->over[0] && binned(b, PROF_BIN_TOTAL) == 7u,
	      "the ring of those over 30 us: %" PRIu64 " passes, as over 30 us", binned(b, PROF_BIN_SUBSET));
	prof_stats_detach(&p);
}

// a loop thread with stats and a main thread at once: every pass in exactly one bank, each bank whole; every 97th
// pass slow (75 us of ring), each in the slow ring whole, as it did it, or counted dropped
#define BANK_PASSES 300000u
#define BANK_SLOW_RING 15000u
static struct loop_prof bank_loop;
static struct prof_stats *bank_st;
static void *bank_producer(void *arg)
{
	(void)arg;
	uint64_t t = 1000000u;
	for (unsigned i = 0; i < BANK_PASSES; ++i) {
		quick(&bank_loop, bank_st, &t, i % 97u == 0u ? BANK_SLOW_RING : 100u + i % 7000u, 0, i % 11u);
	}
	return NULL;
}

// the slow passes taken so far, and those not as their pass made them
static uint64_t slow_taken, slow_bad;
static void slow_drain(void)
{
	struct prof_did_rec d;
	uint32_t n;
	while (prof_take_did(bank_st, PROF_RING_SLOW, &d, &n)) {
		slow_taken++;
		slow_bad += d.r.phase[1] != BANK_SLOW_RING || (d.r.pass - 1u) % 97u != 0u || d.did[0] != (d.r.pass - 1u) % 11u;
	}
}

static bool whole(const struct prof_bank *b)
{
	uint64_t n = 0;
	for (unsigned k = 0; k < PROF_PDUS; ++k) {
		n += b->n[k];
	}
	return b->passes == binned(b, PROF_BIN_TOTAL) && b->passes == binned(b, PROF_BIN_PHASE) && b->passes == n;
}

static void bank_threads(void)
{
	bank_st = stats_for(&bank_loop);
	CHECK(bank_st != NULL, "stats");
	if (bank_st == NULL) {
		return;
	}
	pthread_t th;
	CHECK(pthread_create(&th, NULL, bank_producer, NULL) == 0, "thread");
	// as housekeeping does, without its 10 s between: a request, then its bank once the loop hands it over
	static struct prof_bank out;
	uint64_t sum = 0, banks_taken = 0, last = 0, missed = 0;
	unsigned bad = 0;
	while (atomic_load(&bank_loop.passes) < BANK_PASSES) {
		prof_bank_request(bank_st);
		bool got = false;
		while (!(got = prof_bank_take(bank_st, &out)) && atomic_load(&bank_loop.passes) < BANK_PASSES) {
			slow_drain();
		}
		if (got) {
			bad += !whole(&out) || out.seq <= last;
			missed += out.missed;
			last = out.seq;
			sum += out.passes;
			banks_taken++;
		}
	}
	pthread_join(th, NULL);
	if (prof_bank_take(bank_st, &out)) {
		bad += !whole(&out);
		missed += out.missed;
		sum += out.passes;
		banks_taken++;
	}
	// the last window: the loop's bank, now that its thread is done
	const struct prof_bank *b = &bank_st->bank[bank_st->cur];
	bad += !whole(b);
	sum += b->passes;
	CHECK(sum == BANK_PASSES && bad == 0u && missed == 0u && banks_taken > 1u, "%" PRIu64 " banks: %" PRIu64 " passes "
	      "of %u, %u not whole, %" PRIu64 " handoffs missed", banks_taken, sum, BANK_PASSES, bad, missed);
	slow_drain();
	uint64_t slow = (BANK_PASSES + 96u) / 97u, dropped = atomic_load(&bank_loop.drops);
	CHECK(slow_taken > 0u && slow_taken + dropped == slow && slow_bad == 0u, "the slow passes: %" PRIu64 " taken and %"
	      PRIu64 " dropped of %" PRIu64 ", %" PRIu64 " not as their pass made them", slow_taken, dropped, slow, slow_bad);
	prof_stats_detach(&bank_loop);
}

// the listener's did names and a fast pass (3 us), for passes with late PDUs (the rings shared, late_kept)
static const char *const LATE_DID[PROF_DID] = {"pdus", "other", "late", NULL};
static const char *const LATE_WRITES[PROF_DID] = {"pdus", "other", "late", "writes", NULL};
static const uint32_t FAST[PROF_PHASES] = {200, 300, 0, 0, 0, 100};      // 3 us
// a pass from *t, its phases ph and its lateness late_ns, its counters moving 10 * (i + 1) from 1000 * (i + 1), its
// prefetch made (12 lines, 40 ticks, 777 cycles), at gPTP 123456789 ns + *t; late PDUs by input in `by` (NULL: none),
// `late_pdus` of them the PDUs late (the pass-wide count)
static void late_full(struct loop_prof *p, struct prof_stats *st, uint64_t *t, const uint32_t *ph, int64_t late_ns,
		      const uint32_t *by, uint32_t late_pdus)
{
	p->t0 = *t;
	p->c0_ok = true;
	uint64_t c[PROF_EV];
	for (unsigned i = 0; i < PROF_EV; ++i) {
		p->c0[i] = 1000u * (i + 1u) + *t;
		c[i] = p->c0[i] + 10u * (i + 1u);
	}
	p->gptp_ns = 123456789 + (int64_t)*t;
	p->late_ns = late_ns;
	p->pf = PROF_PF_DONE;
	p->pf_lines = 12;
	p->pf_ticks = 40;
	p->pf_cycles = 777;
	p->pf_cycles_ok = true;
	uint64_t at = *t;
	p->np = 0;
	for (unsigned i = 0; i < 5u; ++i) {
		at += ph[i];
		p->stamp[p->np++] = at;
	}
	prof_did_clear(st);
	prof_did(st, 0, 3u);
	for (unsigned i = 0; by != NULL && i < PROF_IN; ++i) {
		for (uint32_t k = 0; k < by[i]; ++k) {
			prof_key(st, i);
		}
	}
	prof_did(st, 2, late_pdus);
	prof_account_stats(p, st, at + ph[5], c, true);
	*t += 100000u;
}
static void late_pass(struct loop_prof *p, struct prof_stats *st, uint64_t *t, const uint32_t *ph, uint32_t late_pdus)
{
	const uint32_t by[PROF_IN] = {late_pdus};
	late_full(p, st, t, ph, 0, by, late_pdus);
}

// the rings shared: a loop thread and a main thread slower than it, so that a ring fills and the loop writes each
// slot as soon as it is taken: every record taken whole, as its pass made it, numbered one more each in its ring, or
// counted dropped (ThreadSanitizer, test_loop_prof_race: the slot's copy before the tail's release). `kept` 0: slow
// passes only; 1: every other pass a fast one with a late PDU (late_kept), into the second ring; 2: every pass that,
// so that each slot is published by the kept path's own release
#define RING_PASSES (3u * PROF_STATS_RING)
static struct loop_prof ring_loop;
static struct prof_stats *ring_st;
static atomic_bool ring_done;
static atomic_uint ring_kept;
static bool ring_is_kept(unsigned kept, uint64_t i)
{
	return kept == 2u || (kept == 1u && i % 2u == 1u);
}
static void *ring_producer(void *arg)
{
	(void)arg;
	uint64_t t = 1000000u;
	for (unsigned i = 0; i < RING_PASSES; ++i) {
		if (ring_is_kept(atomic_load(&ring_kept), i)) {
			late_pass(&ring_loop, ring_st, &t, FAST, 1);
		} else {
			quick(&ring_loop, ring_st, &t, BANK_SLOW_RING + i % 64u, 0, i % 11u);
		}
	}
	atomic_store(&ring_done, true);
	return NULL;
}

static void slow_ring_threads(unsigned kept)
{
	ring_st = stats_for(&ring_loop);
	CHECK(ring_st != NULL, "stats");
	if (ring_st == NULL) {
		return;
	}
	if (kept != 0u) {
		ring_st->did_names = LATE_DID;
		ring_st->keep_key = 2;
	}
	atomic_store(&ring_kept, kept);
	atomic_store(&ring_done, false);
	pthread_t th;
	CHECK(pthread_create(&th, NULL, ring_producer, NULL) == 0, "thread");
	uint64_t taken[2] = {0, 0}, bad = 0, out_of_order = 0;
	struct prof_did_rec d;
	uint32_t n;
	for (;;) {
		bool done = atomic_load(&ring_done), any = false;
		for (unsigned ring = PROF_RING_SLOW; ring <= PROF_RING_KEPT; ++ring) {
			if (!prof_take_did(ring_st, ring, &d, &n)) {
				continue;
			}
			any = true;
			out_of_order += n != taken[ring];
			taken[ring]++;
			bad += ring == PROF_RING_KEPT
				       ? !ring_is_kept(kept, d.r.pass - 1u) || d.kind != PROF_REC_KEPT ||
						 !(d.r.have & PROF_HAVE_KEPT) || d.r.phase[1] != FAST[1] || d.did[0] != 3u ||
						 d.did[2] != 1u || d.key_in[0] != 1u
				       : ring_is_kept(kept, d.r.pass - 1u) || d.kind != PROF_REC_SLOW ||
						 (d.r.have & PROF_HAVE_KEPT) || d.r.phase[1] != BANK_SLOW_RING + (d.r.pass - 1u) % 64u ||
						 d.did[0] != (d.r.pass - 1u) % 11u || d.key_in[0] != 0u;
			nanosleep(&(struct timespec){.tv_nsec = 2000}, NULL);
		}
		if (!any && done) {
			break;
		}
	}
	pthread_join(th, NULL);
	const struct prof_bank *b = &ring_st->bank[ring_st->cur];
	uint64_t n_kept = kept == 2u ? RING_PASSES : kept == 1u ? RING_PASSES / 2u : 0u, n_slow = RING_PASSES - n_kept;
	uint64_t slow_dropped = atomic_load(&ring_loop.drops), kept_dropped = b->dropped[PROF_REC_KEPT];
	CHECK(taken[PROF_RING_SLOW] + slow_dropped == n_slow && taken[PROF_RING_KEPT] + kept_dropped == n_kept &&
	      b->recs[PROF_REC_SLOW] == taken[PROF_RING_SLOW] && b->dropped[PROF_REC_SLOW] == slow_dropped &&
	      b->recs[PROF_REC_KEPT] == taken[PROF_RING_KEPT] && slow_dropped + kept_dropped > 0u && bad == 0u &&
	      out_of_order == 0u,
	      "the rings shared%s: slow %" PRIu64 " taken, %" PRIu64 " dropped of %" PRIu64 "; kept %" PRIu64 " taken, %"
	      PRIu64 " dropped of %" PRIu64 "; %" PRIu64 " not as their pass made them, %" PRIu64 " out of their order",
	      kept == 2u ? ", every pass kept" : kept == 1u ? ", every other pass kept" : "", taken[PROF_RING_SLOW],
	      slow_dropped, n_slow, taken[PROF_RING_KEPT], kept_dropped, n_kept, bad, out_of_order);
	CHECK(b->key_said[0] == n_kept && b->key_recorded[0] == taken[PROF_RING_KEPT] && b->key_dropped[0] == kept_dropped,
	      "the late PDUs: %" PRIu64 " counted, %" PRIu64 " recorded, %" PRIu64 " dropped", b->key_said[0],
	      b->key_recorded[0], b->key_dropped[0]);
	prof_stats_detach(&ring_loop);
}

// with stats a slow pass goes into the stats' ring with what it did, the record's ring left empty; that ring holds
// PROF_STATS_RING, the drops counted; without stats, as prof_account
static void did_ring(void)
{
	static struct loop_prof p;
	struct prof_stats *st = stats_for(&p);
	CHECK(st != NULL, "stats");
	if (st == NULL) {
		return;
	}
	uint64_t t = 1000000u;
	const uint32_t slow[PROF_PHASES] = {200, 7000, 0, 0, 0, 10000};
	for (uint32_t i = 0; i < 3u; ++i) {
		quick(&p, st, &t, 100, 0, 9);
		pass_st(&p, st, t, 0, slow, i);
		t += 100000u;
	}
	struct prof_rec r;
	CHECK(!prof_take(&p, &r) && atomic_load(&p.head) == atomic_load(&p.tail), "the record's ring left empty");
	struct prof_did_rec d;
	uint32_t n;
	for (uint32_t i = 0; i < 3u; ++i) {
		CHECK(prof_take_did(st, PROF_RING_SLOW, &d, &n) && n == i && d.r.pass == 2u * i + 2u && d.did[0] == i &&
		      d.did[1] == 1u && d.r.phase[1] == 7000u && d.kind == PROF_REC_SLOW,
		      "slow pass %u: number %" PRIu32 ", pass %" PRIu64 ", did %u", i, n, d.r.pass, d.did[0]);
	}
	CHECK(!prof_take_did(st, PROF_RING_SLOW, &d, &n) && !prof_take_did(st, PROF_RING_KEPT, &d, &n), "no more");
	char line[PROF_DID_LINE + 1u];
	size_t len = prof_format(&p, "listener", &d.r, line, PROF_DID_LINE);
	len = prof_did_format(st, &d, line, len, PROF_DID_LINE);
	CHECK(len == strlen(line) && strstr(line, "; did pdus 2, other 1") != NULL && strstr(line, "other 1,") == NULL,
	      "what it did, its names up to the first NULL: %s", line);
	len = prof_rec_format(&p, st, "listener", &d, line, PROF_DID_LINE);
	CHECK(len == strlen(line) && strncmp(line, "listener slow pass 6 at gPTP ", 29) == 0 &&
	      strstr(line, "by input") == NULL, "no keep_key: nothing by input: %s", line);
	for (unsigned i = 0; i < PROF_STATS_RING + 5u; ++i) {
		pass_st(&p, st, t, 0, slow, 1);
		t += 100000u;
	}
	unsigned got = 0;
	while (prof_take_did(st, PROF_RING_SLOW, &d, &n)) {
		got++;
	}
	const struct prof_bank *b = &st->bank[st->cur];
	CHECK(got == PROF_STATS_RING && atomic_load(&p.drops) == 5u && b->dropped[PROF_REC_SLOW] == 5u &&
	      b->recs[PROF_REC_SLOW] == PROF_STATS_RING + 3u && n == PROF_STATS_RING + 2u,
	      "%u held, %" PRIu64 " dropped (the bank: %" PRIu64 " records, %" PRIu64 " dropped), the last number %" PRIu32,
	      got, (uint64_t)atomic_load(&p.drops), b->recs[PROF_REC_SLOW], b->dropped[PROF_REC_SLOW], n);
	// a slow pass that ends its bank: the bank handed over after the pass is in the ring, not before (housekeeping
	// takes the bank, then drains the ring: rtc_poll.c prof_log)
	prof_bank_request(st);
	bank_watch = st;
	bank_early = 0;
	pass_st(&p, st, t, 0, slow, 4);
	t += 100000u;
	bank_watch = NULL;
	struct prof_bank out;
	CHECK(bank_early == 0u && prof_bank_take(st, &out) && prof_take_did(st, PROF_RING_SLOW, &d, &n) && d.did[0] == 4u,
	      "the bank after its slow pass: %u taken during the pass", bank_early);
	prof_stats_detach(&p);
	// no stats: prof_account's
	setup(&p);
	pass_st(&p, NULL, t, 0, slow, 1);
	CHECK(prof_take(&p, &r) && r.phase[1] == 7000u && atomic_load(&p.passes) == 1u, "without stats: the record's ring");
}

// the bank's keep_key by input: counted, recorded and dropped, input 0 to 2
static bool by_is(const struct prof_bank *b, const uint64_t said[3], const uint64_t rec[3], const uint64_t drop[3])
{
	for (unsigned i = 0; i < PROF_IN; ++i) {
		uint64_t s = i < 3u ? said[i] : 0u, r = i < 3u ? rec[i] : 0u, d = i < 3u ? drop[i] : 0u;
		if (b->key_said[i] != s || b->key_recorded[i] != r || b->key_dropped[i] != d) {
			return false;
		}
	}
	return true;
}

// With stats, a pass that counted keep_key (the listener's late PDUs) goes into the second ring whatever its time, its
// line a kept pass, its record as a slow one's, made before the accounting moves the loop's state on; a slow pass with
// it, into the slow ring, once; none by default; each ring's drops apart; work outside a pass, a record of its own
// (prof_key_close); the bank's counts by input, exact. Without stats, only the slow passes, as prof_account.
static void late_kept(void)
{
	static struct loop_prof p;
	struct prof_stats *st = stats_for(&p);
	CHECK(st != NULL, "stats");
	if (st == NULL) {
		return;
	}
	st->did_names = LATE_DID;
	const uint32_t *fast = FAST;
	const uint32_t slow[PROF_PHASES] = {200, 7000, 0, 0, 0, 10000};   // 86 us
	const uint32_t two[PROF_IN] = {2}, one[PROF_IN] = {1}, fan[PROF_IN] = {1, 1, 1};
	uint64_t t = 1000000u;
	struct prof_did_rec d;
	uint32_t n;
	CHECK(st->keep_key == PROF_DID, "attached: no key keeps a pass (%u)", st->keep_key);
	late_pass(&p, st, &t, fast, 1);
	CHECK(!prof_take_did(st, PROF_RING_KEPT, &d, &n) && st->bank[st->cur].key_said[0] == 0u,
	      "no key: a fast pass with a late PDU neither kept nor counted");
	st->keep_key = 2;
	late_pass(&p, st, &t, fast, 0);                                  // pass 2
	late_full(&p, st, &t, fast, 1500, two, 2);                       // 3: kept
	late_pass(&p, st, &t, slow, 1);                                  // 4: slow, with one
	late_pass(&p, st, &t, slow, 0);                                  // 5: slow
	late_full(&p, st, &t, fast, 0, fan, 1);                          // 6: kept, one PDU late for three inputs
	// the kept pass, every field as a slow one's: its number, time and lateness, phases, counts over it and over the
	// spin before it (from pass 2's end), the prefetch in that spin
	uint64_t t3 = 1000000u + 2u * 100000u;
	CHECK(prof_take_did(st, PROF_RING_KEPT, &d, &n) && n == 0u && d.kind == PROF_REC_KEPT && d.r.pass == 3u &&
	      d.r.gptp_ns == 123456789 + (int64_t)t3 && d.r.late_ns == 1500 && d.r.phase[1] == 300u &&
	      d.r.phase[5] == 100u && d.did[2] == 2u && d.key_in[0] == 2u && d.key_in[1] == 0u,
	      "the fast pass with 2 late PDUs kept: number %" PRIu32 ", pass %" PRIu64 ", late %u, gPTP %" PRId64, n,
	      d.r.pass, d.did[2], d.r.gptp_ns);
	CHECK(d.r.have == (PROF_HAVE_WORK | PROF_HAVE_SPIN | PROF_HAVE_PF | PROF_HAVE_KEPT) && d.r.work[0] == 10u &&
	      d.r.work[3] == 40u && d.r.spin[0] == 1000u + t3 - (1000u + t3 - 100000u + 10u) &&
	      d.r.spin_ticks == (uint32_t)(t3 - (t3 - 100000u + 600u)) && d.r.pf == PROF_PF_DONE && d.r.pf_lines == 12u &&
	      d.r.pf_ticks == 40u && d.r.pf_cycles == 777u,
	      "its counts, spin and prefetch, as before the accounting: have %#x, work %" PRIu64 ", spin %" PRIu64 " in %"
	      PRIu32 " ticks, prefetch %u lines %" PRIu64 " cycles", (unsigned)d.r.have, d.r.work[0], d.r.spin[0],
	      d.r.spin_ticks, (unsigned)d.r.pf_lines, d.r.pf_cycles);
	char line[PROF_DID_LINE + 1u];
	size_t len = prof_rec_format(&p, st, "listener", &d, line, PROF_DID_LINE);
	CHECK(len == strlen(line) && strncmp(line, "listener kept pass 3 at gPTP 0.124656789: ", 42) == 0 &&
	      strstr(line, "= late 1.5 +") != NULL &&
	      strstr(line, "; prefetch in it 0.20 us, 12 lines, 777 cycles") != NULL &&
	      strstr(line, "; did pdus 3, other 0, late 2; late by input 2,0,0,0,0,0,0,0") != NULL,
	      "its line, a kept pass: %s", line);
	CHECK(prof_take_did(st, PROF_RING_KEPT, &d, &n) && n == 1u && d.r.pass == 6u && d.did[2] == 1u &&
	      d.key_in[0] == 1u && d.key_in[1] == 1u && d.key_in[2] == 1u && d.key_in[3] == 0u &&
	      !prof_take_did(st, PROF_RING_KEPT, &d, &n), "one PDU late for three inputs: late 1, by input 1,1,1");
	CHECK(prof_take_did(st, PROF_RING_SLOW, &d, &n) && n == 0u && d.r.pass == 4u && d.did[2] == 1u &&
	      d.key_in[0] == 1u && d.kind == PROF_REC_SLOW, "the slow pass with a late PDU, once: pass %" PRIu64, d.r.pass);
	len = prof_rec_format(&p, st, "listener", &d, line, PROF_DID_LINE);
	CHECK(strncmp(line, "listener slow pass 4 at gPTP ", 29) == 0 && strstr(line, "; late by input 1,0,0") != NULL,
	      "its line, a slow pass: %s", line);
	CHECK(prof_take_did(st, PROF_RING_SLOW, &d, &n) && n == 1u && d.r.pass == 5u && d.did[2] == 0u,
	      "the slow pass without");
	CHECK(!prof_take_did(st, PROF_RING_SLOW, &d, &n) && atomic_load(&p.drops) == 0u, "no more, none dropped");
	// at slow_us exactly, kept; 1 ns over, slow (30 us of work, and late)
	const uint32_t at30[PROF_PHASES] = {200, 5000, 0, 0, 0, 800};
	const int64_t lates[] = {29999, 30000, 30001};
	for (unsigned i = 0; i < 3u; ++i) {
		late_full(&p, st, &t, at30, lates[i], one, 1);
	}
	CHECK(prof_take_did(st, PROF_RING_KEPT, &d, &n) && d.r.pass == 7u && prof_take_did(st, PROF_RING_KEPT, &d, &n) &&
	      d.r.pass == 8u && !prof_take_did(st, PROF_RING_KEPT, &d, &n) && prof_take_did(st, PROF_RING_SLOW, &d, &n) &&
	      d.r.pass == 9u && d.key_in[0] == 1u, "59999, 60000 and 60001 ns: kept, kept, slow");
	// work outside a pass: a rebind's backlog, a record of its own whatever it counted, numbered from 1, with the
	// inputs it bound again; an untimed pass only with a late PDU; each after the passes so far. The deliveries by
	// input (to_key "writes", prof_to): its writes, and each input's
	st->did_names = LATE_WRITES;
	st->to_key = 3;
	prof_did_clear(st);
	prof_did(st, 0, 1u);
	prof_to(st, 1);
	prof_key(st, 1);
	prof_did(st, 2, 1u);
	prof_key_close(&p, st, PROF_REC_REBIND, 5000000001, 1u << 2);
	prof_did_clear(st);
	prof_key_close(&p, st, PROF_REC_REBIND, 5000000002, 1u << 0 | 1u << 3);
	prof_did_clear(st);
	prof_key_close(&p, st, PROF_REC_UNTIMED, 5000000003, 1u << 1);
	prof_did_clear(st);
	prof_to(st, 0);
	prof_to(st, 0);
	prof_to(st, 4);
	prof_key(st, 0);
	prof_key(st, 0);
	prof_did(st, 2, 2u);
	prof_key_close(&p, st, PROF_REC_UNTIMED, -3, 1u << 1);
	CHECK(prof_take_did(st, PROF_RING_KEPT, &d, &n) && n == 4u && d.kind == PROF_REC_REBIND && d.r.pass == 9u &&
	      d.r.gptp_ns == 5000000001 && d.key_in[1] == 1u && d.key_in[0] == 0u && d.did[0] == 1u && d.did[3] == 1u &&
	      d.to_in[1] == 1u && d.to_in[0] == 0u && d.event == 1u && d.inputs == 1u << 2,
	      "the rebind's backlog: number %" PRIu32 ", after pass %" PRIu64 ", rebind %" PRIu64 " of %#x", n, d.r.pass,
	      d.event, d.inputs);
	len = prof_rec_format(&p, st, "listener", &d, line, PROF_DID_LINE);
	CHECK(len == strlen(line) && strcmp(line, "listener rebind #1 of inputs 2 after pass 9 at gPTP 5.000000001; did "
	      "pdus 1, other 0, late 1, writes 1; late by input 0,1,0,0,0,0,0,0; writes by input 0,1,0,0,0,0,0,0") == 0,
	      "its line: %s", line);
	CHECK(prof_take_did(st, PROF_RING_KEPT, &d, &n) && n == 5u && d.kind == PROF_REC_REBIND && d.event == 2u &&
	      d.inputs == (1u << 0 | 1u << 3) && d.did[2] == 0u, "a rebind with no late PDU: recorded, number 2");
	len = prof_rec_format(&p, st, "listener", &d, line, PROF_DID_LINE);
	CHECK(strcmp(line, "listener rebind #2 of inputs 0,3 after pass 9 at gPTP 5.000000002; did pdus 0, other 0, "
	      "late 0, writes 0; late by input 0,0,0,0,0,0,0,0; writes by input 0,0,0,0,0,0,0,0") == 0, "its line: %s",
	      line);
	CHECK(prof_take_did(st, PROF_RING_KEPT, &d, &n) && n == 6u && d.kind == PROF_REC_UNTIMED && d.key_in[0] == 2u &&
	      d.event == 0u && d.inputs == 0u && d.to_in[0] == 2u && d.to_in[4] == 1u && d.did[3] == 3u &&
	      !prof_take_did(st, PROF_RING_KEPT, &d, &n), "the untimed pass with 2, its writes by input, no rebind's "
	      "number or inputs; none for the one without");
	len = prof_rec_format(&p, st, "listener", &d, line, PROF_DID_LINE);
	CHECK(strncmp(line, "listener untimed after pass 9 at gPTP 0.000000003; did pdus 0", 61) == 0 &&
	      strstr(line, "; writes by input 2,0,0,0,1,0,0,0") != NULL, "its line: %s", line);
	st->did_names = LATE_DID;
	st->to_key = PROF_DID;
	// counted, and no record closes it: the next pass's start clears it, and that pass is not kept for it
	prof_key(st, 2);
	late_pass(&p, st, &t, fast, 0);
	CHECK(!prof_take_did(st, PROF_RING_KEPT, &d, &n), "an unclosed count: not the next pass's");
	prof_key(st, PROF_IN);
	// the bank: by kind, and by input exact, the unclosed count counted only
	struct prof_bank out;
	prof_bank_request(st);
	late_pass(&p, st, &t, fast, 0);
	const uint64_t said[3] = {2 + 1 + 1 + 3 + 2, 1 + 1, 1 + 1}, rec[3] = {2 + 1 + 1 + 3 + 2, 1 + 1, 1}, none[3] = {0};
	CHECK(prof_take_did(st, PROF_RING_KEPT, &d, &n) == false && prof_bank_take(st, &out) && out.passes == 11u &&
	      out.over[0] == 3u && out.recs[PROF_REC_SLOW] == 3u && out.recs[PROF_REC_KEPT] == 4u &&
	      out.recs[PROF_REC_REBIND] == 2u && out.recs[PROF_REC_UNTIMED] == 1u && out.dropped[PROF_REC_KEPT] == 0u &&
	      by_is(&out, said, rec, none),
	      "the bank: %" PRIu64 " passes, %" PRIu64 " over; records %" PRIu64 " slow, %" PRIu64 " kept, %" PRIu64
	      " rebind, %" PRIu64 " untimed; late by input %" PRIu64 ",%" PRIu64 ",%" PRIu64 " counted, %" PRIu64 ",%"
	      PRIu64 ",%" PRIu64 " recorded", out.passes, out.over[0], out.recs[PROF_REC_SLOW], out.recs[PROF_REC_KEPT],
	      out.recs[PROF_REC_REBIND], out.recs[PROF_REC_UNTIMED], out.key_said[0], out.key_said[1], out.key_said[2],
	      out.key_recorded[0], out.key_recorded[1], out.key_recorded[2]);
	static char bl[PROF_STATS_LINE];
	prof_bank_line(&p, st, "listener", &out, bl, sizeof bl);
	CHECK(strstr(bl, "; records slow 3, kept 4, rebind 2, untimed 1; dropped slow 0, kept 0, rebind 0, untimed 0; late "
		     "by input counted 9,2,2,0,0,0,0,0, recorded 9,2,1,0,0,0,0,0, dropped 0,0,0,0,0,0,0,0") != NULL &&
	      strlen(bl) == strcspn(bl, "\n"), "the bank's line: %s",
	      strstr(bl, "; records") ? strstr(bl, "; records") : bl);
	// a late storm: the second ring full, its drops its own; a slow pass after it still recorded
	for (unsigned i = 0; i < PROF_KEPT_RING + 3u; ++i) {
		late_pass(&p, st, &t, fast, 1);
	}
	late_pass(&p, st, &t, slow, 1);
	prof_did_clear(st);
	prof_key(st, 1);
	prof_key_close(&p, st, PROF_REC_REBIND, 0, 1u);
	unsigned got = 0;
	while (prof_take_did(st, PROF_RING_KEPT, &d, &n)) {
		got++;
	}
	const struct prof_bank *b = &st->bank[st->cur];
	const uint64_t s2[3] = {PROF_KEPT_RING + 3u + 1u, 1}, r2[3] = {PROF_KEPT_RING + 1u}, d2[3] = {3, 1};
	CHECK(got == PROF_KEPT_RING && b->dropped[PROF_REC_KEPT] == 3u && b->dropped[PROF_REC_REBIND] == 1u &&
	      atomic_load(&p.drops) == 0u && prof_take_did(st, PROF_RING_SLOW, &d, &n) && d.key_in[0] == 1u &&
	      b->recs[PROF_REC_SLOW] == 1u && by_is(b, s2, r2, d2),
	      "a storm: %u kept held, %" PRIu64 " kept and %" PRIu64 " rebind dropped, %" PRIu64 " slow; the slow pass "
	      "after it recorded", got, b->dropped[PROF_REC_KEPT], b->dropped[PROF_REC_REBIND],
	      (uint64_t)atomic_load(&p.drops));
	// the rebind dropped keeps its number: the next is number 4, so the one dropped shows
	prof_did_clear(st);
	prof_key_close(&p, st, PROF_REC_REBIND, 0, 1u);
	CHECK(prof_take_did(st, PROF_RING_KEPT, &d, &n) && d.kind == PROF_REC_REBIND && d.event == 4u,
	      "the rebind after the one dropped: number %" PRIu64, d.event);
	prof_stats_detach(&p);
	// no stats: prof_account's, the slow passes only
	setup(&p);
	late_pass(&p, NULL, &t, fast, 1);
	struct prof_rec r;
	CHECK(!prof_take(&p, &r) && atomic_load(&p.passes) == 1u, "without stats: a fast pass not recorded");
}

// a line longer than PROF_LINE, written whole
static void file_text(void)
{
	char path[] = "/tmp/test_loop_prof_text.XXXXXX";
	const char *tmp = getenv("TMPDIR");
	char where[256];
	snprintf(where, sizeof where, "%s/test_loop_prof_text.XXXXXX", tmp != NULL ? tmp : "/tmp");
	int fd = mkstemp(tmp != NULL ? where : path);
	CHECK(fd >= 0, "mkstemp");
	if (fd < 0) {
		return;
	}
	close(fd);
	struct prof_file f = {.path = tmp != NULL ? where : path, .max = 1u << 20, .fd = -1};
	static char big[60001];
	memset(big, 'x', 60000);
	CHECK(prof_file_text(&f, big, 60000), "written");
	prof_file_close(&f);
	struct stat sb;
	CHECK(stat(f.path, &sb) == 0 && sb.st_size == 60001, "60000 bytes and the newline: %lld", (long long)sb.st_size);
	unlink(f.path);
}

// a playout's copy: the calls, their bins, the line
static void copies(void)
{
	static int po, jack, third;
	struct prof_copy *c = prof_copy_attach(&po);
	CHECK(c != NULL && prof_copy_attach(&jack) != NULL && prof_copy_attach(&third) == NULL && prof_copy_of(&po) == c,
	      "two playouts' counts, not a third's");
	if (c == NULL) {
		return;
	}
	c->ns_q32 = 1ull << 32;         // 1 ns a tick
	for (unsigned i = 0; i < 98u; ++i) {
		prof_copy_note(c, 1000, 64);
	}
	prof_copy_note(c, 5000, 64);
	prof_copy_note(c, 100000, 64);
	char line[PROF_SAY];
	size_t n = prof_copy_say(c, "playout", line, sizeof line);
	const char *want_line = "playout copy 10 s: 100 calls, 6400 frames, 31 ns a frame; a call's copy p50 1250 ns, p99 5250, "
				"p99.9 63750+, max since start 100000";
	CHECK(n == strlen(line) && strcmp(line, want_line) == 0, "%s", line);
	// the next line: what moved since
	prof_copy_note(c, 5100, 10);
	prof_copy_say(c, "jack", line, sizeof line);
	CHECK(strcmp(line, "jack copy 10 s: 1 calls, 10 frames, 510 ns a frame; a call's copy p50 5250 ns, p99 5250, "
		      "p99.9 5250, max since start 100000") == 0, "%s", line);
	prof_copy_say(c, "jack", line, sizeof line);
	CHECK(strstr(line, "0 calls, 0 frames, 0 ns a frame; a call's copy p50 - ns, p99 -, p99.9 -") != NULL, "%s", line);
	CHECK(prof_copy_say(c, "jack", line, 0) == 0u, "no room: nothing");
	CHECK(prof_copy_attach(&po) == c && atomic_load(&c->calls) == 0u, "attached again: the same, zeroed");
	prof_copy_detach(&po);
	prof_copy_detach(&jack);
	CHECK(prof_copy_of(&po) == NULL && prof_copy_attach(&third) != NULL, "detached: none, room for another");
	prof_copy_detach(&third);
}

int main(void)
{
	pmc();
	account();
	ring_full();
	ring_threads();
	longest();
	prefetch();
	wrap();
	calls();
	describe();
	file();
	stats();
	banks();
	edges();
	bank_threads();
	slow_ring_threads(0);
	slow_ring_threads(1);
	slow_ring_threads(2);
	did_ring();
	late_kept();
	file_text();
	copies();
	open_here();
	if (failures != 0) {
		printf("test_loop_prof: %d FAILED\n", failures);
		return 1;
	}
	printf("test_loop_prof: OK\n");
	return 0;
}
