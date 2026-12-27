// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// listener_tm.c - the listener's thread with the media telemetry (media_tm.h): listener.c compiled again with MEDIA_TM,
// and listener_start_tm, which starts it, or with AVB_LOOP_STATS=1 the one of listener_tm_stats.c. listener.c's own
// unit has none of this code. The rest of its interface comes from there: this unit's copy is renamed out of the way.

#define MEDIA_TM 1
#define listener_start listener_start_tm
#define listener_main_stats listener_main_tm_stats
#define listener_report listener_report_unused_tm
#define listener_stop listener_stop_unused_tm
#include "listener.c"
