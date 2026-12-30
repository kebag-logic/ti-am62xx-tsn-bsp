// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// rtc_poll.c - run-to-completion polling of the AVB interface (rtc_poll.h).

#define _GNU_SOURCE
#include "rtc_poll.h"
#include "crc32.h"
#include "loop.h"
#include "proc_runs.h"
#include "xsk.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/ethtool.h>
#include <linux/genetlink.h>
#include <linux/io_uring.h>
#include <linux/netlink.h>
#include <linux/sockios.h>
#include <net/if.h>
#include <sched.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <syslog.h>
#include <time.h>
#include <unistd.h>

// The uapi this needs from kernels newer than some toolchains' headers
// (linux/netdev.h, linux/io_uring.h of 6.13 and later), by value.
#define NL_NETDEV_CMD_QUEUE_GET 10
#define NL_NETDEV_CMD_NAPI_GET 11
#define NL_NETDEV_CMD_NAPI_SET 14
#define NL_NETDEV_A_QUEUE_ID 1
#define NL_NETDEV_A_QUEUE_IFINDEX 2
#define NL_NETDEV_A_QUEUE_TYPE 3
#define NL_NETDEV_A_QUEUE_NAPI_ID 4
#define NL_NETDEV_QUEUE_TYPE_TX 1
#define NL_NETDEV_A_NAPI_ID 2
#define NL_NETDEV_A_NAPI_PID 4
#define NL_NETDEV_A_NAPI_DEFER_HARD_IRQS 5
#define NL_NETDEV_A_NAPI_GRO_FLUSH_TIMEOUT 6
#define NL_NETDEV_FAMILY_VERSION 1
#define IOU_REGISTER_NAPI 27
#define IOU_UNREGISTER_NAPI 28
#define IOU_NAPI_REGISTER_OP 0
#define IOU_NAPI_STATIC_ADD_ID 1
#define IOU_NAPI_TRACKING_STATIC 1
struct iou_napi {
	uint32_t busy_poll_to;
	uint8_t prefer_busy_poll;
	uint8_t opcode;
	uint8_t pad[2];
	uint32_t op_param;
	uint32_t resv;
};

#define POLL_PRIO 2             // the loop: below every other real-time thread on its core
#define HK_PRIO 3               // rcuc/N, ktimers/N, irq_work/N on the core: above the loop
#define DEFER_IRQS 2u
#define HOLDOFF_NS 200000u      // gro_flush_timeout (-Y): the loop's absence before the NAPI thread takes over
#define SQ_IDLE_MS (1u << 30)   // the SQPOLL thread's idle before it sleeps (12 days; the tick wakes it)
#define FLAG_NAME "combined-napi"
#ifndef MAP_PARAM
#define MAP_PARAM "/sys/module/ti_am65_cpsw_nuss/parameters/combined_napi_flows"
#endif
#define MAX_IDS (2 * RTC_POLL_MAX_Q)
#define MAX_HK 6                // rcuc, ktimers, irq_work of up to two CPUs

struct order {
	const struct rtc_poll_queues *q;
	const int *flow_of_tx;
	uint32_t *ids;
	unsigned n, max;
	bool rx_taken[RTC_POLL_MAX_Q];
};

static void order_add(struct order *o, uint32_t id)
{
	if (id == 0u || o->n >= o->max) {
		return;
	}
	for (unsigned i = 0; i < o->n; ++i) {
		if (o->ids[i] == id) {
			return;
		}
	}
	o->ids[o->n++] = id;
}

static void order_rx(struct order *o, int f)
{
	if (f < 0 || (unsigned)f >= o->q->n_rx || (unsigned)f >= RTC_POLL_MAX_Q || o->rx_taken[f]) {
		return;
	}
	order_add(o, o->q->rx[f]);
	o->rx_taken[f] = true;
}

// a TX channel: the RX flow serving it, or its own NAPI
static void order_tx(struct order *o, int t)
{
	if (t < 0 || (unsigned)t >= o->q->n_tx || (unsigned)t >= RTC_POLL_MAX_Q) {
		return;
	}
	int f = o->flow_of_tx != NULL ? o->flow_of_tx[t] : -1;
	if (f >= 0 && (unsigned)f < o->q->n_rx && (unsigned)f < RTC_POLL_MAX_Q) {
		order_add(o, o->q->rx[f]);
		o->rx_taken[f] = true;
	} else {
		order_add(o, o->q->tx[t]);
	}
}

unsigned rtc_poll_order(const struct rtc_poll_queues *q, const int *flow_of_tx, int xsk_tx, int xsk_rx,
			bool class_a_only, uint32_t *ids, unsigned max)
{
	struct order o = {.q = q, .flow_of_tx = flow_of_tx, .ids = ids, .max = max};
	order_tx(&o, xsk_tx);
	order_rx(&o, xsk_rx);
	if (!class_a_only) {
		for (int t = (int)q->n_tx - 1; t >= 0; --t) {
			order_tx(&o, t);
		}
		for (int f = (int)q->n_rx - 1; f >= 0; --f) {
			order_rx(&o, f);
		}
	}
	return o.n;
}

// ---- the state everything is put back from ----

struct moved {                  // a NAPI thread moved off the core
	pid_t pid;
	char comm[20];
	cpu_set_t was;
};
struct hk {                     // a housekeeping thread given SCHED_FIFO
	pid_t pid;
	char comm[20];
	int policy, prio;
};
struct napi_was {
	uint32_t id;
	uint32_t defer;
	uint64_t gro;
};

static struct {
	bool on;
	struct rtc_poll_cfg cfg;
	unsigned ifindex;
	int nl;                 // generic netlink socket
	uint16_t family;
	int ring;               // the io_uring, -1 for none
	volatile uint32_t *sq_flags;
	void *sq_map;
	size_t sq_map_len;
	pid_t sqp_tid;
	uint32_t ids[MAX_IDS];
	unsigned n_ids;
	struct napi_was napi[MAX_IDS];
	unsigned n_napi;
	struct moved moved[MAX_IDS];
	unsigned n_moved;
	struct hk hk[MAX_HK];
	unsigned n_hk;
	cpu_set_t away;         // the CPUs the NAPI threads leave: the polling core, or the loops'
	int hk_prio;            // rcuc, ktimers, irq_work there go to this SCHED_FIFO priority
	bool sockets;           // socket mode (rtc_poll.h)
	bool renumbered;        // a socket's queue has another NAPI than the one it polls
	bool fb_known, fb_placed;       // the talker's fallback found, and placed (fallback_check)
	const char *fb_unread;          // the last check that could not read: the step, and its errno (0: none)
	int fb_err;
	struct {
		uint32_t napi;          // the NAPI id the loop's socket polls
		pid_t napi_pid;         // its thread, the fallback (0: not threaded)
		uint64_t passes, vol, invol;
		bool ever, stalled;
		struct loop_snap snap;
		struct {                // the loop's per-pass record (loop_prof.h) at the last 10 s line
			bool said;      // its PMU line logged
			uint64_t passes, over[PROF_OVER], cycles, ticks, drops, pf_done, pf_skipped, syscalls;
			int lost;       // with stats: the errno of the run's first line not written, 0: none
			// with stats: the run's last graded bank, at the stop request, and the teardown's after it: each
			// one's number and its last pass (bank_log); 0: none. And the number of the last bank taken or
			// closed
			uint64_t end[4], seq;
		} pr;
	} sl[2];
	struct prof_file slow;  // the loops' slow passes
	bool ending;            // a loop with stats: its last lines and PROF_FILE's close are rtc_poll_end's
	int flag_bit;           // the combined-napi bit, -1 when the driver has none
	bool flag_set;          // set by this, to clear at stop
	char map_was[64];       // combined_napi_flows as found, "" when not changed
	int undo_waits;         // why the record is not put back yet: -EBUSY, its owner still ran at the last look, or
				// the error of its read; 0: none waits
	const char *undo_file;
	bool undo;              // undo_file is this process's
	unsigned tick;
	unsigned rebuilds, wakeups;
	uint64_t cut_was[2];    // each loop's stats (prof_stats, AVB_LOOP_STATS=1) at the last 10 s line
} S = {.nl = -1, .ring = -1, .flag_bit = -1, .undo_file = RTC_POLL_UNDO_FILE, .slow = {.path = PROF_FILE, .max = PROF_FILE_MAX, .fd = -1}};

