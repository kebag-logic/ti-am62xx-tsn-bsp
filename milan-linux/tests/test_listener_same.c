// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_listener_same.c - measuring changes no decision of the listener. Its own loop, listener_main(), runs on a made
// clock with a fixed list of PDUs, and prints what the playout gets of each and the inputs' counters. Built once as
// listener.c is and once with MEDIA_TM, as listener_tm.c is, the two must print the same (Makefile,
// check-listener-same).
//
// Time passes only in calls that both builds make: the wait, the change of the bindings, a read of the ring. Reading the
// clock takes none. So a decision that one build makes at another reading than the other shows.
//
// usage: test_listener_same ring|packet

#define _GNU_SOURCE
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/socket.h>
#include <time.h>

#include "../src/gptp_time.h"
#include "../src/media.h"
#include "../src/playout.h"
#include "../src/rxsock.h"
#include "../src/xsk.h"

#define US 1000ll
#define MS 1000000ll

static struct gptp_reading clock_now = {.gptp = 1700000000000 * MS, .mono_raw = 5000 * MS, .jumps = 3};
static int64_t mono_now = 7000 * MS;

static struct gptp_reading test_gptp_read(const struct gptp_time *g) { (void)g; return clock_now; }
static int test_clock_gettime(clockid_t id, struct timespec *ts);
static int test_clock_nanosleep(clockid_t id, int flags, const struct timespec *until, struct timespec *left);
static void test_tick_align(struct timespec *tick, long phase);
static int test_eventfd_write(int fd, eventfd_t value);
static ssize_t test_recv(int fd, void *buf, size_t len, int flags);
static int test_recvmmsg(int fd, struct mmsghdr *msgs, unsigned n, int flags, struct timespec *timeout);
static long test_write_map(struct playout *p, unsigned path, int64_t f, const struct playout_map *m, unsigned n,
			   const int32_t *samples, unsigned frames, struct media_trace_record *trace);

#define gptp_read test_gptp_read
#define gptp_now(g) (test_gptp_read(g).gptp)
#define milan_mono_ns() (mono_now)
#define clock_gettime test_clock_gettime
#define clock_nanosleep test_clock_nanosleep
#define media_tick_align test_tick_align
#define eventfd_write test_eventfd_write
#define recv test_recv
#define recvmmsg test_recvmmsg
#define playout_write_map test_write_map
#include "../src/listener.c"

#if MEDIA_TM
#include "../src/media_tm_roll.h"
#endif

#define FRAMES 6
#define DMAC 0x91e0f0000012ull
#define SID(stream) (0x0200000000120000ull + (stream))
#define STREAMS 2u
#define INPUTS 4u                       // input k listens to stream k, input 2 to stream 0 too, input 3 to none
#define EARLY MILAN_LISTENER_BUFFER_NS
#define ORDINARY (1500 * US)
#define GUARD 20833ll                   // the one frame of the default guard
#define APPLY_NS (10 * US)              // what a change of the bindings takes
#define READ_NS (3 * US)                // and a read of the ring

static struct listener ls;
static struct milan_dp dp;
static struct playout out;
static struct media_clock mc;
static bool packet;                     // the packet socket alone, no ring
static unsigned slot;                   // the waits so far

static void advance(int64_t ns)
{
	clock_now.gptp += ns;
	clock_now.mono_raw += ns;
	mono_now += ns;
}

// ---- the PDUs --------------------------------------------------------------------------------------------------------

struct arrival {
	unsigned at;                    // the slot, or which change of the bindings it waits over
	unsigned stream;
	int64_t ahead;                  // of its stamp, at the end of the slot's wait or before the change
	unsigned skips;                 // sequence numbers
	bool mr, tu, no_tv;             // mr: toggled from here on
};

