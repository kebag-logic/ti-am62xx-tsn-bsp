// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_prof_log.c - milan-mediad -Z's 10 s lines of each loop's record (rtc_poll.c prof_log, loop_prof.h), as the
// main thread says them: the counts' moves since the line before, not their totals; with the loop's stats
// (AVB_LOOP_STATS=1, prof_stats) and the prefetch on, a second line with the lines its prefetches left out since the
// line before; without either, none. Each loop's from its own reading. With the stats, in PROF_FILE: each bank the
// loop handed over since the line before, whole, then the next requested; the slow passes from the stats' ring with
// what each did; at the stop request, the loop still passing: the bank of the request before, then one more, the
// run's last graded bank, each taken from the loop's next pass, or none in time, said; the loop stopped: any bank it
// handed over since and its own, the teardown's, its records, then the run's end line, signed, with both banks, each
// ring's records and the report's late PDUs by input, only if every line of the run was written and the stop's bank
// is among them. With "run PATH": a whole run of the listener's to PATH, stopped and ended as milan-mediad -Z does
// (rtc_poll_stopping, rtc_poll_end), passes between the two, for the gate's reader (validation/pb2-tsn/margin-gate.py).
// With "norun": no random bits for the run's id (the link's --wrap=getrandom), so no id, said.

#define _GNU_SOURCE
#include <inttypes.h>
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

// each line whole, as rtc_poll.c's say() passes it on (its 512-byte buffer and its prefix), whatever TMPDIR's length
static char said[4][512 + sizeof "rtc-poll: "];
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
	prof_log(i, false, NULL);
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

// one pass of the loop with stats, `ns` long, which did `pdus`, each written to input `in` (to_key, if any), `late` of
// them late for it (keep_key 1)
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
	for (uint32_t k = 0; k < pdus; ++k) {
		prof_to(st, in);
	}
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
static char file_text[1u << 21];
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

