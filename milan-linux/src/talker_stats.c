// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// talker_stats.c - milan-mediad -Z with AVB_LOOP_STATS=1: the talker's thread with the loop's stats (loop_prof.h
// prof_stats), talker_main_stats, from talker.c compiled again with LOOP_STATS. So talker.c's own thread, the one
// that runs without them, is built from a unit that has none of their code. The rest of talker.c's interface comes
// from talker.c: this unit's copy of it is renamed out of the way, and unused.

#define LOOP_STATS 1
#define talker_pace_ns talker_pace_ns_unused
#define talker_hold talker_hold_unused
#define talker_report talker_report_unused
#define talker_set_pace talker_set_pace_unused
#define talker_start talker_start_unused
#define talker_stop talker_stop_unused
#include "talker.c"