#define SLOTS 1200u
#define STEP_AT 60u                     // gPTP time steps, by nothing: only the telemetry looks for it
#define IDLE_FROM 700u                  // the playout is idle from here to IDLE_TO
#define IDLE_TO 900u
// In place of the slot's ordinary PDU
static const struct arrival in_slot[] = {
	{.at = 90, .ahead = EARLY + 5 * US}, {.at = 91, .ahead = EARLY - 5 * US}, {.at = 92, .ahead = EARLY + 200},
	{.at = 93, .ahead = EARLY - 200}, {.at = 95, .ahead = ORDINARY, .skips = 3},
	{.at = 100, .ahead = ORDINARY, .mr = true}, {.at = 104, .ahead = ORDINARY, .tu = true},
	{.at = 106, .ahead = ORDINARY, .no_tv = true}, {.at = 120, .ahead = -40 * US}, {.at = 130, .ahead = 15 * US},
	{.at = 131, .stream = 1, .ahead = -5 * US}, {.at = 140, .ahead = 300 * US}, {.at = 141, .ahead = 300 * US},
	// the first one is played where the stream was, the others at their own time, which the playout has reached
	{.at = 150, .ahead = 15 * US}, {.at = 151, .ahead = 15 * US}, {.at = 152, .ahead = GUARD + 200}, {.at = 153, .ahead = GUARD - 200},
	{.at = 750, .ahead = -260 * US}, {.at = 760, .ahead = -240 * US},
};
// Over the k-th change, which input 1 has every REBIND_SLOTS: on either side of each limit by less than APPLY_NS, the
// playout running at the first ones and idle at the last two
#define REBIND_SLOTS 100u
static const struct arrival over_change[] = {
	{.at = 1, .ahead = EARLY + 5 * US}, {.at = 1, .stream = 1, .ahead = EARLY + 5 * US}, {.at = 2, .ahead = EARLY + 15 * US},
	{.at = 3, .ahead = 25 * US, .skips = 2}, {.at = 3, .ahead = 5 * US}, {.at = 4, .ahead = ORDINARY, .mr = true},
	{.at = 5, .ahead = 5 * US, .tu = true}, {.at = 7, .ahead = -245 * US}, {.at = 8, .ahead = -255 * US},
};
static unsigned changes;

static struct {
	uint8_t frame[256];
	size_t len;
} queue[16];
static unsigned queued, taken;

static void put(const struct arrival *a, int64_t from)
{
	static const int32_t samples[FRAMES * 8];
	static uint8_t seq[STREAMS];
	static bool mr[STREAMS];
	seq[a->stream] = (uint8_t)(seq[a->stream] + a->skips);
	mr[a->stream] = mr[a->stream] != a->mr;
	struct aaf_params p = {.stream_id = SID(a->stream), .vlan_tci = 3u << 13 | 2u, .mr = mr[a->stream], .tu = a->tu,
			       .channels = 8, .frames = FRAMES};
	for (int b = 5; b >= 0; --b) {
		p.dst[5 - b] = (uint8_t)(DMAC >> (8 * b));
	}
	assert(queued < sizeof queue / sizeof queue[0]);
	queue[queued].len = aaf_build(queue[queued].frame, sizeof queue[0].frame, &p, seq[a->stream]++, !a->no_tv,
				      (uint32_t)(from + a->ahead), samples);
	queued++;
}

// Those of list[0..n-1] that are `at`. Which streams have one: a bit each
static unsigned put_all(const struct arrival *list, size_t n, unsigned at, int64_t from)
{
	unsigned streams = 0;
	for (size_t k = 0; k < n; ++k) {
		if (list[k].at == at) {
			put(&list[k], from);
			streams |= 1u << list[k].stream;
		}
	}
	return streams;
}

static void bind_input(unsigned i, unsigned stream)
{
	dp.sinks[i] = (struct milan_dp_sink){.stream_id = SID(stream), .dest_mac = DMAC, .vlan_id = 2, .listening = 1, .bound = 1,
					     .binds = dp.sinks[i].binds + 1u, .format = 0x0205022002006000ull, .started = 1};
}

static void print_counters(void)
{
	struct milan_media_listener l[MILAN_MEDIA_MAX_AAF];
	memset(l, 0, sizeof l);
	listener_report(&ls, l);
	for (unsigned i = 0; i < INPUTS; ++i) {
		printf("slot %u input %u: rx %llu early %llu late %llu mismatch %llu jumps %llu interrupted %llu underruns %llu "
		       "restarts %llu locked %u active %u;", slot, i, (unsigned long long)l[i].frames_rx,
		       (unsigned long long)l[i].early_timestamp, (unsigned long long)l[i].late_timestamp,
		       (unsigned long long)l[i].seq_mismatch, (unsigned long long)l[i].jumps,
		       (unsigned long long)l[i].stream_interrupted, (unsigned long long)l[i].underruns,
		       (unsigned long long)l[i].media_restarts, (unsigned)l[i].locked, (unsigned)l[i].active);
		for (unsigned k = 0; k < MILAN_COUNTERS; ++k) {
			printf(" %u", (unsigned)l[i].milan.value[k]);
		}
		printf("\n");
	}
}

