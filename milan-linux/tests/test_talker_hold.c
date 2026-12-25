// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// A talker held (talker_hold: socket mode, class A's fallback NAPI thread not placed, rtc_poll.h) sends no stream:
// what milan-ctrld publishes is read as no stream at all (talker.c streams_of, read every DP_SLOTS slots and at
// the block's updates), so each running output stops as one taken away does, and starts again once released.
#define _GNU_SOURCE
#include "../src/talker.c"
#include <stdio.h>

static int failed;

static void expect(const char *what, bool got, bool want)
{
	if (got != want) {
		printf("FAIL %s: %d, want %d\n", what, got, want);
		failed = 1;
	} else {
		printf("ok   %s\n", what);
	}
}

int main(void)
{
	static struct talker tk;
	static struct milan_dp dp;
	struct stream s[2];
	tk.cfg.n_streams = 1;
	tk.cfg.pto_ns = 2000000;
	dp.n_sources = 1;
	dp.sources[0].dest_mac_valid = 1;
	dp.sources[0].dest_mac = 0x91e0f0000102ull;
	dp.sources[0].stream_id = 0x020000fffe000001ull;

	streams_of(&tk, &dp, s, 2);
	expect("a destination published: the stream sends", s[0].valid, true);
	talker_hold(&tk, true);
	streams_of(&tk, &dp, s, 2);
	expect("held: no stream", s[0].valid, false);
	expect("held: the default PTO kept", s[0].pto_ns == 2000000u, true);
	talker_hold(&tk, false);
	streams_of(&tk, &dp, s, 2);
	expect("released: the stream sends again", s[0].valid && s[0].dest_mac == dp.sources[0].dest_mac, true);
	return failed;
}
