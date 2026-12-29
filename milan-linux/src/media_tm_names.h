// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm_names.h - the names of what the timing block (media_tm.h) holds, one
// set for its two readers: the telemetry exporter's labels and `milan-dp -t`.

#ifndef MILAN_MEDIA_TM_NAMES_H
#define MILAN_MEDIA_TM_NAMES_H

#include "media_tm.h"

_Static_assert(MTM_INPUTS == 4u, "a name for each input's slack");

static const char *const mtm_source_names[MTM_SOURCES] = {
	[MTM_TALKER_SLACK] = "talker_slack", [MTM_TALKER_WAKE] = "talker_wake", [MTM_TALKER_FIFO] = "talker_fifo",
	[MTM_TALKER_WORK] = "talker_work", [MTM_LISTENER_SLACK] = "listener_slack_0",
	[MTM_LISTENER_SLACK + 1] = "listener_slack_1", [MTM_LISTENER_SLACK + 2] = "listener_slack_2",
	[MTM_LISTENER_SLACK + 3] = "listener_slack_3", [MTM_LISTENER_DELAY] = "listener_delay",
	[MTM_LISTENER_DRAIN] = "listener_drain", [MTM_LISTENER_WORK] = "listener_work",
	[MTM_CLOCK_ERROR] = "media_clock",
};

static const char *const mtm_window_names[MTM_WINDOWS] = {[MTM_1S] = "1s", [MTM_5S] = "5s"};

static const char *const mtm_fault_names[MTM_FAULT_KINDS] = {
	[MTM_LATE_SEND] = "late_send", [MTM_SKIPPED] = "skipped", [MTM_SEND_ERROR] = "send_error",
	[MTM_MISSING] = "missing", [MTM_BACK] = "back", [MTM_LATE] = "late", [MTM_EARLY] = "early",
};

static const char *const mtm_test_names[MTM_LATE_TESTS] = {
	[MTM_TEST_HELD] = "held", [MTM_TEST_IDLE] = "idle", [MTM_TEST_SHORT] = "short_write",
};

static const char *const mtm_loop_names[MTM_LOOPS] = {[MTM_LOOP_TALKER] = "talker", [MTM_LOOP_LISTENER] = "listener"};

#endif // MILAN_MEDIA_TM_NAMES_H