static void say(int level, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void say(int level, const char *fmt, ...)
{
	char buf[512];
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(buf, sizeof buf, fmt, ap);
	va_end(ap);
	if (S.cfg.log != NULL) {
		S.cfg.log(level, "rtc-poll: %s", buf);
	} else {
		fprintf(stderr, "rtc-poll: %s\n", buf);
	}
}

// ---- generic netlink (netdev family) ----

struct req {
	struct nlmsghdr n;
	struct genlmsghdr g;
	char attrs[64];
};

static void put_attr(struct req *r, uint16_t type, const void *data, uint16_t len)
{
	struct nlattr *a = (struct nlattr *)((char *)r + NLMSG_ALIGN(r->n.nlmsg_len));
	a->nla_type = type;
	a->nla_len = (uint16_t)(NLA_HDRLEN + len);
	memcpy((char *)a + NLA_HDRLEN, data, len);
	r->n.nlmsg_len = NLMSG_ALIGN(r->n.nlmsg_len) + NLA_ALIGN(a->nla_len);
}

static void req_init(struct req *r, uint16_t type, uint8_t cmd, uint16_t flags)
{
	memset(r, 0, sizeof *r);
	r->n.nlmsg_len = NLMSG_LENGTH(GENL_HDRLEN);
	r->n.nlmsg_type = type;
	r->n.nlmsg_flags = (uint16_t)(NLM_F_REQUEST | flags);
	r->g.cmd = cmd;
	r->g.version = type == GENL_ID_CTRL ? 1 : NL_NETDEV_FAMILY_VERSION;
}

// One request; every reply's attributes to fn. 0, or -errno (the kernel's).
static int talk(struct req *r, void (*fn)(struct nlattr **tb, void *ctx), void *ctx)
{
	static uint32_t seq;
	static char buf[32768];
	r->n.nlmsg_seq = ++seq;
	if (send(S.nl, r, r->n.nlmsg_len, 0) < 0) {
		return -errno;
	}
	for (;;) {
		ssize_t n = recv(S.nl, buf, sizeof buf, 0);
		if (n < 0) {
			return -errno;
		}
		for (struct nlmsghdr *h = (struct nlmsghdr *)buf; NLMSG_OK(h, (size_t)n); h = NLMSG_NEXT(h, n)) {
			if (h->nlmsg_seq != r->n.nlmsg_seq) {
				continue;
			}
			if (h->nlmsg_type == NLMSG_DONE) {
				return 0;
			}
			if (h->nlmsg_type == NLMSG_ERROR) {
				return ((const struct nlmsgerr *)NLMSG_DATA(h))->error;
			}
			struct nlattr *tb[16] = {0};
			int len = (int)h->nlmsg_len - NLMSG_LENGTH(GENL_HDRLEN);
			for (struct nlattr *a = (struct nlattr *)((char *)NLMSG_DATA(h) + GENL_HDRLEN);
			     len >= NLA_HDRLEN && a->nla_len >= NLA_HDRLEN && a->nla_len <= len;
			     len -= NLA_ALIGN(a->nla_len), a = (struct nlattr *)((char *)a + NLA_ALIGN(a->nla_len))) {
				unsigned t = a->nla_type & NLA_TYPE_MASK;
				if (t < 16u) {
					tb[t] = a;
				}
			}
			if (fn != NULL) {
				fn(tb, ctx);
			}
			if (!(r->n.nlmsg_flags & NLM_F_DUMP) && !(r->n.nlmsg_flags & NLM_F_ACK)) {
				return 0;
			}
		}
	}
}

static uint64_t uint_of(const struct nlattr *a)
{
	if (a->nla_len >= NLA_HDRLEN + 8) {
		uint64_t v;
		memcpy(&v, (const char *)a + NLA_HDRLEN, sizeof v);
		return v;
	}
	uint32_t v = 0;
	memcpy(&v, (const char *)a + NLA_HDRLEN, sizeof v);
	return v;
}

static void family_id(struct nlattr **tb, void *ctx)
{
	if (tb[CTRL_ATTR_FAMILY_ID] != NULL) {
		memcpy(ctx, (const char *)tb[CTRL_ATTR_FAMILY_ID] + NLA_HDRLEN, sizeof(uint16_t));
	}
}

static void queue_one(struct nlattr **tb, void *ctx)
{
	struct rtc_poll_queues *q = ctx;
	if (tb[NL_NETDEV_A_QUEUE_ID] == NULL || tb[NL_NETDEV_A_QUEUE_TYPE] == NULL) {
		return;
	}
	uint32_t id = (uint32_t)uint_of(tb[NL_NETDEV_A_QUEUE_ID]);
	uint32_t napi = tb[NL_NETDEV_A_QUEUE_NAPI_ID] != NULL ? (uint32_t)uint_of(tb[NL_NETDEV_A_QUEUE_NAPI_ID]) : 0u;
	if (id >= RTC_POLL_MAX_Q) {
		return;
	}
	if (uint_of(tb[NL_NETDEV_A_QUEUE_TYPE]) == NL_NETDEV_QUEUE_TYPE_TX) {
		q->tx[id] = napi;
		q->n_tx = id + 1 > q->n_tx ? id + 1 : q->n_tx;
	} else {
		q->rx[id] = napi;
		q->n_rx = id + 1 > q->n_rx ? id + 1 : q->n_rx;
	}
}

static int list_queues(struct rtc_poll_queues *q)
{
	struct req r;
	memset(q, 0, sizeof *q);
	req_init(&r, S.family, NL_NETDEV_CMD_QUEUE_GET, NLM_F_DUMP);
	put_attr(&r, NL_NETDEV_A_QUEUE_IFINDEX, &S.ifindex, sizeof S.ifindex);
	return talk(&r, queue_one, q);
}

struct napi_info {
	uint32_t pid, defer;
	uint64_t gro;
};

static void napi_one(struct nlattr **tb, void *ctx)
{
	struct napi_info *i = ctx;
	if (tb[NL_NETDEV_A_NAPI_PID] != NULL) {
		i->pid = (uint32_t)uint_of(tb[NL_NETDEV_A_NAPI_PID]);
	}
	if (tb[NL_NETDEV_A_NAPI_DEFER_HARD_IRQS] != NULL) {
		i->defer = (uint32_t)uint_of(tb[NL_NETDEV_A_NAPI_DEFER_HARD_IRQS]);
	}
	if (tb[NL_NETDEV_A_NAPI_GRO_FLUSH_TIMEOUT] != NULL) {
		i->gro = uint_of(tb[NL_NETDEV_A_NAPI_GRO_FLUSH_TIMEOUT]);
	}
}

static int napi_get(uint32_t id, struct napi_info *i)
{
	struct req r;
	memset(i, 0, sizeof *i);
	req_init(&r, S.family, NL_NETDEV_CMD_NAPI_GET, 0);
	put_attr(&r, NL_NETDEV_A_NAPI_ID, &id, sizeof id);
	return talk(&r, napi_one, i);
}

static int napi_set(uint32_t id, uint32_t defer, uint64_t gro)
{
	struct req r;
	req_init(&r, S.family, NL_NETDEV_CMD_NAPI_SET, NLM_F_ACK);
	put_attr(&r, NL_NETDEV_A_NAPI_ID, &id, sizeof id);
	put_attr(&r, NL_NETDEV_A_NAPI_DEFER_HARD_IRQS, &defer, sizeof defer);
	put_attr(&r, NL_NETDEV_A_NAPI_GRO_FLUSH_TIMEOUT, &gro, sizeof gro);
	return talk(&r, NULL, NULL);
}

// ---- the driver's flag and map ----

static int ethtool(void *cmd)
{
	struct ifreq ifr;
	memset(&ifr, 0, sizeof ifr);
	snprintf(ifr.ifr_name, sizeof ifr.ifr_name, "%s", S.cfg.ifname);
	ifr.ifr_data = cmd;
	int fd = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	if (fd < 0) {
		return -errno;
	}
	int rc = ioctl(fd, SIOCETHTOOL, &ifr) == 0 ? 0 : -errno;
	close(fd);
	return rc;
}

// The flag's bit, -ENOENT when the driver has none, or the negative errno of a call that failed.
static int flag_bit(void)
{
	struct {
		struct ethtool_sset_info h;
		uint32_t len;
	} si = {.h = {.cmd = ETHTOOL_GSSET_INFO, .sset_mask = 1ull << ETH_SS_PRIV_FLAGS}};
	int rc = ethtool(&si);
	if (rc != 0) {
		return rc;
	}
	if (!(si.h.sset_mask & (1ull << ETH_SS_PRIV_FLAGS)) || si.len == 0u || si.len > 32u) {
		return -ENOENT;
	}
	struct {
		struct ethtool_gstrings h;
		char s[32][ETH_GSTRING_LEN];
	} gs = {.h = {.cmd = ETHTOOL_GSTRINGS, .string_set = ETH_SS_PRIV_FLAGS, .len = si.len}};
	rc = ethtool(&gs);
	if (rc != 0) {
		return rc;
	}
	for (unsigned i = 0; i < si.len; ++i) {
		if (strncmp(gs.s[i], FLAG_NAME, ETH_GSTRING_LEN) == 0) {
			return (int)i;
		}
	}
	return -ENOENT;
}

static int flags_get(uint32_t *v)
{
	struct ethtool_value e = {.cmd = ETHTOOL_GPFLAGS};
	int rc = ethtool(&e);
	*v = e.data;
	return rc;
}

static int flag_put(bool on)
{
	if (S.flag_bit < 0) {
		return S.flag_bit;
	}
	uint32_t v;
	int rc = flags_get(&v);
	if (rc != 0) {
		return rc;
	}
	struct ethtool_value e = {.cmd = ETHTOOL_SPFLAGS,
				  .data = on ? v | (1u << S.flag_bit) : v & ~(1u << S.flag_bit)};
	return ethtool(&e);
}

static int file_read(const char *path, char *buf, size_t len)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return -errno;
	}
	ssize_t n = read(fd, buf, len - 1);
	close(fd);
	if (n < 0) {
		return -errno;
	}
	buf[n] = '\0';
	buf[strcspn(buf, "\n")] = '\0';
	return 0;
}

static int file_write(const char *path, const char *s)
{
	int fd = open(path, O_WRONLY | O_CLOEXEC);
	if (fd < 0) {
		return -errno;
	}
	ssize_t n = write(fd, s, strlen(s));
	int rc = n == (ssize_t)strlen(s) ? 0 : (n < 0 ? -errno : -EIO);
	close(fd);
	return rc;
}

// combined_napi_flows ("4,6,5,2,-1,..."): the RX flow serving each TX channel
static void map_parse(const char *s, int *flow_of_tx)
{
	for (unsigned t = 0; t < RTC_POLL_MAX_Q; ++t) {
		flow_of_tx[t] = -1;
	}
	for (unsigned t = 0; t < RTC_POLL_MAX_Q && *s != '\0'; ++t) {
		char *end;
		long v = strtol(s, &end, 10);
		if (end == s) {
			break;
		}
		flow_of_tx[t] = (int)v;
		s = *end == ',' ? end + 1 : end;
	}
}

// ---- threads ----

static int comm_of(pid_t pid, char *buf, size_t len)
{
	char path[64];
	snprintf(path, sizeof path, "/proc/%d/comm", (int)pid);
	return file_read(path, buf, len);
}

// a thread moved off the core when its NAPI is polled from it
static void move_off(pid_t pid)
{
	cpu_set_t was, to;
	cpu_set_t on;
	if (pid <= 0 || S.n_moved >= MAX_IDS || sched_getaffinity(pid, sizeof was, &was) != 0) {
		return;
	}
	CPU_AND(&on, &was, &S.away);
	if (CPU_COUNT(&on) == 0) {
		return;
	}
	struct moved *m = &S.moved[S.n_moved];
	if (comm_of(pid, m->comm, sizeof m->comm) != 0) {
		return;
	}
	CPU_ZERO(&to);
	CPU_SET(S.cfg.hk_cpu, &to);
	if (sched_setaffinity(pid, sizeof to, &to) != 0) {
		say(LOG_WARNING, "thread %d (%s) stays where it was: %s", (int)pid, m->comm, strerror(errno));
		return;
	}
	m->pid = pid;
	m->was = was;
	S.n_moved++;
}