// the loop's passes while housekeeping waits for a bank at the stop (the link's --wrap=clock_nanosleep): `waiting`
// once each wait, none (a sleep) without it
static void (*waiting)(void);
int __real_clock_nanosleep(clockid_t clock, int flags, const struct timespec *t, struct timespec *left);
int __wrap_clock_nanosleep(clockid_t clock, int flags, const struct timespec *t, struct timespec *left)
{
	if (waiting != NULL) {
		waiting();
		return 0;
	}
	return __real_clock_nanosleep(clock, flags, t, left);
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
static struct loop *stop_loop;
static struct prof_stats *stop_st;

// every 10 s: the loop serves the request at once, between housekeeping's take and its next tick
static void serve_after(bool after)
{
	if (after) {
		pass(stop_loop, stop_st, &around_t, 1000, 1);
	}
}
// at the stop request: a pass of the loop's while housekeeping waits
static void serve_wait(void)
{
	pass(stop_loop, stop_st, &around_t, 1000, 1);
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

// the listener's end line in f, whole: `head`, then the run's id and the CRC-32 of the line up to there; at what, NULL
// if it is not there so
static const char *end_is(const char *f, const char *head)
{
	char want[512];
	int n = snprintf(want, sizeof want, "%s; run %s", head, run_id());
	snprintf(want + n, sizeof want - (size_t)n, "; crc32 %08" PRIx32 "\n", crc32((const uint8_t *)want, (size_t)n));
	const char *at = strstr(f, want);
	return at != NULL && (at == f || at[-1] == '\n') ? at : NULL;
}

// the passes when the stop's bank was handed over (stop_now)
static uint64_t stop_pass;

// the end line's head as the listener's stats have it now: its last graded bank, `seq`, to the stop's pass, the
// teardown's, numbered one more, to the last pass; each ring's records
static const char *end_head(const struct loop *l, const struct prof_stats *st, uint64_t seq, char *buf, size_t len)
{
	snprintf(buf, len, "listener 10 s end: #%" PRIu64 " to pass %" PRIu64 "; teardown #%" PRIu64 " to pass %" PRIu64
		 "; records slow %" PRIu32 ", kept %" PRIu32, seq, stop_pass, seq + 1u, atomic_load(&l->prof.passes),
		 atomic_load(&st->head), atomic_load(&st->khead));
	return buf;
}

// the stop request, the loop passing while housekeeping waits for its bank (serve_wait; none: `idle`), the passes
// then in stop_pass; `teardown` passes of 1 us; the loop stopped: its last lines; a new run after them, none of the
// last one's lost
static void stop_as(const uint64_t *late, unsigned teardown, bool idle)
{
	n_said = 0;
	waiting = idle ? NULL : serve_wait;
	(void)bank_log(1, BANK_STOP);
	waiting = NULL;
	stop_pass = atomic_load(&stop_loop->prof.passes);
	for (unsigned k = 0; k < teardown; ++k) {
		pass(stop_loop, stop_st, &around_t, 1000, 1);
	}
	prof_log(1, true, late);
	S.sl[1].pr.lost = 0;
}
static void stop_now(const uint64_t *late)
{
	stop_as(late, 0, false);
}

// The handoff's boundary as housekeeping keeps it (#179 R3): at the stop request the bank of the request before, then
// the stop's own, each closing one request, the second the last graded; the passes after it in the teardown's; a bank
// that the loop hands over between the take and the request, whole; a bank that cannot be written, said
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

	// at the stop request: the bank it handed over, then the stop's, numbered one more, with the slow pass and the pass
	// that hands it over; the loop stopped, 2 passes of the teardown since in its bank, numbered one more again, not in
	// the stop's; the slow pass's record, then the end line
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &around_t, 1000, 1);        // request k + 1 served: its bank out
	pass(listener, st, &around_t, 111000, 1);
	k = atomic_load(&st->req);
	stop_as(NULL, 2, false);
	f = file_now();
	char head[256], td[64];
	end_head(listener, st, k + 1u, head, sizeof head);
	snprintf(td, sizeof td, "listener 10 s teardown #%" PRIu64 ": ", k + 2u);
	const char *end = end_is(f, head), *rec = strstr(f, "listener slow pass "), *down = strstr(f, td);
	CHECK(strstr(bank_of(f, k, b, sizeof b), " 1 passes, 1 binned; over 60 us 0,") != NULL,
	      "request %" PRIu64 "'s bank, handed over: %s", k, f);
	CHECK(strstr(bank_of(f, k + 1u, b, sizeof b), " 2 passes, 2 binned; over 60 us 1, 100 us 1, 150 us 0; handoffs "
		     "missed 0; requests 1; ") != NULL && stop_pass == atomic_load(&listener->prof.passes) - 2u,
	      "the stop's, #%" PRIu64 ", with the 111 us pass and the one that hands it over: %s", k + 1u, f);
	snprintf(b, sizeof b, "%s2 passes, 2 binned; over 60 us 0, 100 us 0, 150 us 0; handoffs missed 0; requests 1; to "
		 "pass %" PRIu64 ";", td, atomic_load(&listener->prof.passes));
	CHECK(down != NULL && strncmp(down, b, strlen(b)) == 0, "the teardown's, #%" PRIu64 ", its 2 passes: %s", k + 2u,
	      f);
	CHECK(end != NULL && rec != NULL && end > rec && rec > down && strstr(end + 1, "listener 10 s end") == NULL,
	      "then its record, then the run's end, once, %s: %s", head, f);
	// a request the loop had not seen at the stop: its bank from the next pass, then the stop's
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &around_t, 1000, 1);
	tick(1, passes++, 0, 0);
	k = atomic_load(&st->req);
	stop_now(NULL);
	f = file_now();
	CHECK(strstr(bank_of(f, k, b, sizeof b), " 2 passes, 2 binned; ") != NULL &&
	      strstr(b, "; handoffs missed 0; requests 1; ") != NULL &&
	      strstr(bank_of(f, k + 1u, b, sizeof b), " 1 passes, 1 binned; ") != NULL &&
	      strstr(b, "; handoffs missed 0; requests 1; ") != NULL &&
	      end_is(f, end_head(listener, st, k + 1u, head, sizeof head)) != NULL,
	      "request %" PRIu64 ", not seen: its bank, the stop's, then the end: %s", k, f);
	// a request the loop saw with the spare out: the next bank closes it, the handoff missed, then the stop's
	unlink(path);
	prof_file_close(&S.slow);
	tick(1, passes++, 0, 0);
	pass(listener, st, &around_t, 1000, 1);        // its bank out
	k = prof_bank_request(st);
	pass(listener, st, &around_t, 1000, 1);        // seen, the spare not back
	stop_now(NULL);
	f = file_now();
	CHECK(strstr(bank_of(f, k - 1u, b, sizeof b), " 1 passes, ") != NULL &&
	      strstr(bank_of(f, k, b, sizeof b), " 2 passes, 2 binned; ") != NULL &&
	      strstr(b, "; handoffs missed 1 (the window is invalid); requests 1; ") != NULL &&
	      strstr(bank_of(f, k + 1u, b, sizeof b), " 1 passes, 1 binned; ") != NULL &&
	      end_is(f, end_head(listener, st, k + 1u, head, sizeof head)) != NULL,
	      "request %" PRIu64 ", seen, the spare out: its bank, missed, then the stop's: %s", k, f);

	// a bank that cannot be written: said, with its number, and the next written; at stop, the run's lines not all
	// there, no end line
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
	stop_now(NULL);
	char want[512];
	snprintf(want, sizeof want, "listener 10 s end: not written to %s: a line of the run before it was not (No such "
		 "file or directory): the run reads as cut short", path);
	CHECK(said_has(want) && strstr(file_now(), " 10 s end") == NULL && strstr(file_text, "listener 10 s #") != NULL,
	      "a bank lost before: its last written, no end line, said: %s | %s", said[0], file_text);
	// the stop's, refused by the file: said, and no end line after it
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &around_t, 1000, 1);
	tick(1, passes++, 0, 0);
	pass(listener, st, &around_t, 1000, 1);        // its bank out
	k = atomic_load(&st->req);
	snprintf(b, sizeof b, "listener 10 s #%" PRIu64 ": ", k + 1u);
	refused = b;
	stop_now(NULL);
	refused = NULL;
	f = file_now();
	snprintf(want, sizeof want, "listener 10 s #%" PRIu64 ": not written to %s (No space left on device): that window is "
		 "lost", k + 1u, path);
	CHECK(said_has(want) && said_has("listener 10 s end: not written to ") && strstr(bank_of(f, k, b, sizeof b),
	      " 2 passes, ") != NULL && strstr(f, " 10 s end") == NULL,
	      "the stop's bank refused: said, the one before it written, and no end line: %s | %s", said[0], f);
	// the teardown's refused: said, and no end line
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &around_t, 1000, 1);
	k = atomic_load(&st->req);
	refused = "listener 10 s teardown #";
	stop_now(NULL);
	refused = NULL;
	snprintf(want, sizeof want, "listener 10 s teardown #%" PRIu64 ": not written to %s (No space left on device): "
		 "that window is lost", k + 2u, path);
	CHECK(said_has(want) && said_has("listener 10 s end: not written to ") && strstr(file_now(), " 10 s end") == NULL &&
	      strstr(bank_of(file_text, k + 1u, b, sizeof b), " 2 passes, ") != NULL,
	      "the teardown's refused: said, the stop's written, no end line: %s | %s", said[0], said[1]);
	// its end line refused: said
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &around_t, 1000, 1);
	refused = "listener 10 s end: ";
	stop_now(NULL);
	refused = NULL;
	snprintf(want, sizeof want, ": not written to %s (No space left on device): the run reads as cut short", path);
	snprintf(b, sizeof b, "listener 10 s end: #%" PRIu64 " to pass %" PRIu64 ": not written to ",
		 atomic_load(&st->req) - 1u, stop_pass);
	CHECK(said_has(b) && said_has(want) &&
	      strstr(file_now(), " 10 s end") == NULL, "the end line refused: said: %s | %s", said[0], said[1]);
	// the last, at stop, no file: said, and the end line not tried
	tick(1, passes++, 0, 0);
	pass(listener, st, &around_t, 1000, 1);
	prof_file_close(&S.slow);
	S.slow.path = "/nonexistent/test_prof_log";
	k = atomic_load(&st->req);
	stop_now(NULL);
	snprintf(b, sizeof b, "listener 10 s #%" PRIu64 ": not written to /nonexistent/test_prof_log", k + 1u);
	CHECK(said_has(b), "the last bank lost at stop, said: %s | %s | %s", said[0], said[1], said[2]);
	CHECK(said_has("listener 10 s end: not written to /nonexistent/test_prof_log: a line of the run before it was "
		       "not") &&
	      !said_has(" to pass "), "no end line tried: %s | %s", said[0], said[1]);
	prof_file_close(&S.slow);
	S.slow.path = path;
	unlink(path);
	// the stop's bank not handed over in time (no pass while housekeeping waits): said; the loop hands it over later,
	// in the teardown, so it is the teardown's, and no end line
	pass(listener, st, &around_t, 1000, 1);
	k = atomic_load(&st->req);
	stop_as(NULL, 1, true);
	f = file_now();
	snprintf(b, sizeof b, "listener 10 s: request %" PRIu64 " at the stop not handed over in 100 ms (no pass): its "
		 "passes are the teardown's, the run reads as cut short", k + 1u);
	snprintf(want, sizeof want, "listener 10 s end: not written to %s: no bank closed at the stop request: the run "
		 "reads as cut short", path);
	snprintf(td, sizeof td, "listener 10 s teardown #%" PRIu64 ": 2 passes, ", k + 1u);
	CHECK(said_has(b) && said_has(want) && strstr(f, td) != NULL && strstr(f, " 10 s end") == NULL &&
	      strstr(f, "listener 10 s #") == NULL,
	      "the stop's bank too late: said, the teardown's, no end line: %s | %s | %s", said[0], said[1], f);
	prof_file_close(&S.slow);
	unlink(path);
	// the bank of the request before handed over, the stop's not in time: the first written, graded, and no end line
	// all the same, since the passes after it are the teardown's
	tick(1, passes++, 0, 0);
	pass(listener, st, &around_t, 1000, 1);        // its bank out
	k = atomic_load(&st->req);
	stop_as(NULL, 1, true);
	f = file_now();
	snprintf(td, sizeof td, "listener 10 s teardown #%" PRIu64 ": 1 passes, ", k + 1u);
	CHECK(strstr(bank_of(f, k, b, sizeof b), " 1 passes, ") != NULL && said_has(want) && strstr(f, td) != NULL &&
	      strstr(f, " 10 s end") == NULL, "the bank before written, the stop's too late: no end line: %s", f);
	prof_file_close(&S.slow);
	unlink(path);
	// the bank of the request before refused, the stop's written: no end line, the run's lines not all there
	tick(1, passes++, 0, 0);
	pass(listener, st, &around_t, 1000, 1);        // its bank out
	k = atomic_load(&st->req);
	snprintf(b, sizeof b, "listener 10 s #%" PRIu64 ": ", k);
	refused = b;
	stop_now(NULL);
	refused = NULL;
	f = file_now();
	CHECK(strstr(bank_of(f, k + 1u, b, sizeof b), " 1 passes, ") != NULL &&
	      said_has("listener 10 s end: not written to ") && strstr(f, " 10 s end") == NULL,
	      "the bank before the stop's refused: no end line: %s | %s", said[0], f);
	prof_file_close(&S.slow);
	unlink(path);
	// the run's settings line refused: no end line, the run's lines not all there
	refused = "listener loop: ";
	settings_write(1);
	refused = NULL;
	tick(1, passes++, 0, 0);
	pass(listener, st, &around_t, 1000, 1);
	stop_now(NULL);
	CHECK(strstr(file_now(), "listener loop: ") == NULL && said_has("listener 10 s end: not written to ") &&
	      strstr(file_text, " 10 s end") == NULL, "the settings line refused: no end line: %s | %s", said[0],
	      file_text);
	prof_file_close(&S.slow);
	unlink(path);

	// the slow ring full at stop: the last pass, slow, drops its record, the summary and its bank count that drop,
	// and the end line follows the ring's records, those not dropped
	for (unsigned i = 0; i <= PROF_STATS_RING; ++i) {
		pass(listener, st, &around_t, 80000, 1);
	}
	uint32_t was = atomic_load(&st->head);
	k = atomic_load(&st->req);
	stop_now(NULL);
	snprintf(b, sizeof b, "; file +%u lost 1", PROF_STATS_RING);
	CHECK(said_has(b), "the stop's dropped record counted: %s | %s", said[0], said[1]);
	f = file_now();
	CHECK(strstr(bank_of(f, k + 1u, b, sizeof b), "; dropped slow 1, kept 0, ") != NULL &&
	      end_is(f, end_head(listener, st, k + 1u, head, sizeof head)) != NULL && was == atomic_load(&st->head),
	      "the stop's bank, a slow record dropped, then the end, %s: %s", head, b);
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
	stop_loop = listener;
	stop_st = st;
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
	// at the stop request, request 2 not seen: its bank from the next pass, with the slow pass, then the stop's,
	// then, the loop stopped, the teardown's with none, then the end
	unlink(path);
	prof_file_close(&S.slow);
	stop_now(NULL);
	char head[256];
	CHECK(strstr(file_now(), "listener 10 s #2: 2 passes, 2 binned; over 60 us 1, ") != NULL &&
	      strstr(file_text, "listener 10 s #3: 1 passes, 1 binned; over 60 us 0, ") != NULL &&
	      strstr(file_text, "listener 10 s teardown #4: 0 passes, 0 binned; ") != NULL &&
	      end_is(file_text, "listener 10 s end: #3 to pass 9003; teardown #4 to pass 9003; records slow 1, "
		     "kept 0") != NULL,
	      "at the stop, request 2 not seen: its bank, the stop's, the teardown's and the end: %s", file_text);
	// at the stop request, the passes since: a slow one, then one more, in the stop's bank, numbered one more, with
	// the pass that hands it over; a pass of the teardown in its own bank; the slow one's record, number 1, then the
	// end
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &t, 80000, 1);
	snprintf(head, sizeof head, "listener slow pass %" PRIu64 " at gPTP ", atomic_load(&listener->prof.passes));
	pass(listener, st, &t, 2000, 1);
	stop_as(NULL, 1, false);
	f = file_now();
	const char *end = end_is(f, end_head(listener, st, 5, b1, sizeof b1));
	CHECK(strstr(f, "listener 10 s #5: 3 passes, 3 binned; over 60 us 1,") != NULL &&
	      strstr(f, "listener 10 s teardown #6: 1 passes, 1 binned; over 60 us 0,") != NULL &&
	      signed_rec(f, head, "slow", 1, rb, sizeof rb) != NULL && end != NULL && end > strstr(f, head) &&
	      strstr(f, head) > strstr(f, "10 s teardown #6: "),
	      "at the stop, the passes since in its bank, the teardown's after, the slow one, number 1, then the end, "
	      "%s: %s", b1, f);
	// a record refused at stop: said, and no end line
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &t, 80000, 1);
	refused = "listener slow pass ";
	stop_now(NULL);
	refused = NULL;
	CHECK(strstr(file_now(), " 10 s end") == NULL && strstr(file_text, "listener 10 s #7: ") != NULL &&
	      said_has(": a line of the run before it was not (No space left on device): the run reads as cut short"),
	      "a record refused at stop: no end line, said: %s | %s | %s", said[0], said[1], file_text);
	// a record refused in the run, every line after it written: the run's lines not all there, no end line at stop
	unlink(path);
	prof_file_close(&S.slow);
	pass(listener, st, &t, 80000, 1);
	refused = "listener slow pass ";
	tick(1, passes++, 0, 0);
	refused = NULL;
	CHECK(said_has("; file +0 lost 1"), "the record refused in the run, said: %s", said[0]);
	pass(listener, st, &t, 80000, 1);
	tick(1, passes++, 0, 0);
	pass(listener, st, &t, 2000, 1);
	tick(1, passes++, 0, 0);
	stop_now(NULL);
	f = file_now();
	CHECK(strstr(f, " 10 s end") == NULL && strstr(f, "listener slow pass ") != NULL &&
	      strstr(f, "listener 10 s teardown #13: ") != NULL && said_has("listener 10 s end: not written to ") &&
	      said_has(": a line of the run before it was not (No space left on device): the run reads as cut short"),
	      "a record refused before: the lines since written, no end line at stop, said: %s | %s | %s", said[0],
	      said[1], f);
	// a bank whose line is longer than a slow pass's PROF_LINE: written whole
	unlink(path);
	prof_file_close(&S.slow);
	for (unsigned k = 0; k < 100u; ++k) {
		pass(listener, st, &t, 1000u + k * 250u, 1);
	}
	tick(1, passes++, 0, 0);
	uint64_t k7 = atomic_load(&st->req);
	pass(listener, st, &t, 1000, 1);
	tick(1, passes++, 0, 0);
	f = file_now();
	snprintf(b1, sizeof b1, "listener 10 s #%" PRIu64 ": 101 passes", k7);
	const char *l5 = strstr(f, b1);
	const char *nl = l5 != NULL ? strchr(l5, '\n') : NULL;
	CHECK(l5 != NULL && nl != NULL && nl - l5 > (long)PROF_LINE && strstr(l5, " 25.75:1; ring us") != NULL,
	      "a line of %ld bytes, whole: %s", l5 != NULL && nl != NULL ? (long)(nl - l5) : -1L, f);
	handoffs(listener, path);
	prof_file_close(&S.slow);
	unlink(path);
}

