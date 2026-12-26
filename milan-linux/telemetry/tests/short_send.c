// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// short_send.c - a kernel that takes less than it is given, linked into the
// daemon with --wrap=send,sendmsg,ioctl,getsockopt,recv,__recv_chk
// (milan-telemetryd-short, make check). A compiler that fortifies the build
// (_FORTIFY_SOURCE, on by default in some distributions) turns a recv into
// a buffer whose size it knows into __recv_chk: both are wrapped alike.
//
// What a slow or busy link does to the daemon, on demand:
//   TM_SHORT_SEND=N     each call takes N bytes at most
//   TM_SHORT_SEND=iov   each sendmsg takes its first part only: every cut
//                       falls on a boundary between head, body and tail
//   TM_SHORT_EAGAIN=K   every Kth call takes nothing and says EAGAIN
//   TM_SHORT_EPIPE=N    the Nth sendmsg fails with EPIPE, as for a client
//                       gone in the middle of its answer
//   TM_SHORT_SNDBUF=B   each socket sent on asks for a send buffer of B
//                       bytes first (SO_SNDBUF): with a client that does
//                       not read, an answer then stays in the middle of its
//                       sending, never all queued and shut
//   TM_SOCKET_TIMELINE=M,M,...
//                       what a draining answer's looks find, moment by
//                       moment: each read of the TCP state or of the send
//                       queue takes the next moment, a read of SO_ERROR the
//                       one the next of those will take. Past the last, the
//                       real socket. A moment is open/QUEUE or closed/QUEUE,
//                       then /ERRNO for an error the socket holds. One
//                       draining answer at a time: the moments are shared.
//   TM_SHORT_PEEK_STOP=1
//                       the daemon stops itself (SIGSTOP) just before its
//                       first recv with MSG_PEEK, its first look at a reading
//                       client in a CPU pause: the test queues bytes, then
//                       lets it go on, as after a preemption there
//   TM_SHORT_ETHTOOL=NAME=VALUE,NAME=VALUE,...
//                       the driver's counters eth0 answers with
//                       (ETHTOOL_GSSET_INFO, GSTRINGS, GSTATS), instead of
//                       the host's own; with "many", more than the daemon
//                       takes; with "fail", a refusal. Lists with a ';'
//                       between them serve one reading each, the last one
//                       every reading after it. A list after "no-names," or
//                       "no-values," gives none to that request, as when the
//                       driver's counters change in the middle of a reading.
//                       No other device has counters
//   TM_SHORT_READ_STOP=TEXT
//                       the daemon stops itself just after its first recv
//                       that reads a request starting with TEXT, before it
//                       acts on it: the test queues bytes for the others
//                       while that turn is held
// The test then checks that every answer and refusal still arrives whole,
// that a failed answer does not hold up the next one, and that a drain ends
// as its moments say: the order of two reads, a race on a real socket, is
// then the same each run.

#define _GNU_SOURCE
#include <errno.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <linux/ethtool.h>
#include <linux/sockios.h>
#include <net/if.h>
#include <signal.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/uio.h>

ssize_t __real_send(int fd, const void *buf, size_t len, int flags);
ssize_t __real_sendmsg(int fd, const struct msghdr *msg, int flags);
ssize_t __wrap_send(int fd, const void *buf, size_t len, int flags);
ssize_t __wrap_sendmsg(int fd, const struct msghdr *msg, int flags);
// as libc declares them: ioctl takes its argument as a variadic one
int __real_ioctl(int fd, unsigned long request, ...);
int __wrap_ioctl(int fd, unsigned long request, ...);
int __real_getsockopt(int fd, int level, int name, void *restrict value, socklen_t *restrict len);
int __wrap_getsockopt(int fd, int level, int name, void *restrict value, socklen_t *restrict len);
ssize_t __real_recv(int fd, void *buf, size_t len, int flags);
ssize_t __wrap_recv(int fd, void *buf, size_t len, int flags);
ssize_t __real___recv_chk(int fd, void *buf, size_t len, size_t buflen, int flags);
ssize_t __wrap___recv_chk(int fd, void *buf, size_t len, size_t buflen, int flags);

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

// TM_SHORT_SNDBUF: the send buffer asked for before each send. The kernel
// takes it as a bound: a buffer of its own minimum at the least.
static void small_buffer(int fd)
{
	int bytes = (int)env_number("TM_SHORT_SNDBUF");
	if (bytes != 0) {
		setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &bytes, sizeof(bytes));
	}
}

