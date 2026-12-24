// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_prof_log.c - milan-mediad -Z's 10 s lines of each loop's record (rtc_poll.c prof_log, loop_prof.h), as the
// main thread says them: the counts' moves since the line before, not their totals; with the loop's stats
// (AVB_LOOP_STATS=1, prof_stats) and the prefetch on, a second line with the lines its prefetches left out since the
// line before; without either, none. Each loop's from its own reading. With the stats, in PROF_FILE: each bank the
// loop handed over since the line before, whole, then the next requested; the slow passes from the stats' ring with
// what each did; at stop the window since the last request, once the loop has handed it over, or that it did not.
// With "run PATH": a whole run of the listener's to PATH, for the gate's reader (validation/pb2-tsn/margin-gate.py).
// With "norun": no random bits for the run's id (the link's --wrap=getrandom), so no id, said.

#define _GNU_SOURCE
#include <inttypes.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>

#include "../src/rtc_poll.c"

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

static char said[4][PROF_SAY + 32];
static unsigned n_said;

static void log_line(int level, const char *fmt, ...)
{
	(void)level;
	va_list ap;
	va_start(ap, fmt);
	if (n_said < 4u) {
		vsnprintf(said[n_said], sizeof said[0], fmt, ap);
	}
	n_said++;
	va_end(ap);
}

// the loop's counts moved to these totals, then its 10 s lines said
static void tick(unsigned i, uint64_t passes, uint64_t done, uint64_t cut)
{
	struct loop_prof *p = &S.cfg.loops[i]->prof;
	atomic_store(&p->passes, passes);
	atomic_store(&p->pf_done, done);
	struct prof_stats *st = prof_stats_of(p);
	if (st != NULL) {
		atomic_store(&st->pf_cut, cut);
	}
	n_said = 0;
	prof_log(i, false);
}

static void loop_ready(struct loop *l, const char *name)
{
	l->name = name;
	l->prof.slow_us = 60;
	l->prof.pf_on = true;
	l->prof.hz = 1000000000u;
	l->prof.ns_q32 = 1ull << 32;
	l->prof.over_ns[0] = 60000;
	l->prof.over_ns[1] = 100000;
	l->prof.over_ns[2] = 150000;
	atomic_store(&l->prof.ready, true);
}

// one pass of the loop with stats, `ns` long, which did `pdus`, `late` of them late for input `in` (keep_key 1)
static void pass_late(struct loop *l, struct prof_stats *st, uint64_t *t, uint32_t ns, uint32_t pdus, uint32_t late,
		      unsigned in)
{
	struct loop_prof *p = &l->prof;
	p->t0 = *t;
	p->late_ns = 0;
	p->np = 0;
	for (unsigned i = 0; i < 5u; ++i) {
		p->stamp[p->np++] = *t + (i + 1u) * 100u;
	}
	prof_did_clear(st);
	prof_did(st, 0, pdus);
	prof_did(st, 1, late);
	for (uint32_t k = 0; k < late; ++k) {
		prof_key(st, in);
	}
	prof_account_stats(p, st, *t + ns, NULL, false);
	*t += 1000000u;
}
static void pass(struct loop *l, struct prof_stats *st, uint64_t *t, uint32_t ns, uint32_t pdus)
{
	pass_late(l, st, t, ns, pdus, 0, 0);
}

// a record's line in f that starts with `head`, signed: the run's id, its ring and number, the CRC-32 of the line up
// to there; NULL if it is not there or not so signed
static const char *signed_rec(const char *f, const char *head, const char *ring, uint32_t n, char *buf, size_t len)
{
	const char *l = strstr(f, head);
	const char *nl = l != NULL ? strchr(l, '\n') : NULL;
	if (nl == NULL || (size_t)(nl - l) >= len) {
		return NULL;
	}
	memcpy(buf, l, (size_t)(nl - l));
	buf[nl - l] = '\0';
	char want[160];
	snprintf(want, sizeof want, "; run %s; %s rec %" PRIu32 "; crc32 ", run_id(), ring, n);
	const char *at = strstr(buf, want), *crc = strstr(buf, "; crc32 ");
	if (at == NULL || crc == NULL || strlen(crc) != 16u ||
	    strtoul(crc + 8, NULL, 16) != crc32((const uint8_t *)buf, (size_t)(crc - buf))) {
		return NULL;
	}
	return buf;
}

