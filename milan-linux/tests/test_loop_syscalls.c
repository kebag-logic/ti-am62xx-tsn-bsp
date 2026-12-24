// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_loop_syscalls.c - milan-mediad -Z's loops make no system call but their socket's sendto and recvfrom, and so
// wake no thread (loop.h), as the kernel sees it: the real talker (LOOP 1) or listener (LOOP 2) thread runs in busy
// mode under a seccomp filter that traps every other call (syscall_trap.h). The AF_XDP socket is the test's (src/xsk.c
// is not linked): its send and poll each make the one real call, on a datagram socket.
//
// LOOP 1, the talker: an AAF and the CRF output from a capture PCM (alsa-lib's null one) through the audio ring, the
// pace on (the SK-AM62B-P1's jack microphone, whose PCM this loop reads itself, is not part of it):
// - the outputs stopped and started while it runs, each of which posts the pitch: no trapped call while it streams,
//   and the pitch reaches the control, written by its own thread;
// - the outputs stopped for a while: the idle wait's calls, and the count in the loop's record (prof_syscalls) is the
//   kernel's, exactly;
// - the plant: the pitch's writer woken by each post (pitch_poll_ms 0): the trap sees the wakes.
// LOOP 2, the listener: an AAF input and the CRF input, stepped inline, rebound every 100 ms while their PDUs come:
// - no trapped call, though each binding is handed to the filter worker, which applies it, and the socket's drops
//   are read (getsockopt) by the worker, not by the loop;
// - the plant: the worker woken by each post (poll_ms 0): the trap sees the wakes.
// With LOOP_STATS (test_loop_stats_1 and _2), the same threads as milan-mediad has them with AVB_LOOP_STATS=1: also
// the line their first prefetch leaves out, counted once, in one prefetch; and every pass in the loop's bank, the
// listener's by its ring and its ring's PDUs.

#define _GNU_SOURCE
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include "syscall_trap.h"

#if LOOP_STATS
// The thread with the loop's stats, as talker_stats.c and listener_stats.c build it: its first prefetch leaves out
// exactly one line, at the set's cap of lines (the talker) or of spans (the listener), and the count must say one
// line in one prefetch, as the loop's own call site passes it.
#include "../src/loop_prefetch.h"
static unsigned prefetches, first_cut;
static void one_cut(struct pf_set *s)
{
	static _Alignas(64) char pad[PF_LINE * (PF_MAX_LINES + 1u)];
	if (++prefetches == 1u) {
#if LOOP == 1
		pf_add(s, pad, (PF_MAX_LINES + 1u - s->lines) * PF_LINE, false);
#else
		for (unsigned k = s->n; k <= PF_SPANS; ++k) {
			pf_add(s, pad + k * PF_LINE, PF_LINE, false);
		}
#endif
		first_cut = s->cut;
	}
	pf_touch(s);
}
#define pf_touch one_cut
#endif

#if LOOP == 1
// the packet socket, which needs CAP_NET_RAW: a datagram one, not bound (the AF_XDP one sends)
#define socket(domain, type, protocol) (socket)(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0)
#define bind(fd, addr, len) 0
#include "../src/talker.c"
#undef socket
#undef bind
#include "../src/audio_ring.h"
#include <alsa/asoundlib.h>
#elif LOOP == 2
static int fixture_setsockopt(int fd, int level, int name, const void *value, socklen_t len);
#define setsockopt fixture_setsockopt
#include "../src/listener.c"
#undef setsockopt
#include "../src/crf.h"
#endif

#if !LOOP_STATS
// listener_stats.c's or talker_stats.c's thread, stood in for: the start must take it for a loop with stats, and only
// for one (this unit's thread runs, which counts none)
static atomic_bool stats_thread;
#if LOOP == 1
void *talker_main_stats(void *arg)
{
	atomic_store(&stats_thread, true);
	return talker_main(arg);
}
#else
void *listener_main_stats(void *arg)
{
	atomic_store(&stats_thread, true);
	return listener_main(arg);
}
#endif
#endif

static int failures;
#define CHECK(cond, ...) \
	do { \
		bool ok_ = (cond); \
		failures += !ok_; \
		printf("[%s] ", ok_ ? "PASS" : "FAIL"); \
		printf(__VA_ARGS__); \
		printf("\n"); \
	} while (0)

