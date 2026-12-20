// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// Which source each cluster of the output port gets (talker.c cluster_source),
// on the two models, one STREAM_PORT_OUTPUT each: its clusters 0 to 31 are
// USB channels 0 to 31 (the port's run, usb_first 0, usb_run 32), and past
// them the loopback's two clusters, "Loopback Out 01" and "Loopback Out 02",
// are its last two, never the microphone's, whether or not the loopback runs.
// The microphone ("Jack In", SK) is the last port's cluster past the run.
// And how late each tap is told its slot is (read_taps): as it reads, not as
// the slot's wake found it, so a talker held between the two does not leave the
// tap's source with frames it takes for an excess.
#define _GNU_SOURCE
#include "../src/talker.c"
#include <stdio.h>

static int failed;

static void expect(const char *what, int got, int want)
{
	if (got != want) {
		printf("FAIL %s: source %d, want %d\n", what, got, want);
		failed = 1;
	} else {
		printf("ok   %s\n", what);
	}
}

static void record(struct talker_tap *t, int64_t f, int32_t *buf, unsigned frames)
{
	(void)t;
	(void)f;
	memset(buf, 0, sizeof(int32_t) * frames * t->channels);
}

static void late_in(const char *what, long got, long lo, long hi)
{
	if (got < lo || got > hi) {
		printf("FAIL %s: %ld frames late, want %ld to %ld\n", what, got, lo, hi);
		failed = 1;
	} else {
		printf("ok   %s: %ld frames late\n", what, got);
	}
}

