// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// fake_board.c - for the host test: a board that started in 1970. Its wall clock is this process's own, its log is
// stderr, and it changes no user, as the test's namespace has only one.

#define _GNU_SOURCE
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "clock_drop.h"

int __real_clock_gettime(clockid_t clock, struct timespec *now);
int __wrap_clock_gettime(clockid_t clock, struct timespec *now);
int __wrap_clock_settime(clockid_t clock, const struct timespec *to);
void __wrap_syslog(int priority, const char *format, ...);

static int64_t date_at_start_ns;        // the wall clock less the monotonic one

static int64_t monotonic_ns(void)
{
	struct timespec ts;
	__real_clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

int __wrap_clock_gettime(clockid_t clock, struct timespec *now)
{
	if (clock != CLOCK_REALTIME) {
		return __real_clock_gettime(clock, now);
	}
	int64_t ns = date_at_start_ns + monotonic_ns();
	*now = (struct timespec){.tv_sec = (time_t)(ns / 1000000000), .tv_nsec = (long)(ns % 1000000000)};
	return 0;
}

int __wrap_clock_settime(clockid_t clock, const struct timespec *to)
{
	if (clock != CLOCK_REALTIME) {
		abort();                // any other clock is gPTP's
	}
	date_at_start_ns = to->tv_sec * 1000000000LL + to->tv_nsec - monotonic_ns();
	return 0;
}

void __wrap_syslog(int priority, const char *format, ...)
{
	va_list ap;
	(void)priority;
	va_start(ap, format);
	vfprintf(stderr, format, ap);
	fputc('\n', stderr);
	va_end(ap);
}

bool clock_drop(const char *user, bool may_set_clock)
{
	(void)user;
	(void)may_set_clock;
	return true;
}