// ---- what the listener calls -----------------------------------------------------------------------------------------

// A wait ends: a slot's PDUs are there, one of each stream. No streams in the last 100 slots: the inputs stop.
static void next_slot(int64_t until)
{
	advance(until - mono_now + slot % 7u * US);
	slot++;
	clock_now.jumps += slot == STEP_AT;
	if (slot % 50u == 0u) {
		print_counters();
	}
	if (slot == SLOTS) {
		atomic_store(&ls.stop, true);
	}
	atomic_store(&out.running, slot < IDLE_FROM || slot >= IDLE_TO);
	atomic_store(&out.next, media_clock_frame_at(&mc, clock_now.gptp) + 1);      // the frame of now is gone
	queued = taken = 0;
	unsigned given = put_all(in_slot, sizeof in_slot / sizeof in_slot[0], slot, clock_now.gptp);
	for (unsigned s = 0; s < STREAMS && slot < SLOTS - 100u; ++s) {
		if ((given & 1u << s) == 0u) {
			put(&(struct arrival){.stream = s, .ahead = ORDINARY}, clock_now.gptp);
		}
	}
	if (slot % REBIND_SLOTS == 0u) {
		bind_input(1, 1);
	}
}

static int64_t ns_of(const struct timespec *ts)
{
	return (int64_t)ts->tv_sec * 1000000000 + ts->tv_nsec;
}

static struct timespec ts_of(int64_t ns)
{
	return (struct timespec){ns / 1000000000, ns % 1000000000};
}

static int test_clock_gettime(clockid_t id, struct timespec *ts)
{
	*ts = ts_of(id == CLOCK_MONOTONIC ? mono_now : clock_now.mono_raw);
	return 0;
}

static void test_tick_align(struct timespec *tick, long phase)
{
	*tick = ts_of(mono_now - mono_now % TICK_NS + phase);
}

static int test_clock_nanosleep(clockid_t id, int flags, const struct timespec *until, struct timespec *left)
{
	(void)id, (void)flags, (void)left;
	next_slot(ns_of(until));
	return 0;
}

// The listener wakes its worker: it has applied a change of the bindings, and PDUs came in the meantime
static int test_eventfd_write(int fd, eventfd_t value)
{
	(void)fd, (void)value;
	int64_t before = clock_now.gptp;
	advance(APPLY_NS);
	queued = taken = 0;
	(void)put_all(over_change, sizeof over_change / sizeof over_change[0], changes++, before);
	return 0;
}

static ssize_t test_recv(int fd, void *buf, size_t len, int flags)
{
	(void)fd;
	if (!packet || taken == queued) {
		return -1;
	}
	if ((flags & MSG_PEEK) != 0) {
		return 1;
	}
	assert(queue[taken].len <= len);
	memcpy(buf, queue[taken].frame, queue[taken].len);
	return (ssize_t)queue[taken++].len;
}

static int test_recvmmsg(int fd, struct mmsghdr *msgs, unsigned n, int flags, struct timespec *timeout)
{
	(void)timeout;
	next_slot(mono_now - mono_now % TICK_NS + TICK_NS);
	unsigned got = 0;
	for (; got < n && taken < queued; ++got) {
		struct iovec *to = msgs[got].msg_hdr.msg_iov;
		msgs[got].msg_len = (unsigned)test_recv(fd, to->iov_base, to->iov_len, flags & ~MSG_PEEK);
	}
	return got > 0u ? (int)got : -1;
}

