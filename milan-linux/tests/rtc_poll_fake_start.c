// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// rtc_poll_fake_start.c - src/rtc_poll.c for milan-mediad -Z on a veth in a user namespace
// (tests/run-netns-loops-fallback.sh): all of it but the driver's part of the start (the map, the flag, the NAPIs'
// settings, the threads moved and raised), which a veth does not have, and the check of the CPUs' isolation. The netdev family's answers are
// fake_netdev.h's, read from the file AVB_FAKE_NAPI at each queue read: "<NAPI> <thread> <policy> <priority> <err>"
// for the talker's queue, err a -errno its NAPI reads fail with (0: none); the listener's NAPI 12 on a thread at
// FIFO 68. The start's own reads from AVB_FAKE_NAPI_START instead, when set. Linked with --wrap=xsk_set_busy and
// --wrap=pthread_attr_setinheritsched: no busy mode on a veth, no real-time priority in the namespace.
// For tests/run-netns-loops-stop.sh it says on stderr which loops still run, and how many AF_XDP sockets are open, at
// each rtc_poll_stop and when a housekeeping thread gets its priority back (the talker's NAPI thread, recorded as
// raised), and whether the listener still runs when the talker closes its socket (--wrap=xsk_close). AVB_FAKE_FAULT
// names what goes wrong at the start: "checks", rtc_poll_start fails; "busy", no socket takes busy mode; "sigterm", a
// SIGTERM comes during rtc_poll_start; "talker", its thread is not created (--wrap=talker_start).

#define _GNU_SOURCE
#include "fake_netdev.h"
#define rtc_poll_socket_prepare real_socket_prepare
#define rtc_poll_start real_start
#define rtc_poll_isolated real_isolated
#define rtc_poll_stop real_stop
#define sched_setscheduler fake_setscheduler
static int fake_setscheduler(pid_t pid, int policy, const struct sched_param *sp);
#include "../src/rtc_poll.c"
#undef rtc_poll_socket_prepare
#undef rtc_poll_start
#undef rtc_poll_isolated
#undef rtc_poll_stop

#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/prctl.h>

#include "../src/talker.h"

int rtc_poll_socket_prepare(const char *ifname, int xsk_tx, void (*log)(int level, const char *fmt, ...));
int rtc_poll_start(const struct rtc_poll_cfg *cfg);
bool rtc_poll_isolated(int tx_cpu, int rx_cpu, void (*log)(int level, const char *fmt, ...));
void rtc_poll_stop(void);
void __real_xsk_close(struct xsk *x);
void __wrap_xsk_close(struct xsk *x);
int __real_talker_start(struct talker *tk, const struct talker_cfg *cfg);
int __wrap_talker_start(struct talker *tk, const struct talker_cfg *cfg);
unsigned __wrap_xsk_set_busy(struct xsk *x, bool on);
int __wrap_pthread_attr_setinheritsched(pthread_attr_t *a, int inherit);

static bool fault(const char *name)
{
	const char *f = getenv("AVB_FAKE_FAULT");
	return f != NULL && strcmp(f, name) == 0;
}

static void load_from(const char *path)
{
	FILE *f = fopen(path, "r");
	unsigned id = 0;
	int pid = 0, policy = 0, prio = 0, err = -EIO;
	if (f != NULL) {
		if (fscanf(f, "%u %d %d %d %d", &id, &pid, &policy, &prio, &err) != 5) {
			err = -EIO;
		}
		fclose(f);
	}
	F.q[0] = (struct fake_napi){.id = id, .pid = pid, .policy = policy, .prio = prio};
	F.q[1] = (struct fake_napi){.id = 12, .pid = getppid(), .policy = SCHED_FIFO, .prio = 68};
	F.napi_err = err;
}

static void fake_load(void)
{
	load_from(getenv("AVB_FAKE_NAPI"));
}

// a host's CPUs are not isolated
bool rtc_poll_isolated(int tx_cpu, int rx_cpu, void (*log)(int level, const char *fmt, ...))
{
	(void)tx_cpu;
	(void)rx_cpu;
	(void)log;
	return true;
}