static void sleep_ms(unsigned ms)
{
	struct timespec ts = {ms / 1000u, (long)(ms % 1000u) * 1000000L};
	nanosleep(&ts, NULL);
}

// ---- the AF_XDP socket, in the loop thread's calls -----------------------------------------------------------------

struct xsk {
	int fd[2];
};
static struct xsk sock;
static struct loop lp;
static atomic_bool trapped;             // the filter is on the loop thread
static atomic_uint polls;               // its passes since
static atomic_uint kernel_calls;        // calls the kernel trapped, and the last one's number
static atomic_int kernel_last;
static atomic_uint code_calls;          // and the calls the loop's own record has, since the filter

static struct xsk *sock_open(void)
{
	assert(socketpair(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK, 0, sock.fd) == 0);
	return &sock;
}

// once a pass: the filter on at the first one in busy mode, then what both counted so far
static void pass(void)
{
	static __thread uint64_t code0;
	if (!atomic_load(&trapped)) {
		if (atomic_load(&lp.busy) != LOOP_BUSY_YES) {
			return;
		}
		static const int allow[] = {SYS_sendto, SYS_recvfrom};
		trap_syscalls(allow, 2);
		trap_calls = 0;
		code0 = atomic_load(&lp.prof.syscalls);
		atomic_store(&trapped, true);
	}
	atomic_store(&code_calls, (unsigned)(atomic_load(&lp.prof.syscalls) - code0));
	atomic_store(&kernel_last, trap_last);
	atomic_store(&kernel_calls, trap_calls);
	atomic_fetch_add(&polls, 1u);
}

unsigned xsk_set_busy(struct xsk *x, bool on) { (void)x; return on ? 1u : 0u; }
unsigned xsk_napi_id(const struct xsk *x) { (void)x; return 1u; }
bool xsk_zero_copy(const struct xsk *x) { (void)x; return true; }
bool xsk_huge_pages(const struct xsk *x) { (void)x; return true; }
void xsk_close(struct xsk *x)
{
	if (x != NULL) {
		close(x->fd[0]);
		close(x->fd[1]);
	}
}

// waits up to 10 s for `n` more passes
static bool passes(unsigned n)
{
	unsigned was = atomic_load(&polls);
	for (unsigned i = 0; i < 10000u && atomic_load(&polls) - was < n; ++i) {
		sleep_ms(1);
	}
	return atomic_load(&polls) - was >= n;
}

static void reset(const char *name)
{
	memset(&lp, 0, sizeof lp);
	lp.name = name;
	atomic_store(&trapped, false);
	atomic_store(&polls, 0);
	atomic_store(&kernel_calls, 0);
	atomic_store(&code_calls, 0);
#if LOOP_STATS
	prefetches = first_cut = 0;
	(void)prof_stats_attach(&lp.prof);
#else
	// the first run's loop has stats, the second's none
	static unsigned runs;
	atomic_store(&stats_thread, false);
	if (runs++ == 0u) {
		(void)prof_stats_attach(&lp.prof);
	} else {
		prof_stats_detach(&lp.prof);
	}
#endif
}

