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
// For tests/run-netns-loops-stop.sh it notes every thread that talker_start and listener_start create, and its join
// (--wrap of those two, pthread_create and pthread_join). On stderr it says, without waiting for anything: at each
// rtc_poll_stop, and when a housekeeping thread gets its priority back (the talker's NAPI thread, recorded as raised),
// how many of those threads are not joined yet and how many AF_XDP sockets are open; and at the first join whether both
// loops had been asked to stop. AVB_FAKE_FAULT names what goes wrong at the start: "checks", rtc_poll_start fails;
// "busy", no socket takes busy mode; "sigterm", a SIGTERM comes during rtc_poll_start; "talker", its thread is not
// created; "confined", no thread may change its CPUs once it runs (--wrap=sched_setaffinity).
// It also says which CPUs the first thread may run on when it starts, and the last one when main has returned.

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

#include "../src/listener.h"
#include "../src/talker.h"

int rtc_poll_socket_prepare(const char *ifname, int xsk_tx, void (*log)(int level, const char *fmt, ...));
int rtc_poll_start(const struct rtc_poll_cfg *cfg);
bool rtc_poll_isolated(int tx_cpu, int rx_cpu, void (*log)(int level, const char *fmt, ...));
void rtc_poll_stop(void);
int __real_talker_start(struct talker *tk, const struct talker_cfg *cfg);
int __wrap_talker_start(struct talker *tk, const struct talker_cfg *cfg);
int __real_listener_start(struct listener *ls, const struct listener_cfg *cfg);
int __wrap_listener_start(struct listener *ls, const struct listener_cfg *cfg);
int __real_pthread_create(pthread_t *t, const pthread_attr_t *a, void *(*fn)(void *), void *arg);
int __wrap_pthread_create(pthread_t *t, const pthread_attr_t *a, void *(*fn)(void *), void *arg);
int __real_pthread_join(pthread_t t, void **ret);
int __wrap_pthread_join(pthread_t t, void **ret);
unsigned __wrap_xsk_set_busy(struct xsk *x, bool on);
int __wrap_pthread_attr_setinheritsched(pthread_attr_t *a, int inherit);
int __real_sched_setaffinity(pid_t pid, size_t size, const cpu_set_t *cpus);
int __wrap_sched_setaffinity(pid_t pid, size_t size, const cpu_set_t *cpus);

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

// the threads the two loops' starts created: main creates and joins them all
enum { TALKER, LISTENER, NONE };
static struct {
	pthread_t thread;
	int of;
	bool joined;
} made[16];
static unsigned n_made;
static _Thread_local int starting = NONE;
static struct talker *talker;           // NULL until its start succeeded
static struct listener *listener;
static bool any_joined;

static void look(const char *what)
{
	unsigned left[2] = {0}, open = 0;
	for (unsigned i = 0; i < n_made; ++i) {
		left[made[i].of] += !made[i].joined;
	}
	for (int fd = 0; fd < 1024; ++fd) {
		int domain = 0;
		socklen_t len = sizeof domain;
		open += getsockopt(fd, SOL_SOCKET, SO_DOMAIN, &domain, &len) == 0 && domain == AF_XDP;
	}
	fprintf(stderr, "%s %s: not joined: %u of the talker's threads, %u of the listener's; %u AF_XDP sockets open\n",
		what, left[TALKER] + left[LISTENER] + open != 0u ? "TOO EARLY" : "after the loops", left[TALKER],
		left[LISTENER], open);
}

int __wrap_pthread_create(pthread_t *t, const pthread_attr_t *a, void *(*fn)(void *), void *arg)
{
	int rc = __real_pthread_create(t, a, fn, arg);
	if (rc == 0 && starting != NONE) {
		if (n_made == sizeof made / sizeof made[0]) {
			abort();
		}
		made[n_made].thread = *t;
		made[n_made++].of = starting;
	}
	return rc;
}

int __wrap_pthread_join(pthread_t t, void **ret)
{
	unsigned i = 0;
	while (i < n_made && (made[i].joined || !pthread_equal(made[i].thread, t))) {
		++i;
	}
	if (i < n_made && !any_joined) {
		bool tk = talker == NULL || atomic_load(&talker->stop), ls = listener == NULL || atomic_load(&listener->stop);
		any_joined = true;
		fprintf(stderr, "first join %s: talker %s, listener %s\n", tk && ls ? "with both asked" : "TOO EARLY",
			tk ? "asked" : "not asked", ls ? "asked" : "not asked");
	}
	int rc = __real_pthread_join(t, ret);
	if (i < n_made && rc == 0) {
		made[i].joined = true;
	}
	return rc;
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

int __wrap_talker_start(struct talker *tk, const struct talker_cfg *cfg)
{
	starting = TALKER;
	int rc = fault("talker") ? EAGAIN : __real_talker_start(tk, cfg);
	starting = NONE;
	talker = rc == 0 ? tk : NULL;
	return rc;
}

int __wrap_listener_start(struct listener *ls, const struct listener_cfg *cfg)
{
	starting = LISTENER;
	int rc = __real_listener_start(ls, cfg);
	starting = NONE;
	listener = rc == 0 ? ls : NULL;
	return rc;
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

// a thread that moves itself (pid 0) is the last one, at the end
int __wrap_sched_setaffinity(pid_t pid, size_t size, const cpu_set_t *cpus)
{
	if (pid == 0) {
		look("moved");
	}
	if (fault("confined")) {
		errno = EPERM;
		return -1;
	}
	return __real_sched_setaffinity(pid, size, cpus);
}

static void say_cpus(const char *thread)
{
	cpu_set_t cpus;
	int first = 0;
	if (sched_getaffinity(0, sizeof cpus, &cpus) != 0) {
		abort();
	}
	while (!CPU_ISSET(first, &cpus)) {
		++first;
	}
	fprintf(stderr, "%s thread: %d CPU(s), from CPU %d\n", thread, CPU_COUNT(&cpus), first);
}

__attribute__((constructor)) static void started(void)
{
	say_cpus("first");
}

__attribute__((destructor)) static void ending(void)
{
	say_cpus("last");
}
