// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// listener_stats.c - milan-mediad -Z with AVB_LOOP_STATS=1: the listener's thread with the loop's stats (loop_prof.h
// prof_stats), listener_main_stats, from listener.c compiled again with LOOP_STATS. So listener.c's own thread, the
// one that runs without them, is built from a unit that has none of their code. The rest of listener.c's interface
// comes from listener.c: this unit's copy of it is renamed out of the way, and unused.

#define LOOP_STATS 1
#define listener_report listener_report_unused
#define listener_start listener_start_unused
#define listener_stop listener_stop_unused
#include "listener.c"