int main(void)
{
	struct talker_tap mic = {.channels = 1, .from_end = 0};
	struct talker_tap loop = {.channels = 2, .from_end = 2, .all_ports = true};
	struct talker_cfg c = {.n_streams = 4, .channels = {8, 8, 8, 8}, .usb_channels = 32,
			       .tap_port = MILAN_DP_LAST_PORT, .tap_end_reserved = 2};
	static struct milan_dp dp;
	const int usb = 32;
	char what[160];

	// PocketBeagle 2: the port's 32 USB clusters, Loopback Out 01 and 02 (34)
	dp.n_output_ports = 1;
	dp.output_maps[0] = (struct milan_dp_out_map){.clusters = 34, .usb_first = 0, .usb_run = 32};
	c.taps[0] = &mic;
	c.n_taps = 1;
	expect("PB2, the microphone alone: cluster 32, Loopback Out 01, silent", cluster_source(&c, &dp, 0, 32), UNMAPPED);
	expect("PB2, the microphone alone: cluster 33, Loopback Out 02, silent", cluster_source(&c, &dp, 0, 33), UNMAPPED);
	for (unsigned k = 0; k < 32; k += 7) {
		snprintf(what, sizeof what, "PB2: cluster %u, USB channel %u", k, k);
		expect(what, cluster_source(&c, &dp, 0, k), (int)k);
	}
	expect("PB2: cluster 31, the run's last", cluster_source(&c, &dp, 0, 31), 31);
	c.taps[1] = &loop;
	c.n_taps = 2;
	expect("PB2, microphone and loopback: cluster 32, the loopback's first", cluster_source(&c, &dp, 0, 32), usb + 1);
	expect("PB2, microphone and loopback: cluster 33, the loopback's second", cluster_source(&c, &dp, 0, 33), usb + 2);
	expect("PB2: cluster 34, past the port", cluster_source(&c, &dp, 0, 34), UNMAPPED);
	c.taps[0] = &loop;
	c.n_taps = 1;
	expect("PB2, the loopback alone: clusters 32 and 33, its two",
	       cluster_source(&c, &dp, 0, 32) * 100 + cluster_source(&c, &dp, 0, 33), usb * 100 + usb + 1);
	// a talker of fewer USB channels than the run: the run's clusters past them are nobody's
	c.usb_channels = 16;
	expect("PB2, 16 USB channels: cluster 15, USB channel 15", cluster_source(&c, &dp, 0, 15), 15);
	expect("PB2, 16 USB channels: cluster 16, past them", cluster_source(&c, &dp, 0, 16), UNMAPPED);
	expect("PB2, 16 USB channels: cluster 32, the loopback's first, after them", cluster_source(&c, &dp, 0, 32), 16);
	c.usb_channels = 32;

	// SK-AM62B-P1: the run's 32, Jack In, Loopback Out 01 and 02 (35)
	dp.output_maps[0].clusters = 35;
	c.taps[0] = &mic;
	c.n_taps = 1;
	expect("SK, the microphone alone: cluster 32, Jack In", cluster_source(&c, &dp, 0, 32), usb);
	expect("SK, the microphone alone: cluster 33, Loopback Out 01, silent", cluster_source(&c, &dp, 0, 33), UNMAPPED);
	expect("SK, the microphone alone: cluster 34, Loopback Out 02, silent", cluster_source(&c, &dp, 0, 34), UNMAPPED);
	c.taps[1] = &loop;
	c.n_taps = 2;
	expect("SK, microphone and loopback: cluster 32, Jack In", cluster_source(&c, &dp, 0, 32), usb);
	expect("SK, microphone and loopback: cluster 33, the loopback's first", cluster_source(&c, &dp, 0, 33), usb + 1);
	expect("SK, microphone and loopback: cluster 34, the loopback's second", cluster_source(&c, &dp, 0, 34), usb + 2);
	expect("SK: cluster 35, past the port", cluster_source(&c, &dp, 0, 35), UNMAPPED);
	c.taps[0] = &loop;
	c.n_taps = 1;
	expect("SK, the loopback alone: cluster 32, Jack In, silent", cluster_source(&c, &dp, 0, 32), UNMAPPED);
	expect("SK, the loopback alone: cluster 33, the loopback's first", cluster_source(&c, &dp, 0, 33), usb);
	expect("SK, the loopback alone: cluster 34, the loopback's second", cluster_source(&c, &dp, 0, 34), usb + 1);
	// the microphone on a port given by number (-j) that is not the last: not this port's
	c.taps[0] = &mic;
	c.n_taps = 1;
	c.tap_port = 1;
	expect("SK, the microphone on port 1: cluster 32 of port 0, Jack In, silent", cluster_source(&c, &dp, 0, 32),
	       UNMAPPED);
	c.tap_port = 0;
	expect("SK, the microphone on port 0 by number: cluster 32, Jack In", cluster_source(&c, &dp, 0, 32), usb);
	c.tap_port = MILAN_DP_LAST_PORT;
	// a port whose map milan-ctrld has not published (no run, no clusters) has no source
	dp.output_maps[0] = (struct milan_dp_out_map){0};
	expect("no map published: cluster 0 is nobody's", cluster_source(&c, &dp, 0, 0), UNMAPPED);
	expect("no map published: cluster 32 is nobody's", cluster_source(&c, &dp, 0, 32), UNMAPPED);

	// A slot due 21 ms ago (the talker held that long after its wake): each
	// tap is told 1008 frames late at its read, and one due later, none.
	struct gptp_time g = {.phc_fd = -1};
	struct talker_tap a = {.channels = 1, .read = record}, b = {.channels = 1, .read = record};
	struct talker_cfg r = {.n_taps = 2, .taps = {&a, &b}, .clk = &g};
	int32_t buf[6 * 2];
	read_taps(&r, 0, gptp_now(&g) - 21000000, false, buf, 6, 2);
	late_in("a slot due 21 ms ago, the first tap", a.late, 1008, 1008 + 48);
	late_in("a slot due 21 ms ago, the second tap", b.late, a.late, a.late + 48);
	read_taps(&r, 0, gptp_now(&g) + 1000000, true, buf, 6, 2);
	late_in("a slot due in 1 ms", a.late, 0, 0);
	expect("a skip told to the tap", a.skipped && b.skipped, 1);
	return failed;
}