// What the playout gets, and takes: the frames past where it plays and its guard
static long test_write_map(struct playout *p, unsigned path, int64_t f, const struct playout_map *m, unsigned n,
			   const int32_t *samples, unsigned frames, struct media_trace_record *trace)
{
	(void)m, (void)n, (void)samples, (void)trace;
	int64_t left = f + (int64_t)frames - atomic_load(&p->next) - (int64_t)playout_guard(&p->cfg);
	long takes = !atomic_load(&p->running) ? -1 : left < 0 ? 0 : left < (int64_t)frames ? (long)left : (long)frames;
	printf("slot %u change %u write: input %u frame %lld takes %ld\n", slot, changes, path, (long long)f, takes);
	return takes;
}

int rxsock_open(struct rxsock_state *s, const char *ifname, int (*filter)(int fd, uint64_t mac), int *ifindex)
{
	(void)ifname, (void)filter;
	*ifindex = 1;
	atomic_store(&s->result, 1);
	return 1000;                    // no such descriptor: every call on it is this test's, or is not to matter
}

static struct xsk { int none; } ring;
struct xsk *xsk_rx_open(const char *ifname, unsigned qid, const char **step)
{
	(void)ifname, (void)qid, (void)step;
	return packet ? NULL : &ring;
}

unsigned xsk_rx_peek(struct xsk *x, const uint8_t **frames, size_t *lens, unsigned max)
{
	(void)x;
	unsigned n = 0;
	for (; n < max && taken < queued; ++n, ++taken) {
		frames[n] = queue[taken].frame;
		lens[n] = queue[taken].len;
	}
	return n;
}

void xsk_rx_release(struct xsk *x, unsigned n) { (void)x, (void)n; advance(READ_NS); }
void xsk_rx_poll(struct xsk *x) { (void)x; }
uint64_t xsk_rx_drops(const struct xsk *x) { (void)x; return 0; }
void xsk_rx_lines(const struct xsk *x, unsigned n, size_t head, struct pf_set *s) { (void)x, (void)n, (void)head, (void)s; }
unsigned xsk_set_busy(struct xsk *x, bool on) { (void)x, (void)on; return 0; }
unsigned xsk_napi_id(const struct xsk *x) { (void)x; return 0; }
bool xsk_zero_copy(const struct xsk *x) { (void)x; return true; }
bool xsk_huge_pages(const struct xsk *x) { (void)x; return true; }
void xsk_close(struct xsk *x) { (void)x; }

#if MEDIA_TM
static void say(int level, const char *fmt, ...) { (void)level; (void)fmt; }

static void tm_start(char name[64])
{
	snprintf(name, 64, "/milan-listener-same-%d", (int)getpid());
	struct mtm_settings set = {.inputs = INPUTS, .guard_ns = playout_lead_ns(&out.cfg), .stop_ns = ls.cfg.interrupt_ns};
	assert(media_tm_start(name, &set, say));
}
#endif

int main(int argc, char **argv)
{
	assert(argc == 2);
	packet = strcmp(argv[1], "packet") == 0;
	media_diagnostics = true;
	dp.magic = MILAN_DP_MAGIC;
	dp.version = MILAN_DP_VERSION;
	dp.n_sinks = INPUTS;
	bind_input(0, 0);
	bind_input(1, 1);
	bind_input(2, 0);
	out.cfg.channels = 32;
	media_clock_init(&mc);
	media_clock_init(&ls.clock);
	static struct listener_filter filter;
	ls.filter = &filter;
	ls.cfg = (struct listener_cfg){.n_streams = INPUTS, .channels = {8, 8, 8, 8}, .pto_ns = 2000000, .early_ns = EARLY,
				       .interrupt_ns = 10 * MS, .cpu = -1, .xsk_queue = 0, .out = &out, .dp = &dp, .mc = &mc};
#if MEDIA_TM
	char name[64];
	tm_start(name);
#endif
	listener_main(&ls);
#if MEDIA_TM
	media_tm_roll(NULL, NULL, mono_now, clock_now.gptp);
	assert(mtm_listener.counts.by_kind[MTM_EARLY] > 0u && mtm_listener.counts.by_kind[MTM_LATE] > 0u);
	// the slack of the slot with the step, on the ring and on the packet socket
	assert(mtm_listener.series[0].closed.total_left_out == 1u);
	media_tm_remove(name);
#endif
	print_counters();
	return 0;
}
