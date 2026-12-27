// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// talker_tm_stats.c - the talker's thread with the media telemetry (talker_tm.c) and with the loop's stats
// (talker_stats.c): talker.c compiled again with both, for a measurement with AVB_LOOP_STATS=1 under DIAG.

#define MEDIA_TM 1
#define LOOP_STATS 1
#define talker_start talker_start_unused_tm_stats
#define talker_main_stats talker_main_tm_stats
#define talker_hold talker_hold_unused_tm_stats
#define talker_pace_ns talker_pace_ns_unused_tm_stats
#define talker_report talker_report_unused_tm_stats
#define talker_set_pace talker_set_pace_unused_tm_stats
#define talker_stop talker_stop_unused_tm_stats
#include "talker.c"