int rtc_poll_socket_prepare(const char *ifname, int xsk_tx, void (*log)(int level, const char *fmt, ...))
{
	(void)ifname;
	(void)xsk_tx;
	S.cfg.log = log;
	return 0;
}

// what start_sockets checks and reads, then its end (sockets_on); the listener has no AF_XDP socket here (no XDP
// program without root), its busy mode answered
int rtc_poll_start(const struct rtc_poll_cfg *cfg)
{
	S.cfg = *cfg;
	S.tick = 0;
	S.sockets = true;
	S.renumbered = S.fb_known = S.fb_placed = false;
	S.fb_unread = "none yet";
	S.fb_err = 0;
	const char *first = getenv("AVB_FAKE_NAPI_START");
	F.load = fake_load;
	load_from(first != NULL ? first : getenv("AVB_FAKE_NAPI"));
	for (unsigned i = 0; i < 2u; ++i) {
		S.sl[i].napi = F.q[i].id;
		S.sl[i].napi_pid = F.q[i].pid;
	}
	// as hk_raise leaves one
	S.hk[0] = (struct hk){.pid = F.q[0].pid, .policy = SCHED_OTHER};
	S.n_hk = comm_of(S.hk[0].pid, S.hk[0].comm, sizeof S.hk[0].comm) == 0;
	if (fault("checks")) {
		return fail("a check made to fail", -EIO);
	}
	atomic_store(&cfg->loops[1]->busy, LOOP_BUSY_YES);
	sockets_on(cfg, "none (a veth)");
	if (fault("sigterm")) {
		(void)kill(getpid(), SIGTERM);
	}
	return 0;
}

// a thread of this process by its name: milan-mediad has one of each loop's. Gone from /proc a moment after its join
static bool runs(const char *name)
{
	bool found = true;
	for (unsigned i = 0; i < 100u && found; ++i) {
		found = false;
		DIR *d = opendir("/proc/self/task");
		for (struct dirent *e; d != NULL && (e = readdir(d)) != NULL;) {
			char comm[20];
			pid_t tid = (pid_t)atoi(e->d_name);
			found = found || (tid > 0 && comm_of(tid, comm, sizeof comm) == 0 && strcmp(comm, name) == 0);
		}
		if (d != NULL) {
			closedir(d);
		}
		if (found) {
			nanosleep(&(struct timespec){0, 10000000}, NULL);
		}
	}
	return found;
}

static void look(const char *what)
{
	bool talker = runs("milan-talker"), listener = runs("milan-listener");
	unsigned open = 0;
	for (int fd = 0; fd < 1024; ++fd) {
		int domain = 0;
		socklen_t len = sizeof domain;
		open += getsockopt(fd, SOL_SOCKET, SO_DOMAIN, &domain, &len) == 0 && domain == AF_XDP;
	}
	fprintf(stderr, "%s %s: talker %s, listener %s, %u AF_XDP sockets open\n", what,
		talker || listener || open != 0u ? "TOO EARLY" : "after the loops", talker ? "runs" : "ended",
		listener ? "runs" : "ended", open);
}

void rtc_poll_stop(void)
{
	look("given back");
	real_stop();
}

static int fake_setscheduler(pid_t pid, int policy, const struct sched_param *sp)
{
	(void)pid;
	(void)policy;
	(void)sp;
	look("housekeeping lowered");
	return 0;
}

void __wrap_xsk_close(struct xsk *x)
{
	char comm[16] = "";
	(void)prctl(PR_GET_NAME, comm);
	if (x != NULL && strcmp(comm, "milan-talker") == 0) {
		bool listener = runs("milan-listener");
		fprintf(stderr, "talker's socket closed %s: listener %s\n", listener ? "TOO EARLY" : "after the loops",
			listener ? "runs" : "ended");
	}
	__real_xsk_close(x);
}

int __wrap_talker_start(struct talker *tk, const struct talker_cfg *cfg)
{
	return fault("talker") ? EAGAIN : __real_talker_start(tk, cfg);
}

unsigned __wrap_xsk_set_busy(struct xsk *x, bool on)
{
	(void)x;
	return on && !fault("busy") ? 1u : 0u;
}

int __wrap_pthread_attr_setinheritsched(pthread_attr_t *a, int inherit)
{
	(void)a;
	(void)inherit;
	return 0;
}
