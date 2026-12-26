// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// bench_tm_pass.c - the media threads' own objects, as milan-mediad links them, through the same slots without and with
// the media telemetry (media_tm.h), for run-tm-cost.sh to count the instructions each slot executes in them. The clock is
// simulated, so both builds see the same times. Around the loops: an AF_XDP socket, a USB host and a datapath block of
// this file; everything else is the daemon's.
//
// usage: bench_tm_pass listener|talker 0|1     1: with the telemetry

#define _GNU_SOURCE
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#include "../src/aaf.h"
#include "../src/audio_ring.h"
#include "../src/crf_rx.h"
#include "../src/listener.h"
#include "../src/loop.h"
#include "../src/loop_prefetch.h"
#include "../src/media.h"
#include "../src/rxsock.h"
#include "../src/talker.h"
#include "../src/xsk.h"

#define SLOT 125000ll
#define PASSES 48u
#define STALL_AT 12u            // this slot comes 49.5 ms late: the next report falls due in the slots counted
#define FAULT_AT 32u            // one stream's PDU is late, or the interface takes all but one
#define BURST_AT 36u            // every stream's PDU is late, after sequence numbers that are missing
#define TAKEN_NS 40             // a clock reading
#define INPUTS 4u

static _Atomic int64_t sim = 1000000000;
static __thread bool loops;     // this thread is the loop: its readings take time
static unsigned pass;
static bool waits;              // the listener's spin begins

void wake_mark(void);
void clock_mark(void);
int __real_clock_gettime(clockid_t id, struct timespec *ts);
int __wrap_clock_gettime(clockid_t id, struct timespec *ts);
int __wrap_clock_gettime(clockid_t id, struct timespec *ts)
{
	int64_t t = atomic_load(&sim);
	if (loops) {
		if (waits && id == CLOCK_MONOTONIC) {
			waits = false;
			wake_mark();
			t = (t / SLOT + 1) * SLOT + 300 + (pass == STALL_AT ? 49500000 : 0);
		}
		clock_mark();
		atomic_store(&sim, t += TAKEN_NS);
	}
	*ts = ns_ts(t);
	return 0;
}

// What the script finds each slot by, in a section of its own
__attribute__((noinline, section("slotmark"))) void slot_mark(void)
{
	__asm__ volatile("nop");
}

// ... and where its wait for the slot's time ends
__attribute__((noinline, section("wakemark"))) void wake_mark(void)
{
	__asm__ volatile("nop");
}

// ... and each clock reading of the loop
__attribute__((noinline, section("clockmark"))) void clock_mark(void)
{
	__asm__ volatile("nop");
}

static struct gptp_time clk;
static struct milan_dp dp;
static struct loop lp = {.name = "bench", .mode = LOOP_ON};
static atomic_bool *stop;

// the talker's packet socket, which it opens and never sends on here
int __wrap_socket(int domain, int type, int protocol);
int __real_socket(int domain, int type, int protocol);
int __wrap_socket(int domain, int type, int protocol)
{
	return domain == AF_PACKET ? __real_socket(AF_UNIX, SOCK_DGRAM, 0) : __real_socket(domain, type, protocol);
}

int __wrap_bind(int fd, const struct sockaddr *a, socklen_t n);
int __wrap_bind(int fd, const struct sockaddr *a, socklen_t n) { (void)fd, (void)a, (void)n; return 0; }

static bool served = true;      // the slot's PDUs are taken

static void next_pass(void)
{
	served = false;
	slot_mark();
	if (++pass == PASSES) {
		atomic_store(stop, true);
	}
}

struct gptp_reading __real_gptp_spin_until(const struct gptp_time *g, int64_t t, const struct gptp_reading *from);
struct gptp_reading __wrap_gptp_spin_until(const struct gptp_time *g, int64_t t, const struct gptp_reading *from);
struct gptp_reading __wrap_gptp_spin_until(const struct gptp_time *g, int64_t t, const struct gptp_reading *from)
{
	struct gptp_reading woke = __real_gptp_spin_until(g, t, from);
	wake_mark();
	return woke;
}

// ---- the AF_XDP socket -----------------------------------------------------------------------------------------------

struct xsk {
	int none;
};
static struct xsk sock;

unsigned xsk_set_busy(struct xsk *x, bool on) { (void)x; return on ? 1u : 0u; }
unsigned xsk_napi_id(const struct xsk *x) { (void)x; return 1u; }
bool xsk_zero_copy(const struct xsk *x) { (void)x; return true; }
bool xsk_huge_pages(const struct xsk *x) { (void)x; return true; }
void xsk_close(struct xsk *x) { (void)x; }
uint64_t xsk_rx_drops(const struct xsk *x) { (void)x; return 0; }
void xsk_rx_release(struct xsk *x, unsigned n) { (void)x; (void)n; }
void xsk_tx_poll(struct xsk *x) { (void)x; }

struct xsk *xsk_rx_open(const char *ifname, unsigned qid, const char **step)
{
	(void)ifname, (void)qid, (void)step;
	loops = true;
	return &sock;
}

struct xsk *xsk_tx_open(const char *ifname, unsigned qid, const char **step) { return xsk_rx_open(ifname, qid, step); }

void xsk_rx_lines(const struct xsk *x, unsigned n, size_t head, struct pf_set *s)
{
	(void)x, (void)n, (void)head, (void)s;
	waits = true;
}

void xsk_tx_lines(const struct xsk *x, const size_t *lens, unsigned n, struct pf_set *s) { (void)x, (void)lens, (void)n, (void)s; }

