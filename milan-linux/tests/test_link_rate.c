// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// When milan-ctrld reads the link rate again (milan_ctrld.c refresh_link_rate),
// at the moments a network test cannot place: the mailbox clock at its wrap,
// 49.7 days after the daemon's start, and a link lost and back between two
// looks or two passes. The daemon's own function, on a clock, a link, a speed
// and a cbs qdisc of ours.
#include <stdio.h>
static FILE *speed_open(const char *path, const char *mode);
#define fopen speed_open
#define cbs_qdisc_set slope_set
#define main ctrld_main
#include "../src/milan_ctrld.c"
#undef main
#undef fopen

static unsigned speed_mbps;
static int failures;
static bool slope_over_rate;            // the qdisc was given a slope the port cannot carry

// the port's speed in sysfs; the daemon opens no other file here
static FILE *speed_open(const char *path, const char *mode)
{
	(void)path;
	(void)mode;
	static char text[16];
	snprintf(text, sizeof text, "%u\n", speed_mbps);
	return fmemopen(text, strlen(text), "r");
}

int slope_set(struct cbs_qdisc *q, uint32_t idle_bps, uint32_t link_bps)
{
	(void)q;
	slope_over_rate |= idle_bps > link_bps;
	return 0;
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

static void nothing_owed(void)
{
	srp.ifs[0].sources_owed = false;
	srp.tx_due = 0;
}

// the link up at a rate that was read just now, on a daemon as at its start
static void start(uint32_t now, unsigned mbps)
{
	srp_cfg.link_rate_bps = srp.config.link_rate_bps = 10000000u;
	speed_mbps = mbps;
	set_link(true);
	look(now);
	nothing_owed();
}

// `weighed`: SRP owes its outputs a new look, and a transmit pass is asked for that
static void expect(unsigned mbps, bool weighed, const char *what)
{
	bool as_wanted = srp_cfg.link_rate_bps == mbps * 1000000u && srp.config.link_rate_bps == mbps * 1000000u &&
			 srp.ifs[0].sources_owed == weighed && ((srp.tx_due & 1u) != 0u) == weighed;
	printf("%s %s: %u Mb/s, the outputs %s, a transmit pass %s\n", as_wanted ? "ok  " : "FAIL", what,
	       srp_cfg.link_rate_bps / 1000000u, srp.ifs[0].sources_owed ? "weighed again" : "left as they are",
	       (srp.tx_due & 1u) != 0u ? "asked for" : "not asked for");
	failures += !as_wanted;
	nothing_owed();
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
	set_link(false);
	set_link(true);
	look(9001);
	expect(10, true, "lost and back at a lower rate between two looks");
}

// Down in one look and up in the next. SRP may have heard of neither, and may have
// weighed an output at the 10 Mb/s that stand in for a lost link: so it weighs all
// of them at the return, whatever the rate.
static void test_loss_seen(void)
{
	static const unsigned BACK[] = {1000, 100, 10};
	for (unsigned k = 0; k < 3u; ++k) {
		start(6000, 1000);
		set_link(false);
		look(6100);
		expect(10, false, "the link lost");
		speed_mbps = BACK[k];
		set_link(true);
		look(6200);
		expect(BACK[k], true, "the link back");
		look(7300);
		expect(BACK[k], false, "a second later, the rate as it was");
	}
}

// SRP lowers the class A slope only after the rate: until then the qdisc keeps
// what it has
static void test_slope_within_the_rate(void)
{
	cbs.fd = 0;
	shaper.set_bps = 71936000u;     // all five outputs
	start(8000, 1000);
	speed_mbps = 10;
	set_link(false);
	set_link(true);
	look(8001);
	expect(10, true, "71.936 Mb/s on the qdisc, then a 10 Mb/s link");
	printf("%s the qdisc is given no slope above the port's rate\n", slope_over_rate ? "FAIL" : "ok  ");
	failures += slope_over_rate;
	cbs.fd = -1;
}

int main(void)
{
	opt.ifname = "example";
	cbs.fd = -1;
	test_retry_across_the_wrap();
	test_loss_over_before_a_look();
	test_loss_seen();
	test_slope_within_the_rate();
	printf("test_link_rate: %s\n", failures != 0 ? "FAILED" : "all passed");
	return failures != 0;
}