// the file's lines, joined
static char file_text[1u << 16];
static const char *file_now(void)
{
	FILE *f = fopen(S.slow.path, "r");
	size_t n = f != NULL ? fread(file_text, 1, sizeof file_text - 1u, f) : 0u;
	file_text[n] = '\0';
	if (f != NULL) {
		fclose(f);
	}
	return file_text;
}

// at stop: the loop's next pass once the request is made
static struct loop *stop_loop;
static struct prof_stats *stop_st;
static uint64_t stop_was;
static uint32_t stop_ns = 2000;         // that pass's time
static void *stop_pass(void *arg)
{
	uint64_t *t = arg;
	while (atomic_load(&stop_st->req) == stop_was) {
	}
	pass(stop_loop, stop_st, t, stop_ns, 1);
	return NULL;
}

// the loop's passes around housekeeping's request (the link's --wrap=prof_bank_request): `around` before and after
uint64_t __real_prof_bank_request(struct prof_stats *st);
static void (*around)(bool after);
uint64_t __wrap_prof_bank_request(struct prof_stats *st)
{
	if (around != NULL) {
		around(false);
	}
	uint64_t rq = __real_prof_bank_request(st);
	if (around != NULL) {
		around(true);
	}
	return rq;
}

// a line to the file that starts with `refused`, refused as a full card would refuse it
static const char *refused;
static bool refuse(struct prof_file *f, const char *line)
{
	if (refused != NULL && strncmp(line, refused, strlen(refused)) == 0) {
		f->err = ENOSPC;
		return true;
	}
	return false;
}
bool __real_prof_file_text(struct prof_file *f, char *buf, size_t n);
bool __wrap_prof_file_text(struct prof_file *f, char *buf, size_t n)
{
	return !refuse(f, buf) && __real_prof_file_text(f, buf, n);
}
bool __real_prof_file_line(struct prof_file *f, const char *line);
bool __wrap_prof_file_line(struct prof_file *f, const char *line)
{
	return !refuse(f, line) && __real_prof_file_line(f, line);
}

// the run id's random bits (the link's --wrap=getrandom), none with "norun"
static bool no_random;
ssize_t __real_getrandom(void *buf, size_t len, unsigned flags);
ssize_t __wrap_getrandom(void *buf, size_t len, unsigned flags)
{
	if (no_random) {
		errno = ENOSYS;
		return -1;
	}
	return __real_getrandom(buf, len, flags);
}

static uint64_t around_t;
static pthread_t spare_th;
static bool spare_started;

// the loop's next pass once its spare is back (housekeeping took the bank out)
static void *spare_pass(void *arg)
{
	(void)arg;
	while (!atomic_load(&stop_st->spare_back)) {
	}
	pass(stop_loop, stop_st, &around_t, 1000, 1);
	return NULL;
}

// at stop, as a reviewer ordered it: the loop serves the periodic request between housekeeping's take and its
// request, so that bank is out when the loop sees the request at stop, after a pass of 111 us; then its next pass
// once the spare is back
static void stop_around(bool after)
{
	if (!after) {
		pass(stop_loop, stop_st, &around_t, 1000, 1);
		return;
	}
	pass(stop_loop, stop_st, &around_t, 111000, 1);
	spare_started = pthread_create(&spare_th, NULL, spare_pass, NULL) == 0;
}

// every 10 s: the loop serves the request at once, between housekeeping's take and its next tick
static void serve_after(bool after)
{
	if (after) {
		pass(stop_loop, stop_st, &around_t, 1000, 1);
	}
}

static bool said_has(const char *s)
{
	for (unsigned k = 0; k < n_said && k < 4u; ++k) {
		if (strstr(said[k], s) != NULL) {
			return true;
		}
	}
	return false;
}

// the bank's line for request `seq` in the file, from its number to its newline
static const char *bank_of(const char *f, uint64_t seq, char *buf, size_t len)
{
	char key[64];
	snprintf(key, sizeof key, "listener 10 s #%" PRIu64 ": ", seq);
	const char *l = strstr(f, key);
	const char *nl = l != NULL ? strchr(l, '\n') : NULL;
	size_t n = nl != NULL && (size_t)(nl - l) < len ? (size_t)(nl - l) : 0u;
	memcpy(buf, l != NULL ? l : "", n);
	buf[n] = '\0';
	return buf;
}

