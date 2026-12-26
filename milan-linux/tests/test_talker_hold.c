// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// A held talker (talker_hold: socket mode, class A's fallback NAPI thread not found placed, rtc_poll.h) sends no
// stream. What milan-ctrld publishes is read with no stream valid, a controller's presentation time offset kept
// (talker.c streams_of). In the talker's loop (run, on a deterministic clock, its sends captured) a running output
// stops at the next read of the datapath block, within DP_SLOTS slots, and at the end of the slot the hold comes
// in while milan-ctrld writes the block (its sequence odd: no snapshot to read), and at the slot a step of gPTP
// time rebases when that slot's read is due; released, it starts again.
#define _GNU_SOURCE
#include "../src/talker.h"
static struct gptp_reading test_read(const struct gptp_time *clk);
static struct gptp_reading test_sleep(const struct gptp_time *clk, int64_t target, const struct gptp_reading *from);
#define gptp_read test_read
#define gptp_now(clk) test_read(clk).gptp
#define gptp_sleep_until test_sleep
#define sendmmsg test_send
#include "../src/talker.c"
#include <stdio.h>

static int failed;
static struct talker tk;
static struct milan_dp dp;
static unsigned packets, hold_at, end_at, slots;
static unsigned step_at;                // the wake gPTP time steps 10 us forward at, flexptpd counting it (0: none)
static bool writing;                    // the hold comes while milan-ctrld writes the block
static int64_t now_ns = 1000000000, mono_ns;

static void expect(const char *what, bool ok)
{
	printf("%s %s\n", ok ? "ok  " : "FAIL", what);
	failed |= !ok;
}

struct gptp_reading test_read(const struct gptp_time *clk)
{
	(void)clk;
	return (struct gptp_reading){.gptp = now_ns, .mono_raw = mono_ns, .jumps = step_at != 0u && slots >= step_at};
}

// a slot's wait; a run that never ends by itself is ended at 2000 slots
struct gptp_reading test_sleep(const struct gptp_time *clk, int64_t target, const struct gptp_reading *from)
{
	(void)from;
	mono_ns += 125000;
	now_ns = target;
	if (++slots == step_at) {
		now_ns += 10000;
	}
	if (slots == 2000u) {
		atomic_store(&tk.stop, true);
	}
	return test_read(clk);
}

// the hold comes with send hold_at (0: never), the run is ended at send end_at
int test_send(int fd, struct mmsghdr *msgs, unsigned n, int flags)
{
	(void)fd;
	(void)msgs;
	(void)flags;
	if (++packets == hold_at) {
		talker_hold(&tk, true);
		if (writing) {
			dp.seq = 1;
		}
	}
	if (packets == end_at) {
		atomic_store(&tk.stop, true);
	}
	return (int)n;
}

static long available(struct audio_src *s) { (void)s; return 0; }
static long read_audio(struct audio_src *s, int32_t *p, unsigned n)
{
	(void)s;
	memset(p, 0, n * sizeof *p);
	return n;
}
static int set_pitch(struct audio_src *s, long p) { (void)s; (void)p; return 0; }

// one run of the talker's loop, the block readable at its start
static void run_once(unsigned hold, unsigned end, bool during_write, struct report *rep)
{
	packets = slots = 0;
	hold_at = hold;
	end_at = end;
	writing = during_write;
	dp.seq = 0;
	talker_hold(&tk, false);
	atomic_store(&tk.stop, false);
	memset(rep, 0, sizeof *rep);
	run(&tk, -1, NULL, rep);
}

int main(void)
{
	static struct audio_src src = {.avail = available, .read = read_audio, .set_pitch = set_pitch, .channels = 1,
				       .pitch_min = 999000, .pitch_max = 1001000};
	static struct gptp_time clk;
	static struct report rep;
	dp.n_sources = 1;
	dp.sources[0].dest_mac_valid = 1;
	dp.sources[0].dest_mac = 0x91e0f0000102ull;
	dp.sources[0].stream_id = 0x020000fffe000001ull;
	tk.cfg = (struct talker_cfg){.src = &src, .dp = &dp, .clk = &clk, .n_streams = 1, .channels = {1},
				     .usb_channels = 1, .frames_per_pdu = 6, .lead_ns = 125000, .level_max = 288,
				     .pto_ns = 2000000};
	media_clock_init(&tk.clock);

	struct stream s[2];
	streams_of(&tk, &dp, s, 2);
	expect("a destination published: the stream valid", s[0].valid && s[0].dest_mac == dp.sources[0].dest_mac);
	dp.sources[0].pto_set = 1;
	dp.sources[0].pto_ns = 3000000;
	talker_hold(&tk, true);
	streams_of(&tk, &dp, s, 2);
	expect("held: no stream valid, the controller's offset kept", !s[0].valid && s[0].pto_ns == 3000000u);
	talker_hold(&tk, false);
	streams_of(&tk, &dp, s, 2);
	expect("released: valid again, the same offset", s[0].valid && s[0].pto_ns == 3000000u);
	dp.sources[0].pto_set = 0;

	const struct milan_counters *c = &rep.t[0].milan;
	run_once(20, 1000, false, &rep);
	printf("     held at send 20, the block readable: %u sends, %u slots\n", packets, slots);
	expect("the block readable: stopped within DP_SLOTS slots, the run ended",
	       packets >= 20u && packets <= 20u + DP_SLOTS && slots < 2000u &&
	       c->value[MILAN_SO_STREAM_START] == 1u && c->value[MILAN_SO_STREAM_STOP] == 1u);
	run_once(20, 1000, true, &rep);
	printf("     held at send 20, the block being written: %u sends, %u slots\n", packets, slots);
	expect("the block being written: stopped at that slot's end, the run ended",
	       packets == 20u && slots < 2000u && c->value[MILAN_SO_STREAM_STOP] == 1u);
	step_at = DP_SLOTS;
	run_once(20, 1000, false, &rep);
	printf("     held at send 20, a step at wake %u, the block's read due there: %u sends, %u slots\n", step_at,
	       packets, slots);
	expect("a step where the block's read is due: stopped at that slot, before another send",
	       packets >= 20u && packets < DP_SLOTS && slots < 2000u && c->value[MILAN_SO_STREAM_STOP] == 1u);
	step_at = 0;
	run_once(0, 30, false, &rep);
	expect("released: the stream starts and sends again", packets == 30u && c->value[MILAN_SO_STREAM_START] == 1u);
	return failed;
}
