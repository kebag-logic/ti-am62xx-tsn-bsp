// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_daemons.c - the Milan daemons as the kernel sees them: CPU time per
// thread, resident memory, and the preemptions of the media loops.
//
// Only comm, stat, status and statm are read under /proc/<pid>/. The files
// that take the target's memory-map lock (maps, smaps, smaps_rollup, pagemap,
// cmdline, environ) are never read, and no signal is sent: a daemon does no
// work of its own for this page (design 3.2).

#define _GNU_SOURCE
#include "tm_collect.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "tm_read.h"

#define MAX_THREADS 64u                 // threads on the page, all daemons together
#define THREAD_NAME 32u

// The processes on the page; their PIDs are found by name.
enum { FLEXPTPD, CTRLD, MEDIAD, DAEMONS };
static const char *const daemons[DAEMONS] = {"flexptpd", "milan-ctrld", "milan-mediad"};

// milan-mediad's threads that run the media loops (src/loop.h) and their
// label. In threads mode the same threads stream without a loop; their
// preemptions are as telling.
static const char *const loop_threads[][2] = {{"milan-talker", "talker"}, {"milan-listener", "listener"}};
#define LOOPS (sizeof loop_threads / sizeof loop_threads[0])

// A PID found by name stays valid while that process runs under it, so the
// whole of /proc is scanned only when a daemon (re)starts.
static uint32_t daemon_pid[DAEMONS];

struct thread {
	unsigned daemon;
	uint32_t tid;
	char name[THREAD_NAME];         // as label text, unique within its process
	uint64_t cpu_ticks;             // utime + stime
};

static struct thread threads[MAX_THREADS];
static unsigned n_threads;

// ---- finding the daemons -------------------------------------------------------------

static void match_pid(uint32_t pid, void *arg)
{
	(void)arg;
	char comm[32];
	if (!tm_read_linef(comm, sizeof comm, "/proc/%u/comm", pid)) {
		return;
	}
	for (unsigned d = 0; d < DAEMONS; ++d) {
		if (daemon_pid[d] == 0u && strcmp(comm, daemons[d]) == 0 && tm_pid_is(pid, comm)) {
			daemon_pid[d] = pid;
		}
	}
}

static void find_daemons(void)
{
	bool missing = false;
	for (unsigned d = 0; d < DAEMONS; ++d) {
		if (daemon_pid[d] != 0u && !tm_pid_is(daemon_pid[d], daemons[d])) {
			daemon_pid[d] = 0;
		}
		missing |= daemon_pid[d] == 0u;
	}
	if (missing) {
		tm_each_number("/proc", match_pid, NULL);
	}
}

// ---- threads ----------------------------------------------------------------------------

// utime and stime, fields 14 and 15 of a stat line. comm (field 2) may hold
// spaces and parentheses, so the fields are counted from its last ')'.
static bool stat_cpu_ticks(const char *line, uint64_t *out)
{
	const char *p = strrchr(line, ')');
	if (p == NULL) {
		return false;
	}
	++p;
	// after ')': field 3 (state) is the first; utime is the 12th from there
	for (int field = 3; field < 14; ++field) {
		p = strchr(p + 1, ' ');
		if (p == NULL) {
			return false;
		}
	}
	char *end;
	uint64_t utime = strtoull(p, &end, 10);
	if (end == p) {
		return false;
	}
	uint64_t stime = strtoull(end, &end, 10);
	*out = utime + stime;
	return true;
}

// "-2", "-3" ... on a name the process already has, so that two threads of the
// same name are two series.
static void unique_thread_name(unsigned daemon, char *name)
{
	char base[THREAD_NAME];
	snprintf(base, sizeof base, "%s", name);
	for (unsigned copy = 2; copy < 100u; ++copy) {
		bool clash = false;
		for (unsigned k = 0; k < n_threads && !clash; ++k) {
			clash = threads[k].daemon == daemon && strcmp(threads[k].name, name) == 0;
		}
		if (!clash) {
			return;
		}
		snprintf(name, THREAD_NAME, "%.24s-%u", base, copy);
	}
}

struct task_walk {
	unsigned daemon;
	uint32_t pid;
};