void xsk_rx_poll(struct xsk *x)
{
	(void)x;
	next_pass();
}

unsigned xsk_rx_peek(struct xsk *x, const uint8_t **frames, size_t *lens, unsigned max)
{
	static uint8_t wire[INPUTS][256], seq;
	static const int32_t samples[6 * 8];
	(void)x, (void)max;
	if (served) {
		return 0;
	}
	served = true;
	int64_t t = gptp_at(&clk, atomic_load(&sim)) + 1500000;
	seq = (uint8_t)(seq + (pass == BURST_AT ? 3u : 1u));
	for (unsigned k = 0; k < INPUTS; ++k) {
		bool late = pass == BURST_AT || (pass == FAULT_AT && k == 2u);
		struct aaf_params p = {.stream_id = 10u + k, .dst = {0x91, 0xe0, 0xf0, 0, 0, (uint8_t)(1u + k)},
				       .src = {2, 0, 0, 0, 0, 1}, .channels = 8, .frames = 6};
		lens[k] = aaf_build(wire[k], sizeof wire[k], &p, seq, true, (uint32_t)(late ? t - 12000000 : t), samples);
		frames[k] = wire[k];
	}
	return INPUTS;
}

unsigned xsk_tx_send(struct xsk *x, const uint8_t *const *frames, const size_t *lens, unsigned n)
{
	(void)x, (void)frames, (void)lens;
	next_pass();
	return pass == FAULT_AT ? n - 1u : n;
}

int rxsock_open(struct rxsock_state *st, const char *ifname, int (*filter)(int fd, uint64_t mac), int *ifindex)
{
	(void)st, (void)ifname, (void)filter;
	*ifindex = 1;
	return socket(AF_UNIX, SOCK_DGRAM, 0);
}

// ---- the two loops ---------------------------------------------------------------------------------------------------

static void run_listener(bool tm)
{
	static struct playout out;
	out.cfg.channels = 8u * INPUTS;
	out.ring_frames = 1024;
	out.ring = calloc(1024u * 8u * INPUTS, sizeof(int32_t));
	dp.n_sinks = INPUTS;
	for (unsigned i = 0; i < INPUTS; ++i) {
		dp.sinks[i] = (struct milan_dp_sink){.stream_id = 10u + i, .dest_mac = 0x91e0f0000001ull + i, .listening = 1,
						     .started = 1, .bound = 1, .binds = 1};
	}
	static struct listener ls;
	struct listener_cfg cfg = {.ifname = "lo", .n_streams = INPUTS, .channels = {8, 8, 8, 8}, .pto_ns = 2000000,
				   .early_ns = 10000000, .interrupt_ns = 100000000, .cpu = -1, .xsk_queue = 0, .out = &out,
				   .clk = &clk, .dp = &dp, .loop = &lp};
	stop = &ls.stop;
	assert((tm ? listener_start_tm : listener_start)(&ls, &cfg) == 0);
	while (!atomic_load(&ls.stop)) {
		usleep(1000);
	}
	listener_stop(&ls);
}

static long usb_avail(struct audio_src *s) { (void)s; return 100; }
static long usb_read(struct audio_src *s, int32_t *p, unsigned n) { memset(p, 0, 4u * n * s->channels); return (long)n; }
static int usb_pitch(struct audio_src *s, long p) { (void)s, (void)p; return 0; }

void audio_ring_lines(const struct audio_src *s, unsigned frames, struct pf_set *set) { (void)s, (void)frames, (void)set; }

static void run_talker(bool tm)
{
	static struct audio_src usb = {.avail = usb_avail, .read = usb_read, .set_pitch = usb_pitch, .channels = 8u * INPUTS,
				       .pitch_min = 999000, .pitch_max = 1001000};
	dp.n_sources = INPUTS + 1u;
	for (unsigned i = 0; i <= INPUTS; ++i) {
		dp.sources[i].stream_id = 1u + i;
		dp.sources[i].dest_mac = 0x91e0f0000001ull + i;
		dp.sources[i].dest_mac_valid = 1;
	}
	static struct talker tk;
	struct talker_cfg cfg = {.ifname = "lo", .priority = 3, .n_streams = INPUTS, .channels = {8, 8, 8, 8},
				 .usb_channels = 8u * INPUTS, .crf = true, .frames_per_pdu = 6, .pto_ns = 2000000,
				 .fixed_delay_ns = 125000, .level_target = 96, .level_max = 288, .late_ns = 1000000,
				 .lead_ns = 125000, .pace_ns = 12176, .cpu = -1, .xsk_queue = 0, .src_mac = 0x020000000001ull,
				 .src = &usb, .clk = &clk, .dp = &dp, .loop = &lp};
	stop = &tk.stop;
	assert((tm ? talker_start_tm : talker_start)(&tk, &cfg) == 0);
	talker_hold(&tk, false);
	while (!atomic_load(&tk.stop)) {
		usleep(1000);
	}
	talker_stop(&tk);
}

int main(int argc, char **argv)
{
	assert(argc == 3);
	media_diagnostics = true;
	dp.magic = MILAN_DP_MAGIC;
	dp.version = MILAN_DP_VERSION;
	gptp_time_init(&clk);
	clk.phc_fd = 0;                 // never read: one measurement, made here
	gptp_time_feed(&clk, 1000000000, 1700000000000000000, 0);
	(strcmp(argv[1], "talker") == 0 ? run_talker : run_listener)(atoi(argv[2]) != 0);
	printf("%u slots\n", pass);
	return 0;
}