// after the thread stopped: which thread its start took, and what its stats counted (LOOP_STATS)
static void stats_check(void)
{
#if !LOOP_STATS
	bool with = prof_stats_of(&lp.prof) != NULL;
	CHECK(atomic_load(&stats_thread) == with, "a loop %s stats: its start took the thread %s them", with ? "with" : "without",
	      atomic_load(&stats_thread) ? "with" : "without");
#else
	uint64_t was = 0, lines, made;
	prof_cut_take(prof_stats_of(&lp.prof), &was, &lines, &made);
	CHECK(prefetches > 0u && first_cut == 1u && lines == 1u && made == 1u,
	      "the stats: the first of %u prefetches left out %u line, counted as %llu lines in %llu prefetches", prefetches,
	      first_cut, (unsigned long long)lines, (unsigned long long)made);
	// every pass in the bank (none was requested), binned by its total; the listener's by its ring too, and sorted
	// by the ring's AAF PDUs of its input: 0 or 1 a pass, as the fixture's ring gives them (the CRF PDUs are not)
	const struct prof_stats *st = prof_stats_of(&lp.prof);
	const struct prof_bank *b = &st->bank[st->cur];
	uint64_t passes = atomic_load(&lp.prof.passes), total = 0, ring = 0, sorted = 0;
	for (unsigned k = 0; k < PROF_BINS; ++k) {
		total += b->bins[PROF_BIN_TOTAL][k];
		ring += b->bins[PROF_BIN_PHASE][k];
	}
	for (unsigned k = 0; k < PROF_PDUS; ++k) {
		sorted += b->n[k];
	}
	CHECK(passes > 0u && b->passes == passes && total == passes, "the bank: %llu passes of the loop's %llu, %llu binned",
	      (unsigned long long)b->passes, (unsigned long long)passes, (unsigned long long)total);
#if LOOP == 2
	CHECK(st->ring_phase == LISTENER_RING_PHASE && ring == passes && sorted == passes && b->n[0] > 0u && b->n[1] > 0u &&
	      sorted == b->n[0] + b->n[1], "the listener's bank by its ring: %llu binned, %llu passes with no PDU, %llu with "
	      "1, %llu with more", (unsigned long long)ring, (unsigned long long)b->n[0], (unsigned long long)b->n[1],
	      (unsigned long long)(sorted - b->n[0] - b->n[1]));
#else
	CHECK(st->ring_phase == 0u && ring == 0u && sorted == 0u, "the talker's bank: by its total only, %llu %llu",
	      (unsigned long long)ring, (unsigned long long)sorted);
#endif
#endif
}

static void loop_start(void)
{
	while (!atomic_load(&lp.published)) {
		sleep_ms(1);
	}
	atomic_store(&lp.mode, LOOP_ON);
}

// the datapath block, written as milan-ctrld does
static struct milan_dp dp;
#define DP_WRITE(...) \
	do { \
		__atomic_fetch_add(&dp.seq, 1u, __ATOMIC_SEQ_CST); \
		__VA_ARGS__; \
		__atomic_fetch_add(&dp.seq, 1u, __ATOMIC_SEQ_CST); \
	} while (0)

static struct gptp_time clk = {.phc_fd = -1};   // CLOCK_TAI

#if LOOP == 1
// ---- the talker ----------------------------------------------------------------------------------------------------

struct xsk *xsk_tx_open(const char *ifname, unsigned qid, const char **step)
{
	(void)ifname;
	(void)qid;
	(void)step;
	return sock_open();
}

static atomic_uint frames_sent;

void xsk_tx_poll(struct xsk *x)
{
	pass();
	(void)sendto(x->fd[0], "", 0, MSG_DONTWAIT, NULL, 0);
}

unsigned xsk_tx_send(struct xsk *x, const uint8_t *const *frames, const size_t *lens, unsigned n)
{
	(void)frames;
	(void)lens;
	atomic_fetch_add(&frames_sent, n);
	xsk_tx_poll(x);
	return n;
}

void xsk_tx_lines(const struct xsk *x, const size_t *lens, unsigned n, struct pf_set *s)
{
	(void)x;
	(void)lens;
	(void)n;
	(void)s;
}

// alsa-lib's control calls, as alsa_port.c uses them: the control's last value and its writer
static atomic_long control;
static atomic_uint control_writes;
static atomic_int control_tid;
static int fake_ctl;
int snd_ctl_open(snd_ctl_t **ctl, const char *name, int mode)
{
	(void)name;
	(void)mode;
	*ctl = (snd_ctl_t *)&fake_ctl;
	return 0;
}
int snd_ctl_close(snd_ctl_t *ctl) { (void)ctl; return 0; }
int snd_ctl_elem_info(snd_ctl_t *ctl, snd_ctl_elem_info_t *info) { (void)ctl; (void)info; return 0; }
long snd_ctl_elem_info_get_min(const snd_ctl_elem_info_t *info) { (void)info; return 750000; }
long snd_ctl_elem_info_get_max(const snd_ctl_elem_info_t *info) { (void)info; return 1005000; }
int snd_ctl_elem_write(snd_ctl_t *ctl, snd_ctl_elem_value_t *value)
{
	(void)ctl;
	atomic_store(&control, snd_ctl_elem_value_get_integer(value, 0));
	atomic_store(&control_tid, (int)gettid());
	atomic_fetch_add(&control_writes, 1u);
	return 0;
}