// The handoff's boundary as housekeeping keeps it (#179 R3): at stop the bank that its request closes, not an older
// one; a bank that the loop hands over between the take and the request, whole; a bank that cannot be written, said
static void handoffs(struct loop *listener, const char *path)
{
	struct prof_stats *st = prof_stats_of(&listener->prof);
	CHECK(st != NULL, "stats");
	if (st == NULL) {
		return;
	}
	char b[2048];
	stop_loop = listener;
	stop_st = st;
	around_t = 100000000u;
	uint64_t passes = 10000;

	// every 10 s, the loop serving the request between the take and the next tick: no handoff missed
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &around_t, 1000, 1);   // the last request served: its bank out
	around = serve_after;
	uint64_t k = atomic_load(&st->req) + 1u;
	tick(1, passes++, 0, 0);
	around = NULL;
	tick(1, passes++, 0, 0);
	const char *f = file_now();
	CHECK(strstr(bank_of(f, k, b, sizeof b), " 1 passes, 1 binned; ") != NULL &&
	      strstr(b, "; handoffs missed 0; requests 1; ") != NULL, "request %" PRIu64 "'s bank, served at once: %s", k, f);

	// at stop: the older bank, then the one the stop's request closes, marked as the loop missed it
	unlink(path);
	prof_file_close(&S.slow);
	k = atomic_load(&st->req);
	around = stop_around;
	spare_started = false;
	n_said = 0;
	prof_log(1, true);
	around = NULL;
	if (spare_started) {
		pthread_join(spare_th, NULL);
	}
	f = file_now();
	CHECK(strstr(bank_of(f, k, b, sizeof b), " 1 passes, 1 binned; ") != NULL, "request %" PRIu64 "'s bank: %s", k, f);
	CHECK(strstr(bank_of(f, k + 1u, b, sizeof b), " 2 passes, 2 binned; over 60 us 1, 100 us 1, 150 us 0; handoffs "
		     "missed 1 (the window is invalid); ") != NULL && strstr(f, "not handed over") == NULL,
	      "the stop's, request %" PRIu64 ", with the 111 us pass, invalid: %s", k + 1u, f);
	snprintf(b, sizeof b, "listener 10 s end: #%" PRIu64 " to pass %" PRIu64 "\n", k + 1u,
		 atomic_load(&listener->prof.passes));
	CHECK(strstr(f, b) != NULL && strstr(f, b) > strstr(f, "missed 1 (the window is invalid)"),
	      "then the run's end, after its last bank: %s", f);

	// a bank that cannot be written: said, with its number, and the next written
	unlink(path);
	prof_file_close(&S.slow);
	tick(1, passes++, 0, 0);
	pass(listener, st, &around_t, 1000, 1);
	S.slow.path = "/nonexistent/test_prof_log";
	k = atomic_load(&st->req);
	tick(1, passes++, 0, 0);
	snprintf(b, sizeof b, "listener 10 s #%" PRIu64 ": not written to /nonexistent/test_prof_log (No such file or "
		 "directory): that window is lost", k);
	CHECK(said_has(b), "the lost bank said: %s | %s | %s", said[0], said[1], said[2]);
	prof_file_close(&S.slow);
	S.slow.path = path;
	pass(listener, st, &around_t, 1000, 1);
	tick(1, passes++, 0, 0);
	CHECK(strstr(bank_of(file_now(), k + 1u, b, sizeof b), " 1 passes, ") != NULL, "the next written: %s", file_text);
	// the last, at stop, refused by the file: said, and no end line after it
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &around_t, 1000, 1);
	k = atomic_load(&st->req);
	snprintf(b, sizeof b, "listener 10 s #%" PRIu64 ": ", k + 1u);
	refused = b;
	n_said = 0;
	stop_loop = listener;
	stop_st = st;
	stop_was = k;
	pthread_t th;
	CHECK(pthread_create(&th, NULL, stop_pass, &around_t) == 0, "thread");
	prof_log(1, true);
	pthread_join(th, NULL);
	refused = NULL;
	f = file_now();
	char want[512];
	snprintf(want, sizeof want, "listener 10 s #%" PRIu64 ": not written to %s (No space left on device): that window is "
		 "lost", k + 1u, path);
	CHECK(said_has(want) && strstr(bank_of(f, k, b, sizeof b), " 1 passes, ") != NULL && strstr(f, " 10 s end") == NULL &&
	      strstr(f, "not handed over") == NULL,
	      "the last bank refused at stop: said, the one before it written, and no end line: %s | %s", said[0], f);
	// its end line refused: said
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &around_t, 1000, 1);
	refused = "listener 10 s end: ";
	n_said = 0;
	stop_was = atomic_load(&st->req);
	CHECK(pthread_create(&th, NULL, stop_pass, &around_t) == 0, "thread");
	prof_log(1, true);
	pthread_join(th, NULL);
	refused = NULL;
	snprintf(want, sizeof want, ": not written to %s (No space left on device): the run reads as cut short", path);
	CHECK(said_has("listener 10 s end: #") && said_has(want) && strstr(file_now(), " 10 s end") == NULL,
	      "the end line refused: said: %s | %s", said[0], said[1]);
	tick(1, passes++, 0, 0);
	// the last, at stop: said too, and the stop's window that did not come
	pass(listener, st, &around_t, 1000, 1);
	prof_file_close(&S.slow);
	S.slow.path = "/nonexistent/test_prof_log";
	k = atomic_load(&st->req);
	n_said = 0;
	prof_log(1, true);
	snprintf(b, sizeof b, "listener 10 s #%" PRIu64 ": not written to /nonexistent/test_prof_log", k);
	CHECK(said_has(b), "the last bank lost at stop, said: %s | %s | %s", said[0], said[1], said[2]);
	snprintf(b, sizeof b, "listener 10 s #%" PRIu64 ": the window at stop not handed over (no pass in 20 ms): it is lost",
		 k + 1u);
	CHECK(said_has(b), "the stop's window, said: %s | %s | %s", said[0], said[1], said[2]);
	CHECK(!said_has(" 10 s end"), "no end line tried");
	prof_file_close(&S.slow);
	S.slow.path = path;
	unlink(path);

	// the slow ring full at stop: the stop's pass, slow, drops its record before it hands the bank over, and the
	// summary counts that drop
	for (unsigned i = 0; i < PROF_STATS_RING; ++i) {
		pass(listener, st, &around_t, 80000, 1);
	}
	stop_was = atomic_load(&st->req);
	stop_ns = 80000;
	n_said = 0;
	pthread_t th2;
	CHECK(pthread_create(&th2, NULL, stop_pass, &around_t) == 0, "thread");
	prof_log(1, true);
	pthread_join(th2, NULL);
	stop_ns = 2000;
	snprintf(b, sizeof b, "; file +%u lost 1", PROF_STATS_RING);
	CHECK(said_has(b), "the stop's dropped record counted: %s | %s", said[0], said[1]);
	prof_file_close(&S.slow);
	unlink(path);
}