ssize_t __wrap_send(int fd, const void *buf, size_t len, int flags)
{
	small_buffer(fd);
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
	small_buffer(fd);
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

// ---- the socket timeline (TM_SOCKET_TIMELINE) ----------------------------------------------

#define MOMENTS_MAX 16

struct moment {
	bool closed;            // TCP_CLOSE, or else FIN_WAIT1: an answer's socket after its shutdown
	int queued;             // the bytes SIOCOUTQ finds
	int error;              // what SO_ERROR reads: 0, or an errno
};

static struct moment timeline[MOMENTS_MAX];
static int moments = -1;        // -1: the variable not read yet
static int moment_at;

// One moment, "open/QUEUE" or "closed/QUEUE", then "/ERRNO" or nothing: its
// length, or 0 when it is none of these.
static int read_moment(const char *text, struct moment *m)
{
	char state[8];
	int used = 0;
	*m = (struct moment){0};
	if (sscanf(text, "%7[a-z]/%d%n", state, &m->queued, &used) != 2 || used == 0) {
		return 0;
	}
	int more = 0;
	if (text[used] == '/' && sscanf(text + used, "/%d%n", &m->error, &more) != 1) {
		return 0;
	}
	m->closed = strcmp(state, "closed") == 0;
	return strcmp(state, "open") == 0 || m->closed ? used + more : 0;
}

// A timeline the test got wrong ends the daemon at once: a test that read
// the real socket instead would pass or fail for another reason.
static void read_timeline(void)
{
	const char *text = getenv("TM_SOCKET_TIMELINE");
	moments = 0;
	while (text != NULL && *text != '\0') {
		int used = moments < MOMENTS_MAX ? read_moment(text, &timeline[moments]) : 0;
		if (used == 0 || (text[used] != ',' && text[used] != '\0')) {
			fprintf(stderr, "short_send: TM_SOCKET_TIMELINE: bad moment at \"%s\"\n", text);
			abort();
		}
		++moments;
		text += used + (text[used] == ',');
	}
}

// The moment the next read takes, or NULL past the last: the real socket.
static const struct moment *next_moment(void)
{
	if (moments < 0) {
		read_timeline();
	}
	return moment_at < moments ? &timeline[moment_at] : NULL;
}

// ---- the driver's counters (TM_SHORT_ETHTOOL) ----------------------------------------------

// The list of the reading under way: each reading starts with a request for
// the number of counters.
static const char *reading(const char *script, bool starts)
{
	static char list[8192];
	static unsigned started;
	started += starts ? 1u : 0u;
	for (unsigned k = 1; k < started && strchr(script, ';') != NULL; ++k) {
		script = strchr(script, ';') + 1;
	}
	size_t n = strcspn(script, ";");
	if (n >= sizeof list) {
		fprintf(stderr, "short_send: TM_SHORT_ETHTOOL: a list over %zu bytes\n", sizeof list);
		abort();
	}
	memcpy(list, script, n);
	list[n] = '\0';
	return list;
}

// Counter k of the list: its name and value. False past the last.
static bool scripted_counter(const char *text, unsigned k, char name[ETH_GSTRING_LEN], unsigned long long *value)
{
	for (; k > 0 && text != NULL; --k) {
		text = strchr(text, ',');
		text = text != NULL ? text + 1 : NULL;
	}
	memset(name, 0, ETH_GSTRING_LEN);
	return text != NULL && sscanf(text, "%31[A-Za-z0-9_]=%llu", name, value) == 2;
}

static uint32_t scripted_count(const char *text)
{
	char name[ETH_GSTRING_LEN];
	unsigned long long value;
	uint32_t n = 0;
	if (strcmp(text, "many") == 0) {
		return 100000;
	}
	while (scripted_counter(text, n, name, &value)) {
		++n;
	}
	return n;
}

// True, and text past the word, when it starts with it.
static bool skip_word(const char **text, const char *word)
{
	if (strncmp(*text, word, strlen(word)) != 0) {
		return false;
	}
	*text += strlen(word);
	return true;
}

// As the kernel does it: the number of counters is the driver's, and a
// request for another number of them gets none.
static int scripted_ethtool(const char *script, const char *dev, void *data)
{
	if (strcmp(dev, "eth0") != 0) {
		errno = ENODEV;
		return -1;
	}
	const char *text = reading(script, *(const uint32_t *)data == ETHTOOL_GSSET_INFO);
	if (strcmp(text, "fail") == 0) {
		errno = EOPNOTSUPP;
		return -1;
	}
	bool names = !skip_word(&text, "no-names,"), values = !skip_word(&text, "no-values,");
	uint32_t n = scripted_count(text);
	char name[ETH_GSTRING_LEN];
	unsigned long long value = 0;
	switch (*(const uint32_t *)data) {
	case ETHTOOL_GSSET_INFO:
		((struct ethtool_sset_info *)data)->data[0] = n;
		return 0;
	case ETHTOOL_GSTRINGS: {
		struct ethtool_gstrings *s = data;
		s->len = names && s->len == n ? n : 0;
		for (uint32_t k = 0; k < s->len && scripted_counter(text, k, name, &value); ++k) {
			memcpy(s->data + k * ETH_GSTRING_LEN, name, ETH_GSTRING_LEN);
		}
		return 0;
	}
	case ETHTOOL_GSTATS: {
		struct ethtool_stats *s = data;
		s->n_stats = values && s->n_stats == n ? n : 0;
		for (uint32_t k = 0; k < s->n_stats && scripted_counter(text, k, name, &value); ++k) {
			s->data[k] = value;
		}
		return 0;
	}
	default:
		errno = EOPNOTSUPP;
		return -1;
	}
}

// The daemon's ioctls, each with its argument's own type, as the caller
// passed it: SIOCGIFADDR and SIOCETHTOOL a struct ifreq *, SIOCOUTQ and
// FIONREAD an int *. The driver's counters and the send queue are scripted.
// Any other request is a new call this wrapper does not know the argument of:
// it stops the daemon.
int __wrap_ioctl(int fd, unsigned long request, ...)
{
	va_list args;
	va_start(args, request);
	if (request == SIOCGIFADDR || request == SIOCETHTOOL) {
		struct ifreq *ifr = va_arg(args, struct ifreq *);
		va_end(args);
		const char *counters = request == SIOCETHTOOL ? getenv("TM_SHORT_ETHTOOL") : NULL;
		return counters != NULL ? scripted_ethtool(counters, ifr->ifr_name, ifr->ifr_data) : __real_ioctl(fd, request, ifr);
	}
	if (request != SIOCOUTQ && request != FIONREAD) {
		va_end(args);
		fprintf(stderr, "short_send: ioctl request %#lx: its argument's type is not known here\n", request);
		abort();
	}
	int *count = va_arg(args, int *);
	va_end(args);
	const struct moment *m = request == SIOCOUTQ ? next_moment() : NULL;
	if (m == NULL) {
		return __real_ioctl(fd, request, count);
	}
	*count = m->queued;
	++moment_at;
	return 0;
}

// SO_ERROR and the TCP state are scripted; the rest of TCP_INFO, and every
// other option, is the real socket's.
int __wrap_getsockopt(int fd, int level, int name, void *restrict value, socklen_t *restrict len)
{
	const struct moment *m = next_moment();
	if (m != NULL && level == SOL_SOCKET && name == SO_ERROR) {
		*(int *)value = m->error;
		*len = sizeof(int);
		return 0;
	}
	int rc = __real_getsockopt(fd, level, name, value, len);
	if (m != NULL && level == IPPROTO_TCP && name == TCP_INFO) {
		((struct tcp_info *)value)->tcpi_state = m->closed ? TCP_CLOSE : TCP_FIN_WAIT1;
		++moment_at;
		return 0;
	}
	return rc;
}

// ---- TM_SHORT_PEEK_STOP, TM_SHORT_READ_STOP: a preemption at a chosen place, once each -----

static bool peek_stopped, read_stopped;

static void before_recv(int flags)
{
	if ((flags & MSG_PEEK) && !peek_stopped && env_number("TM_SHORT_PEEK_STOP") != 0) {
		peek_stopped = true;
		raise(SIGSTOP);
	}
}

static ssize_t after_recv(const void *buf, ssize_t n, int flags)
{
	const char *text = getenv("TM_SHORT_READ_STOP");
	if (!(flags & MSG_PEEK) && !read_stopped && text != NULL && n >= (ssize_t)strlen(text) &&
	    memcmp(buf, text, strlen(text)) == 0) {
		read_stopped = true;
		raise(SIGSTOP);
	}
	return n;
}

ssize_t __wrap_recv(int fd, void *buf, size_t len, int flags)
{
	before_recv(flags);
	return after_recv(buf, __real_recv(fd, buf, len, flags), flags);
}

// The real one still checks len against buflen: only the stops are added.
ssize_t __wrap___recv_chk(int fd, void *buf, size_t len, size_t buflen, int flags)
{
	before_recv(flags);
	return after_recv(buf, __real___recv_chk(fd, buf, len, buflen, flags), flags);
}
