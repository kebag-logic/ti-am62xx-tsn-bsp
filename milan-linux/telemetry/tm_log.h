// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_log.h - at most one log line a minute (design 3.2).
//
// Lines go to syslog through /dev/log, written by hand into a fixed buffer
// (glibc's syslog() may allocate), or to stderr when there is no /dev/log.
// A line within a minute of the last one is dropped and counted; the next
// line that goes out says how many were dropped. The last one dropped is
// kept and goes out once the minute is over (tm_log_flush), so a change of
// usb0 just after the start is not lost. A fatal line, the daemon's last,
// never waits.

#ifndef MILAN_TM_LOG_H
#define MILAN_TM_LOG_H

#include <stdbool.h>

// stderr: a host test's daemon logs to its own output, not the host's syslog.
void tm_log_open(const char *ident, bool stderr_only);
void tm_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
// Called every few seconds: the kept line, once the gap allows it.
void tm_log_flush(void);
void tm_log_fatal(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

#endif // MILAN_TM_LOG_H