static void file_lines(struct loop *listener)
{
	static const char *const did[PROF_DID] = {"pdus", NULL};
	static const char *const names[PROF_PHASES] = {"pmu", "poll", "recv", "ring", "crf", "drain"};
	char path[256];
	const char *tmp = getenv("TMPDIR");
	snprintf(path, sizeof path, "%s/test_prof_log.%d", tmp != NULL ? tmp : "/tmp", (int)getpid());
	unlink(path);
	S.slow.path = path;
	S.slow.max = 1u << 20;
	listener->prof.names = names;
	struct prof_stats *st = prof_stats_attach(&listener->prof);
	CHECK(st != NULL, "stats");
	if (st == NULL) {
		return;
	}
	st->ring_phase = 3;
	st->did_names = did;
	st->pdu_key = 0;
	uint64_t t = 1000000u, passes = 9000;
	// a pass, the line that requests the first bank, the pass that hands it over with a slow one after it
	pass(listener, st, &t, 1000, 2);
	tick(1, passes++, 0, 0);
	CHECK(strstr(file_now(), "10 s #") == NULL && atomic_load(&st->req) == 1u, "no bank yet, one requested: %s",
	      file_text);
	pass(listener, st, &t, 1500, 1);
	pass(listener, st, &t, 80000, 4);
	tick(1, passes++, 0, 0);
	const char *f = file_now();
	CHECK(strstr(f, "listener 10 s #1: 2 passes, 2 binned; over 60 us 0, 100 us 0, 150 us 0; handoffs missed 0; ") != NULL &&
	      strstr(f, "ring by pdus, ticks at 1000000000 Hz: 1 n 1 sum 100 sq 10000 2 n 1 sum 100 sq 10000; "
		     "records slow 0, kept 0, rebind 0, untimed 0; dropped slow 0, kept 0, rebind 0, untimed 0; run ") != NULL,
	      "the first bank, whole: %s", f);
	// signed: the run's id, its 4 bins (2 by total, 2 by ring, none over 30 us), the CRC-32 of the line up to there
	char b1[1024], want[128];
	const char *crc_at = strstr(bank_of(f, 1, b1, sizeof b1), "; crc32 ");
	snprintf(want, sizeof want, "; run %s; bins 4; crc32 ", run_id());
	CHECK(strlen(run_id()) == 53u && run_id()[36] == '/' && crc_at != NULL && strstr(b1, want) != NULL &&
	      strtoul(crc_at + 8, NULL, 16) == crc32((const uint8_t *)b1, (size_t)(crc_at - b1)) && strlen(crc_at) == 16u,
	      "the first bank signed, %s: %s", want, b1);
	char rb[PROF_DID_LINE + 128u];
	CHECK(signed_rec(f, "listener slow pass 9002 at gPTP 0.000000000: 80.0 us", "slow", 0, rb, sizeof rb) != NULL &&
	      strstr(rb, "; did pdus 4; run ") != NULL, "the slow pass, with what it did, signed, number 0: %s", f);
	CHECK(atomic_load(&st->req) == 2u, "the next requested");
	// at stop, no pass since request 2: none handed over, said
	unlink(path);
	prof_file_close(&S.slow);
	prof_log(1, true);
	CHECK(strstr(file_now(), " passes, ") == NULL &&
	      strstr(file_text, "listener 10 s #3: the window at stop not handed over (no pass in 20 ms): it is lost\n") != NULL &&
	      strstr(file_text, " 10 s end") == NULL,
	      "at stop, no pass: no end line: %s", file_text);
	// at stop, a pass after the request: its window too
	unlink(path);
	prof_file_close(&S.slow);
	stop_loop = listener;
	stop_st = st;
	stop_was = atomic_load(&st->req);
	pthread_t th;
	CHECK(pthread_create(&th, NULL, stop_pass, &t) == 0, "thread");
	prof_log(1, true);
	pthread_join(th, NULL);
	char end[128];
	snprintf(end, sizeof end, "listener 10 s end: #4 to pass %" PRIu64 "\n", atomic_load(&listener->prof.passes));
	CHECK(strstr(file_now(), "listener 10 s #4: 2 passes, 2 binned; over 60 us 1,") != NULL &&
	      strstr(file_text, "not handed over") == NULL && strstr(file_text, end) > strstr(file_text, "10 s #4: "),
	      "at stop, the window since the last handover, the slow pass and the one after request 4, then the end: %s",
	      file_text);
	// at stop, the stop's pass slow: its record before the end line, the next number in its ring
	unlink(path);
	prof_file_close(&S.slow);
	stop_was = atomic_load(&st->req);
	stop_ns = 80000;
	CHECK(pthread_create(&th, NULL, stop_pass, &t) == 0, "thread");
	prof_log(1, true);
	pthread_join(th, NULL);
	stop_ns = 2000;
	uint64_t last = atomic_load(&listener->prof.passes);
	char head[128];
	snprintf(head, sizeof head, "listener slow pass %" PRIu64 " at gPTP ", last);
	snprintf(end, sizeof end, "listener 10 s end: #5 to pass %" PRIu64 "\n", last);
	f = file_now();
	CHECK(signed_rec(f, head, "slow", 1, rb, sizeof rb) != NULL && strstr(f, end) != NULL &&
	      strstr(f, end) > strstr(f, head), "at stop, the stop's slow pass, number 1, then the end: %s", f);
	// a record refused at stop: said, and no end line
	unlink(path);
	prof_file_close(&S.slow);
	stop_was = atomic_load(&st->req);
	stop_ns = 80000;
	refused = "listener slow pass ";
	n_said = 0;
	CHECK(pthread_create(&th, NULL, stop_pass, &t) == 0, "thread");
	prof_log(1, true);
	pthread_join(th, NULL);
	refused = NULL;
	stop_ns = 2000;
	CHECK(strstr(file_now(), " 10 s end") == NULL && strstr(file_text, "listener 10 s #6: ") != NULL &&
	      said_has(": a record before it was not (No space left on device): the run reads as cut short"),
	      "a record refused at stop: no end line, said: %s | %s | %s", said[0], said[1], file_text);
	// a bank whose line is longer than a slow pass's PROF_LINE: written whole
	unlink(path);
	prof_file_close(&S.slow);
	for (unsigned k = 0; k < 100u; ++k) {
		pass(listener, st, &t, 1000u + k * 250u, 1);
	}
	tick(1, passes++, 0, 0);
	pass(listener, st, &t, 1000, 1);
	tick(1, passes++, 0, 0);
	f = file_now();
	const char *l5 = strstr(f, "listener 10 s #7: 101 passes");
	const char *nl = l5 != NULL ? strchr(l5, '\n') : NULL;
	CHECK(l5 != NULL && nl != NULL && nl - l5 > (long)PROF_LINE && strstr(l5, " 25.75:1; ring us") != NULL,
	      "a line of %ld bytes, whole: %s", l5 != NULL && nl != NULL ? (long)(nl - l5) : -1L, f);
	handoffs(listener, path);
	prof_file_close(&S.slow);
	unlink(path);
}

