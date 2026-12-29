// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_log.c - see tm_log.h.

#define _GNU_SOURCE
#include "tm_log.h"
#include "tm_time.h"

#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define LOG_GAP_NS 60000000000LL
#define LINE_MAX_BYTES 400
#define LOG_DAEMON_INFO 30              // <30>: facility daemon (3) x 8 + severity info (6)

static const char *log_ident = "milan-telemetryd";
static bool log_stderr;
static int64_t last_ns = -LOG_GAP_NS;
static unsigned dropped;
static char pending[LINE_MAX_BYTES];    // the last line dropped, "" when none

void tm_log_open(const char *ident, bool stderr_only)
{
	log_ident = ident;
	log_stderr = stderr_only;
}

// One datagram to the syslog socket; false if there is none.
static bool to_syslog(const char *line)
{
	char msg[512];
	int n = snprintf(msg, sizeof msg, "<%d>%s[%d]: %s", LOG_DAEMON_INFO, log_ident, (int)getpid(), line);
	if (n < 0) {
		return false;
	}
	int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	if (fd < 0) {
		return false;
	}
	struct sockaddr_un sun = {.sun_family = AF_UNIX};
	strcpy(sun.sun_path, "/dev/log");
	bool ok = sendto(fd, msg, strlen(msg), MSG_DONTWAIT | MSG_NOSIGNAL, (struct sockaddr *)&sun, sizeof sun) >= 0;
	close(fd);
	return ok;
}

static void emit(const char *line)
{
	if (log_stderr || !to_syslog(line)) {
		fprintf(stderr, "%s: %s\n", log_ident, line);
	}
}

// The line, and how many went unsaid before it.
static void put(int64_t now, const char *text)
{
	char line[LINE_MAX_BYTES + 32];
	if (dropped > 0) {
		snprintf(line, sizeof line, "%s (%u lines dropped)", text, dropped);
	} else {
		snprintf(line, sizeof line, "%s", text);
	}
	last_ns = now;
	dropped = 0;
	pending[0] = '\0';
	emit(line);
}

void tm_log(const char *fmt, ...)
{
	char text[LINE_MAX_BYTES];
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(text, sizeof text, fmt, ap);
	va_end(ap);
	int64_t now = tm_mono_ns();
	if (now - last_ns < LOG_GAP_NS) {
		// kept: the last of the lines dropped goes out once the gap is over
		snprintf(pending, sizeof pending, "%s", text);
		++dropped;
		return;
	}
	put(now, text);
}

void tm_log_flush(void)
{
	int64_t now = tm_mono_ns();
	if (pending[0] != '\0' && now - last_ns >= LOG_GAP_NS) {
		--dropped;              // the pending line itself goes out
		char text[LINE_MAX_BYTES];
		snprintf(text, sizeof text, "%s", pending);
		put(now, text);
	}
}

void tm_log_fatal(const char *fmt, ...)
{
	char text[LINE_MAX_BYTES];
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(text, sizeof text, fmt, ap);
	va_end(ap);
	put(tm_mono_ns(), text);
}
