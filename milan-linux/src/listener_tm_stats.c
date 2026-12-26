// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// listener_tm_stats.c - the listener's thread with the media telemetry (listener_tm.c) and with the loop's stats
// (listener_stats.c): listener.c compiled again with both, for a measurement with AVB_LOOP_STATS=1 under DIAG.

#define MEDIA_TM 1
#define LOOP_STATS 1
#define listener_start listener_start_unused_tm_stats
#define listener_main_stats listener_main_tm_stats
#define listener_report listener_report_unused_tm_stats
#define listener_stop listener_stop_unused_tm_stats
#include "listener.c"
