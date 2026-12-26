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
//   are read (getsockopt) by the worker, not by the loop; with the stats, none in any run in busy mode either (inputs
//   on one stream, a rebind's backlog with a late PDU, late PDUs kept);
// - the plant: the worker woken by each post (poll_ms 0): the trap sees the wakes.
// With LOOP_STATS (test_loop_stats_1 and _2), the same threads as milan-mediad has them with AVB_LOOP_STATS=1: also
// the line their first prefetch leaves out, counted once, in one prefetch; and every pass in the loop's bank, the
// listener's by its ring and its ring's PDUs.
// With MEDIA_TM (test_loop_tm_*, test_loop_tm_stats_*), the threads as talker_tm.c and listener_tm.c build them: the same
// checks, so their telemetry makes no system call, and what they measured is in the block (media_tm.h).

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
// the listener's AAF inputs (run_listener), bound again `rebinds` times while it runs
static unsigned inputs = 1, rebinds = 5;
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

#if MEDIA_TM
static void tm_roll(void);
#endif

// waits up to 10 s for `n` more passes; the telemetry's rings are emptied meanwhile, as milan-mediad's main thread does
static bool passes(unsigned n)
{
	unsigned was = atomic_load(&polls);
	for (unsigned i = 0; i < 10000u && atomic_load(&polls) - was < n; ++i) {
		sleep_ms(1);
#if MEDIA_TM
		if (i % 100u == 99u) {
			tm_roll();
		}
#endif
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
	// no PDU late: a record for each binding change only, whatever its backlog, numbered 1, 2, ... (#193 round 3, a
	// reviewer's M1), naming the input bound again, which it wrote nothing to
	struct prof_did_rec d;
	uint32_t n;
	uint64_t recs = 0, numbered = 0, named = 0;
	while (prof_take_did((struct prof_stats *)st, PROF_RING_KEPT, &d, &n)) {
		recs++;
		numbered += d.kind == PROF_REC_REBIND && d.event == recs;
		named += d.inputs == 1u && d.to_in[0] == 0u && d.key_in[0] == 0u;
	}
	CHECK(recs == st->rebinds && recs >= rebinds && numbered == recs && named == recs &&
	      b->recs[PROF_REC_REBIND] == recs && b->dropped[PROF_REC_REBIND] == 0u, "bound again %u times: %llu records, "
	      "%llu numbered in order, %llu of input 0 with nothing written to it, of the loop's %llu rebinds", rebinds,
	      (unsigned long long)recs,
	      (unsigned long long)numbered, (unsigned long long)named, (unsigned long long)st->rebinds);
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

#if MEDIA_TM
// ---- the media telemetry's block, as milan-mediad's main thread keeps it
#include "../src/media_tm_roll.h"

static char media_name[64];
static void say(int level, const char *fmt, ...) { (void)level; (void)fmt; }

// The passes whose work the loop itself counted (loop.h loop_work)
static uint64_t worked(void)
{
	uint64_t n = 0;
	for (unsigned k = 0; k < LOOP_BINS; ++k) {
		n += atomic_load(&lp.bins[k]);
	}
	return n;
}

// Whether the telemetry's work is the loop's: its sum is within the loop's bins, each pass's in its own; the last bin
// has no upper end
static bool same_work(const struct mtm_stat *work)
{
	int64_t low = 0, high = 0;
	for (unsigned k = 0; k < LOOP_BINS; ++k) {
		int64_t n = atomic_load(&lp.bins[k]);
		low += n * k * LOOP_BIN_NS;
		high += k == LOOP_BINS - 1u && n != 0 ? INT64_MAX / 2 : n * (k + 1) * LOOP_BIN_NS;
	}
	return work->samples == worked() && work->sum >= low && work->sum <= high;
}

static void tm_open(const struct mtm_settings *set)
{
	snprintf(media_name, sizeof media_name, "/milan-loop-tm-%d", (int)getpid());
	assert(media_tm_start(media_name, set, say));
}

#define TM_LOOPS (LOOP == 1 ? &lp.prof : NULL), (LOOP == 2 ? &lp.prof : NULL)
static void tm_roll(void)
{
	media_tm_roll(TM_LOOPS, milan_mono_ns(), gptp_now(&clk));
}

// A copy of it after the thread stopped, its last buckets in it: the daemon's own end
static struct media_tm tm_close(void)
{
	char name[96];
	struct media_tm b;
	media_tm_end(TM_LOOPS, milan_mono_ns(), gptp_now(&clk));
	snprintf(name, sizeof name, "%s" MEDIA_TM_SUFFIX, media_name);
	const struct media_tm *shm = shmblk_open(name, sizeof *shm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION);
	assert(shm != NULL && shmblk_snapshot(shm, &b, sizeof b));
	media_tm_remove(media_name);
	return b;
}
#endif

#if LOOP == 1
// ---- the talker ----------------------------------------------------------------------------------------------------

struct xsk *xsk_tx_open(const char *ifname, unsigned qid, const char **step)
{
	(void)ifname;
	(void)qid;
	(void)step;
	return sock_open();
}

static atomic_uint frames_sent, sends;  // PDUs, and the slots they went out in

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
	atomic_fetch_add(&sends, n != 0u);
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

#if MEDIA_TM
static void tm_start(const struct talker_cfg *c)
{
	tm_open(&(struct mtm_settings){.talks = true, .lead_ns = c->lead_ns, .fixed_delay_ns = c->fixed_delay_ns,
				       .late_ns = c->late_ns, .loops = true});
}

// after the thread stopped: every slot it sent is in the block, and each start of its six runs and each of the
// five stops of its outputs is a generation
static void tm_check(void)
{
	struct media_tm b = tm_close();
	const struct mtm_stat *slack = &b.stat[MTM_TALKER_SLACK], *wake = &b.stat[MTM_TALKER_WAKE];
	const struct mtm_stat *work = &b.stat[MTM_TALKER_WORK], *fifo = &b.stat[MTM_TALKER_FIFO];
	unsigned slots = atomic_load(&sends);
	CHECK(slack->samples > 0u && slack->samples + slack->left_out == slots && wake->samples >= slack->samples,
	      "the telemetry: %llu slots' slack and %llu wakes, of %u slots sent", (unsigned long long)slack->samples,
	      (unsigned long long)wake->samples, slots);
	CHECK(work->samples > 0u && work->samples <= b.loop[MTM_LOOP_TALKER].passes && fifo->samples > 0u, "and the work of %llu of %llu passes, "
	      "%llu readings of the FIFO", (unsigned long long)work->samples,
	      (unsigned long long)b.loop[MTM_LOOP_TALKER].passes,
	      (unsigned long long)fifo->samples);
	CHECK(same_work(work), "as many and as long as in the loop's own count: %llu, %lld us", (unsigned long long)worked(),
	      (long long)work->sum / 1000);
	CHECK(work->generation == 6u + 5u && work->missed == 0u && b.talker.by_kind[MTM_SEND_ERROR] == 0u,
	      "its 6 runs of slots, 5 of them ended by its outputs: %u generations, %llu buckets missed", work->generation,
	      (unsigned long long)work->missed);
}
#endif

static void run_talker(unsigned pitch_poll_ms)
{
	reset("talker");
	atomic_store(&frames_sent, 0);
	atomic_store(&sends, 0);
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
#if MEDIA_TM
	tm_start(&cfg);
#endif
	assert(talker_start(&tk, &cfg) == 0);
	talker_hold(&tk, false); // as milan-mediad, once socket mode's check finds the fallback placed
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
#if MEDIA_TM
		tm_roll();
#endif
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
#if MEDIA_TM
	if (ran) {
		tm_check();
	}
#endif
	atomic_store(&fill_stop, true);
	pthread_join(fill, NULL);
	ring->close(ring);
}

int main(void)
{
	// the stats as they are measured: without the diagnostics
#if MEDIA_TM
	media_diagnostics = true;       // there is no telemetry without them
#else
	media_diagnostics = !LOOP_STATS;
#endif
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

static int pkt_peer = -1;               // the packet socket's other end: the packet run's PDUs
static bool packet;                     // the packet run: no AF_XDP socket, the listener's packet socket batches
int rxsock_open(struct rxsock_state *s, const char *ifname, int (*filter)(int fd, uint64_t mac), int *ifindex)
{
	(void)ifname;
	(void)filter;
	int fd[2];
	assert(socketpair(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK, 0, fd) == 0);
	*ifindex = 1;
	atomic_store(&s->result, 1);
	pkt_peer = fd[1];
	return fd[0];
}

struct xsk *xsk_rx_open(const char *ifname, unsigned qid, const char **step)
{
	(void)ifname;
	(void)qid;
	(void)step;
	if (packet) {
		return NULL;
	}
	return sock_open();
}

static atomic_uint since_poll;           // the ring's peeks since the last poll: 2 or more, a rebind's backlog
static void stall(bool in_pass);
void xsk_rx_poll(struct xsk *x)
{
	atomic_store(&since_poll, 0);
	pass();
	stall(true);
	(void)recvfrom(x->fd[0], NULL, 0, MSG_DONTWAIT, NULL, NULL);
}

// a slot's PDUs: the AAF input's, and every 16th the CRF input's, 2 ms apart on its grid. With `fan` inputs bound to
// the AAF stream (LOOP_STATS): 3 or 8 of its PDUs a slot, in turn, and one of a stream no input is bound to; and the
// ring phase made 20 us longer by each release of PDUs. With `late_every`, that slot's AAF PDUs are stamped 11 ms in
// the past, until `late_off`: the playout idle, a PDU late (listener.c); with `late_two` (one input), two of them;
// with `late_pre_ms`, every slot's before busy mode, `pre_late` of them. With `asym`, each input on its own stream, a
// PDU each a slot, and only input 2's late, in a slot with none for input 3: a write credited to another input shows.
// `late_sent` counts the slots with late PDUs.
// With `drain_late` set, the first peek of a rebind's backlog (a second since the poll) gets one AAF PDU so stamped,
// and with `rebind_one` each pass up to it its slot's PDUs, late: the pass before the rebind has some
#define AAF_MAC 0x91e0f0000001ull
#define CRF_MAC 0x91e0f0000002ull
#define FAN_SPIN_NS 20000
static uint8_t wire[11][FRAME_BYTES];
static bool served;
static unsigned fan, late_every;
static bool late_two, asym;
static unsigned late_pre_ms;            // the late run: ms before busy mode, the passes not timed
static atomic_uint pre_late, late_sent;
static bool stop_late;                  // the late run stopped right after a late PDU, inside the report's interval
static atomic_bool late_off, drain_late;
static bool rebind_one;                 // input 1 alone bound again 3 times, each with a late PDU in its backlog
// With `stall_every` (one input): the thread is held off for STALL_NS before that slot's pass, on its way to the wait or,
// with `stall_in_pass`, after its wake, before the ring is read; and the slot's PDU is stamped 500 us in the past, so
// that the stall covers it. In the middle between two of those a PDU is stamped 11 ms in the past, which nothing covers
#define STALL_NS 2000000
static unsigned stall_every;
static bool stall_in_pass;
static uint64_t next_slot;
static const int32_t samples[6 * 8];
static const struct aaf_params aaf_p = {.stream_id = 1, .dst = {0x91, 0xe0, 0xf0, 0, 0, 1}, .src = {2, 0, 0, 0, 0, 1},
				       .channels = 8, .frames = 6};
static uint8_t aaf_seq;
unsigned xsk_rx_peek(struct xsk *x, const uint8_t **frames, size_t *lens, unsigned max)
{
	(void)x;
	(void)max;
	const uint64_t slot = next_slot;
	if (atomic_fetch_add(&since_poll, 1u) >= 1u && atomic_exchange(&drain_late, false)) {
		lens[0] = aaf_build(wire[0], sizeof wire[0], &aaf_p, aaf_seq++, true, (uint32_t)(gptp_now(&clk) - 11000000),
				    samples);
		frames[0] = wire[0];
		return 1;
	}
	bool before_drain = rebind_one && atomic_load(&drain_late);
	served = !served || before_drain;
	if (!served) {
		return 0;
	}
	int64_t t = gptp_now(&clk) + 1000000;
	struct aaf_params p = aaf_p;
	unsigned n = 0;
	bool pre = late_pre_ms != 0u && atomic_load(&lp.busy) != LOOP_BUSY_YES;
	bool late = (late_every != 0u && !atomic_load(&late_off) && (pre || slot % late_every == late_every - 1u)) ||
		    before_drain;
	if (late && pre) {
		atomic_fetch_add(&pre_late, 1u);
	}
	int64_t t_aaf = late ? t - 12000000 : t;
	if (stall_every != 0u && atomic_load(&lp.busy) == LOOP_BUSY_YES && slot % (stall_every / 2u) == 0u) {
		bool stalled = slot % stall_every == 0u;
		t_aaf = t - (stalled ? 1500000 : 12000000);
		atomic_fetch_add(&late_sent, stalled ? 1u : 0u);
	}
	for (unsigned k = 0; asym && k < (late ? 3u : 4u); ++k) {
		static uint8_t seq[4];
		p.stream_id = 10u + k;
		p.dst[5] = (uint8_t)(0x11u + k);
		lens[n] = aaf_build(wire[n], sizeof wire[n], &p, seq[k]++, true, (uint32_t)(k == 2u ? t_aaf : t), samples);
		frames[n] = wire[n];
		n++;
	}
	for (unsigned k = 0; !asym && k < (fan != 0u ? slot % 2u == 0u ? 3u : 8u : late && late_two ? 2u : 1u); ++k) {
		lens[n] = aaf_build(wire[n], sizeof wire[n], &p, aaf_seq++, true, (uint32_t)t_aaf, samples);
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
	if (late) {
		atomic_fetch_add(&late_sent, 1u);
	}
	next_slot++;
	return n;
}

static int64_t mono_ns(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static void stall(bool in_pass)
{
	if (stall_every != 0u && in_pass == stall_in_pass && !served && next_slot % stall_every == 0u) {
		for (int64_t end = mono_ns() + STALL_NS; mono_ns() < end;) {
		}
	}
}

void xsk_rx_release(struct xsk *x, unsigned n)
{
	(void)x;
	if (n == 0u) {
		stall(false);
	}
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

// the AAF inputs, `inputs` of them, all bound to its stream (with `asym`, each to its own); the CRF input after them;
// bound again `rebinds` times while it runs (above)
static void bind_both(void)
{
	DP_WRITE(for (unsigned i = 0; i <= inputs; ++i) {
		bool aaf = i < inputs;
		dp.sinks[i] = (struct milan_dp_sink){.stream_id = !aaf ? 2u : asym ? 10u + i : 1u,
						     .dest_mac = !aaf ? CRF_MAC : asym ? AAF_MAC + 0x10u + i : AAF_MAC,
						     .listening = 1, .started = 1, .bound = 1, .binds = dp.sinks[i].binds + 1u};
	});
}

// input i bound again, the others as they were
static void bind_one(unsigned i)
{
	DP_WRITE(dp.sinks[i].binds++;);
}

static void fan_check(void);
static void late_check(struct listener *ls);
#if MEDIA_TM
static void tm_check(const struct listener *ls);
#endif

// the run, as its checks name it
static const char *run_name(char *buf, size_t len)
{
	if (rebind_one) {
		snprintf(buf, len, "input 1 bound again 3 times, a late PDU in each backlog");
	} else if (stall_every != 0u) {
		snprintf(buf, len, "held off 2 ms %s", stall_in_pass ? "after its wake" : "before its wait");
	} else if (asym) {
		snprintf(buf, len, "4 inputs on 4 streams, input 2's late");
	} else if (packet) {
		snprintf(buf, len, "the packet socket's batches, late PDUs in them");
	} else if (late_every != 0u) {
		snprintf(buf, len, "keeping the late PDUs' passes, %u input%s%s", inputs, inputs > 1u ? "s" : "",
			 stop_late ? ", stopped right after one" : "");
	} else if (fan != 0u) {
		snprintf(buf, len, "%u inputs on one stream, rebound %u times", inputs, rebinds);
	} else {
		snprintf(buf, len, "receiving, rebound %u times", rebinds);
	}
	return buf;
}

// the packet run: n slots' PDUs, as the ring would have them, into the packet socket 125 us apart
static bool send_slots(unsigned n)
{
	unsigned sent = 0;
	for (unsigned k = 0; k < n;) {
		const uint8_t *f[64];
		size_t len[64];
		unsigned got = xsk_rx_peek(NULL, f, len, 64);
		for (unsigned j = 0; j < got; ++j) {
			sent += send(pkt_peer, f[j], len[j], 0) == (ssize_t)len[j];
		}
		if (got != 0u) {
			k++;
			nanosleep(&(struct timespec){0, 125000}, NULL);
#if MEDIA_TM
			if (k % 100u == 0u) {
				tm_roll();
			}
#endif
		}
	}
	return sent > 0u;
}

static void run_listener(bool woken, unsigned n_inputs)
{
	reset("listener");
	inputs = n_inputs;
	fan = n_inputs > 1u && !asym ? n_inputs : 0u;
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
#if MEDIA_TM
	tm_open(&(struct mtm_settings){.inputs = inputs, .guard_ns = playout_lead_ns(&out.cfg), .stop_ns = cfg.interrupt_ns,
				       .loops = !packet});
#endif
	assert(listener_start(&ls, &cfg) == 0);
	if (woken) {
		ls.filter->poll_ms = 0;         // before the loop's first pass in busy mode
	}
	bool ran;
	if (packet) {
		ran = send_slots(2000);
	} else {
		atomic_store(&pre_late, 0);
		sleep_ms(late_pre_ms);
		for (unsigned w = 0; late_pre_ms != 0u && atomic_load(&pre_late) < 3u && w < 2000u; ++w) {
			sleep_ms(1);    // 3 late PDUs or more before busy mode, however slow the start
		}
		loop_start();
		ran = passes(2000);
	}
	for (unsigned i = 0; i < rebinds; ++i) {
		bind_both();
		sleep_ms(100);
#if MEDIA_TM
		tm_roll();
#endif
	}
	for (unsigned i = 0; rebind_one && i < 3u; ++i) {
		atomic_store(&drain_late, true);
		bind_one(1);
		sleep_ms(100);
#if MEDIA_TM
		tm_roll();
#endif
	}
	ran = (packet || passes(800)) && ran;
	if (late_every != 0u && !stop_late) {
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
	} else if (asym) {
		CHECK(ran && l[0].frames_rx > 0u && l[1].frames_rx > 0u && l[2].frames_rx > 0u && l[3].frames_rx > 0u,
		      "4 inputs on 4 streams, each receives its own: %u passes, AAF PDUs %llu, %llu, %llu and %llu",
		      atomic_load(&polls), (unsigned long long)l[0].frames_rx, (unsigned long long)l[1].frames_rx,
		      (unsigned long long)l[2].frames_rx, (unsigned long long)l[3].frames_rx);
	} else if (packet) {
		CHECK(ran && l[0].frames_rx > 0u, "the packet socket's batches: %llu AAF PDUs",
		      (unsigned long long)l[0].frames_rx);
	} else if (late_every != 0u) {
		CHECK(ran && l[0].frames_rx > 0u, "the listener receives PDUs stamped in the past: %u passes, %llu AAF PDUs",
		      atomic_load(&polls), (unsigned long long)l[0].frames_rx);
	} else if (!woken) {
		CHECK(ran && l[0].frames_rx > 0u && c.pdus > 0u, "the listener receives in busy mode: %u passes, AAF and CRF PDUs "
		      "since the last binding %llu and %llu", atomic_load(&polls), (unsigned long long)l[0].frames_rx,
		      (unsigned long long)c.pdus);
		CHECK(atomic_load(&config_calls) >= (rebinds != 0u ? 6u : 3u), "each binding applied by the worker: %u filter and membership calls",
		      atomic_load(&config_calls));
		CHECK(atomic_load(&drops_reads) >= 5u && atomic_load(&drops_on_loop) == 0u && l[0].xsk_drops == 7u,
		      "the socket's drops read by the worker, %u times, none by the loop, and reported",
		      atomic_load(&drops_reads));
	} else {
		CHECK(ran && kernel >= 5u && code == 0u, "the plant, a binding post that wakes the worker: %u system calls seen by "
		      "the trap", kernel);
	}
	if (!woken && !packet) {
		// every pass since busy mode, whatever it did: its late PDUs kept, a rebind's backlog drained
		char name[96];
		CHECK(kernel == 0u && code == 0u, "%s: %u system calls but recvfrom (the last %d), %u counted in the code",
		      run_name(name, sizeof name), kernel, atomic_load(&kernel_last), code);
	}
	if (stop_late) {
		// stopped right after a late PDU: the report's last 50 ms publication before it (listener.c REPORT_NS)
		unsigned was = atomic_load(&late_sent);
		while (atomic_load(&late_sent) == was) {
		}
	}
	listener_stop(&ls);
#if MEDIA_TM
	tm_check(&ls);
#endif
	if (fan != 0u) {
		fan_check();
	}
	if (late_every != 0u || rebind_one) {
		late_check(&ls);
	} else if (fan == 0u) {
		stats_check();
	}
	crf_rx_stop(&crf);
	free(out.ring);
	atomic_store(&late_off, false);
	atomic_store(&late_sent, 0);
	fan = 0;
	inputs = 1;
}

#if MEDIA_TM
// After the thread stopped, the block against the listener's own counters: they agree to the PDU when its last report is
// published as it ends, with the stats; else that report is up to 50 ms old
static void tm_check(const struct listener *ls)
{
	struct media_tm b = tm_close();
	struct milan_media_listener l[MILAN_MEDIA_MAX_AAF];
	memset(l, 0, sizeof l);
	listener_report(ls, l);
	const uint64_t ahead = LOOP_STATS ? 0u : 400u * (fan != 0u ? 8u : 1u) + 64u;
	bool slack = true, late = true, tests = true, steps = true, passes_ok = true, whole = true;
	uint64_t n_late = 0, n_slack = 0;
	for (unsigned i = 0; i < inputs; ++i) {
		const struct mtm_stat *s = &b.stat[MTM_LISTENER_SLACK + i];
		const uint64_t *n = b.input[i];
		uint64_t by_delay = n[MTM_N_LATE_COVERS] + n[MTM_N_LATE_SHORT] + n[MTM_N_LATE_UNKNOWN];
		uint64_t by_test = n[MTM_N_TEST] + n[MTM_N_TEST + 1u] + n[MTM_N_TEST + 2u];
		uint64_t bound = n[MTM_N_PASS] + n[MTM_N_PASS + 1u] + n[MTM_N_PASS + 2u] + n[MTM_N_PASS + 3u];
		slack = slack && s->samples > 0u && s->samples + s->left_out - l[i].frames_rx <= ahead;
		late = late && by_delay - l[i].late_timestamp <= ahead;
		tests = tests && by_test >= by_delay && (packet ? n[MTM_N_LATE_UNKNOWN] == by_delay : true);
		steps = steps && n[MTM_N_MISSING] + n[MTM_N_BACK] >= l[i].seq_mismatch;
		passes_ok = passes_ok && (packet ? bound == 0u : bound > 0u && bound <= b.stat[MTM_LISTENER_DELAY].samples);
		whole = whole && s->missed == 0u;
		n_late += by_delay;
		n_slack += s->samples;
	}
	char name[96];
	run_name(name, sizeof name);
	CHECK(slack && whole, "%s, the telemetry: a slack for each PDU, %llu, no bucket missed", name,
	      (unsigned long long)n_slack);
	CHECK(late && tests && (late_every == 0u || n_late > 0u) &&
	      b.listener.by_kind[MTM_LATE] == n_late, "each late PDU counted once by the delay, and by a test at least: %llu",
	      (unsigned long long)n_late);
	CHECK(steps && passes_ok, "its steps of the sequence, and the PDUs of its passes");
	if (stall_every != 0u) {
		// a preemption of 10 ms may cover one of those that nothing should, and its record says so
		unsigned stalls = atomic_load(&late_sent);
		uint64_t covers = b.input[0][MTM_N_LATE_COVERS], is_short = b.input[0][MTM_N_LATE_SHORT];
		const int64_t near = STALL_NS - 2 * TICK_NS;
		unsigned told = 0;
		for (unsigned k = 0; k < MTM_KEPT; ++k) {
			const struct mtm_fault *f = &b.listener.last[k];
			told += (f->have & MTM_HAVE_DELAY) != 0u && (f->delay_ns >= near) == (f->deficit_ns < near);
		}
		CHECK(stalls > 5u && covers >= stalls && covers <= stalls + 2u && is_short + 3u >= stalls &&
		      b.stat[MTM_LISTENER_DELAY].sum >= (int64_t)stalls * near && told + 1u >= MTM_KEPT,
		      "%u stalls: %llu late PDUs that the delay covers, %llu that it does not; %u of the last %u records tell "
		      "them apart", stalls, (unsigned long long)covers, (unsigned long long)is_short, told, MTM_KEPT);
	}
	CHECK(b.loop[MTM_LOOP_LISTENER].passes == atomic_load(&lp.prof.passes) && b.loop[MTM_LOOP_TALKER].passes == 0u,
	      "the passes are the listener's loop's: %llu", (unsigned long long)b.loop[MTM_LOOP_LISTENER].passes);
	const struct mtm_stat *work = &b.stat[MTM_LISTENER_WORK], *delay = &b.stat[MTM_LISTENER_DELAY];
	if (late_pre_ms != 0u) {
		CHECK(delay->generation == 2u, "the loop took its core after %u ms: the delay's windows start anew", late_pre_ms);
	}
	CHECK(packet ? work->samples == 0u && delay->samples == 0u
		     : work->samples > 0u && work->samples <= delay->samples && delay->sum > 0,
	      "the delay in %llu passes, the work in %llu", (unsigned long long)delay->samples,
	      (unsigned long long)work->samples);
	CHECK(same_work(work), "as many and as long as in the loop's own count: %llu, %lld us", (unsigned long long)worked(),
	      (long long)work->sum / 1000);
}
#endif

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

// With the stats, AAF PDUs stamped in the past (#179: the late PDUs' passes), the inputs bound once (the report's
// counts are since the binding): each input's late PDUs, as its report counts them once the thread has stopped, are
// those of the records and of the records dropped, exactly; every record has some, but a slow pass's; a kept pass is
// not slow, a slow pass not kept; the pass-wide count is the PDUs, each once whatever the inputs it was late for, so
// at least each input's. By the run: late PDUs before busy mode in untimed records; two in a pass counted 2; one for
// every input of a fan-out; input 2's alone, each input on its own stream; one in each rebind's backlog, for the input
// not bound again, in a rebind record, the passes before it with theirs; the packet socket's batches' in untimed
// records; and stopped right after a late PDU, with no wait for the report's next publication
static void late_check(struct listener *ls)
{
#if LOOP_STATS
	struct milan_media_listener l[MILAN_MEDIA_MAX_AAF];
	memset(l, 0, sizeof l);
	listener_report(ls, l);
	struct prof_stats *st = prof_stats_of(&lp.prof);
	const struct prof_bank *b = &st->bank[st->cur];
	struct prof_did_rec d;
	uint32_t n;
	uint64_t in_recs[PROF_IN] = {0}, kinds[PROF_RECS] = {0}, bad = 0, two = 0, fanned = 0, late_recs = 0, rebind_ok = 0;
	uint64_t miscredited = 0, misnumbered = 0;
	for (unsigned ring = PROF_RING_SLOW; ring <= PROF_RING_KEPT; ++ring) {
		while (prof_take_did(st, ring, &d, &n)) {
			uint64_t sum = 0, most = 0, writes = 0;
			bool same = true;
			for (unsigned i = 0; i < PROF_IN; ++i) {
				in_recs[i] += d.key_in[i];
				sum += d.key_in[i];
				most = d.key_in[i] > most ? d.key_in[i] : most;
				same = same && (i >= inputs || d.key_in[i] == d.key_in[0]);
				writes += d.to_in[i];
				// a late PDU credited at a write to its own input, once; a rebind's backlog writes nothing to
				// the inputs it bound again
				miscredited += d.key_in[i] > d.to_in[i] || ((d.inputs >> i & 1u) && d.to_in[i] != 0u);
			}
			miscredited += writes != d.did[DID_WRITES] || (d.kind == PROF_REC_REBIND) != (d.inputs != 0u);
			kinds[d.kind < PROF_RECS ? d.kind : 0]++;
			// a rebind numbered as the loop counts them, one more each
			misnumbered += d.kind == PROF_REC_REBIND ? d.event != kinds[PROF_REC_REBIND] : d.event != 0u;
			bool kept = (d.r.have & PROF_HAVE_KEPT) != 0u, timed = d.kind == PROF_REC_SLOW || d.kind == PROF_REC_KEPT;
			bad += d.kind >= PROF_RECS || (ring == PROF_RING_SLOW) != (d.kind == PROF_REC_SLOW) ||
			       kept != (d.kind == PROF_REC_KEPT) ||
			       ((d.kind == PROF_REC_KEPT || d.kind == PROF_REC_UNTIMED) && sum == 0u) ||
			       (d.did[DID_LATE] == 0u) != (sum == 0u) || d.did[DID_LATE] > sum || d.did[DID_LATE] < most ||
			       (timed && d.did[DID_LATE] > d.did[DID_PDUS]);
			two += d.did[DID_LATE] == 2u && d.key_in[0] == 2u;
			late_recs += sum != 0u;
			fanned += sum != 0u && same && d.key_in[0] == d.did[DID_LATE];
			rebind_ok += d.kind == PROF_REC_REBIND && d.key_in[0] == 1u && d.key_in[1] == 0u && d.did[DID_LATE] == 1u &&
				     d.inputs == 1u << 1 && d.to_in[1] == 0u;
		}
	}
	uint64_t recs = 0, dropped = 0, with = 0;
	for (unsigned k = 0; k < PROF_RECS; ++k) {
		recs += b->recs[k];
		dropped += b->dropped[k];
		with += kinds[k];
	}
	bool exact = recs == with && dropped == 0u;
	for (unsigned i = 0; i < PROF_IN; ++i) {
		uint64_t rep = i < inputs ? l[i].late_timestamp : 0u;
		exact = exact && b->key_said[i] == rep && b->key_recorded[i] == in_recs[i] && b->key_dropped[i] == 0u &&
			b->key_said[i] == b->key_recorded[i] + b->key_dropped[i];
	}
	unsigned in = asym ? 2u : 0u;
	char name[96];
	CHECK(st->to_key == DID_WRITES && miscredited == 0u && misnumbered == 0u &&
	      kinds[PROF_REC_REBIND] == st->rebinds && kinds[PROF_REC_REBIND] > 0u,
	      "%s: every record's late PDUs at writes to their own inputs, %llu not; %llu rebind records, %llu not "
	      "numbered in order, of the loop's %llu", run_name(name, sizeof name), (unsigned long long)miscredited,
	      (unsigned long long)kinds[PROF_REC_REBIND], (unsigned long long)misnumbered,
	      (unsigned long long)st->rebinds);
	CHECK(st->keep_key == DID_LATE && strcmp(st->did_names[DID_LATE], "late") == 0 && l[in].late_timestamp > 0u &&
	      exact && bad == 0u, "%s, late PDUs: %llu in the report (input %u), %llu in records, %llu dropped; records "
	      "%llu slow, %llu kept, %llu rebind, %llu untimed; %llu not as their kind", run_name(name, sizeof name),
	      (unsigned long long)l[in].late_timestamp, in, (unsigned long long)in_recs[in],
	      (unsigned long long)b->key_dropped[in],
	      (unsigned long long)kinds[PROF_REC_SLOW], (unsigned long long)kinds[PROF_REC_KEPT],
	      (unsigned long long)kinds[PROF_REC_REBIND], (unsigned long long)kinds[PROF_REC_UNTIMED],
	      (unsigned long long)bad);
	if (late_pre_ms != 0u) {
		CHECK(kinds[PROF_REC_UNTIMED] > 0u && kinds[PROF_REC_KEPT] > 0u, "late PDUs before busy mode, %u ms: %llu "
		      "untimed records; %llu kept passes after", late_pre_ms, (unsigned long long)kinds[PROF_REC_UNTIMED],
		      (unsigned long long)kinds[PROF_REC_KEPT]);
	}
	if (asym) {
		// each input's as exact as above; the others' PDUs, stamped 1 ms ahead, late only now and then on a loaded
		// host (under the playout's lead): input 2's, stamped in the past, are most
		uint64_t others = l[0].late_timestamp + l[1].late_timestamp + l[3].late_timestamp;
		CHECK(l[2].late_timestamp > others && in_recs[2] == l[2].late_timestamp, "input 2's late PDUs: %llu in the "
		      "report, %llu in its records; inputs 0, 1 and 3: %llu, %llu and %llu",
		      (unsigned long long)l[2].late_timestamp, (unsigned long long)in_recs[2],
		      (unsigned long long)l[0].late_timestamp, (unsigned long long)l[1].late_timestamp,
		      (unsigned long long)l[3].late_timestamp);
	}
	if (late_two) {
		CHECK(two > 0u, "two late PDUs in a pass: late 2, by input 2, in %llu records", (unsigned long long)two);
	}
	if (fan != 0u && late_every != 0u) {
		CHECK(fanned == late_recs && fanned > 0u, "%u inputs on one stream: each late PDU once in the pass, once for "
		      "each input, in %llu of the %llu records with any", inputs, (unsigned long long)fanned,
		      (unsigned long long)late_recs);
	}
	if (packet) {
		CHECK(kinds[PROF_REC_UNTIMED] > 0u && kinds[PROF_REC_UNTIMED] == late_recs &&
		      kinds[PROF_REC_UNTIMED] + kinds[PROF_REC_REBIND] == kinds[0] + kinds[1] + kinds[2] + kinds[3],
		      "the packet socket's batches: every record untimed, %llu, each with its late PDUs, but the binding's",
		      (unsigned long long)kinds[PROF_REC_UNTIMED]);
	}
	if (rebind_one) {
		// and the first binding's, with none
		CHECK(rebind_ok == 3u && kinds[PROF_REC_REBIND] == 4u, "input 1 bound again 3 times, a late PDU in each "
		      "backlog: %llu rebind records of input 1 with input 0's, nothing written to input 1, of %llu",
		      (unsigned long long)rebind_ok, (unsigned long long)kinds[PROF_REC_REBIND]);
	}
#else
	(void)ls;
#endif
}

int main(void)
{
	// the stats as they are measured: without the diagnostics, but for the telemetry, which needs them
	media_diagnostics = !LOOP_STATS || MEDIA_TM;
	run_listener(false, 1);
	run_listener(true, 1);
#if MEDIA_TM && !LOOP_STATS
	rebinds = 0;
	stall_every = 64;
	run_listener(false, 1);
	stall_in_pass = true;
	run_listener(false, 1);
	stall_every = 0;
#endif
#if LOOP_STATS
	run_listener(false, 4);
	rebinds = 0;
	late_every = 32;
	late_two = true;
	late_pre_ms = 20;
	run_listener(false, 1);
	late_two = false;
	late_pre_ms = 0;
	run_listener(false, 4);
	asym = true;
	run_listener(false, 4);
	asym = false;
	stop_late = true;
	run_listener(false, 1);
	stop_late = false;
	packet = true;
	run_listener(false, 1);
	packet = false;
	late_every = 0;
	rebind_one = true;
	run_listener(false, 2);
	rebind_one = false;
	rebinds = 5;
#endif
	printf("test_loop_syscalls listener: %s\n", failures ? "FAIL" : "OK");
	return failures != 0;
}
#endif
