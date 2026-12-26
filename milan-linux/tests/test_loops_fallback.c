// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_loops_fallback.c - socket mode's check of the talker's fallback NAPI thread (rtc_poll.c fallback_check,
// rtc_poll.h rtc_poll_fallback_placed), on the netdev family and the threads of fake_netdev.h:
//   - placed or not follows each check: one error when it is lost, naming the repair and the fault, one notice
//     when it is placed again, nothing while it stays as it is; the talker told (rtc_poll_cfg.placed) before
//     any line;
//   - placed only by a check that read the queue's NAPI, its thread and both priorities: a NAPI or scheduler read
//     that fails changes nothing, and no NAPI on the queue (the port closed) neither; a listener's NAPI not
//     threaded is not placed; the listener's read failing, a talker's thread read time-shared is not placed;
//   - a NAPI threaded again is read on its new thread; not threaded is not placed; the listener's priority above
//     the talker's thread is not placed; a renumbered queue is not placed, the restart's line its own;
//   - tick_sockets checks once a second, after its queue read, before the renumbering's line; no check read in
//     the 5 s after the start: one error naming the read that failed last; no "no pass" warning for the
//     talker's loop while it is held.

#define _GNU_SOURCE
#include "fake_netdev.h"
#include "../src/rtc_poll.c"

#include <stdarg.h>
#include <stdio.h>

static int failures;
#define CHECK(cond) \
	do { \
		if (!(cond)) { \
			failures++; \
			printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
		} \
	} while (0)

static char said[512];
static int said_level;
static unsigned n_said;
static int told = -1;           // what the last check told the talker (rtc_poll_cfg.placed), -1: nothing
static unsigned told_said;      // the lines said by then

static void keep(int level, const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(said, sizeof said, fmt, ap);
	va_end(ap);
	said_level = level;
	n_said++;
}

static void tell(void *ctx, bool placed)
{
	CHECK(ctx == &told);
	told = placed;
	told_said = n_said;
}

// one check with the queue's NAPI `has`: placed after it, and the one line it said (level, text) or none (-1)
static void check(const char *what, uint32_t has, bool placed, int level, const char *text)
{
	unsigned before = n_said;
	told = -1;
	fallback_check(has);
	bool ok = rtc_poll_fallback_placed() == placed && (level < 0 ? n_said == before
		  : n_said == before + 1u && said_level == level && strstr(said, text) != NULL);
	// a check that read it tells the talker, before its line
	ok = ok && (told < 0 || (told == (int)placed && told_said == before));
	printf("%s %s: placed %d, told %d, %u line(s)%s%s\n", ok ? "ok  " : "FAIL", what, rtc_poll_fallback_placed(),
	       told, n_said - before, n_said != before ? ": " : "", n_said != before ? said : "");
	failures += !ok;
}

static void thread(unsigned i, pid_t pid, int policy, int prio)
{
	F.q[i].pid = pid;
	F.q[i].policy = policy;
	F.q[i].prio = prio;
}