static void outputs(bool on)
{
	DP_WRITE(dp.sources[0].dest_mac_valid = dp.sources[1].dest_mac_valid = on);
}

// the playout thread's part: the capture into the ring, every 125 us
static struct audio_src *ring;
static atomic_bool fill_stop;
static void *filler(void *arg)
{
	(void)arg;
	while (!atomic_load(&fill_stop)) {
		audio_ring_fill(ring);
		struct timespec ts = {0, 125000};
		nanosleep(&ts, NULL);
	}
	return NULL;
}

static void run_talker(unsigned pitch_poll_ms)
{
	reset("talker");
	atomic_store(&frames_sent, 0);
	atomic_store(&control_writes, 0);
	struct audio_src *pcm = audio_alsa_open("null", "fake", 8, 48000, pitch_poll_ms);
	ring = pcm != NULL ? audio_ring_open(pcm, 576) : NULL;
	assert(ring != NULL);
	memset(&dp, 0, sizeof dp);
	dp.magic = MILAN_DP_MAGIC;
	dp.version = MILAN_DP_VERSION;
	dp.n_sources = 2;
	for (unsigned i = 0; i < 2; ++i) {
		dp.sources[i].stream_id = 1u + i;
		dp.sources[i].dest_mac = 0x91e0f0000001ull + i;
	}
	outputs(true);
	static struct talker tk;
	struct talker_cfg cfg = {.ifname = "lo", .priority = 3, .n_streams = 1, .channels = {8}, .usb_channels = 8, .crf = true,
				 .frames_per_pdu = 6, .pto_ns = 2000000, .fixed_delay_ns = 125000, .level_target = 96,
				 .level_max = 288, .late_ns = 1000000, .lead_ns = 125000, .pace_ns = 12176, .cpu = -1,
				 .src_mac = 0x020000000001ull, .src = ring, .clk = &clk, .dp = &dp, .loop = &lp,
				 .src_ring_on = audio_ring_on};
	pthread_t fill;
	atomic_store(&fill_stop, false);
	assert(pthread_create(&fill, NULL, filler, NULL) == 0);
	assert(talker_start(&tk, &cfg) == 0);
	loop_start();

	// streaming; the servo, the report and the datapath block's reads each 10 to 50 ms
	bool ran = passes(4000);
	unsigned kernel = atomic_load(&kernel_calls), code = atomic_load(&code_calls);
	unsigned sent = atomic_load(&frames_sent);
	if (pitch_poll_ms != 0u) {
		CHECK(ran && sent > 4000u, "the talker streams in busy mode: %u passes, %u PDUs", atomic_load(&polls), sent);
		CHECK(kernel == 0u && code == 0u, "streaming: %u system calls but sendto (the last %d), %u counted in the code",
		      kernel, atomic_load(&kernel_last), code);
	}
	if (!ran) {
		failures++;             // not streaming: nothing below to measure
		goto stop;
	}
	// stopped and started: each run of slots posts the pitch at its start and its end; the waits between are counted
	for (unsigned i = 0; i < 5u; ++i) {
		outputs(false);
		sleep_ms(60);
		outputs(true);
		ran = passes(800) && ran;
	}
	unsigned idle = atomic_load(&kernel_calls), idle_code = atomic_load(&code_calls);
	if (pitch_poll_ms != 0u) {
		CHECK(ran && idle > 0u && idle == idle_code, "stopped and started 5 times, its idle waits: %u system calls, %u "
		      "counted in the code", idle, idle_code);
		sleep_ms(2u * pitch_poll_ms + 50u);
		CHECK(atomic_load(&control_writes) >= 1u && atomic_load(&control) > 0 && atomic_load(&control_tid) != 0 &&
		      atomic_load(&control_tid) != atomic_load(&lp.tid),
		      "the pitch reaches the control by its own thread: %u writes, %ld", atomic_load(&control_writes),
		      atomic_load(&control));
	} else {
		CHECK(ran && idle >= idle_code + 10u, "the plant, a pitch post that wakes its writer: %u system calls the code "
		      "does not count, seen by the trap (5 runs, 2 posts each at least)", idle - idle_code);
	}
stop:
	talker_stop(&tk);
	stats_check();
	atomic_store(&fill_stop, true);
	pthread_join(fill, NULL);
	ring->close(ring);
}