static void moved_back(void)
{
	for (unsigned i = 0; i < S.n_moved; ++i) {
		char comm[20];
		struct moved *m = &S.moved[i];
		if (comm_of(m->pid, comm, sizeof comm) == 0 && strcmp(comm, m->comm) == 0) {
			(void)sched_setaffinity(m->pid, sizeof m->was, &m->was);
		}
	}
	S.n_moved = 0;
}

static int undo_save(void);

// 0, or a negative errno when one could not be recorded: it is not raised then, nor any after it.
static int hk_raise(void)
{
	static const char *const names[] = {"rcuc", "ktimers", "irq_work"};
	DIR *d = opendir("/proc");
	if (d == NULL) {
		return 0;
	}
	int saved = 0;
	for (struct dirent *e; saved == 0 && (e = readdir(d)) != NULL && S.n_hk < MAX_HK;) {
		pid_t pid = (pid_t)atoi(e->d_name);
		char comm[20];
		if (pid <= 0 || comm_of(pid, comm, sizeof comm) != 0) {
			continue;
		}
		for (unsigned k = 0; k < 3u * 2u; ++k) {
			// the polling core's, or both loop CPUs'
			int cpu = k < 3u ? (S.sockets ? S.cfg.tx_cpu : S.cfg.cpu) : S.cfg.rx_cpu;
			if (k >= 3u && !S.sockets) {
				break;
			}
			char want[20];
			snprintf(want, sizeof want, "%s/%d", names[k % 3u], cpu);
			if (strcmp(comm, want) != 0) {
				continue;
			}
			struct sched_param sp;
			int pol = sched_getscheduler(pid);
			if (pol < 0 || sched_getparam(pid, &sp) != 0) {
				break;
			}
			if ((pol == SCHED_FIFO || pol == SCHED_RR) && sp.sched_priority >= S.hk_prio) {
				break;
			}
			S.hk[S.n_hk++] = (struct hk){.pid = pid, .policy = pol, .prio = sp.sched_priority};
			snprintf(S.hk[S.n_hk - 1].comm, sizeof S.hk[0].comm, "%s", comm);
			struct sched_param to = {.sched_priority = S.hk_prio};
			saved = S.undo ? undo_save() : 0;
			if (saved != 0) {
				S.n_hk--;
				break;
			}
			if (sched_setscheduler(pid, SCHED_FIFO, &to) != 0) {
				say(LOG_WARNING, "%s stays below the loop: %s", comm, strerror(errno));
				S.n_hk--;
				break;
			}
		}
	}
	closedir(d);
	return saved;
}

// True when a thread that still runs did not take its settings back: it stays listed.
static bool hk_back(void)
{
	unsigned left = 0;
	for (unsigned i = 0; i < S.n_hk; ++i) {
		char comm[20];
		struct hk *h = &S.hk[i];
		if (comm_of(h->pid, comm, sizeof comm) == 0 && strcmp(comm, h->comm) == 0) {
			struct sched_param sp = {.sched_priority = h->prio};
			if (sched_setscheduler(h->pid, h->policy, &sp) != 0 && errno != ESRCH) {
				S.hk[left++] = *h;
			}
		}
	}
	S.n_hk = left;
	return left != 0u;
}

bool rtc_poll_cpu_listed(const char *list, int cpu)
{
	for (const char *s = list; *s >= '0' && *s <= '9'; ++s) {
		char *end;
		long first = strtol(s, &end, 10), last = first;
		if (*end == '-') {
			last = strtol(end + 1, &end, 10);
		}
		if (cpu >= first && cpu <= last) {
			return true;
		}
		if (*end != ',') {
			break;
		}
		s = end;
	}
	return false;
}

bool rtc_poll_isolated(int tx_cpu, int rx_cpu, void (*log)(int level, const char *fmt, ...))
{
	char domain[128] = "", nohz[128] = "";
	// a file that is not there (a kernel without the option) leaves its list empty
	(void)file_read("/sys/devices/system/cpu/isolated", domain, sizeof domain);
	(void)file_read("/sys/devices/system/cpu/nohz_full", nohz, sizeof nohz);
	if (rtc_poll_cpu_listed(domain, tx_cpu) && rtc_poll_cpu_listed(domain, rx_cpu) &&
	    rtc_poll_cpu_listed(nohz, tx_cpu) && rtc_poll_cpu_listed(nohz, rx_cpu)) {
		return true;
	}
	log(LOG_ERR, "the loops' CPUs %d and %d need isolcpus= and nohz_full= on the boot loader's command line: "
	    "isolated \"%s\", nohz_full \"%s\"", tx_cpu, rx_cpu, domain, nohz);
	return false;
}

int rtc_poll_fallback_prio(int policy, int prio, int listener_policy, int listener_prio, int loop_prio)
{
	bool listener_rt = (listener_policy == SCHED_FIFO || listener_policy == SCHED_RR) && listener_prio >= 1;
	int want = listener_rt ? listener_prio : loop_prio - 2;
	if (want < 1) {
		want = 1;
	}
	if ((policy == SCHED_FIFO || policy == SCHED_RR) && prio >= want) {
		return 0;
	}
	return want;
}

static uint64_t status_count(pid_t pid, const char *key);

// socket mode: the talker's NAPI thread, which takes the queue when the hold-off expires, read back against the
// listener's: SCHED_OTHER on hk_cpu it took 1-18 ms, at the listener's priority (FIFO) it takes it at once.
// avb-irq.sh napi places it; this process only reads it, at the start and every second. `has`: the NAPI the
// talker's RX queue has now (0: none, the port closed). Placed only by what this check reads; a read that fails,
// or no NAPI, changes nothing
static void fallback_check(uint32_t has)
{
	if (has == 0u) {
		S.fb_unread = "no NAPI on the talker's RX queue (the port closed)";
		S.fb_err = 0;
		return;
	}
	if (has != S.sl[0].napi) {
		S.fb_placed = false; // the sockets bind again (tick_sockets says why)
		if (S.on && S.cfg.placed != NULL) {
			S.cfg.placed(S.cfg.ctx, false);
		}
		return;
	}
	struct napi_info inf[2];
	struct sched_param sp[2] = {{0}, {0}};
	int pol[2] = {SCHED_OTHER, SCHED_OTHER};
	for (unsigned i = 0; i < 2u; ++i) {
		const char *step = "NAPI get";
		int rc = napi_get(S.sl[i].napi, &inf[i]);
		pid_t pid = rc == 0 ? (pid_t)inf[i].pid : 0;
		if (rc == 0 && pid > 0 &&
		    ((pol[i] = sched_getscheduler(pid)) < 0 || sched_getparam(pid, &sp[i]) != 0)) {
			step = "a NAPI thread's priority";
			rc = -errno;
		}
		if (rc != 0) {
			S.fb_unread = step;
			S.fb_err = rc < 0 ? -rc : rc;
			// the listener's not read: a talker's thread read time-shared, or none, is not placed anyway
			if (i == 0u || (S.sl[0].napi_pid > 0 && (pol[0] == SCHED_FIFO || pol[0] == SCHED_RR))) {
				return;
			}
			pol[1] = SCHED_OTHER;
			sp[1].sched_priority = 0;
			break;
		}
		// a NAPI threaded again has another thread
		if (pid != S.sl[i].napi_pid) {
			S.sl[i].napi_pid = pid;
			S.sl[i].vol = status_count(pid, "voluntary_ctxt_switches");
		}
	}
	pid_t pid = S.sl[0].napi_pid;
	int want = rtc_poll_fallback_prio(pol[0], sp[0].sched_priority, pol[1], sp[1].sched_priority, S.cfg.loop_prio);
	// both threads' priorities read: a listener's NAPI not threaded has none to place the talker's against
	bool placed = pid > 0 && S.sl[1].napi_pid > 0 && want == 0;
	bool known = S.fb_known, was = S.fb_placed;
	S.fb_known = true;
	S.fb_placed = placed;
	if (S.on && S.cfg.placed != NULL) {
		S.cfg.placed(S.cfg.ctx, placed); // the talker before any line: a line may wait for the log
	}
	if (known && placed == was) {
		return;
	}
	char comm[20] = "not threaded";
	if (pid > 0 && comm_of(pid, comm, sizeof comm) != 0) {
		snprintf(comm, sizeof comm, "gone");
	}
	say(!placed ? LOG_ERR : known ? LOG_NOTICE : LOG_INFO,
	    "%s NAPI thread %d (%s): policy %d priority %d (the listener's thread %d: policy %d priority %d)%s",
	    S.cfg.loops[0]->name, (int)pid, comm, pol[0], sp[0].sched_priority, (int)S.sl[1].napi_pid, pol[1],
	    sp[1].sched_priority,
	    !placed ? ": not placed, class A's queue would wait for CPU 0; the talker's streams are held until it is "
		      "(/etc/init.d/S95avb restart; media_fault_napi)"
	    : known ? ": placed again, the talker's streams run" : "");
}

bool rtc_poll_fallback_placed(void)
{
	return S.on && S.sockets && S.fb_known && S.fb_placed;
}

// ---- the io_uring ----

