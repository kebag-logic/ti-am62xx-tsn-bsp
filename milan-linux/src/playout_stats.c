// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// playout_stats.c - milan-mediad -Z with AVB_LOOP_STATS=1: the playout's writer thread that times its copy out of the
// ring (loop_prof.h prof_copy), playout_main_stats, from playout.c compiled again with PLAYOUT_STATS. So playout.c's
// own thread, the one that runs without them, is built from a unit that has none of their code. The rest of
// playout.c's interface comes from playout.c: this unit's copy of it is renamed out of the way, and unused.

#define PLAYOUT_STATS 1
#define playout_alloc playout_alloc_unused
#define playout_attach playout_attach_unused
#define playout_diag_bind playout_diag_bind_unused
#define playout_drained playout_drained_unused
#define playout_free playout_free_unused
#define playout_has_sink playout_has_sink_unused
#define playout_lines playout_lines_unused
#define playout_listening playout_listening_unused
#define playout_map_prepare playout_map_prepare_unused
#define playout_position_lines playout_position_lines_unused
#define playout_report playout_report_unused
#define playout_start playout_start_unused
#define playout_stop playout_stop_unused
#define playout_want playout_want_unused
#define playout_write playout_write_unused
#define playout_write_map playout_write_map_unused
#define playout_write_map_row playout_write_map_row_unused
#define playout_write_path playout_write_path_unused
#define playout_write_record playout_write_record_unused
#define playout_write_routed playout_write_routed_unused
#define playout_write_row playout_write_row_unused
#define playout_write_span playout_write_span_unused
#include "playout.c"
