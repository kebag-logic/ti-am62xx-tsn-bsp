// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// fake_netdev.h - the kernel's side of what socket mode's fallback check reads (rtc_poll.c fallback_check),
// included before src/rtc_poll.c: the netdev family's answers to its netlink requests (send and recv), and the
// two NAPI threads' scheduler reads. RX queue 3 (milan-mediad -x 3,2) has F.q[0], the talker's NAPI, RX queue 2
// F.q[1], the listener's. A thread that is neither NAPI's is read for real.

#ifndef MILAN_FAKE_NETDEV_H
#define MILAN_FAKE_NETDEV_H

#include <errno.h>
#include <linux/genetlink.h>
#include <linux/netlink.h>
#include <sched.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>

struct fake_napi {
	uint32_t id;            // the NAPI on the queue, 0: none (the port closed)
	pid_t pid;              // its thread, 0: not threaded
	int policy, prio;       // the thread's
};

static struct {
	struct fake_napi q[2];
	int queue_err, napi_err, sched_err;     // a read of that kind fails with this -errno; 0: answered
	void (*load)(void);                     // called at each queue read, to take F from elsewhere; NULL: none
	char reply[1024];
	size_t len;
} F;

// rtc_poll.c's values (the netdev family's, linux/netdev.h)
enum { FAKE_QUEUE_GET = 10, FAKE_NAPI_GET = 11, FAKE_A_QUEUE_ID = 1, FAKE_A_QUEUE_TYPE = 3, FAKE_A_QUEUE_NAPI_ID = 4,
       FAKE_A_NAPI_ID = 2, FAKE_A_NAPI_PID = 4 };

// one reply of the netdev family: u32 attributes, n of them as {type, value}
static void fake_put(uint32_t seq, uint16_t type, const uint32_t (*a)[2], unsigned n)
{
	struct nlmsghdr *h = (struct nlmsghdr *)(F.reply + F.len);
	h->nlmsg_len = NLMSG_LENGTH(GENL_HDRLEN + n * NLA_ALIGN(NLA_HDRLEN + 4u));
	h->nlmsg_type = type;
	h->nlmsg_flags = 0;
	h->nlmsg_seq = seq;
	h->nlmsg_pid = 0;
	memset(NLMSG_DATA(h), 0, GENL_HDRLEN);
	char *at = (char *)NLMSG_DATA(h) + GENL_HDRLEN;
	for (unsigned i = 0; i < n; ++i, at += NLA_ALIGN(NLA_HDRLEN + 4u)) {
		struct nlattr *na = (struct nlattr *)at;
		na->nla_type = (uint16_t)a[i][0];
		na->nla_len = NLA_HDRLEN + 4u;
		memcpy(at + NLA_HDRLEN, &a[i][1], 4);
	}
	F.len += NLMSG_ALIGN(h->nlmsg_len);
}

// the end of a request's replies: NLMSG_DONE, or NLMSG_ERROR with err (0: an ack)
static void fake_end(uint32_t seq, uint16_t type, int err)
{
	struct nlmsghdr *h = (struct nlmsghdr *)(F.reply + F.len);
	memset(h, 0, NLMSG_SPACE(sizeof(struct nlmsgerr)));
	h->nlmsg_len = NLMSG_LENGTH(sizeof(struct nlmsgerr));
	h->nlmsg_type = type;
	h->nlmsg_seq = seq;
	((struct nlmsgerr *)NLMSG_DATA(h))->error = err;
	F.len += NLMSG_ALIGN(h->nlmsg_len);
}

static ssize_t fake_send(int fd, const void *buf, size_t len, int flags)
{
	(void)fd;
	(void)flags;
	const struct nlmsghdr *r = buf;
	const struct genlmsghdr *g = NLMSG_DATA(r);
	uint32_t arg = 0;
	memcpy(&arg, (const char *)g + GENL_HDRLEN + NLA_HDRLEN, sizeof arg);
	uint32_t seq = r->nlmsg_seq;
	F.len = 0;
	if (g->cmd == FAKE_QUEUE_GET) {
		if (F.load != NULL) {
			F.load();
		}
		if (F.queue_err != 0) {
			fake_end(seq, NLMSG_ERROR, F.queue_err);
			return (ssize_t)len;
		}
		for (unsigned i = 0; i < 2u; ++i) {
			const uint32_t a[3][2] = {{FAKE_A_QUEUE_ID, 3u - i}, {FAKE_A_QUEUE_TYPE, 0}, {FAKE_A_QUEUE_NAPI_ID, F.q[i].id}};
			fake_put(seq, r->nlmsg_type, a, F.q[i].id != 0u ? 3u : 2u);
		}
		fake_end(seq, NLMSG_DONE, 0);
	} else if (g->cmd == FAKE_NAPI_GET) {
		unsigned i = arg == F.q[0].id ? 0u : arg == F.q[1].id ? 1u : 2u;
		if (F.napi_err != 0 || i == 2u || arg == 0u) {
			fake_end(seq, NLMSG_ERROR, F.napi_err != 0 ? F.napi_err : -ENOENT);
			return (ssize_t)len;
		}
		const uint32_t a[2][2] = {{FAKE_A_NAPI_ID, arg}, {FAKE_A_NAPI_PID, (uint32_t)F.q[i].pid}};
		fake_put(seq, r->nlmsg_type, a, F.q[i].pid > 0 ? 2u : 1u);
	} else {
		fake_end(seq, NLMSG_ERROR, 0);
	}
	return (ssize_t)len;
}

static ssize_t fake_recv(int fd, void *buf, size_t len, int flags)
{
	(void)fd;
	(void)flags;
	if (F.len == 0u || F.len > len) {
		errno = EAGAIN;
		return -1;
	}
	memcpy(buf, F.reply, F.len);
	size_t n = F.len;
	F.len = 0;
	return (ssize_t)n;
}

static const struct fake_napi *fake_thread(pid_t pid)
{
	for (unsigned i = 0; i < 2u; ++i) {
		if (pid > 0 && F.q[i].pid == pid) {
			return &F.q[i];
		}
	}
	return NULL;
}

static int fake_getscheduler(pid_t pid)
{
	const struct fake_napi *t = fake_thread(pid);
	if (t == NULL) {
		return sched_getscheduler(pid);
	}
	if (F.sched_err != 0) {
		errno = -F.sched_err;
		return -1;
	}
	return t->policy;
}

static int fake_getparam(pid_t pid, struct sched_param *sp)
{
	const struct fake_napi *t = fake_thread(pid);
	if (t == NULL) {
		return sched_getparam(pid, sp);
	}
	if (F.sched_err != 0) {
		errno = -F.sched_err;
		return -1;
	}
	sp->sched_priority = t->prio;
	return 0;
}

#define send fake_send
#define recv fake_recv
#define sched_getscheduler fake_getscheduler
#define sched_getparam fake_getparam

#endif // MILAN_FAKE_NETDEV_H
