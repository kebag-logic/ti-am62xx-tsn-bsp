// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// syslogcap.c - a daemon's syslog lines (-s) with their severity, for the checks that read it
// (run-netns-xsk-fault.sh). Preloaded (LD_PRELOAD), it appends each line to the file SYSLOGCAP as
//
//   3 talker: AF_XDP on veth0 queue 7 failed at ...
//
// the severity first (LOG_ERR 3), and sends nothing to the system's log.
//
// build: cc -shared -fPIC -o syslogcap.so syslogcap.c

#define _GNU_SOURCE
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <syslog.h>

void openlog(const char *ident, int option, int facility);
void syslog(int pri, const char *fmt, ...);
void vsyslog(int pri, const char *fmt, va_list ap);
void __syslog_chk(int pri, int flag, const char *fmt, ...);
void __vsyslog_chk(int pri, int flag, const char *fmt, va_list ap);

static void cap(int pri, const char *fmt, va_list ap)
{
	const char *to = getenv("SYSLOGCAP");
	FILE *f = to != NULL ? fopen(to, "a") : NULL;
	if (f == NULL) {
		return;
	}
	fprintf(f, "%d ", LOG_PRI(pri));
	vfprintf(f, fmt, ap);
	fputc('\n', f);
	fclose(f);
}

void openlog(const char *ident, int option, int facility)
{
	(void)ident;
	(void)option;
	(void)facility;
}

void syslog(int pri, const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	cap(pri, fmt, ap);
	va_end(ap);
}

void vsyslog(int pri, const char *fmt, va_list ap)
{
	cap(pri, fmt, ap);
}

// the same, built with _FORTIFY_SOURCE
void __syslog_chk(int pri, int flag, const char *fmt, ...)
{
	(void)flag;
	va_list ap;
	va_start(ap, fmt);
	cap(pri, fmt, ap);
	va_end(ap);
}

void __vsyslog_chk(int pri, int flag, const char *fmt, va_list ap)
{
	(void)flag;
	cap(pri, fmt, ap);
}