static int ring_open(void)
{
	struct io_uring_params p;
	memset(&p, 0, sizeof p);
	p.flags = IORING_SETUP_SQPOLL | IORING_SETUP_SQ_AFF;
	p.sq_thread_cpu = (uint32_t)S.cfg.cpu;
	p.sq_thread_idle = SQ_IDLE_MS;
	// the SQPOLL thread takes its creator's policy: the creator at the loop's for the call
	struct sched_param was_p, sp = {.sched_priority = POLL_PRIO};
	int was_pol = sched_getscheduler(0);
	(void)sched_getparam(0, &was_p);
	if (sched_setscheduler(0, SCHED_FIFO, &sp) != 0) {
		return -errno;
	}
	int fd = (int)syscall(__NR_io_uring_setup, 4, &p);
	int err = fd < 0 ? errno : 0;
	if (fd < 0 && err == EINVAL) {
		// the core outside the cpuset SQ_AFF checks against (isolcpus): unpinned, pinned below
		memset(&p, 0, sizeof p);
		p.flags = IORING_SETUP_SQPOLL;
		p.sq_thread_idle = SQ_IDLE_MS;
		fd = (int)syscall(__NR_io_uring_setup, 4, &p);
		err = fd < 0 ? errno : 0;
	}
	(void)sched_setscheduler(0, was_pol, &was_p);
	if (fd < 0) {
		return -err;
	}
	S.ring = fd;
	S.sq_map_len = p.sq_off.array + p.sq_entries * sizeof(uint32_t);
	S.sq_map = mmap(NULL, S.sq_map_len, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_POPULATE, fd, IORING_OFF_SQ_RING);
	if (S.sq_map == MAP_FAILED) {
		S.sq_map = NULL;
		return -errno;
	}
	S.sq_flags = (volatile uint32_t *)((char *)S.sq_map + p.sq_off.flags);
	// the thread: iou-sqp-<pid> among this process's
	char want[20], comm[20], dir[64];
	snprintf(want, sizeof want, "iou-sqp-%d", (int)getpid());
	snprintf(dir, sizeof dir, "/proc/%d/task", (int)getpid());
	DIR *d = opendir(dir);
	for (struct dirent *e; d != NULL && (e = readdir(d)) != NULL;) {
		pid_t tid = (pid_t)atoi(e->d_name);
		if (tid > 0 && comm_of(tid, comm, sizeof comm) == 0 && strcmp(comm, want) == 0) {
			S.sqp_tid = tid;
		}
	}
	if (d != NULL) {
		closedir(d);
	}
	if (S.sqp_tid <= 0) {
		return -ESRCH;
	}
	if (!(p.flags & IORING_SETUP_SQ_AFF)) {
		// unpinned, the thread sets itself to every online CPU when it first runs: pin it after that
		cpu_set_t to, now;
		CPU_ZERO(&to);
		CPU_SET(S.cfg.cpu, &to);
		bool pinned = false;
		for (unsigned i = 0; i < 10u && !pinned; ++i) {
			struct timespec ts = {0, 20000000};
			nanosleep(&ts, NULL);
			if (sched_setaffinity(S.sqp_tid, sizeof to, &to) != 0) {
				return -errno;
			}
			nanosleep(&ts, NULL);
			pinned = sched_getaffinity(S.sqp_tid, sizeof now, &now) == 0 && CPU_EQUAL(&now, &to);
		}
		if (!pinned) {
			return -EAGAIN;
		}
		say(LOG_INFO, "the core is outside the SQ_AFF cpuset: thread %d pinned by affinity", (int)S.sqp_tid);
	}
	return 0;
}

static void ring_close(void)
{
	if (S.ring >= 0) {
		struct iou_napi n;
		memset(&n, 0, sizeof n);
		(void)syscall(__NR_io_uring_register, S.ring, IOU_UNREGISTER_NAPI, &n, 1);
	}
	if (S.sq_map != NULL) {
		munmap(S.sq_map, S.sq_map_len);
		S.sq_map = NULL;
		S.sq_flags = NULL;
	}
	if (S.ring >= 0) {
		close(S.ring);
		S.ring = -1;
	}
	S.sqp_tid = 0;
}

static int napi_register(uint8_t op, uint32_t param)
{
	struct iou_napi n;
	memset(&n, 0, sizeof n);
	n.busy_poll_to = 1;     // nonzero, or the SQPOLL thread does not poll; no end with a static list
	n.prefer_busy_poll = 1;
	n.opcode = op;
	n.op_param = param;
	return syscall(__NR_io_uring_register, S.ring, IOU_REGISTER_NAPI, &n, 1) == 0 ? 0 : -errno;
}

// ---- the NAPI list ----

// The NAPIs' settings as found. An RX flow's NAPI keeps its settings while the port is down, and none can be changed
// then, nor by a stop that has no netlink socket, nor when the kernel refuses: those stay listed (true), for the next
// start.
static bool napi_restore(void)
{
	unsigned left = 0;
	for (unsigned i = 0; i < S.n_napi; ++i) {
		if (S.nl < 0 || napi_set(S.napi[i].id, S.napi[i].defer, S.napi[i].gro) != 0) {
			S.napi[left++] = S.napi[i];
		}
	}
	S.n_napi = left;
	return left != 0u;
}

// A NAPI's settings before the first change here: one still listed from an earlier run has them already. A full list
// loses its oldest: a driver that gives its NAPIs new IDs at each open leaves IDs that never come back.
static void napi_found(uint32_t id, const struct napi_info *inf)
{
	for (unsigned i = 0; i < S.n_napi; ++i) {
		if (S.napi[i].id == id) {
			return;
		}
	}
	if (S.n_napi == MAX_IDS) {
		memmove(&S.napi[0], &S.napi[1], --S.n_napi * sizeof S.napi[0]);
	}
	S.napi[S.n_napi++] = (struct napi_was){.id = id, .defer = inf->defer, .gro = inf->gro};
}

static int wanted(uint32_t *ids, unsigned *n)
{
	struct rtc_poll_queues q;
	int rc = list_queues(&q);
	if (rc != 0) {
		return rc;
	}
	int flow_of_tx[RTC_POLL_MAX_Q];
	char map[64] = "";
	if (S.flag_bit >= 0 && file_read(MAP_PARAM, map, sizeof map) == 0) {
		map_parse(map, flow_of_tx);
	} else {
		map_parse("", flow_of_tx);
	}
	*n = rtc_poll_order(&q, flow_of_tx, S.cfg.xsk_tx, S.cfg.xsk_rx, S.cfg.class_a_only, ids, MAX_IDS);
	return 0;
}

// (Re)build the list: the IDs in order, each NAPI's interrupt hold-off, its thread off the core.
static int build(const uint32_t *ids, unsigned n)
{
	xsk_set_polled(false);
	// a static list is cleared by unregistering (harmless when none is registered)
	struct iou_napi u;
	memset(&u, 0, sizeof u);
	(void)syscall(__NR_io_uring_register, S.ring, IOU_UNREGISTER_NAPI, &u, 1);
	S.n_ids = 0;
	(void)napi_restore();
	S.n_napi = 0;
	moved_back();
	int rc = napi_register(IOU_NAPI_REGISTER_OP, IOU_NAPI_TRACKING_STATIC);
	if (rc != 0) {
		return rc;
	}
	for (unsigned i = 0; i < n; ++i) {
		struct napi_info inf;
		rc = napi_get(ids[i], &inf);
		if (rc != 0) {
			return rc;
		}
		S.napi[S.n_napi++] = (struct napi_was){.id = ids[i], .defer = inf.defer, .gro = inf.gro};
		rc = napi_set(ids[i], DEFER_IRQS, HOLDOFF_NS);
		if (rc != 0) {
			return rc;
		}
		move_off((pid_t)inf.pid);
	}
	for (unsigned i = 0; i < n; ++i) {
		rc = napi_register(IOU_NAPI_STATIC_ADD_ID, ids[i]);
		if (rc != 0) {
			return rc;
		}
		S.ids[S.n_ids++] = ids[i];
	}
	xsk_set_polled(true);
	char list[256];
	size_t o = 0;
	for (unsigned i = 0; i < n && o < sizeof list; ++i) {
		o += (size_t)snprintf(list + o, sizeof list - o, "%s%u", i ? "," : "", ids[i]);
	}
	say(LOG_INFO, "polling NAPIs %s on CPU %d, %u threads moved to CPU %d", n ? list : "(none)", S.cfg.cpu,
	    S.n_moved, S.cfg.hk_cpu);
	return 0;
}

// ---- the record of what socket mode changed (rtc_poll.h, RTC_POLL_UNDO_FILE) ----

// Written whole before each change, which is not made without it, so that the next milan-mediad puts it back when this
// one is killed. One item a line: the owner's pid, the interface, the map as found, the flag set here, each NAPI's and
// each thread's settings. 0, or a negative errno, the last record kept.
static int undo_save(void)
{
	char tmp[128];
	snprintf(tmp, sizeof tmp, "%s.new", S.undo_file);
	FILE *f = fopen(tmp, "we");
	if (f == NULL) {
		return -errno;
	}
	fprintf(f, "owner %d\ninterface %s\n", (int)getpid(), S.cfg.ifname);
	if (S.map_was[0] != '\0') {
		fprintf(f, "map %s\n", S.map_was);
	}
	if (S.flag_set) {
		fprintf(f, "flag\n");
	}
	for (unsigned i = 0; i < S.n_napi; ++i) {
		fprintf(f, "napi %u %u %llu\n", S.napi[i].id, S.napi[i].defer, (unsigned long long)S.napi[i].gro);
	}
	for (unsigned i = 0; i < S.n_hk; ++i) {
		fprintf(f, "thread %d %d %d %s\n", (int)S.hk[i].pid, S.hk[i].policy, S.hk[i].prio, S.hk[i].comm);
	}
	bool bad = ferror(f) != 0;
	bad = fclose(f) != 0 || bad;
	if (bad || rename(tmp, S.undo_file) != 0) {
		(void)unlink(tmp);
		return -EIO;
	}
	return 0;
}

// another milan-mediad that still runs
static bool owner_runs(int owner)
{
	char path[64], stat[512];
	snprintf(path, sizeof path, "/proc/%d/stat", owner);
	return owner > 0 && owner != (int)getpid() && file_read(path, stat, sizeof stat) == 0 &&
	       proc_stat_runs(stat, "milan-mediad");
}

// The record of a milan-mediad that is gone, into S. False: none, or one that waits (S.undo_waits). A line that is not
// understood is left out.
static bool undo_load(char ifname[IFNAMSIZ])
{
	FILE *f = fopen(S.undo_file, "re");
	S.undo_waits = f != NULL || errno == ENOENT ? 0 : -errno;
	if (f == NULL) {
		return false;
	}
	char line[128], comm[20];
	int owner = 0;
	ifname[0] = '\0';
	while (fgets(line, sizeof line, f) != NULL) {
		line[strcspn(line, "\n")] = '\0';
		unsigned id, defer;
		unsigned long long gro;
		int pid, policy, prio;
		if (sscanf(line, "owner %d", &owner) == 1 || sscanf(line, "interface %15s", ifname) == 1 ||
		    sscanf(line, "map %63s", S.map_was) == 1) {
			continue;
		}
		if (strcmp(line, "flag") == 0) {
			S.flag_set = true;
		} else if (sscanf(line, "napi %u %u %llu", &id, &defer, &gro) == 3 && S.n_napi < MAX_IDS) {
			S.napi[S.n_napi++] = (struct napi_was){.id = id, .defer = defer, .gro = gro};
		} else if (sscanf(line, "thread %d %d %d %19s", &pid, &policy, &prio, comm) == 4 && S.n_hk < MAX_HK) {
			S.hk[S.n_hk] = (struct hk){.pid = pid, .policy = policy, .prio = prio};
			memcpy(S.hk[S.n_hk++].comm, comm, sizeof comm);
		}
	}
	S.undo_waits = ferror(f) ? -EIO : owner_runs(owner) ? -EBUSY : 0;
	fclose(f);
	if (S.undo_waits != 0) {
		S.map_was[0] = '\0';
		S.flag_set = false;
		S.n_napi = S.n_hk = 0;
		return false;
	}
	return true;
}