int main(void)
{
	static struct loop loops[2] = {{.name = "talker"}, {.name = "listener"}};
	S.cfg = (struct rtc_poll_cfg){.xsk_tx = 3, .xsk_rx = 2, .loop_prio = 70, .log = keep,
				      .loops = {&loops[0], &loops[1]}, .placed = tell, .ctx = &told};
	S.on = S.sockets = true;
	F.q[0] = (struct fake_napi){.id = 11, .pid = 9000101, .policy = SCHED_FIFO, .prio = 68};
	F.q[1] = (struct fake_napi){.id = 12, .pid = 9000102, .policy = SCHED_FIFO, .prio = 68};
	S.sl[0].napi = 11;
	S.sl[1].napi = 12;
	S.sl[0].napi_pid = 9000101;
	S.sl[1].napi_pid = 9000102;     // above any pid_max: no such thread to name

	CHECK(!rtc_poll_fallback_placed());
	check("the start, placed: its place said", 11, true, LOG_INFO, "talker NAPI thread 9000101");
	CHECK(told == 1);
	check("placed still: nothing said", 11, true, -1, NULL);
	thread(0, 9000101, SCHED_OTHER, 0);
	check("time-shared: one error, the repair and the fault named", 11, false, LOG_ERR,
	      "(/etc/init.d/S95avb restart; media_fault_napi)");
	CHECK(told == 0);
	check("still time-shared: nothing more said", 11, false, -1, NULL);
	CHECK(told == 0);
	thread(0, 9000101, SCHED_FIFO, 68);
	thread(1, 0, SCHED_OTHER, 0);
	check("the listener's NAPI not threaded: still not placed", 11, false, -1, NULL);
	thread(1, 9000102, SCHED_FIFO, 68);
	check("placed again: one notice", 11, true, LOG_NOTICE, "placed again, the talker's streams run");
	CHECK(told == 1);
	thread(1, 0, SCHED_OTHER, 0);
	check("the listener's NAPI not threaded while placed: one error", 11, false, LOG_ERR,
	      "the listener's thread 0: policy 0 priority 0");
	thread(1, 9000102, SCHED_FIFO, 68);
	check("the listener's threaded again", 11, true, LOG_NOTICE, "placed again");
	thread(1, 9000102, SCHED_FIFO, 70);
	check("the listener's thread above it: not placed", 11, false, LOG_ERR, "media_fault_napi");
	thread(1, 9000102, SCHED_FIFO, 68);
	check("at the listener's priority again", 11, true, LOG_NOTICE, "placed again");

	// a read that fails changes nothing, either way
	F.napi_err = -EIO;
	thread(0, 9000101, SCHED_OTHER, 0);
	check("placed, its NAPI read fails: no change", 11, true, -1, NULL);
	CHECK(told < 0);
	F.napi_err = 0;
	check("read again, time-shared", 11, false, LOG_ERR, "media_fault_napi");
	thread(0, 9000101, SCHED_FIFO, 68);
	F.napi_err = -EIO;
	check("not placed, its NAPI read fails: still not placed", 11, false, -1, NULL);
	F.napi_err = 0;
	F.sched_err = -ESRCH;
	check("not placed, its scheduler read fails: still not placed", 11, false, -1, NULL);
	CHECK(told < 0);
	F.sched_err = 0;
	check("both read: placed", 11, true, LOG_NOTICE, "placed again");
	thread(0, 9000101, SCHED_OTHER, 0);
	check("the port closed (no NAPI on the queue): no change", 0, true, -1, NULL);
	CHECK(told < 0);
	F.q[1].id = 99; // the listener's NAPI read fails (no such NAPI)
	thread(0, 9000101, SCHED_FIFO, 68);
	check("placed, the listener's NAPI read fails: no change", 11, true, -1, NULL);
	CHECK(told < 0);
	thread(0, 9000101, SCHED_OTHER, 0);
	check("time-shared, the listener's NAPI read fails: not placed all the same", 11, false, LOG_ERR,
	      "media_fault_napi");
	F.q[1].id = 12;
	thread(0, 9000101, SCHED_FIFO, 68);
	check("both read again: placed", 11, true, LOG_NOTICE, "placed again");
	thread(0, 9000101, SCHED_OTHER, 0);
	check("open again, time-shared", 11, false, LOG_ERR, "media_fault_napi");

	// threaded off, then on: another thread
	thread(0, 0, SCHED_OTHER, 0);
	check("not threaded: not placed, nothing more said", 11, false, -1, NULL);
	CHECK(S.sl[0].napi_pid == 0);
	thread(0, 9000103, SCHED_FIFO, 68);
	check("threaded again, the new thread placed", 11, true, LOG_NOTICE, "talker NAPI thread 9000103");
	CHECK(S.sl[0].napi_pid == 9000103);
	thread(0, 0, SCHED_OTHER, 0);
	check("threaded off while placed: one error", 11, false, LOG_ERR, "talker NAPI thread 0 (not threaded)");
	thread(0, 9000103, SCHED_FIFO, 68);
	check("on again", 11, true, LOG_NOTICE, "placed again");
	check("renumbered: not placed, tick_sockets' line alone", 13, false, -1, NULL);
	CHECK(told == 0);

	// a start that finds it not placed says so at once; outside socket mode never placed
	S.fb_known = S.fb_placed = false;
	thread(0, 9000103, SCHED_OTHER, 0);
	check("the start, time-shared: the error at once", 11, false, LOG_ERR, "media_fault_napi");
	thread(0, 9000103, SCHED_FIFO, 68);
	check("then placed", 11, true, LOG_NOTICE, "placed again");
	S.sockets = false;
	CHECK(!rtc_poll_fallback_placed());
	S.sockets = true;

	// tick_sockets: a check each tenth tick (1 s), on its own queue read; the queue read failing changes nothing
	thread(0, 9000103, SCHED_OTHER, 0);
	unsigned before = n_said;
	for (unsigned t = 1; t < 10u; ++t) {
		tick_sockets();
	}
	CHECK(n_said == before && rtc_poll_fallback_placed());
	F.queue_err = -EIO;
	tick_sockets();
	CHECK(n_said == before && rtc_poll_fallback_placed());
	F.queue_err = 0;
	for (unsigned t = 1; t < 10u; ++t) {
		tick_sockets();
	}
	CHECK(n_said == before && rtc_poll_fallback_placed());
	tick_sockets();
	CHECK(n_said == before + 1u && said_level == LOG_ERR && !rtc_poll_fallback_placed());
	printf("%s tick_sockets: a check each second, none on a failed queue read\n", failures ? "...." : "ok  ");

	// renumbered: the talker told before the line that says so
	thread(0, 9000103, SCHED_FIFO, 68);
	for (unsigned t = 1; t <= 10u; ++t) {
		tick_sockets();
	}
	CHECK(rtc_poll_fallback_placed());
	F.q[0].id = 13;
	told = -1;
	before = n_said;
	for (unsigned t = 1; t <= 10u; ++t) {
		tick_sockets();
	}
	CHECK(told == 0 && told_said == before && n_said == before + 1u && strstr(said, "bind again") != NULL);
	CHECK(S.renumbered && !rtc_poll_fallback_placed());
	F.q[0].id = 11;
	S.renumbered = false;
	printf("%s tick_sockets, renumbered: the talker told before the line\n", failures ? "...." : "ok  ");

	// a start no check could read: one error 5 s after it, naming the read that failed last
	S.tick = 0;
	S.fb_known = S.fb_placed = false;
	S.fb_unread = "none yet";
	F.napi_err = -EIO;
	fallback_check(11); // the start's
	before = n_said;
	for (unsigned t = 1; t < 50u; ++t) {
		if (t == 40u) {
			F.queue_err = -EIO;
		}
		tick_sockets();
	}
	CHECK(n_said == before && !rtc_poll_fallback_placed());
	tick_sockets();
	CHECK(n_said == before + 1u && said_level == LOG_ERR && strstr(said, "media_fault_napi") != NULL &&
	      strstr(said, "not read in the 5 s since the start (the interface's queues: ") != NULL);
	printf("%s %s\n", n_said == before + 1u ? "ok  " : "FAIL", n_said == before + 1u ? said : "no 5 s line");
	for (unsigned t = 51; t < 100u; ++t) {
		tick_sockets();
	}
	CHECK(n_said == before + 1u);
	F.queue_err = F.napi_err = 0;
	S.tick = 0;
	S.fb_known = S.fb_placed = false;
	fallback_check(11);
	before = n_said;
	for (unsigned t = 1; t < 100u; ++t) {
		tick_sockets();
	}
	CHECK(n_said == before && rtc_poll_fallback_placed());
	printf("%s tick_sockets: one error when no check read it in 5 s, none when the start's did\n",
	       failures ? "...." : "ok  ");

	// the talker's loop without a pass: a warning while placed, none while held
	S.tick = 0;
	atomic_store(&loops[0].passes, 1u);
	for (unsigned t = 1; t <= 10u; ++t) {
		tick_sockets();
	}
	before = n_said;
	for (unsigned t = 1; t <= 10u; ++t) {
		tick_sockets();
	}
	CHECK(n_said == before + 1u && said_level == LOG_WARNING && strstr(said, "talker loop: no pass") != NULL);
	S.sl[0].stalled = false;
	thread(0, 9000103, SCHED_OTHER, 0);
	before = n_said;
	for (unsigned t = 1; t <= 10u; ++t) {
		tick_sockets();
	}
	CHECK(n_said == before + 1u && said_level == LOG_ERR && !rtc_poll_fallback_placed() && !S.sl[0].stalled);
	thread(0, 9000103, SCHED_FIFO, 68);
	before = n_said;
	for (unsigned t = 1; t <= 10u; ++t) {
		tick_sockets();
	}
	CHECK(n_said == before + 1u && said_level == LOG_NOTICE && !S.sl[0].stalled); // released in this second
	printf("%s tick_sockets: the talker's loop with no pass, a warning while placed, none in a second held\n",
	       failures ? "...." : "ok  ");

	if (failures != 0) {
		printf("%d failure(s)\n", failures);
		return 1;
	}
	printf("test_loops_fallback: PASS\n");
	return 0;
}
