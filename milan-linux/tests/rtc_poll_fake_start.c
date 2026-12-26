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

#define _GNU_SOURCE
#include "fake_netdev.h"
#define rtc_poll_socket_prepare real_socket_prepare
#define rtc_poll_start real_start
#define rtc_poll_isolated real_isolated
#include "../src/rtc_poll.c"
#undef rtc_poll_socket_prepare
#undef rtc_poll_start
#undef rtc_poll_isolated

#include <stdio.h>
#include <stdlib.h>

int rtc_poll_socket_prepare(const char *ifname, int xsk_tx, void (*log)(int level, const char *fmt, ...));
int rtc_poll_start(const struct rtc_poll_cfg *cfg);
bool rtc_poll_isolated(int tx_cpu, int rx_cpu, void (*log)(int level, const char *fmt, ...));
unsigned __wrap_xsk_set_busy(struct xsk *x, bool on);
int __wrap_pthread_attr_setinheritsched(pthread_attr_t *a, int inherit);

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
	atomic_store(&cfg->loops[1]->busy, LOOP_BUSY_YES);
	sockets_on(cfg, "none (a veth)");
	return 0;
}

unsigned __wrap_xsk_set_busy(struct xsk *x, bool on)
{
	(void)x;
	return on ? 1u : 0u;
}

int __wrap_pthread_attr_setinheritsched(pthread_attr_t *a, int inherit)
{
	(void)a;
	(void)inherit;
	return 0;
}