int main(void)
{
	// the stats as they are measured: without the diagnostics
	media_diagnostics = !LOOP_STATS;
	run_talker(LOOP_PITCH_POLL_MS);
	run_talker(0);
	printf("test_loop_syscalls talker: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}

#elif LOOP == 2
// ---- the listener --------------------------------------------------------------------------------------------------

static atomic_uint config_calls;        // the sockets' multicast and filter calls
static atomic_uint drops_reads, drops_on_loop;

static bool on_loop(void)
{
	return atomic_load(&trapped) && (int)gettid() == atomic_load(&lp.tid);
}

static int fixture_setsockopt(int fd, int level, int name, const void *value, socklen_t len)
{
	(void)fd;
	(void)value;
	(void)len;
	if (level == SOL_PACKET || name == SO_ATTACH_FILTER) {
		atomic_fetch_add(&config_calls, 1u);
	}
	return 0;
}

int rxsock_open(struct rxsock_state *s, const char *ifname, int (*filter)(int fd, uint64_t mac), int *ifindex)
{
	(void)ifname;
	(void)filter;
	int fd[2];
	assert(socketpair(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK, 0, fd) == 0);
	*ifindex = 1;
	atomic_store(&s->result, 1);
	return fd[0];
}

struct xsk *xsk_rx_open(const char *ifname, unsigned qid, const char **step)
{
	(void)ifname;
	(void)qid;
	(void)step;
	return sock_open();
}

void xsk_rx_poll(struct xsk *x)
{
	pass();
	(void)recvfrom(x->fd[0], NULL, 0, MSG_DONTWAIT, NULL, NULL);
}

// a slot's PDUs: the AAF input's, and every 16th the CRF input's, 2 ms apart on its grid. With `fan` inputs bound to
// the AAF stream (LOOP_STATS): 3 or 8 of its PDUs a slot, in turn, and one of a stream no input is bound to; and the
// ring phase made 20 us longer by each release of PDUs. With `late_every`, that slot's AAF PDU is stamped 11 ms in the
// past, until `late_off`: the playout idle, a PDU late (listener.c)
#define AAF_MAC 0x91e0f0000001ull
#define CRF_MAC 0x91e0f0000002ull
#define FAN_SPIN_NS 20000
static uint8_t wire[11][FRAME_BYTES];
static bool served;
static unsigned fan, late_every;
static atomic_bool late_off;
unsigned xsk_rx_peek(struct xsk *x, const uint8_t **frames, size_t *lens, unsigned max)
{
	(void)x;
	(void)max;
	static uint64_t slot;
	served = !served;
	if (!served) {
		return 0;
	}
	int64_t t = gptp_now(&clk) + 1000000;
	static const int32_t samples[6 * 8];
	struct aaf_params p = {.stream_id = 1, .dst = {0x91, 0xe0, 0xf0, 0, 0, 1}, .src = {2, 0, 0, 0, 0, 1}, .channels = 8,
			       .frames = 6};
	unsigned n = 0;
	static uint8_t seq;
	int64_t t_aaf = late_every != 0u && !atomic_load(&late_off) && slot % late_every == late_every - 1u ? t - 12000000 : t;
	for (unsigned k = 0; k < (fan == 0u ? 1u : slot % 2u == 0u ? 3u : 8u); ++k) {
		lens[n] = aaf_build(wire[n], sizeof wire[n], &p, seq++, true, (uint32_t)t_aaf, samples);
		frames[n] = wire[n];
		n++;
	}
	if (fan != 0u) {
		struct aaf_params other = p;
		other.stream_id = 9;
		lens[n] = aaf_build(wire[n], sizeof wire[n], &other, (uint8_t)slot, true, (uint32_t)t, samples);
		frames[n] = wire[n];
		n++;
	}
	if (slot % 16u == 0u) {
		struct crf_pdu c = {.sv = true, .seq = (uint8_t)(slot / 16u), .type = CRF_TYPE_AUDIO_SAMPLE, .stream_id = 2,
				    .pull = CRF_MILAN_PULL, .base_frequency = CRF_MILAN_BASE_FREQUENCY, .data_len = 8,
				    .timestamp_interval = CRF_MILAN_INTERVAL, .n_timestamps = 1, .timestamps = {(uint64_t)t}};
		static const uint8_t dst[6] = {0x91, 0xe0, 0xf0, 0, 0, 2}, src[6] = {2, 0, 0, 0, 0, 1};
		lens[n] = crf_build(wire[n], sizeof wire[n], dst, src, &c);
		frames[n] = wire[n];
		n++;
	}
	slot++;
	return n;
}

static int64_t mono_ns(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

void xsk_rx_release(struct xsk *x, unsigned n)
{
	(void)x;
	if (fan != 0u && n > 0u) {
		for (int64_t end = mono_ns() + FAN_SPIN_NS; mono_ns() < end;) {
		}
	}
}

uint64_t xsk_rx_drops(const struct xsk *x)
{
	(void)x;
	atomic_fetch_add(&drops_reads, 1u);
	if (on_loop()) {
		atomic_fetch_add(&drops_on_loop, 1u);
	}
	return 7;
}

void xsk_rx_lines(const struct xsk *x, unsigned n, size_t head, struct pf_set *s)
{
	(void)x;
	(void)n;
	(void)head;
	(void)s;
}

// the AAF inputs, `inputs` of them, all bound to its stream; the CRF input after them; bound again `rebinds` times
// while it runs
static unsigned inputs = 1, rebinds = 5;
static void bind_both(void)
{
	DP_WRITE(for (unsigned i = 0; i <= inputs; ++i) {
		bool aaf = i < inputs;
		dp.sinks[i] = (struct milan_dp_sink){.stream_id = aaf ? 1u : 2u, .dest_mac = aaf ? AAF_MAC : CRF_MAC,
						     .listening = 1, .started = 1, .bound = 1, .binds = dp.sinks[i].binds + 1u};
	});
}

static void fan_check(void);
static void late_check(struct listener *ls);

static void run_listener(bool woken, unsigned n_inputs)
{
	reset("listener");
	inputs = n_inputs;
	fan = n_inputs > 1u ? n_inputs : 0u;
	atomic_store(&config_calls, 0);
	atomic_store(&drops_reads, 0);
	memset(&dp, 0, sizeof dp);
	dp.magic = MILAN_DP_MAGIC;
	dp.version = MILAN_DP_VERSION;
	dp.n_sinks = inputs + 1u;
	bind_both();
	static struct playout out;
	memset(&out, 0, sizeof out);
	out.cfg.channels = 8u * inputs;
	out.ring_frames = 1024;
	out.ring = calloc(1024u * 8u * inputs, sizeof(int32_t));
	assert(out.ring != NULL);
	static struct crf_rx_others others;
	memset(&others, 0, sizeof others);
	static struct crf_rx crf;
	struct crf_rx_cfg ccfg = {.ifname = "lo", .sink = inputs, .early_ns = 10000000, .interrupt_ns = 100000000, .cpu = -1,
				  .clk = &clk, .dp = &dp, .others = &others, .loop = true};
	assert(crf_rx_start(&crf, &ccfg) == 0);
	static struct listener ls;
	struct listener_cfg cfg = {.ifname = "lo", .n_streams = inputs, .channels = {8, 8, 8, 8}, .pto_ns = 2000000, .early_ns = 10000000,
				   .interrupt_ns = 100000000, .cpu = -1, .xsk_queue = 0, .out = &out, .clk = &clk, .dp = &dp,
				   .crf_others = &others, .loop = &lp, .crf = &crf};
	assert(listener_start(&ls, &cfg) == 0);
	if (woken) {
		ls.filter->poll_ms = 0;         // before the loop's first pass in busy mode
	}
	loop_start();
	bool ran = passes(2000);
	for (unsigned i = 0; i < rebinds; ++i) {
		bind_both();
		sleep_ms(100);
	}
	ran = passes(800) && ran;
	if (late_every != 0u) {
		// no more late PDUs, and the report published since (every 50 ms: listener.c REPORT_NS)
		atomic_store(&late_off, true);
		sleep_ms(150);
	}
	unsigned kernel = atomic_load(&kernel_calls), code = atomic_load(&code_calls);
	struct milan_media_listener l[MILAN_MEDIA_MAX_AAF];
	memset(l, 0, sizeof l);
	listener_report(&ls, l);
	struct milan_media_crf c;
	crf_rx_report(&crf, &c);
	if (fan != 0u) {
		CHECK(ran && l[0].frames_rx > 0u && l[inputs - 1u].frames_rx > 0u && c.pdus > 0u, "%u inputs bound to one "
		      "stream receive it: %u passes, AAF PDUs %llu and %llu", inputs, atomic_load(&polls),
		      (unsigned long long)l[0].frames_rx, (unsigned long long)l[inputs - 1u].frames_rx);
	} else if (late_every != 0u) {
		CHECK(ran && l[0].frames_rx > 0u, "the listener receives PDUs stamped in the past: %u passes, %llu AAF PDUs",
		      atomic_load(&polls), (unsigned long long)l[0].frames_rx);
	} else if (!woken) {
		CHECK(ran && l[0].frames_rx > 0u && c.pdus > 0u, "the listener receives in busy mode: %u passes, AAF and CRF PDUs "
		      "since the last binding %llu and %llu", atomic_load(&polls), (unsigned long long)l[0].frames_rx,
		      (unsigned long long)c.pdus);
		CHECK(kernel == 0u && code == 0u, "receiving, rebound 5 times: %u system calls but recvfrom (the last %d), %u "
		      "counted in the code", kernel, atomic_load(&kernel_last), code);
		CHECK(atomic_load(&config_calls) >= 6u, "each binding applied by the worker: %u filter and membership calls",
		      atomic_load(&config_calls));
		CHECK(atomic_load(&drops_reads) >= 5u && atomic_load(&drops_on_loop) == 0u && l[0].xsk_drops == 7u,
		      "the socket's drops read by the worker, %u times, none by the loop, and reported",
		      atomic_load(&drops_reads));
	} else {
		CHECK(ran && kernel >= 5u && code == 0u, "the plant, a binding post that wakes the worker: %u system calls seen by "
		      "the trap", kernel);
	}
	listener_stop(&ls);
	if (fan != 0u) {
		fan_check();
	} else if (late_every != 0u) {
		late_check(&ls);
	} else {
		stats_check();
	}
	crf_rx_stop(&crf);
	free(out.ring);
	atomic_store(&late_off, false);
	fan = 0;
	inputs = 1;
}

// With the stats, inputs bound to one stream (#179 R4: the passes by their ring's PDUs): each of its PDUs counted
// once, whatever the inputs it goes to; the other stream's, the CRF's and the slots with none not counted; 8 apart
// from 9 or more; each count's sum and sum of squares of the ring's ticks; and the ring binned: the passes with PDUs
// at FAN_SPIN_NS or more, and few others
static void fan_check(void)
{
#if LOOP_STATS
	const struct prof_stats *st = prof_stats_of(&lp.prof);
	const struct prof_bank *b = &st->bank[st->cur];
	uint64_t passes = atomic_load(&lp.prof.passes), others = 0, with = b->n[3] + b->n[8], long_ring = 0;
	for (unsigned k = 0; k < PROF_PDUS; ++k) {
		others += k != 0u && k != 3u && k != 8u ? b->n[k] : 0u;
	}
	CHECK(b->passes == passes && b->n[0] > 0u && b->n[3] > 0u && b->n[8] > 0u && others == 0u &&
	      b->n[0] + with == passes, "%u inputs on one stream: passes by its PDUs, %llu with none, %llu with 3, %llu with "
	      "8, %llu other, of %llu", inputs, (unsigned long long)b->n[0], (unsigned long long)b->n[3],
	      (unsigned long long)b->n[8], (unsigned long long)others, (unsigned long long)passes);
	bool sums = true;
	for (unsigned k = 0; k < PROF_PDUS; ++k) {
		// each count's ticks and squares: there with its passes, and the squares' sum at least the sum's square over n
		sums = sums && (b->n[k] == 0u ? b->ticks[k] == 0u && b->sq[k] == 0u
					      : b->ticks[k] > 0u && (double)b->sq[k] * (double)b->n[k] >=
									    (double)b->ticks[k] * (double)b->ticks[k]);
	}
	uint64_t spun = (uint64_t)FAN_SPIN_NS * lp.prof.hz / 1000000000u;
	CHECK(sums && b->ticks[3] >= b->n[3] * spun && b->ticks[8] >= b->n[8] * spun,
	      "each count's ring ticks and squares, the PDUs' passes %llu ticks or more each", (unsigned long long)spun);
	for (unsigned k = FAN_SPIN_NS / PROF_BIN_NS; k < PROF_BINS; ++k) {
		long_ring += b->bins[PROF_BIN_PHASE][k];
	}
	static char line[PROF_STATS_LINE + 1u];
	prof_bank_line(&lp.prof, st, lp.name, b, line, PROF_STATS_LINE);
	// a pass without PDUs preempted in its ring for 20 us on a loaded host lands there too: a few more, never fewer
	CHECK(long_ring >= with && long_ring - with <= with / 100u + 5u && strstr(line, "; ring us ") != NULL &&
	      strstr(line, "; ring by pdus, ") != NULL,
	      "the ring binned: %llu passes at %u us or more, the %llu with PDUs and at most 1 %% more; the line names it",
	      (unsigned long long)long_ring, FAN_SPIN_NS / 1000u, (unsigned long long)with);
	for (unsigned k = 0; k < PROF_OVER; ++k) {
		CHECK(b->over[k] == atomic_load(&lp.prof.over[k]), "over %u: the bank's %llu, the loop's own %llu", k,
		      (unsigned long long)b->over[k], (unsigned long long)atomic_load(&lp.prof.over[k]));
	}
#endif
}

// With the stats, one AAF PDU a slot, every 32nd stamped in the past, bound once (the report's counts are since
// the binding; #179: the late PDUs' passes): each late PDU counted LATE_TIMESTAMP and in what its pass did, and
// every pass with one kept in the stats' ring whatever its time, the others only if slow
static void late_check(struct listener *ls)
{
#if LOOP_STATS
	struct milan_media_listener l[MILAN_MEDIA_MAX_AAF];
	memset(l, 0, sizeof l);
	listener_report(ls, l);
	struct prof_stats *st = prof_stats_of(&lp.prof);
	struct prof_did_rec d;
	uint64_t late = 0, with = 0, kept = 0, kept_without = 0, slow_with = 0;
	while (prof_take_did(st, &d)) {
		late += d.did[DID_LATE];
		with += d.did[DID_LATE] != 0u;
		kept += (d.r.have & 8u) != 0u;
		kept_without += (d.r.have & 8u) != 0u && d.did[DID_LATE] == 0u;
		slow_with += (d.r.have & 8u) == 0u && d.did[DID_LATE] != 0u;
	}
	CHECK(st->keep_key == DID_LATE && strcmp(st->did_names[DID_LATE], "late") == 0 && l[0].late_timestamp > 0u &&
	      late == l[0].late_timestamp && with == late && kept > 0u && kept + slow_with == with && kept_without == 0u &&
	      atomic_load(&lp.prof.drops) == 0u, "PDUs stamped 11 ms past: %llu late, %llu in the ring's passes, %llu of "
	      "them kept, %llu slow; %llu kept without one; %llu dropped", (unsigned long long)l[0].late_timestamp,
	      (unsigned long long)late, (unsigned long long)kept, (unsigned long long)slow_with,
	      (unsigned long long)kept_without, (unsigned long long)atomic_load(&lp.prof.drops));
#else
	(void)ls;
#endif
}

int main(void)
{
	// the stats as they are measured: without the diagnostics
	media_diagnostics = !LOOP_STATS;
	run_listener(false, 1);
	run_listener(true, 1);
#if LOOP_STATS
	run_listener(false, 4);
	late_every = 32;
	rebinds = 0;
	run_listener(false, 1);
	late_every = 0;
	rebinds = 5;
#endif
	printf("test_loop_syscalls listener: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
#endif
