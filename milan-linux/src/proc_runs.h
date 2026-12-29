// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// proc_runs.h - whether the process that wrote a shared block still runs, one
// rule for the block's readers. A process that has exited keeps its PID and its
// name in /proc until its parent has waited for it, so the name is not enough.

#ifndef MILAN_PROC_RUNS_H
#define MILAN_PROC_RUNS_H

#include <stdbool.h>
#include <stddef.h>
#include <string.h>

// line: /proc/PID/stat, "PID (name) state ...". A name may hold spaces and
// parentheses, so it ends at the last ')'. The states Z and X have exited.
static inline bool proc_stat_runs(const char *line, const char *name)
{
	const char *open = strchr(line, '('), *close = strrchr(line, ')');
	size_t length = strlen(name);
	if (open == NULL || close == NULL || close != open + 1 + length || strncmp(open + 1, name, length) != 0) {
		return false;
	}
	return close[1] == ' ' && close[2] != '\0' && strchr("ZXx", close[2]) == NULL;
}

#endif // MILAN_PROC_RUNS_H