static int netdev_open(void);

void rtc_poll_undo(void (*log)(int level, const char *fmt, ...))
{
	char ifname[IFNAMSIZ];
	S.cfg.log = log;
	if (!undo_load(ifname)) {
		return;
	}
	S.cfg.ifname = ifname;
	S.flag_bit = flag_bit();
	S.flag_set = S.flag_set && S.flag_bit != -ENOENT;
	(void)netdev_open();            // without it the NAPIs stay on the record
	say(LOG_WARNING, "the last milan-mediad left its loops' changes: putting back %s, %u NAPIs, %u threads",
	    S.flag_set ? FLAG_NAME : "no flag", S.n_napi, S.n_hk);
	S.undo = true;
	rtc_poll_stop();
	S.cfg.ifname = NULL;
}

static void prof_log(unsigned i, bool stop, const uint64_t *late);
enum { BANK_TICK, BANK_STOP, BANK_END };
static bool bank_log(unsigned i, unsigned at);

void rtc_poll_stopping(void)
{
	if (!S.on || !S.sockets) {
		return;
	}
	// the slow passes since the last 10 s line. A loop with stats: its last graded bank now, at the stop request, while
	// it still passes; the teardown's and its end once it has stopped (rtc_poll_end)
	for (unsigned i = 0; i < 2u; ++i) {
		struct loop *l = S.cfg.loops[i];
		struct prof_stats *st = prof_stats_of(&l->prof);
		if (st == NULL) {
			prof_log(i, true, NULL);
			continue;
		}
		if (atomic_load_explicit(&l->prof.ready, memory_order_acquire)) {
			(void)bank_log(i, BANK_STOP);
		}
		S.ending = true;
	}
}

void rtc_poll_stop(void)
{
	if (!S.ending) {
		prof_file_close(&S.slow);
	}
	xsk_set_polled(false);
	ring_close();
	S.n_ids = 0;
	bool left = napi_restore();
	if (S.flag_set) {
		int rc = flag_put(false);
		if (rc != 0) {
			say(LOG_ERR, "%s stays on: %s", FLAG_NAME, strerror(-rc));
			left = true;
		} else {
			S.flag_set = false;
		}
	}
	if (S.map_was[0] != '\0') {
		int rc = file_write(MAP_PARAM, S.map_was);
		if (rc != 0) {
			say(LOG_ERR, "%s: %s", MAP_PARAM, strerror(-rc));
			left = true;
		} else {
			S.map_was[0] = '\0';
		}
	}
	moved_back();
	left = hk_back() || left;
	if (left && S.undo) {
		say(LOG_WARNING, "left for the next start to put back: %s, %s, %u NAPIs' settings (none can be set while the "
		    "port is down), %u threads", S.flag_set ? FLAG_NAME : "no flag", S.map_was[0] != '\0' ? "the map" : "no map",
		    S.n_napi, S.n_hk);
		(void)undo_save();      // or the last record stays, which has them too
	} else if (S.undo) {
		(void)unlink(S.undo_file);
	}
	S.flag_set = false;
	S.undo = false;                 // a second stop, at the exit, leaves the record as it is
	if (S.nl >= 0) {
		close(S.nl);
		S.nl = -1;
	}
	if (S.on && S.sockets) {
		say(LOG_INFO, "socket mode stopped; the interface's interrupts as they were");
	} else if (S.on) {
		say(LOG_INFO, "stopped after %u rebuilds, %u wakeups; the interface's interrupts as they were",
		    S.rebuilds, S.wakeups);
	}
	S.on = false;
	S.sockets = false;
}

void rtc_poll_end(const uint64_t *late, unsigned n)
{
	if (!S.ending) {
		return;
	}
	uint64_t by[PROF_IN] = {0};
	for (unsigned k = 0; late != NULL && k < n && k < PROF_IN; ++k) {
		by[k] = late[k];
	}
	for (unsigned i = 0; i < 2u; ++i) {
		const struct prof_stats *st = prof_stats_of(&S.cfg.loops[i]->prof);
		if (st != NULL) {
			prof_log(i, true, late != NULL && st->keep_key < PROF_DID ? by : NULL);
		}
	}
	prof_file_close(&S.slow);
	S.ending = false;
}

static int fail(const char *what, int rc)
{
	say(LOG_ERR, "%s: %s; not polling", what, strerror(rc < 0 ? -rc : rc));
	if (!S.sockets) {
		rtc_poll_stop();
	} // else rtc_poll_start's, the loops' sockets bound: the caller's rtc_poll_stop, once they have stopped
	return rc;
}

// ---- socket mode (rtc_poll.h) ----

bool rtc_poll_socket_map(int xsk_tx, unsigned n, char *buf, size_t len)
{
	size_t o = 0;
	if (len == 0u || xsk_tx < 0 || (unsigned)xsk_tx >= n) {
		return false;
	}
	buf[0] = '\0';
	for (unsigned t = 0; t < n; ++t) {
		int w = snprintf(buf + o, len - o, "%s%d", t ? "," : "", (int)t == xsk_tx ? xsk_tx : -1);
		if (w < 0 || (size_t)w >= len - o) {
			return false;
		}
		o += (size_t)w;
	}
	return true;
}

enum rtc_poll_prep rtc_poll_prepare_step(const char *map_now, bool flag_on, const char *want)
{
	if (strcmp(map_now, want) == 0) {
		return flag_on ? RTC_POLL_PREP_NONE : RTC_POLL_PREP_FLAG;
	}
	return flag_on ? RTC_POLL_PREP_REFUSE : RTC_POLL_PREP_MAP_FLAG;
}

int rtc_poll_socket_prepare(const char *ifname, int xsk_tx, void (*log)(int level, const char *fmt, ...))
{
	// one that outlived its kill still ran at the start's rtc_poll_undo. It may have ended while this one waited for the
	// sound devices it held: put back now. Otherwise its changes would be taken, and recorded here, as the settings found
	if (S.undo_waits != 0) {
		rtc_poll_undo(log);
	}
	S.cfg.ifname = ifname;
	S.cfg.log = log;
	if (S.undo_waits != 0) {
		return fail(S.undo_waits == -EBUSY ? "the loops of a milan-mediad that still runs"
						   : "the record of the last loops' changes", S.undo_waits);
	}
	S.flag_bit = flag_bit();
	if (S.flag_bit < 0) {
		return fail("the driver's " FLAG_NAME " flag", -EOPNOTSUPP);
	}
	char map[64] = "", want[64];
	if (!rtc_poll_socket_map(xsk_tx, RTC_POLL_MAX_Q / 2, want, sizeof want)) {
		return fail("the map", -EINVAL);
	}
	uint32_t v = 0;
	int rc = file_read(MAP_PARAM, map, sizeof map);
	if (rc == 0) {
		rc = flags_get(&v);
	}
	if (rc != 0) {
		return fail("the map and the flag", rc);
	}
	bool on = v & (1u << S.flag_bit);
	enum rtc_poll_prep step = rtc_poll_prepare_step(map, on, want);
	if (step == RTC_POLL_PREP_REFUSE) {
		say(LOG_ERR, "%s is on already, with the map %s", FLAG_NAME, map);
		return fail("the map", -EBUSY);
	}
	// recorded before it changes; a flag found on with this map was left by a killed run, and goes off at the stop
	if (step == RTC_POLL_PREP_MAP_FLAG) {
		snprintf(S.map_was, sizeof S.map_was, "%s", map);
	}
	S.flag_set = true;
	rc = undo_save();
	if (rc != 0) {
		S.flag_set = on;        // nothing changed here, but one found on goes off for the threads
		S.map_was[0] = '\0';
		return fail("the record of what to put back", rc);
	}
	S.undo = true;
	if (step == RTC_POLL_PREP_MAP_FLAG) {
		rc = file_write(MAP_PARAM, want);
		if (rc != 0) {
			return fail(MAP_PARAM, rc);
		}
	}
	if (step != RTC_POLL_PREP_NONE) {
		// setting the flag reads the map
		rc = flag_put(true);
		if (rc != 0) {
			return fail(FLAG_NAME, rc);
		}
	}
	say(LOG_INFO, "socket mode: map %s and %s on before the sockets bind (found %s, %s)", want, FLAG_NAME, map,
	    on ? "on" : "off");
	return 0;
}

// a counter of /proc/<pid>/status ("voluntary_ctxt_switches"), UINT64_MAX when there is none
static uint64_t status_count(pid_t pid, const char *key)
{
	char path[64], line[128];
	snprintf(path, sizeof path, "/proc/%d/status", (int)pid);
	FILE *f = pid > 0 ? fopen(path, "re") : NULL;
	uint64_t v = UINT64_MAX;
	size_t kl = strlen(key);
	while (f != NULL && fgets(line, sizeof line, f) != NULL) {
		if (strncmp(line, key, kl) == 0 && line[kl] == ':') {
			v = strtoull(line + kl + 1, NULL, 10);
			break;
		}
	}
	if (f != NULL) {
		fclose(f);
	}
	return v;
}

// the fair-server rule: no thread of the process but the two loops may run on a loop CPU
static int lone_check(void)
{
	char dir[64];
	snprintf(dir, sizeof dir, "/proc/%d/task", (int)getpid());
	DIR *d = opendir(dir);
	if (d == NULL) {
		return -errno;
	}
	int rc = 0;
	for (struct dirent *e; (e = readdir(d)) != NULL;) {
		pid_t tid = (pid_t)atoi(e->d_name);
		if (tid <= 0 || tid == (pid_t)atomic_load(&S.cfg.loops[0]->tid) ||
		    tid == (pid_t)atomic_load(&S.cfg.loops[1]->tid)) {
			continue;
		}
		cpu_set_t m, on;
		if (sched_getaffinity(tid, sizeof m, &m) != 0) {
			continue;
		}
		CPU_AND(&on, &m, &S.away);
		if (CPU_COUNT(&on) != 0) {
			char comm[20] = "?";
			(void)comm_of(tid, comm, sizeof comm);
			say(LOG_ERR, "thread %d (%s) may run on CPU %d or %d", (int)tid, comm, S.cfg.tx_cpu, S.cfg.rx_cpu);
			rc = -EBUSY;
		}
	}
	closedir(d);
	return rc;
}

