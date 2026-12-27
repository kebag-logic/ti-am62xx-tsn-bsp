// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// The talker's send gate (talker.c streams_of): with SRP an output sends only while milan-ctrld publishes its licence,
// a Listener registered and the reservation made (IEEE 802.1Q 35.2.4; Milan v1.2 4.3.3). Without the gate the board
// floods the network with a stream nobody listens to. With no SRP domain (AVB_SRP_DOMAIN=none) a destination is enough.
// Then the talker's loop (run, on a deterministic clock, its sends captured): a licence taken away stops the output at
// the end of that slot, one given back starts it again, and each counts once (STREAM_START, STREAM_STOP).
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

#define LAST_SLOT 2000u                 // a run that nothing else ends
#define PDUS_BEFORE_LOSS 20u
#define SLOTS_WITHOUT 100u

static int failed;
static struct talker tk;
static struct milan_dp dp;
static bool taken_away;                 // the run takes the licence away, and gives it back SLOTS_WITHOUT slots later
static unsigned packets, slots, lost_at_slot, end_at;
static int64_t now_ns = 1000000000, mono_ns;

static void expect(const char *what, bool ok)
{
	printf("%s %s\n", ok ? "ok  " : "FAIL", what);
	failed |= !ok;
}

// as milan-ctrld publishes it: the block's sequence moves on by 2
static void publish_licence(bool licensed)
{
	dp.sources[0].licensed = licensed;
	dp.seq += 2;
}

struct gptp_reading test_read(const struct gptp_time *clk)
{
	(void)clk;
	return (struct gptp_reading){.gptp = now_ns, .mono = mono_ns};
}

struct gptp_reading test_sleep(const struct gptp_time *clk, int64_t target, const struct gptp_reading *from)
{
	(void)from;
	mono_ns += 125000;
	now_ns = target;
	++slots;
	if (lost_at_slot != 0u && slots == lost_at_slot + SLOTS_WITHOUT) {
		publish_licence(true);
	}
	if (slots == LAST_SLOT) {
		atomic_store(&tk.stop, true);
	}
	return test_read(clk);
}

int test_send(int fd, struct mmsghdr *msgs, unsigned n, int flags)
{
	(void)fd;
	(void)msgs;
	(void)flags;
	if (++packets == PDUS_BEFORE_LOSS && taken_away) {
		publish_licence(false);
		lost_at_slot = slots;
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

// one run of the talker's loop, up to its send `end` or LAST_SLOT
static void run_once(bool licensed, bool take_away, unsigned end, struct report *rep)
{
	packets = slots = lost_at_slot = 0;
	taken_away = take_away;
	end_at = end;
	publish_licence(licensed);
	atomic_store(&tk.stop, false);
	memset(rep, 0, sizeof *rep);
	run(&tk, -1, NULL, rep);
}

// what each state of one output gives
static void test_gate(void)
{
	static const struct {
		const char *what;
		bool destination, srp, licensed, sends;
	} rows[] = {
		{"SRP, a destination, no licence: silent", true, true, false, false},
		{"SRP, a destination and a licence: sends", true, true, true, true},
		{"SRP, a licence, no destination: silent", false, true, true, false},
		{"SRP, neither: silent", false, true, false, false},
		{"no SRP, a destination: sends", true, false, false, true},
		{"no SRP, no destination: silent", false, false, false, false},
	};
	struct stream s[2];
	for (unsigned i = 0; i < sizeof rows / sizeof rows[0]; ++i) {
		dp.srp = rows[i].srp;
		dp.sources[0].dest_mac_valid = rows[i].destination;
		dp.sources[0].licensed = rows[i].licensed;
		streams_of(&tk, &dp, s, 2);
		expect(rows[i].what, s[0].valid == rows[i].sends);
	}
}

// each output has a licence of its own
static void test_gate_per_output(void)
{
	struct stream s[2];
	dp.srp = 1;
	dp.n_sources = 2;
	dp.sources[0].dest_mac_valid = dp.sources[1].dest_mac_valid = 1;
	dp.sources[0].licensed = 0;
	dp.sources[1].licensed = 1;
	streams_of(&tk, &dp, s, 2);
	expect("two outputs, the second licensed: it alone sends", !s[0].valid && s[1].valid);
	dp.n_sources = 1;
}

static void test_loop(void)
{
	static struct report rep;
	const struct milan_counters *c = &rep.t[0].milan;
	dp.srp = 1;
	dp.sources[0].dest_mac_valid = 1;

	run_once(false, false, 0, &rep);
	expect("never licensed: no PDU in 2000 slots", packets == 0u && slots == LAST_SLOT);
	expect("... and no start counted", c->value[MILAN_SO_STREAM_START] == 0u && c->value[MILAN_SO_STREAM_STOP] == 0u);

	run_once(true, false, 30, &rep);
	expect("licensed: it sends", packets == 30u);

	run_once(true, true, 0, &rep);
	printf("     the licence lost at PDU %u, back %u slots later: %u PDUs in %u slots\n", PDUS_BEFORE_LOSS,
	       SLOTS_WITHOUT, packets, slots);
	expect("the licence lost: silent from the next slot, and it sends again once it is back",
	       packets == LAST_SLOT - SLOTS_WITHOUT);
	expect("... two starts and two stops counted, the run's own end among them",
	       c->value[MILAN_SO_STREAM_START] == 2u && c->value[MILAN_SO_STREAM_STOP] == 2u);
}

int main(void)
{
	static struct audio_src src = {.avail = available, .read = read_audio, .set_pitch = set_pitch, .channels = 1,
				       .pitch_min = 999000, .pitch_max = 1001000};
	static struct gptp_time clk;
	dp.n_sources = 1;
	dp.sources[0].dest_mac = 0x91e0f0000102ull;
	dp.sources[0].stream_id = 0x020000fffe000001ull;
	tk.cfg = (struct talker_cfg){.src = &src, .dp = &dp, .clk = &clk, .n_streams = 1, .channels = {1},
				     .usb_channels = 1, .frames_per_pdu = 6, .lead_ns = 125000, .level_max = 288,
				     .pto_ns = 2000000, .run_always = true};
	media_clock_init(&tk.clock);

	test_gate();
	test_gate_per_output();
	test_loop();
	return failed;
}