static void add_thread(uint32_t tid, void *arg)
{
	const struct task_walk *w = arg;
	char comm[32], stat[1024];
	if (n_threads >= MAX_THREADS || !tm_read_linef(comm, sizeof comm, "/proc/%u/task/%u/comm", w->pid, tid) ||
	    tm_readf(stat, sizeof stat, "/proc/%u/task/%u/stat", w->pid, tid) < 0) {
		return;
	}
	struct thread *t = &threads[n_threads];
	if (!stat_cpu_ticks(stat, &t->cpu_ticks)) {
		return;
	}
	t->daemon = w->daemon;
	t->tid = tid;
	tm_label_text(t->name, sizeof t->name, comm);
	++n_threads;
}

// Threads in TID order, so that two threads of one name keep their "-2"
// from one build to the next whatever order the kernel lists them in.
static void sort_and_name(unsigned first)
{
	for (unsigned i = first + 1; i < n_threads; ++i) {
		struct thread t = threads[i];
		unsigned j = i;
		for (; j > first && threads[j - 1].tid > t.tid; --j) {
			threads[j] = threads[j - 1];
		}
		threads[j] = t;
	}
	unsigned all = n_threads;
	for (unsigned k = first; k < all; ++k) {
		// a name is checked only against the threads named before it
		n_threads = k;
		unique_thread_name(threads[k].daemon, threads[k].name);
	}
	n_threads = all;
}

static void find_threads(void)
{
	n_threads = 0;
	for (unsigned d = 0; d < DAEMONS; ++d) {
		if (daemon_pid[d] == 0u) {
			continue;
		}
		char dir[64];
		snprintf(dir, sizeof dir, "/proc/%u/task", daemon_pid[d]);
		struct task_walk w = {d, daemon_pid[d]};
		unsigned first = n_threads;
		tm_each_number(dir, add_thread, &w);
		sort_and_name(first);
	}
}

// ---- the families ----------------------------------------------------------------------

static void emit_threads(struct tm_body *b)
{
	tm_family(b, "board_thread_cpu_seconds_total", "counter");
	for (unsigned k = 0; k < n_threads; ++k) {
		tm_fixed(b, tm_ticks_ns(threads[k].cpu_ticks), 9, "process=\"%s\",thread=\"%s\"", daemons[threads[k].daemon],
			 threads[k].name);
	}
}

static void emit_resident(struct tm_body *b)
{
	long page = sysconf(_SC_PAGESIZE);
	tm_family(b, "board_process_resident_bytes", "gauge");
	for (unsigned d = 0; d < DAEMONS; ++d) {
		char statm[128];
		unsigned long size, resident;
		if (daemon_pid[d] == 0u || tm_readf(statm, sizeof statm, "/proc/%u/statm", daemon_pid[d]) < 0 ||
		    sscanf(statm, "%lu %lu", &size, &resident) != 2) {
			continue;
		}
		tm_u64(b, (uint64_t)resident * (uint64_t)page, "process=\"%s\"", daemons[d]);
	}
}

// nonvoluntary_ctxt_switches of a thread's status, as the media daemon's own
// 10 s readback reads it (src/rtc_poll.c).
static bool nonvoluntary(uint32_t pid, uint32_t tid, uint64_t *out)
{
	char status[2048];
	if (tm_readf(status, sizeof status, "/proc/%u/task/%u/status", pid, tid) < 0) {
		return false;
	}
	const char *p = strstr(status, "\nnonvoluntary_ctxt_switches:");
	if (p == NULL) {
		return false;
	}
	*out = strtoull(p + strlen("\nnonvoluntary_ctxt_switches:"), NULL, 10);
	return true;
}

// A loop with several threads of its name (none today) is summed.
static void emit_loop_preemptions(struct tm_body *b)
{
	tm_family(b, "board_loop_preemptions_total", "counter");
	for (unsigned l = 0; l < LOOPS; ++l) {
		uint64_t sum = 0;
		bool found = false;
		for (unsigned k = 0; k < n_threads; ++k) {
			uint64_t n;
			const struct thread *t = &threads[k];
			if (t->daemon == MEDIAD && strncmp(t->name, loop_threads[l][0], strlen(loop_threads[l][0])) == 0 &&
			    nonvoluntary(daemon_pid[MEDIAD], t->tid, &n)) {
				sum += n;
				found = true;
			}
		}
		if (found) {
			tm_u64(b, sum, "loop=\"%s\"", loop_threads[l][1]);
		}
	}
}

void tm_collect_daemons(struct tm_body *b)
{
	find_daemons();
	find_threads();
	emit_threads(b);
	emit_resident(b);
	emit_loop_preemptions(b);
}