// a whole run of the listener's with its stats, as milan-mediad -Z writes it, to `path`: its settings line, banks of
// passes of 20 to 74 us in total with 0 to 4 PDUs, every 17th with a PDU late for input 0, 1 or 2, a rebind's backlog
// and an untimed pass with one in each bank, then at stop the window since the last request, the records, and its
// end line
static void whole_run(struct loop *listener, const char *path)
{
	static const char *const did[PROF_DID] = {"pdus", "late", NULL};
	static const char *const names[PROF_PHASES] = {"pmu", "poll", "recv", "ring", "crf", "drain"};
	unlink(path);
	S.slow.path = path;
	S.slow.max = 1u << 20;
	listener->prof.names = names;
	struct prof_stats *st = prof_stats_of(&listener->prof);
	st->ring_phase = 3;
	st->did_names = did;
	st->pdu_key = 0;
	st->keep_key = 1;
	settings_write(listener);
	char run[128];
	snprintf(run, sizeof run, "diagnostics off (AVB_DIAGNOSTICS not 1); run %s\n", run_id());
	CHECK(strstr(file_now(), run) != NULL, "the settings line whole, with the run's id: %s", file_text);
	uint64_t t = 1000000u;
	for (unsigned k = 0; k < 4u; ++k) {
		n_said = 0;
		prof_log(1, false);
		for (unsigned i = 0; i < 100u; ++i) {
			uint32_t late = i % 17u == 3u ? 1u : 0u;
			pass_late(listener, st, &t, 20000u + i % 7u * 9000u, i % 5u + late, late, i % 3u);
			if (i == 50u) {
				prof_did_clear(st);
				prof_did(st, 0, 1u);
				prof_did(st, 1, 1u);
				prof_key(st, 1);
				prof_key_close(&listener->prof, st, PROF_REC_REBIND, (int64_t)t);
				prof_did_clear(st);
				prof_did(st, 1, 1u);
				prof_key(st, 2);
				prof_key_close(&listener->prof, st, PROF_REC_UNTIMED, (int64_t)t + 1);
			}
		}
	}
	stop_loop = listener;
	stop_st = st;
	stop_was = atomic_load(&st->req);
	pthread_t th;
	CHECK(pthread_create(&th, NULL, stop_pass, &t) == 0, "thread");
	prof_log(1, true);
	pthread_join(th, NULL);
	prof_file_close(&S.slow);
	char end[128];
	snprintf(end, sizeof end, "listener 10 s end: #5 to pass %" PRIu64 "\n", atomic_load(&listener->prof.passes));
	const char *f = file_now(), *last = strstr(f, "listener 10 s #5: 100 passes");
	CHECK(atomic_load(&listener->prof.passes) == 401u && last != NULL && strstr(last, end) != NULL &&
	      strlen(f) < sizeof file_text - 1u && strstr(f, "listener kept pass ") != NULL &&
	      strstr(f, "listener rebind after pass ") != NULL && strstr(f, "listener untimed after pass ") != NULL,
	      "the run's end line after its last bank and its records, %s: %s", end, f);
}

