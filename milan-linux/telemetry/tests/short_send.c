// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// short_send.c - a kernel that takes less than it is given, linked into the
// daemon with --wrap=send,sendmsg,ioctl (milan-telemetryd-short, make check).
//
// What a slow or busy link does to the daemon, on demand:
//   TM_SHORT_SEND=N     each call takes N bytes at most
//   TM_SHORT_SEND=iov   each sendmsg takes its first part only: every cut
//                       falls on a boundary between head, body and tail
//   TM_SHORT_EAGAIN=K   every Kth call takes nothing and says EAGAIN
//   TM_SHORT_EPIPE=N    the Nth sendmsg fails with EPIPE, as for a client
//                       gone in the middle of its answer
//   TM_SHORT_OUTQ_MS=N  a send queue read that finds bytes returns N ms
//                       late, as from a busy CPU: the client's last ACK
//                       and FIN overtake it
// The test then checks that every answer and refusal still arrives whole,
// and that a failed answer does not hold up the next one.

#define _GNU_SOURCE
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <linux/sockios.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/uio.h>

ssize_t __real_send(int fd, const void *buf, size_t len, int flags);
ssize_t __real_sendmsg(int fd, const struct msghdr *msg, int flags);
ssize_t __wrap_send(int fd, const void *buf, size_t len, int flags);
ssize_t __wrap_sendmsg(int fd, const struct msghdr *msg, int flags);
int __real_ioctl(int fd, unsigned long request, void *arg);
int __wrap_ioctl(int fd, unsigned long request, void *arg);

static unsigned long calls;
static unsigned long sendmsg_calls;

static unsigned long env_number(const char *name)
{
	const char *v = getenv(name);
	return v != NULL ? strtoul(v, NULL, 10) : 0;
}

static bool by_part(void)
{
	const char *v = getenv("TM_SHORT_SEND");
	return v != NULL && strcmp(v, "iov") == 0;
}

// True when this call is the one in K that takes nothing.
static bool refused_now(void)
{
	unsigned long every = env_number("TM_SHORT_EAGAIN");
	++calls;
	if (every != 0 && calls % every == 0) {
		errno = EAGAIN;
		return true;
	}
	return false;
}

static size_t cap(size_t len)
{
	unsigned long most = env_number("TM_SHORT_SEND");
	return most != 0 && most < len ? most : len;
}

ssize_t __wrap_send(int fd, const void *buf, size_t len, int flags)
{
	if (refused_now()) {
		return -1;
	}
	return __real_send(fd, buf, by_part() ? len : cap(len), flags);
}

// True when this sendmsg is the one that fails as if the client had gone.
static bool broken_now(void)
{
	unsigned long nth = env_number("TM_SHORT_EPIPE");
	if (nth != 0 && ++sendmsg_calls == nth) {
		errno = EPIPE;
		return true;
	}
	return false;
}

ssize_t __wrap_sendmsg(int fd, const struct msghdr *msg, int flags)
{
	if (broken_now() || refused_now()) {
		return -1;
	}
	struct iovec parts[8];
	struct msghdr cut = *msg;
	size_t left = by_part() ? msg->msg_iov[0].iov_len : cap(SIZE_MAX);
	size_t n = 0;
	for (size_t k = 0; k < msg->msg_iovlen && k < 8 && left > 0; ++k) {
		size_t len = msg->msg_iov[k].iov_len < left ? msg->msg_iov[k].iov_len : left;
		parts[n++] = (struct iovec){msg->msg_iov[k].iov_base, len};
		left -= len;
	}
	cut.msg_iov = parts;
	cut.msg_iovlen = n;
	return __real_sendmsg(fd, &cut, flags);
}

// The daemon's ioctls take one pointer at most: SIOCOUTQ and FIONREAD.
int __wrap_ioctl(int fd, unsigned long request, void *arg)
{
	int rc = __real_ioctl(fd, request, arg);
	unsigned long late = env_number("TM_SHORT_OUTQ_MS");
	if (rc == 0 && request == SIOCOUTQ && late != 0 && *(int *)arg > 0) {
		struct timespec ts = {(time_t)(late / 1000), (long)(late % 1000) * 1000000L};
		nanosleep(&ts, NULL);
	}
	return rc;
}
