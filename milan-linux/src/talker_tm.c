// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// talker_tm.c - the talker's thread with the media telemetry (media_tm.h): talker.c compiled again with MEDIA_TM,
// and talker_start_tm, which starts it, or with AVB_LOOP_STATS=1 the one of talker_tm_stats.c. talker.c's own unit
// has none of this code. The rest of its interface comes from there: this unit's copy is renamed out of the way.

#define MEDIA_TM 1
#define talker_start talker_start_tm
#define talker_main_stats talker_main_tm_stats
#define talker_hold talker_hold_unused_tm
#define talker_pace_ns talker_pace_ns_unused_tm
#define talker_report talker_report_unused_tm
#define talker_set_pace talker_set_pace_unused_tm
#define talker_stop talker_stop_unused_tm
#include "talker.c"