int main(int argc, char **argv)
{
	static struct loop talker, listener;
	loop_ready(&talker, "talker");
	loop_ready(&listener, "listener");
	S.cfg.loops[0] = &talker;
	S.cfg.loops[1] = &listener;
	S.cfg.log = log_line;
	(void)prof_stats_attach(&talker.prof);
	(void)prof_stats_attach(&listener.prof);
	if (argc == 2 && strcmp(argv[1], "norun") == 0) {
		no_random = true;
		n_said = 0;
		CHECK(run_id()[0] == '\0' && said_has("no run id (boot id or random bits not read)"), "no random bits: no run id, "
		      "said: %s", said[0]);
		printf("test_prof_log norun: %s\n", failures == 0 ? "OK" : "FAILED");
		return failures != 0;
	}
	if (argc == 3 && strcmp(argv[1], "run") == 0) {
		whole_run(&listener, argv[2]);
		printf("test_prof_log run: %s\n", failures == 0 ? "OK" : "FAILED");
		return failures != 0;
	}

	// the first 10 s: 5 lines left out in 2 prefetches
	tick(1, 8000, 7000, (UINT64_C(5) << 32) + 2u);
	CHECK(n_said == 2u && strstr(said[0], "rtc-poll: listener prof: 8000 passes") != NULL &&
	      strstr(said[0], "; prefetch 7000 skip 0") != NULL, "%u lines, the first: %s", n_said, said[0]);
	CHECK(n_said == 2u && strcmp(said[1], "rtc-poll: listener prof: prefetch cut 5 lines in 2 prefetches") == 0,
	      "the second: %s", said[1]);
	// the next: what moved since, 3 lines in 1 more
	tick(1, 8100, 7080, (UINT64_C(8) << 32) + 3u);
	CHECK(n_said == 2u && strstr(said[0], "listener prof: 100 passes") != NULL &&
	      strstr(said[0], "; prefetch 80 skip 0") != NULL, "%u lines, the first: %s", n_said, said[0]);
	CHECK(n_said == 2u && strcmp(said[1], "rtc-poll: listener prof: prefetch cut 3 lines in 1 prefetches") == 0,
	      "the second: %s", said[1]);
	// none since: said as none
	tick(1, 8200, 7160, (UINT64_C(8) << 32) + 3u);
	CHECK(n_said == 2u && strcmp(said[1], "rtc-poll: listener prof: prefetch cut 0 lines in 0 prefetches") == 0,
	      "%u lines, the second: %s", n_said, said[1]);
	// the talker's from its own reading
	tick(0, 8000, 8000, (UINT64_C(4) << 32) + 4u);
	CHECK(n_said == 2u && strcmp(said[1], "rtc-poll: talker prof: prefetch cut 4 lines in 4 prefetches") == 0,
	      "%u lines, the talker's second: %s", n_said, said[1]);
	// the prefetch off: no second line
	listener.prof.pf_on = false;
	tick(1, 8300, 7160, (UINT64_C(9) << 32) + 4u);
	CHECK(n_said == 1u && strstr(said[0], "listener prof: 100 passes") != NULL, "prefetch off: %u lines, %s", n_said,
	      said[0]);
	file_lines(&listener);
	// no stats: no second line
	listener.prof.pf_on = true;
	prof_stats_detach(&listener.prof);
	tick(1, 8400, 7240, 0);
	CHECK(n_said == 1u, "no stats: %u lines", n_said);
	prof_stats_detach(&talker.prof);

	if (failures != 0) {
		printf("test_prof_log: %d FAILED\n", failures);
		return 1;
	}
	printf("test_prof_log: OK\n");
	return 0;
}
