// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// kept_waiting.h - the host's share of a time that a test takes. A test with a
// short limit takes it off, so that a busy host does not fail it.
#ifndef KEPT_WAITING_H
#define KEPT_WAITING_H

#include <stdio.h>

// How long this thread has been ready to run with no CPU free for it, in all: the
// host's share of a time taken here. A wait for the medium or a lock is not in it.
// A wait for a CPU that another thread of this program holds is: with one CPU only,
// that thread's own computing would be forgiven too. 0 on a kernel that does not count it
static inline double kept_waiting_ms(void)
{
	unsigned long long ran, waited = 0;
	FILE *f = fopen("/proc/thread-self/schedstat", "r");
	if (f != NULL) {
		if (fscanf(f, "%llu %llu", &ran, &waited) != 2) waited = 0;
		fclose(f);
	}
	return waited / 1e6;
}

#endif