// at the stop request: a pass of both loops' while housekeeping waits
static void serve_both(void)
{
	for (unsigned i = 0; i < 2u; ++i) {
		pass(S.cfg.loops[i], prof_stats_of(&S.cfg.loops[i]->prof), &around_t, 1000, 1);
	}
}

// a whole run of the listener's with its stats, as milan-mediad -Z writes it, to `path`: its settings line, banks of
// passes of 20 to 74 us in total with 0 to 4 PDUs, each written to one input, every 17th with a PDU late for input 0,
// 1 or 2; in each bank a rebind's backlog with one for input 1 (input 2 bound again), a rebind with none (input 0
// bound again) and an untimed pass with one for input 3. Then the stop request (rtc_poll_stopping), both loops passing
// while housekeeping waits: each loop's last graded bank; 30 passes of the teardown, one slow and 3 late PDUs among
// them; the loops stopped (rtc_poll_end): the teardown's bank, the records, and the end line with both banks and the
// late PDUs by input as the report has them; the talker's after it, without
static void whole_run(struct loop *listener, const char *path)
{
	static const char *const did[PROF_DID] = {"pdus", "late", "writes", NULL};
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
	st->to_key = 2;
	// a run without diagnostics, whatever the caller's environment: make check exports AVB_DIAGNOSTICS=1 to every
	// recipe it runs (Makefile, the qualification's evidence), and the settings line names it
	unsetenv("AVB_DIAGNOSTICS");
	settings_write(1);
	char run[128];
	snprintf(run, sizeof run, "diagnostics off (AVB_DIAGNOSTICS not 1); run %s\n", run_id());
	CHECK(strstr(file_now(), run) != NULL, "the settings line whole, with the run's id: %s", file_text);
	uint64_t t = 1000000u, late_by[4] = {0};
	for (unsigned k = 0; k < 4u; ++k) {
		n_said = 0;
		prof_log(1, false, NULL);
		for (unsigned i = 0; i < 100u; ++i) {
			uint32_t late = i % 17u == 3u ? 1u : 0u;
			pass_late(listener, st, &t, 20000u + i % 7u * 9000u, i % 5u + late, late, i % 3u);
			late_by[i % 3u] += late;
			if (i == 50u) {
				late_by[1]++;
				late_by[3]++;
				prof_did_clear(st);
				prof_did(st, 0, 1u);
				prof_did(st, 1, 1u);
				prof_to(st, 1);
				prof_key(st, 1);
				prof_key_close(&listener->prof, st, PROF_REC_REBIND, (int64_t)t, 1u << 2);
				prof_did_clear(st);
				prof_key_close(&listener->prof, st, PROF_REC_REBIND, (int64_t)t + 1, 1u << 0);
				prof_did_clear(st);
				prof_did(st, 1, 1u);
				prof_to(st, 3);
				prof_key(st, 3);
				prof_key_close(&listener->prof, st, PROF_REC_UNTIMED, (int64_t)t + 2, 0u);
			}
		}
	}
	// the end before the stop: none; the stop request, socket mode on, the loops with stats passing while it waits:
	// each one's last graded bank, its end left to the end, the file open
	rtc_poll_end(late_by, 4);
	CHECK(strstr(file_now(), " 10 s end") == NULL, "no end before the stop");
	S.on = S.sockets = true;
	around_t = t;
	waiting = serve_both;
	rtc_poll_stopping();
	waiting = NULL;
	uint64_t at_stop = atomic_load(&listener->prof.passes);
	char last[192];
	snprintf(last, sizeof last, "; to pass %" PRIu64 "; ", at_stop);
	const char *f = file_now(), *b5 = strstr(f, "listener 10 s #5: ");
	CHECK(S.ending && S.slow.fd >= 0 && strstr(f, " 10 s end") == NULL && b5 != NULL && strstr(b5, last) != NULL &&
	      strstr(f, " 10 s teardown") == NULL && strstr(f, "#6: ") == NULL,
	      "the stop: the last graded bank, #5, to pass %" PRIu64 "; no teardown's, no end line yet: %s", at_stop, f);
	// the teardown: 30 passes, the 16th slow, the 5th, 15th and 25th with a PDU late for input 0
	for (unsigned i = 0; i < 30u; ++i) {
		uint32_t late = i % 10u == 4u ? 1u : 0u;
		pass_late(listener, st, &t, i == 15u ? 90000u : 20000u, 1u + late, late, 0);
		late_by[0] += late;
	}
	rtc_poll_stop();
	rtc_poll_end(late_by, 4);
	char head[320];
	int n = snprintf(head, sizeof head, "listener 10 s end: #5 to pass %" PRIu64 "; teardown #6 to pass %" PRIu64 "; "
			 "records slow %" PRIu32 ", kept %" PRIu32 "; late by input %" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%"
			 PRIu64, at_stop, atomic_load(&listener->prof.passes), atomic_load(&st->head),
			 atomic_load(&st->khead), late_by[0], late_by[1], late_by[2], late_by[3]);
	snprintf(head + n, sizeof head - (size_t)n, ",0,0,0,0");
	snprintf(last, sizeof last, "listener 10 s teardown #6: 30 passes, 30 binned; over 60 us 1, 100 us 0, 150 us 0; "
		 "handoffs missed 0; requests 1; to pass %" PRIu64 ";", atomic_load(&listener->prof.passes));
	f = file_now();
	const char *td = strstr(f, last), *end = end_is(f, head);
	CHECK(atomic_load(&listener->prof.passes) == at_stop + 30u && td != NULL && end != NULL && end > td &&
	      td > strstr(f, "listener 10 s #5: ") && end > strstr(f, "listener untimed after pass ") &&
	      strlen(f) < sizeof file_text - 1u && strstr(f, "listener kept pass ") != NULL &&
	      strstr(f, "listener rebind #8 of inputs 0 after pass ") != NULL && strstr(f, "listener rebind #9 ") == NULL &&
	      late_by[0] == 11u && late_by[1] == 12u && late_by[2] == 8u && late_by[3] == 4u,
	      "the run's end line after the teardown's bank, its 30 passes, and the records, %s: %s", head, f);
	CHECK(strstr(f, "talker 10 s end: #1 to pass 1; teardown #2 to pass 2; records slow 0, kept 0; run ") != NULL &&
	      !S.ending && S.slow.fd < 0, "the talker's end, no late PDUs; the file closed");
	size_t was = strlen(f);
	rtc_poll_end(late_by, 4);
	CHECK(strlen(file_now()) == was, "a second end: none");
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