// socket mode's start, its checks passed: the talker's fallback checked with this start's own reads, the counts'
// baselines, and on (`map`: combined_napi_flows)
static void sockets_on(const struct rtc_poll_cfg *cfg, const char *map)
{
	struct loop *const *L = cfg->loops;
	fallback_check(S.sl[0].napi);
	for (unsigned i = 0; i < 2u; ++i) {
		S.sl[i].passes = atomic_load(&L[i]->passes);
		S.sl[i].vol = status_count(S.sl[i].napi_pid, "voluntary_ctxt_switches");
		S.sl[i].invol = status_count((pid_t)atomic_load(&L[i]->tid), "nonvoluntary_ctxt_switches");
		S.sl[i].ever = S.sl[i].stalled = false;
		memset(&S.sl[i].pr, 0, sizeof S.sl[i].pr);
		struct loop_stats st;
		memset(&S.sl[i].snap, 0, sizeof S.sl[i].snap);
		loop_stats(L[i], &S.sl[i].snap, &st);
	}
	S.on = true;
	say(LOG_INFO,
	    "socket mode on: %s loop tid %d CPU %d NAPI %u (thread %d), %s loop tid %d CPU %d NAPI %u (thread %d); "
	    "map %s; %u NAPI threads moved to CPU %d; %u housekeeping threads raised to FIFO %d",
	    L[0]->name, atomic_load(&L[0]->tid), cfg->tx_cpu, S.sl[0].napi, (int)S.sl[0].napi_pid, L[1]->name,
	    atomic_load(&L[1]->tid), cfg->rx_cpu, S.sl[1].napi, (int)S.sl[1].napi_pid, map, S.n_moved, cfg->hk_cpu,
	    S.n_hk, S.hk_prio);
}

static int start_sockets(const struct rtc_poll_cfg *cfg)
{
	struct loop *const *L = cfg->loops;
	if (L[0] == NULL || L[1] == NULL || !atomic_load(&L[0]->published) || !atomic_load(&L[1]->published)) {
		return fail("the loop threads", -ESRCH);
	}
	if (cfg->xsk_tx < 0 || cfg->xsk_tx >= RTC_POLL_MAX_Q || cfg->xsk_rx < 0 || cfg->xsk_rx >= RTC_POLL_MAX_Q ||
	    cfg->xsk_tx == cfg->xsk_rx) {
		return fail("the class A queues", -EINVAL);
	}
	if (S.flag_bit < 0) {
		return fail("the driver's " FLAG_NAME " flag", -EOPNOTSUPP);
	}
	// TX channel xsk_tx served by RX flow xsk_tx's NAPI, the one the talker's socket polls (net/xdp/xsk.c: the
	// bind gives a socket the NAPI id of its queue's RX side). Set before the binds (rtc_poll_socket_prepare):
	// setting it now would give the NAPIs new ids, the sockets keep the ones they bound with
	char map[64] = "", want[64];
	if (!rtc_poll_socket_map(cfg->xsk_tx, RTC_POLL_MAX_Q / 2, want, sizeof want)) {
		return fail("the map", -EINVAL);
	}
	uint32_t v = 0;
	int rc = file_read(MAP_PARAM, map, sizeof map);
	if (rc == 0) {
		rc = flags_get(&v);
	}
	if (rc != 0) {
		return fail("the map and the flag", rc);
	}
	if (strcmp(map, want) != 0 || !(v & (1u << S.flag_bit))) {
		say(LOG_ERR, "map %s, %s %s: not as set before the sockets bound", map, FLAG_NAME,
		    v & (1u << S.flag_bit) ? "on" : "off");
		return fail("the map", -ESTALE);
	}
	// each socket polls its queue's NAPI, or the loop does not do the queue's I/O
	struct rtc_poll_queues q;
	rc = list_queues(&q);
	if (rc != 0) {
		return fail("the interface's queues", rc);
	}
	const int queue[2] = {cfg->xsk_tx, cfg->xsk_rx};
	for (unsigned i = 0; i < 2u; ++i) {
		uint32_t has = (unsigned)queue[i] < q.n_rx ? q.rx[queue[i]] : 0u;
		unsigned got = atomic_load(&L[i]->napi_id);
		say(LOG_INFO, "%s socket: NAPI %u, RX queue %d: NAPI %u", L[i]->name, got, queue[i], has);
		if (has == 0u || got != has) {
			return fail("the NAPI id check", -EXDEV);
		}
		S.sl[i].napi = has;
	}
	rc = lone_check();
	if (rc != 0) {
		return fail("a thread of the process may run on a loop CPU", rc);
	}
	// the interrupt held off while each loop polls, its NAPI thread (the fallback after the hold-off) elsewhere
	for (unsigned i = 0; i < 2u; ++i) {
		struct napi_info inf;
		rc = napi_get(S.sl[i].napi, &inf);
		if (rc != 0) {
			return fail("NAPI get", rc);
		}
		napi_found(S.sl[i].napi, &inf);
		rc = undo_save();
		if (rc != 0) {
			return fail("the record of what to put back", rc);
		}
		rc = napi_set(S.sl[i].napi, DEFER_IRQS, RTC_POLL_SOCKET_HOLDOFF_NS);
		if (rc != 0) {
			return fail("NAPI set", rc);
		}
		S.sl[i].napi_pid = (pid_t)inf.pid;
		move_off((pid_t)inf.pid);
	}
	rc = hk_raise();
	if (rc != 0) {
		return fail("the record of what to put back", rc);
	}
	sockets_on(cfg, want);
	return 0;
}

static uint64_t delta(uint64_t now, uint64_t *was)
{
	uint64_t d = now != UINT64_MAX && *was != UINT64_MAX ? now - *was : 0u;
	*was = now;
	return d;
}

// with the loops' stats: this run's id, "<boot id>/<64 random bits>", on its settings line and each bank's line in
// PROF_FILE, so that no bank or window of another run, or of another boot, passes for this one's (#179 R3); "" if
// either cannot be read, said once, and the reader then refuses the run
static const char *run_id(void)
{
	static char id[64];
	static bool tried;
	if (!tried) {
		tried = true;
		char boot[40] = "";
		uint64_t r = 0;
		FILE *f = fopen("/proc/sys/kernel/random/boot_id", "r");
		bool ok = f != NULL && fgets(boot, sizeof boot, f) != NULL && strlen(boot) == 37u && boot[36] == '\n';
		if (f != NULL) {
			fclose(f);
		}
		ok = ok && getrandom(&r, sizeof r, 0) == (ssize_t)sizeof r;
		if (ok) {
			boot[36] = '\0';
			snprintf(id, sizeof id, "%s/%016" PRIx64, boot, r);
		} else {
			say(LOG_WARNING, "%s: no run id (boot id or random bits not read): its windows cannot be measured",
			    S.slow.path);
		}
	}
	return id;
}

// a line of loop i's to PROF_FILE; not written, the errno kept for its end line (prof_log), if none is there yet
static void file_line(unsigned i, const char *line)
{
	if (!prof_file_line(&S.slow, line) && S.sl[i].pr.lost == 0) {
		S.sl[i].pr.lost = S.slow.err;
	}
}

// loop i's settings line to syslog, and to PROF_FILE whole; with its stats, the run's id after it there
static void settings_write(unsigned i)
{
	const struct loop *l = S.cfg.loops[i];
	char b[PROF_SAY], f[PROF_SAY + 128u];
	prof_settings(&l->prof, l->name, b, sizeof b);
	say(LOG_INFO, "%s", b);
	size_t n = prof_settings(&l->prof, l->name, f, sizeof f);
	if (prof_stats_of(&l->prof) != NULL && n < sizeof f) {
		snprintf(f + n, sizeof f - n, "; run %s", run_id());
	}
	file_line(i, f);
}

// a bank's line as prof_bank_line writes it, then the run's id, the count of its bins over all three sets (the
// total's, the ring's, the ring's over 30 us), and the CRC-32 of the line up to there, into line[BANK_LINE]: a bank
// edited, cut, or taken from another run does not check (#179 R3)
#define BANK_LINE (PROF_STATS_LINE + 128u)      // with room for those after the longest line
static size_t bank_signed(const struct loop *l, const struct prof_stats *st, const struct prof_bank *b, char *line)
{
	size_t n = prof_bank_line(&l->prof, st, l->name, b, line, PROF_STATS_LINE);
	uint64_t bins = 0;
	for (unsigned s = 0; s < PROF_BIN_SETS; ++s) {
		for (unsigned k = 0; k < PROF_BINS; ++k) {
			bins += b->bins[s][k];
		}
	}
	n += (size_t)snprintf(line + n, BANK_LINE - n, "; run %s; bins %" PRIu64, run_id(), bins);
	uint32_t c = crc32((const uint8_t *)line, n);
	n += (size_t)snprintf(line + n, BANK_LINE - n, "; crc32 %08" PRIx32, c);
	return n;
}

// a bank's line to PROF_FILE whole, true if it is; if it cannot be, said here with its number, since the window is
// then lost and a later line clears the file's error
static bool bank_write(const struct loop *l, const struct prof_stats *st, const struct prof_bank *b, char *line)
{
	if (prof_file_text(&S.slow, line, bank_signed(l, st, b, line))) {
		return true;
	}
	say(LOG_WARNING, "%s 10 s %s#%" PRIu64 ": not written to %s (%s): that window is lost", l->name,
	    b->teardown ? "teardown " : "", b->seq, S.slow.path, strerror(S.slow.err));
	return false;
}

// at the stop request, the longest housekeeping waits for the loop's next pass to hand a bank over: 800 passes of a
// loop in busy mode
#define STOP_WAIT_MS 100

