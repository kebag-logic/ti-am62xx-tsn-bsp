// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_loops_fallback.c - socket mode's read back of the talker's fallback NAPI thread (rtc_poll.c fallback_check,
// rtc_poll.h rtc_poll_fallback_step), with the board's helper (AVB_LOOPS_HELPER place-napi PID) a script:
//   - placed at the start: its place said, no helper, nothing held;
//   - not placed, and the helper places it: held at once, the helper run once, with this process's pid, in a session
//     of its own and no signal blocked; the streams run again at the next read back, one warning and one notice said;
//   - the helper exits 3 and it is still not placed: one error, with the status, the streams held after it;
//   - no helper, or one that cannot start: one error at once, no warning before it;
//   - NAPI not threaded (pid 0): not placed, CPU 0's ksoftirqd named.
// The two NAPI threads are children named as the kernel's, their policies stand-ins.

#define _GNU_SOURCE
#include <sched.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/wait.h>

static pid_t talker_thread, listener_thread;
static char placed_file[96];            // the helper's placement, made: the talker's thread FIFO 68

static int fake_getscheduler(pid_t pid);
static int fake_getparam(pid_t pid, struct sched_param *sp);
#define sched_getscheduler fake_getscheduler
#define sched_getparam fake_getparam
#include "../src/rtc_poll.c"
#undef sched_getscheduler
#undef sched_getparam

static bool placed_now(pid_t pid)
{
	return pid == listener_thread || (pid == talker_thread && access(placed_file, F_OK) == 0);
}

static int fake_getscheduler(pid_t pid)
{
	return placed_now(pid) ? SCHED_FIFO : SCHED_OTHER;
}

static int fake_getparam(pid_t pid, struct sched_param *sp)
{
	sp->sched_priority = placed_now(pid) ? 68 : 0;
	return 0;
}

static int failures;
#define CHECK(cond) \
	do { \
		if (!(cond)) { \
			failures++; \
			printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
		} \
	} while (0)

// what was said: each line with its level
static char said[8][512];
static int said_level[8];
static unsigned n_said;

static void keep(int level, const char *fmt, ...)
{
	if (n_said >= 8u) {
		return;
	}
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(said[n_said], sizeof said[n_said], fmt, ap);
	va_end(ap);
	said_level[n_said++] = level;
}

// how many lines at level have text
static unsigned lines(int level, const char *text)
{
	unsigned n = 0;
	for (unsigned i = 0; i < n_said; ++i) {
		n += said_level[i] == level && strstr(said[i], text) != NULL;
	}
	return n;
}

static pid_t child(const char *name)
{
	pid_t pid = fork();
	if (pid == 0) {
		(void)prctl(PR_SET_NAME, name);
		pause();
		_exit(0);
	}
	char comm[20];
	while (comm_of(pid, comm, sizeof comm) != 0 || strcmp(comm, name) != 0) {
		usleep(1000);
	}
	return pid;
}

// a helper that records how it was run and exits with status; with place, it places the thread first
static void helper(const char *path, const char *record, bool place, int status)
{
	FILE *f = fopen(path, "w");
	CHECK(f != NULL);
	if (f == NULL) {
		return;
	}
	fprintf(f, "#!/bin/sh\n{ echo \"$*\"; echo \"$$ $(cut -d' ' -f6 /proc/$$/stat)\"; grep SigBlk /proc/self/status; } > %s\n",
		record);
	if (place) {
		fprintf(f, ": > %s\n", placed_file);
	}
	fprintf(f, "exit %d\n", status);
	fclose(f);
	CHECK(chmod(path, 0700) == 0);
}

// a start with the loops on, as start_sockets leaves it, the talker's thread placed or not
static void start(const char *helper_path, pid_t pid, bool placed)
{
	static struct loop talker = {.name = "talker"};
	S.cfg = (struct rtc_poll_cfg){.sockets = true, .loop_prio = 70, .log = keep, .helper = helper_path,
				      .loops = {&talker, &talker}};
	S.on = S.sockets = true;
	S.nl = -1;              // no netlink: each second's read back keeps the threads it has
	S.fb = (struct rtc_poll_fallback){0};
	S.sl[0].napi_pid = pid;
	S.sl[1].napi_pid = listener_thread;
	n_said = 0;
	if (placed) {
		(void)close(creat(placed_file, 0600));
	} else {
		(void)unlink(placed_file);
	}
	fallback_check(true);
}

// read backs, one every 50 ms, until one says a line at level or 5 s have passed
static void until_said(int level)
{
	for (unsigned i = 0; i < 100u && lines(level, "") == 0u; ++i) {
		usleep(50000);
		fallback_check(false);
	}
}

