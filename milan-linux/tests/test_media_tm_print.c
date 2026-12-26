// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_media_tm_print.c - the timing block as `milan-dp -t` prints it
// (src/media_tm_print.c), line by line: a run with both threads and the loops,
// one with a listener alone, and what a record does not have is not there.

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "media_tm_print.h"

static int failures;

static void check(const char *what, const struct media_tm *m, const char *want)
{
	char *got = NULL;
	size_t n = 0;
	FILE *f = open_memstream(&got, &n);
	if (f == NULL) {
		abort();
	}
	media_tm_print(f, m, 5000);
	fclose(f);
	bool ok = strcmp(got, want) == 0;
	printf("[%s] %s\n", ok ? "PASS" : "FAIL", what);
	if (!ok) {
		printf("--- got\n%s--- want\n%s", got, want);
		failures++;
	}
	free(got);
}

static struct media_tm both;

static void fill(void)
{
	struct media_tm *m = &both;
	*m = (struct media_tm){.writer_pid = 7, .loops = 1, .talks = 1, .inputs = 1, .published_ns = 4000, .lead_ns = 125000,
			       .fixed_delay_ns = 250000, .late_ns = 50000, .guard_ns = 20833, .stop_ns = 10000000};
	m->loop[MTM_LOOP_TALKER] = (struct mtm_loop){{50000, 90000, 125000}, 100, {3, 2, 1}};
	m->loop[MTM_LOOP_LISTENER] = (struct mtm_loop){{50000, 90000, 125000}, 200, {6, 5, 4}};
	// a window of its own length, one without samples, a source that has no window now, and one that never ran
	m->stat[MTM_TALKER_SLACK] = (struct mtm_stat){.end_ns = 3000, .samples = 9, .left_out = 1, .missed = 2,
		.window = {{-5, 30, 35, 7, 1000001}, {0, 0, 0, 0, 5000001}}};
	m->stat[MTM_LISTENER_SLACK] = (struct mtm_stat){.end_ns = 2000, .samples = 4};
	for (unsigned k = 0; k < MTM_FAULT_KINDS; ++k) {
		m->talker.by_kind[k] = 10u + k;
		m->listener.by_kind[k] = 20u + k;
	}
	for (unsigned k = 0; k < MTM_INPUT_COUNTS; ++k) {
		m->input[0][k] = 30u + k;
	}
	m->talker.delivered = 1;
	m->talker.first[0] = (struct mtm_fault){.taken_ns = 1000, .kinds = 1u << MTM_LATE_SEND | 1u << MTM_SKIPPED,
		.have = MTM_HAVE_STREAM | MTM_HAVE_PDU | MTM_HAVE_STAMP | MTM_HAVE_SLACK | MTM_HAVE_WAKE | MTM_SENT | MTM_TIME_SURE,
		.stream_id = 0x0200000000000001, .index = 1, .seq = 250, .presentation_ns = 1700000000000000001, .slack_ns = -60000,
		.wake_late_ns = 300000, .missed = 2};
	// five: the last four are a list of their own, and this one is its first
	m->listener.delivered = 5;
	m->listener.not_delivered = 3;
	for (unsigned k = 0; k < MTM_KEPT; ++k) {
		m->listener.first[k] = (struct mtm_fault){.taken_ns = 1000, .kinds = 1u << MTM_STOPPED, .have = MTM_HAVE_STREAM,
							  .stream_id = 0x0200000000000002};
	}
	m->listener.last[0] = (struct mtm_fault){.taken_ns = 4500, .kinds = 1u << MTM_MISSING | 1u << MTM_LATE,
		.have = MTM_HAVE_STREAM | MTM_HAVE_PDU | MTM_HAVE_DELAY | MTM_HAVE_LAST_SEQ | MTM_HAVE_LATE | MTM_AFTER_STEP,
		.stream_id = 0x0200000000000002, .seq = 9, .last_seq = 6, .missed = 2, .delay_ns = 40000, .deficit_ns = 10833,
		.tests = 1u << MTM_TEST_HELD | 1u << MTM_TEST_SHORT, .written = -1};
}

#define LISTENER_LINES \
	"listener_settings=guard_ns:20833 stop_ns:10000000\n"
#define INPUT_AND_FAULTS \
	"input0=missing:30 back:31 late_covers:32 late_short:33 late_unknown:34 held:35 idle:36 short_write:37 " \
	"passes_0:38 passes_1:39 passes_2:40 passes_3_or_more:41\n" \
	"listener_faults=missing:23 back:24 late:25 early:26 stopped:27 records:5 not_delivered:3\n" \
	"listener_fault_first_1=age_ns:4000 kinds:stopped after_time_step:0 index:0 stream_id:0200000000000002\n" \
	"listener_fault_first_2=age_ns:4000 kinds:stopped after_time_step:0 index:0 stream_id:0200000000000002\n" \
	"listener_fault_first_3=age_ns:4000 kinds:stopped after_time_step:0 index:0 stream_id:0200000000000002\n" \
	"listener_fault_first_4=age_ns:4000 kinds:stopped after_time_step:0 index:0 stream_id:0200000000000002\n" \
	"listener_fault_last_1=age_ns:500 kinds:missing,late after_time_step:1 index:0 stream_id:0200000000000002 seq:9 sent:0 time_sure:0 " \
	"delay_ns:40000 last_seq:6 missing:2 deficit_ns:10833 frames_taken:-1 tests:held,short_write\n"

int main(void)
{
	fill();
	check("both threads, with the loops", &both,
	      "timing_writer_pid=7\ntiming_age_ns=1000\nloops=1\ntalks=1\ninputs=1\n"
	      "talker_slack=samples:9 left_out:1 buckets_missed:2 age_ns:2000\n"
	      "talker_slack_1s=min:-5 avg:5 max:30 samples:7 length_us:1000001\n"
	      "listener_slack_0=samples:4 left_out:0 buckets_missed:0 age_ns:3000\n"
	      "talker_settings=lead_ns:125000 fixed_delay_ns:250000 late_ns:50000\n"
	      "loop_talker=passes:100 over_50000_ns:3 over_90000_ns:2 over_125000_ns:1\n"
	      "talker_faults=late_send:10 skipped:11 send_error:12 records:1 not_delivered:0\n"
	      "talker_fault_first_1=age_ns:4000 kinds:late_send,skipped after_time_step:0 index:1 stream_id:0200000000000001 seq:250 sent:1 "
	      "time_sure:1 presentation_ns:1700000000000000001 slack_ns:-60000 wake_late_ns:300000 skipped_slots:2\n"
	      LISTENER_LINES
	      "loop_listener=passes:200 over_50000_ns:6 over_90000_ns:5 over_125000_ns:4\n"
	      INPUT_AND_FAULTS);
	both.talks = 0;
	both.loops = 0;
	both.stat[MTM_TALKER_SLACK].end_ns = 0;
	check("a listener alone, without the loops", &both,
	      "timing_writer_pid=7\ntiming_age_ns=1000\nloops=0\ntalks=0\ninputs=1\n"
	      "listener_slack_0=samples:4 left_out:0 buckets_missed:0 age_ns:3000\n"
	      LISTENER_LINES INPUT_AND_FAULTS);
	return failures != 0;
}