static int64_t mono_ns(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return (int64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

// With loop i's stats (loop_prof.h struct prof_stats), its banks to PROF_FILE whole; a bank not written: the errno in
// its `lost`, if none is there yet.
// - Every 10 s (BANK_TICK): the bank it completed since the last time, if any; then the next requested.
// - At the stop request (BANK_STOP), the loop still running as socket mode set it up: the bank of the request before,
//   if it is not out yet, then one more requested, each taken as the loop's next pass hands it over, so that each
//   closes one request and the second ends at the stop: the run's last graded bank, its number and its last pass in
//   its end[0], end[1]. A bank the loop does not hand over in STOP_WAIT_MS (no pass: held off its core, or stopped):
//   said, end[0] 0, since a bank it hands over later holds passes of the teardown.
// - Once the loop's thread has stopped (BANK_END): any bank it handed over since, then its own (prof_bank_final), all
//   the teardown's, the passes since the stop's bank, in no graded window: the last's number and last pass in end[2],
//   end[3].
// Each bank taken or closed: its number in its `seq`.
// True when the stop's bank (BANK_STOP) or the last (BANK_END) is in the file.
static bool bank_log(unsigned i, unsigned at)
{
	static struct prof_bank b;
	static char line[BANK_LINE];
	const struct loop *l = S.cfg.loops[i];
	struct prof_stats *st = prof_stats_of(&l->prof);
	uint64_t *end = S.sl[i].pr.end, *seq = &S.sl[i].pr.seq;
	int *lost = &S.sl[i].pr.lost;
	if (at == BANK_STOP) {
		int64_t until = mono_ns() + STOP_WAIT_MS * 1000000;
		end[0] = end[1] = 0;
		for (unsigned k = 0; k < 2u; ++k) {
			uint64_t rq = k == 0u ? atomic_load_explicit(&st->req, memory_order_relaxed) : prof_bank_request(st);
			while (*seq < rq) {
				if (prof_bank_take(st, &b)) {
					*seq = b.seq;
					bool written = bank_write(l, st, &b, line);
					if (!written && *lost == 0) {
						*lost = S.slow.err;
					}
					end[0] = written && k == 1u ? b.seq : 0u;
					end[1] = written && k == 1u ? b.pass_end : 0u;
				} else if (mono_ns() >= until) {
					say(LOG_WARNING, "%s 10 s: request %" PRIu64 " at the stop not handed over in %d ms (no pass): its "
					    "passes are the teardown's, the run reads as cut short", l->name, rq, STOP_WAIT_MS);
					return false;
				} else {
					clock_nanosleep(CLOCK_MONOTONIC, 0, &(struct timespec){0, 50000}, NULL);
				}
			}
		}
		return end[0] != 0u;
	}
	while (prof_bank_take(st, &b)) {
		// at the end, one the loop handed over after the stop's wait: the teardown's too
		*seq = b.seq;
		b.teardown = at == BANK_END;
		if (!bank_write(l, st, &b, line) && *lost == 0) {
			*lost = S.slow.err;
		}
		if (at == BANK_TICK) {
			break;
		}
	}
	if (at == BANK_TICK) {
		(void)prof_bank_request(st);
		return false;
	}
	prof_bank_final(&l->prof, st, &b);
	*seq = b.seq;
	end[2] = b.seq;
	end[3] = b.pass_end;
	if (bank_write(l, st, &b, line)) {
		return true;
	}
	if (*lost == 0) {
		*lost = S.slow.err;
	}
	return false;
}

// a record of the stats' rings to PROF_FILE whole, as prof_rec_format writes it, then the run's id, its ring and its
// number there (from 0, one more each: one lost, twice or out of its order shows), and the CRC-32 of the line up to
// there (#179 R3)
static bool rec_write(const struct loop *l, const struct prof_stats *st, const struct prof_did_rec *r, unsigned ring,
		      uint32_t n)
{
	char b[PROF_DID_LINE + 128u];
	size_t o = prof_rec_format(&l->prof, st, l->name, r, b, PROF_DID_LINE);
	o += (size_t)snprintf(b + o, sizeof b - o, "; run %s; %s rec %" PRIu32, run_id(),
			      ring == PROF_RING_SLOW ? "slow" : "kept", n);
	uint32_t c = crc32((const uint8_t *)b, o);
	o += (size_t)snprintf(b + o, sizeof b - o, "; crc32 %08" PRIx32, c);
	return prof_file_text(&S.slow, b, o);
}

// the run's end line of a loop with stats, as the loop stopped: its last graded bank and the teardown's (bank_log),
// each ring's records (numbered 0 to one less), for the listener its report's late PDUs by input (late, NULL: none),
// the run's id, and the CRC-32 of the line up to there (#179 R3)
static size_t end_signed(const struct loop *l, const struct prof_stats *st, const uint64_t end[4], const uint64_t *late,
			 char *e, size_t len)
{
	size_t n = (size_t)snprintf(e, len, "%s 10 s end: #%" PRIu64 " to pass %" PRIu64 "; teardown #%" PRIu64 " to pass %"
				    PRIu64 "; records slow %" PRIu32 ", kept %" PRIu32, l->name, end[0], end[1], end[2],
				    end[3], atomic_load(&st->head), atomic_load(&st->khead));
	for (unsigned k = 0; late != NULL && k < PROF_IN && n < len; ++k) {
		n += (size_t)snprintf(e + n, len - n, "%s%" PRIu64, k == 0u ? "; late by input " : ",", late[k]);
	}
	n += (size_t)snprintf(e + n, len - n, "; run %s", run_id());
	uint32_t c = crc32((const uint8_t *)e, n);
	n += (size_t)snprintf(e + n, len - n, "; crc32 %08" PRIx32, c);
	return n;
}

// every 10 s and at stop, a loop's record (loop_prof.h): each slow pass since the last time to PROF_FILE, and one short
// line here, two with the loop's stats (AVB_LOOP_STATS=1) and the prefetch on; and with the stats, the passes in a
// bank's line (bank_log), and at stop, the loop stopped, the teardown's bank, the last records, then the run's end line
// (late: the listener's report's late PDUs by input, PROF_IN of them, NULL: none), only if every line of the run was
// written and the stop request closed a bank
static void prof_log(unsigned i, bool stop, const uint64_t *late)
{
	struct loop *l = S.cfg.loops[i];
	struct loop_prof *p = &l->prof;
	if (!atomic_load_explicit(&p->ready, memory_order_acquire)) {
		return;
	}
	struct prof_sum s = {
		.passes = delta(atomic_load_explicit(&p->passes, memory_order_relaxed), &S.sl[i].pr.passes),
		.cycles = delta(atomic_load_explicit(&p->cycles, memory_order_relaxed), &S.sl[i].pr.cycles),
		.cycle_ticks = delta(atomic_load_explicit(&p->cycle_ticks, memory_order_relaxed), &S.sl[i].pr.ticks),
		.pf_done = delta(atomic_load_explicit(&p->pf_done, memory_order_relaxed), &S.sl[i].pr.pf_done),
		.pf_skipped = delta(atomic_load_explicit(&p->pf_skipped, memory_order_relaxed), &S.sl[i].pr.pf_skipped),
		.syscalls = delta(atomic_load_explicit(&p->syscalls, memory_order_relaxed), &S.sl[i].pr.syscalls),
	};
	for (unsigned k = 0; k < PROF_OVER; ++k) {
		s.over[k] = delta(atomic_load_explicit(&p->over[k], memory_order_relaxed), &S.sl[i].pr.over[k]);
	}
	// with stats: the bank first, then the records in the stats' rings, with what each did: at stop, the loop stopped,
	// those of every pass of the last bank
	struct prof_stats *st = prof_stats_of(p);
	uint64_t *end = S.sl[i].pr.end;
	int *lost = &S.sl[i].pr.lost;
	bool ended = st != NULL && bank_log(i, stop ? BANK_END : BANK_TICK);
	// the drops since the last line
	s.lost = delta(atomic_load_explicit(&p->drops, memory_order_relaxed), &S.sl[i].pr.drops);
	struct prof_rec r;
	char b[PROF_LINE];
	while (st == NULL && prof_take(p, &r)) {
		prof_format(p, l->name, &r, b, sizeof b);
		if (prof_file_line(&S.slow, b)) {
			s.written++;
		} else {
			s.lost++;
			s.file_err = S.slow.err;
		}
	}
	struct prof_did_rec dr;
	uint32_t n;
	for (unsigned ring = PROF_RING_SLOW; st != NULL && ring <= PROF_RING_KEPT; ++ring) {
		while (prof_take_did(st, ring, &dr, &n)) {
			if (rec_write(l, st, &dr, ring, n)) {
				s.written++;
			} else {
				s.lost++;
				s.file_err = S.slow.err;
				*lost = *lost != 0 ? *lost : S.slow.err;
			}
		}
	}
	// at stop, the end line once the last bank and every record are in the file, and only if every line of the run
	// was and the stop's bank is among them: the loop has stopped, so no record comes after it
	if (stop && st != NULL && (!ended || *lost != 0)) {
		say(LOG_WARNING, "%s 10 s end: not written to %s: a line of the run before it was not (%s): the run reads as "
		    "cut short", l->name, S.slow.path, strerror(*lost != 0 ? *lost : S.slow.err));
	} else if (stop && st != NULL && end[0] == 0u) {
		say(LOG_WARNING, "%s 10 s end: not written to %s: no bank closed at the stop request: the run reads as cut "
		    "short", l->name, S.slow.path);
	} else if (stop && st != NULL) {
		char e[PROF_SAY + 256u];
		size_t n = end_signed(l, st, end, late, e, sizeof e);
		if (!prof_file_text(&S.slow, e, n)) {
			say(LOG_WARNING, "%s 10 s end: #%" PRIu64 " to pass %" PRIu64 ": not written to %s (%s): the run reads as "
			    "cut short", l->name, end[0], end[1], S.slow.path, strerror(S.slow.err));
		}
	}
	char line[PROF_SAY];
	prof_summary(p, l->name, &s, line, sizeof line);
	say(LOG_INFO, "%s", line);
	if (st != NULL && p->pf_on) {
		uint64_t lines, prefetches;
		prof_cut_take(st, &S.cut_was[i], &lines, &prefetches);
		prof_cut(l->name, lines, prefetches, line, sizeof line);
		say(LOG_INFO, "%s", line);
	}
}

static void tick_sockets(void)
{
	if (++S.tick % 10u != 0u) {
		return;
	}
	// every second: each socket's NAPI still its queue's, the talker's fallback (first: no line before it), passes
	struct rtc_poll_queues q;
	const int queue[2] = {S.cfg.xsk_tx, S.cfg.xsk_rx};
	bool released = rtc_poll_fallback_placed(); // the talker, the second past (with this check below)
	int rc = S.renumbered ? -ESTALE : list_queues(&q);
	if (rc == 0) {
		fallback_check(q.rx[S.cfg.xsk_tx]);
		for (unsigned i = 0; i < 2u; ++i) {
			// none while the port is closed
			uint32_t has = (unsigned)queue[i] < q.n_rx ? q.rx[queue[i]] : 0u;
			if (has != 0u && has != S.sl[i].napi) {
				say(LOG_ERR, "%s socket polls NAPI %u, RX queue %d now has %u: the sockets bind again",
				    S.cfg.loops[i]->name, S.sl[i].napi, queue[i], has);
				S.renumbered = true;
			}
		}
	} else if (!S.renumbered) {
		S.fb_unread = "the interface's queues";
		S.fb_err = rc < 0 ? -rc : rc;
	}
	if (S.tick == 50u && !S.fb_known) {
		say(LOG_ERR,
		    "%s NAPI thread: not read in the 5 s since the start (%s%s%s); the talker's streams are held "
		    "(media_fault_napi)",
		    S.cfg.loops[0]->name, S.fb_unread, S.fb_err != 0 ? ": " : "",
		    S.fb_err != 0 ? strerror(S.fb_err) : "");
	}
	released = released && rtc_poll_fallback_placed();
	for (unsigned i = 0; i < 2u; ++i) {
		struct loop *l = S.cfg.loops[i];
		uint64_t p = atomic_load_explicit(&l->passes, memory_order_relaxed);
		bool moving = p != S.sl[i].passes;
		S.sl[i].passes = p;
		if (moving && S.sl[i].stalled) {
			say(LOG_INFO, "%s loop: passes again", l->name);
			S.sl[i].stalled = false;
		} else if (!moving && S.sl[i].ever && !S.sl[i].stalled && (i != 0u || released)) {
			// not for a talker held in the second: its loop then has no stream, and the check says why
			say(LOG_WARNING, "%s loop: no pass for 1 s (no stream, or held off its core)", l->name);
			S.sl[i].stalled = true;
		}
		S.sl[i].ever = S.sl[i].ever || moving;
		// once the loop thread has opened its counters: how (loop_prof.h)
		if (!S.sl[i].pr.said && atomic_load_explicit(&l->prof.ready, memory_order_acquire)) {
			// to the file too: its lines from here on are this run's
			char b[PROF_SAY];
			prof_describe(&l->prof, l->name, b, sizeof b);
			say(LOG_INFO, "%s", b);
			file_line(i, b);
			settings_write(i);
			S.sl[i].pr.said = true;
		}
	}
	if (S.tick % 100u != 0u) {
		return;
	}
	// every 10 s: the readbacks
	for (unsigned i = 0; i < 2u; ++i) {
		struct loop *l = S.cfg.loops[i];
		struct loop_stats st;
		loop_stats(l, &S.sl[i].snap, &st);
		uint64_t vol = delta(status_count(S.sl[i].napi_pid, "voluntary_ctxt_switches"), &S.sl[i].vol);
		uint64_t inv = delta(status_count((pid_t)atomic_load(&l->tid), "nonvoluntary_ctxt_switches"), &S.sl[i].invol);
		say(LOG_INFO,
		    "%s loop: %llu passes in 10 s, work per slot p50 %u us p99.9 %u us max %llu ns; "
		    "%llu preemptions; NAPI %u thread %d ran %llu times (fallback)",
		    l->name, (unsigned long long)st.passes, st.p50_us, st.p999_us, (unsigned long long)st.max_ns,
		    (unsigned long long)inv, S.sl[i].napi, (int)S.sl[i].napi_pid, (unsigned long long)vol);
		prof_log(i, false, NULL);
	}
}

// the generic netlink socket, and the netdev family's number
static int netdev_open(void)
{
	S.nl = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC, NETLINK_GENERIC);
	if (S.nl < 0) {
		return -errno;
	}
	struct req r;
	req_init(&r, GENL_ID_CTRL, CTRL_CMD_GETFAMILY, 0);
	put_attr(&r, CTRL_ATTR_FAMILY_NAME, "netdev", sizeof "netdev");
	S.family = 0;
	int rc = talk(&r, family_id, &S.family);
	if (rc == 0 && S.family == 0u) {
		rc = -ENOENT;
	}
	if (rc != 0) {
		close(S.nl);
		S.nl = -1;
	}
	return rc;
}

int rtc_poll_start(const struct rtc_poll_cfg *cfg)
{
	S.cfg = *cfg;
	S.tick = S.rebuilds = S.wakeups = 0;
	S.sockets = cfg->sockets;
	S.renumbered = S.fb_known = S.fb_placed = false;
	S.fb_unread = "none yet";
	S.fb_err = 0;
	S.hk_prio = cfg->sockets ? cfg->loop_prio + 1 : HK_PRIO;
	CPU_ZERO(&S.away);
	if (cfg->sockets) {
		if (cfg->tx_cpu < 0 || cfg->tx_cpu >= CPU_SETSIZE || cfg->rx_cpu < 0 || cfg->rx_cpu >= CPU_SETSIZE ||
		    cfg->tx_cpu == cfg->rx_cpu || cfg->hk_cpu == cfg->tx_cpu || cfg->hk_cpu == cfg->rx_cpu ||
		    cfg->loop_prio < 1 || cfg->loop_prio >= 99) {
			return fail("the loop CPUs and priority", -EINVAL);
		}
		CPU_SET(cfg->tx_cpu, &S.away);
		CPU_SET(cfg->rx_cpu, &S.away);
	} else if (cfg->cpu >= 0 && cfg->cpu < CPU_SETSIZE) {
		CPU_SET(cfg->cpu, &S.away);
	}
	S.ifindex = if_nametoindex(cfg->ifname);
	if (S.ifindex == 0u) {
		return fail(cfg->ifname, -errno);
	}
	if (!cfg->sockets && (cfg->cpu < 0 || cfg->cpu >= CPU_SETSIZE)) {
		return fail("the polling CPU", -EINVAL);
	}
	int rc = netdev_open();
	if (rc != 0) {
		return fail("the netdev netlink family", rc);
	}
	// one poll per queue: the driver's flag, the class A pair only when asked
	if (!S.flag_set) {
		S.flag_bit = flag_bit();        // else rtc_poll_socket_prepare's, which set the flag by it
	}
	if (cfg->sockets) {
		return start_sockets(cfg);
	}
	if (S.flag_bit >= 0) {
		if (cfg->class_a_only && cfg->xsk_tx >= 0 && cfg->xsk_rx >= 0) {
			char map[64] = "", want[64] = "";
			if (file_read(MAP_PARAM, map, sizeof map) == 0) {
				size_t o = 0;
				for (int t = 0; t < RTC_POLL_MAX_Q / 2 && o < sizeof want; ++t) {
					o += (size_t)snprintf(want + o, sizeof want - o, "%s%d", t ? "," : "",
							      t == cfg->xsk_tx ? cfg->xsk_rx : -1);
				}
				if (strcmp(map, want) != 0) {
					rc = file_write(MAP_PARAM, want);
					if (rc != 0) {
						return fail(MAP_PARAM, rc);
					}
					snprintf(S.map_was, sizeof S.map_was, "%s", map);
				}
			}
		}
		uint32_t v = 0;
		rc = flags_get(&v);
		if (rc == 0 && !(v & (1u << S.flag_bit))) {
			rc = flag_put(true);
			S.flag_set = rc == 0;
		}
		if (rc != 0) {
			return fail(FLAG_NAME, rc);
		}
	} else {
		say(LOG_WARNING, "the driver has no %s flag: its TX channels' NAPIs are polled on their own", FLAG_NAME);
	}
	(void)hk_raise();               // no record in this mode
	rc = ring_open();
	if (rc != 0) {
		return fail("io_uring SQPOLL", rc);
	}
	uint32_t ids[MAX_IDS];
	unsigned n = 0;
	rc = wanted(ids, &n);
	if (rc != 0) {
		return fail("the interface's queues", rc);
	}
	rc = build(ids, n);
	if (rc != 0) {
		return fail("the NAPI list", rc);
	}
	S.on = true;
	struct sched_param sp = {0};
	int pol = S.sqp_tid > 0 ? sched_getscheduler(S.sqp_tid) : -1;
	if (S.sqp_tid > 0) {
		(void)sched_getparam(S.sqp_tid, &sp);
	}
	say(LOG_INFO, "on: %s, %s, thread %d policy %d prio %d, %u housekeeping threads raised to FIFO %d", cfg->ifname,
	    cfg->class_a_only ? "the class A pair only" : "every queue", (int)S.sqp_tid, pol, sp.sched_priority,
	    S.n_hk, HK_PRIO);
	return 0;
}

bool rtc_poll_tick(void)
{
	if (!S.on) {
		return true;
	}
	if (S.sockets) {
		tick_sockets();
		return !S.renumbered;
	}
	if (S.sq_flags != NULL && (__atomic_load_n(S.sq_flags, __ATOMIC_ACQUIRE) & IORING_SQ_NEED_WAKEUP)) {
		(void)syscall(__NR_io_uring_enter, S.ring, 0, 0, IORING_ENTER_SQ_WAKEUP, NULL, 0);
		S.wakeups++;
	}
	if (++S.tick % 10u != 0u) {
		return true;
	}
	uint32_t ids[MAX_IDS];
	unsigned n = 0;
	if (wanted(ids, &n) != 0) {
		return true;
	}
	if (n == S.n_ids && memcmp(ids, S.ids, n * sizeof ids[0]) == 0) {
		return true;
	}
	S.rebuilds++;
	int rc = build(ids, n);
	if (rc != 0) {
		// not polled until a later second builds it (an ifdown/up in progress): the interrupt path meanwhile
		say(LOG_WARNING, "rebuilding the NAPI list: %s; interrupts until it builds", strerror(-rc));
		xsk_set_polled(false);
		S.n_ids = 0;
	}
	return true;
}