int main(void)
{
	char dir[] = "/tmp/test-loops-fallback.XXXXXX", path[96], record[96], line[128], want[64];
	if (mkdtemp(dir) == NULL) {
		perror(dir);
		return 1;
	}
	snprintf(placed_file, sizeof placed_file, "%s/placed", dir);
	snprintf(path, sizeof path, "%s/S95avb", dir);
	snprintf(record, sizeof record, "%s/ran", dir);
	talker_thread = child("napi/eth9-8");
	listener_thread = child("napi/eth9-6");
	// as milan-mediad's threads have them: the helper runs with none blocked all the same
	sigset_t stop;
	sigemptyset(&stop);
	sigaddset(&stop, SIGTERM);
	sigaddset(&stop, SIGINT);
	(void)sigprocmask(SIG_BLOCK, &stop, NULL);

	// placed at the start: said, nothing held, no helper
	helper(path, record, true, 0);
	start(path, talker_thread, true);
	CHECK(n_said == 1u && lines(LOG_INFO, "talker NAPI thread") == 1u && !rtc_poll_fallback_held());
	CHECK(access(record, F_OK) != 0 && S.fb_helper == 0);

	// not placed: held, the helper places it, the streams run again
	start(path, talker_thread, false);
	CHECK(rtc_poll_fallback_held() && S.fb_helper > 0);
	CHECK(lines(LOG_WARNING, "(napi/eth9-8): policy 0 priority 0") == 1u &&
	      lines(LOG_WARNING, "the talker's streams are held while") == 1u);
	until_said(LOG_NOTICE);
	CHECK(lines(LOG_NOTICE, "placed, the talker's streams run") == 1u && !rtc_poll_fallback_held());
	CHECK(n_said == 2u && S.fb_helper == 0);
	FILE *f = fopen(record, "r");
	CHECK(f != NULL);
	if (f != NULL) {
		snprintf(want, sizeof want, "place-napi %d\n", (int)getpid());
		CHECK(fgets(line, sizeof line, f) != NULL && strcmp(line, want) == 0);
		int pid = 0, sid = -1;
		CHECK(fgets(line, sizeof line, f) != NULL && sscanf(line, "%d %d", &pid, &sid) == 2 && pid == sid);
		CHECK(fgets(line, sizeof line, f) != NULL && strcmp(line, "SigBlk:\t0000000000000000\n") == 0);
		fclose(f);
	}
	(void)unlink(record);

	// the helper exits 3, nothing placed: one error, held after it
	helper(path, record, false, 3);
	start(path, talker_thread, false);
	until_said(LOG_ERR);
	CHECK(lines(LOG_ERR, "place-napi exited with status 3: the talker's streams stop until it is placed") == 1u);
	for (unsigned i = 0; i < 3u; ++i) {
		fallback_check(false);
	}
	CHECK(n_said == 2u && rtc_poll_fallback_held() && access(record, F_OK) == 0);
	// placed by hand after it: the streams run
	(void)close(creat(placed_file, 0600));
	fallback_check(false);
	CHECK(n_said == 3u && lines(LOG_NOTICE, "placed, the talker's streams run") == 1u && !rtc_poll_fallback_held());

	// no helper, or one that cannot start: the error at once, alone
	start(NULL, talker_thread, false);
	CHECK(n_said == 1u && lines(LOG_ERR, "no helper places it (AVB_LOOPS_HELPER)") == 1u && rtc_poll_fallback_held());
	snprintf(path, sizeof path, "%s/none", dir);
	start(path, talker_thread, false);
	CHECK(n_said == 1u && lines(LOG_ERR, "place-napi could not start: No such file or directory") == 1u);
	CHECK(rtc_poll_fallback_held() && S.fb_helper == 0);

	// NAPI not threaded: not placed, the softirq named
	start(NULL, 0, false);
	CHECK(lines(LOG_ERR, "NAPI thread 0 (not threaded: CPU 0's ksoftirqd)") == 1u && rtc_poll_fallback_held());

	// stopped: nothing held
	S.on = false;
	CHECK(!rtc_poll_fallback_held());

	(void)kill(talker_thread, SIGKILL);
	(void)kill(listener_thread, SIGKILL);
	(void)waitpid(talker_thread, NULL, 0);
	(void)waitpid(listener_thread, NULL, 0);
	snprintf(path, sizeof path, "%s/S95avb", dir);
	(void)unlink(path);
	(void)unlink(record);
	(void)unlink(placed_file);
	(void)rmdir(dir);
	if (failures != 0) {
		for (unsigned i = 0; i < n_said; ++i) {
			printf("    %d %s\n", said_level[i], said[i]);
		}
		return 1;
	}
	printf("test_loops_fallback: OK\n");
	return 0;
}
