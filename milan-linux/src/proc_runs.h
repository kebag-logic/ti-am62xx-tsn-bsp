// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// proc_runs.h - whether the process that wrote a shared block, or the record of
// the loops' changes, still runs: one rule for all who read them. A process that
// has exited keeps its PID and its name in /proc until its parent has waited for
// it, so the name is not enough.

#ifndef MILAN_PROC_RUNS_H
#define MILAN_PROC_RUNS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>

// line: /proc/PID/stat, "PID (name) state ...". A name may hold spaces and
// parentheses, so it ends at the last ')'. The states Z and X have exited; but Z
// is also the state of one whose first thread alone has, and its others run on:
// the number of threads, 17 fields after the state, tells
static inline bool proc_stat_runs(const char *line, const char *name)
{
	const char *open = strchr(line, '('), *close = strrchr(line, ')');
	size_t length = strlen(name);
	if (open == NULL || close == NULL || close != open + 1 + length || strncmp(open + 1, name, length) != 0) {
		return false;
	}
	char state = 'X';
	long threads = 0;
	(void)sscanf(close + 1, " %c %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %*s %ld", &state,
		     &threads);
	return state == 'Z' ? threads > 1 : state != 'X' && state != 'x';
}

#endif // MILAN_PROC_RUNS_H
