// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// When milan-ctrld reads the link rate again (milan_ctrld.c refresh_link_rate),
// at the moments a network test cannot place: the mailbox clock at its wrap,
// 49.7 days after the daemon's start, and a link lost and back between two
// looks. The daemon's own function, on a clock, a link and a speed of ours.
#include <stdio.h>
static FILE *speed_open(const char *path, const char *mode);
#define fopen speed_open
#define main ctrld_main
#include "../src/milan_ctrld.c"
#undef main
#undef fopen

static unsigned speed_mbps, reads;
static int failures;

// the port's speed in sysfs; the daemon opens no other file here
static FILE *speed_open(const char *path, const char *mode)
{
	(void)path;
	(void)mode;
	static char text[16];
	snprintf(text, sizeof text, "%u\n", speed_mbps);
	reads++;
	return fmemopen(text, strlen(text), "r");
}

static void look(uint32_t now)
{
	fab.model.now_ms = now;
	refresh_link_rate();
}

static void set_link(bool up)
{
	fab.link_up = up;
	fab.link_changes++;
}

// the link up at a rate that was read just now, on a daemon as at its start
static void start(uint32_t now, unsigned mbps)
{
	srp_cfg.link_rate_bps = srp.config.link_rate_bps = 10000000u;
	speed_mbps = mbps;
	set_link(true);
	look(now);
	srp.ifs[0].sources_owed = false;
	reads = 0;
}

static void expect(unsigned mbps, bool readmitted, const char *what)
{
	bool as_wanted = srp_cfg.link_rate_bps == mbps * 1000000u && srp.config.link_rate_bps == mbps * 1000000u &&
			 srp.ifs[0].sources_owed == readmitted;
	printf("%s %s: %u Mb/s, the outputs %s\n", as_wanted ? "ok  " : "FAIL", what, srp_cfg.link_rate_bps / 1000000u,
	       srp.ifs[0].sources_owed ? "weighed again" : "left as they are");
	failures += !as_wanted;
	srp.ifs[0].sources_owed = false;
}

// A port that reads 10 Mb/s is read again every second, also across the wrap
static void test_retry_across_the_wrap(void)
{
	start(UINT32_MAX - 499u, 10);   // the next reading is due 500 ms after the wrap
	speed_mbps = 1000;
	look(UINT32_MAX);
	look(0);
	look(499);
	expect(10, false, "10 Mb/s just before the clock wraps, not a second later");
	failures += reads != 0;
	look(500);
	expect(1000, true, "a second later, past the wrap");
}

// The link's messages come together: down and up between two looks
static void test_loss_over_before_a_look(void)
{
	start(5000, 1000);
	speed_mbps = 10;
	look(9000);
	expect(1000, false, "1000 Mb/s and no link change: not read again");
	failures += reads != 0;
	set_link(false);
	set_link(true);
	look(9001);
	expect(10, true, "lost and back at a lower rate between two looks");
}

static void test_loss_seen(void)
{
	start(6000, 1000);
	set_link(false);
	look(6100);
	expect(10, false, "the link lost");
	set_link(true);
	look(6200);
	expect(1000, true, "the link back");
}

int main(void)
{
	opt.ifname = "example";
	cbs.fd = -1;
	test_retry_across_the_wrap();
	test_loss_over_before_a_look();
	test_loss_seen();
	printf("test_link_rate: %s\n", failures != 0 ? "FAILED" : "all passed");
	return failures != 0;
}
