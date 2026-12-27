// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// board_clockd.c - the computer at the USB cable sets the board's date (README.md).
//
// Two processes. The reader takes a computer's request on usb0 and has no right at all. The setter has one, setting
// the clock, and never sees a byte of the network: the reader hands it a number, and it answers with a verdict.
// Only the wall clock is set. The port's hardware clock, gPTP's, belongs to flexptpd.

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <syslog.h>
#include <time.h>
#include <unistd.h>

#include "clock_drop.h"
#include "clock_request.h"
#include "clock_rule.h"
#include "tm_listen.h"
#include "tm_time.h"

#ifndef IMAGE_DATE_S
#error "IMAGE_DATE_S: the date of the image, UTC in seconds"
#endif

#define NAME "board-clock"
#define REQUEST_MAX 1024u
#define REQUEST_MS 2000                 // for a whole request
#define PAUSE_S 1                       // after each request: at most one a second, whoever sends
#define LOOK_MS 5000                    // for usb0 made again or with another address
#define LOOK_ABSENT_MS 1000             // while there is no usb0 to listen on
#define TOKEN_MAX 256u                  // 255 bytes and the end, the exporter's bound

// ---- the setter -----------------------------------------------------------------------

static void date_text(char out[32], int64_t utc_s)
{
	time_t s = (time_t)utc_s;
	struct tm tm;
	strftime(out, 32, "%Y-%m-%dT%H:%M:%SZ", gmtime_r(&s, &tm));
}

static enum clock_verdict set_clock(int64_t utc_s)
{
	int64_t now = tm_clock_ns(CLOCK_REALTIME);
	enum clock_verdict verdict = clock_decide(now, utc_s, IMAGE_DATE_S);
	char was[32], is[32];
	date_text(was, now / CLOCK_NS_PER_S);
	date_text(is, utc_s);
	if (verdict == CLOCK_REFUSE) {
		syslog(LOG_WARNING, "the computer's date %s is before this image was made, or far ahead: refused", is);
	} else if (verdict == CLOCK_SET) {
		int64_t meant = clock_meant_ns(utc_s);
		struct timespec ts = {.tv_sec = (time_t)(meant / CLOCK_NS_PER_S), .tv_nsec = (long)(meant % CLOCK_NS_PER_S)};
		if (clock_settime(CLOCK_REALTIME, &ts) != 0) {
			syslog(LOG_ERR, "the date could not be set: %s", strerror(errno));
			return CLOCK_FAILED;
		}
		syslog(LOG_NOTICE, "date set by the computer: %s, was %s", is, was);
	}
	return verdict;
}

// Until the reader is gone. The pause is the setter's own: it does not rely on the reader's.
static int run_setter(int reader)
{
	int64_t utc_s;
	while (recv(reader, &utc_s, sizeof utc_s, 0) == (ssize_t)sizeof utc_s) {
		uint8_t verdict = (uint8_t)set_clock(utc_s);
		if (send(reader, &verdict, sizeof verdict, MSG_NOSIGNAL) != (ssize_t)sizeof verdict) {
			break;
		}
		sleep(PAUSE_S);
	}
	syslog(LOG_ERR, "the reader ended: no date from the computer until the next start");
	return 1;
}

// ---- the reader -----------------------------------------------------------------------

static const char *answer_to(enum clock_request request, enum clock_verdict verdict)
{
	switch (request) {
	case CLOCK_REQ_AUTH:
		return "401 Unauthorized";
	case CLOCK_REQ_TIME:
		return verdict == CLOCK_REFUSE ? "403 Forbidden" :
		       verdict == CLOCK_FAILED ? "500 Internal Server Error" : "200 OK";
	default:
		return "400 Bad Request";
	}
}

static void answer(int fd, const char *status)
{
	char text[128];
	int len = snprintf(text, sizeof text, "HTTP/1.1 %s\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", status);
	(void)send(fd, text, (size_t)len, MSG_NOSIGNAL | MSG_DONTWAIT);
}

// Read until the request is whole, the buffer full or its time over; the last two leave it incomplete.
static enum clock_request read_request(int fd, const char *token, int64_t *utc_s)
{
	char buf[REQUEST_MAX];
	size_t len = 0;
	int64_t end = tm_mono_ns() + REQUEST_MS * 1000000LL;
	enum clock_request request = CLOCK_REQ_INCOMPLETE;
	while (request == CLOCK_REQ_INCOMPLETE && len < sizeof buf) {
		int64_t left_ms = (end - tm_mono_ns()) / 1000000LL;
		struct pollfd p = {.fd = fd, .events = POLLIN};
		if (left_ms <= 0 || poll(&p, 1, (int)left_ms) <= 0) {
			break;
		}
		ssize_t n = recv(fd, buf + len, sizeof buf - len, MSG_DONTWAIT);
		if (n <= 0) {
			break;
		}
		len += (size_t)n;
		request = clock_request_parse(buf, len, token, utc_s);
	}
	return request;
}

// One request of one computer. False: the setter is gone.
static bool serve(int fd, int setter, const char *token)
{
	int64_t utc_s = 0;
	uint8_t verdict = CLOCK_FAILED;
	enum clock_request request = read_request(fd, token, &utc_s);
	if (request == CLOCK_REQ_TIME && (send(setter, &utc_s, sizeof utc_s, MSG_NOSIGNAL) != (ssize_t)sizeof utc_s ||
					  recv(setter, &verdict, sizeof verdict, 0) != (ssize_t)sizeof verdict)) {
		return false;
	}
	answer(fd, answer_to(request, verdict));
	return true;
}

// The pause after a request. Whoever asked meanwhile is sent away to ask again: the time in a request that had to wait
// is old, and would set the board wrong by as much.
static void rest(const struct tm_listen *l)
{
	sleep(PAUSE_S);
	for (unsigned k = 0; k < l->n; ++k) {
		int fd;
		while (l->fd[k] >= 0 && (fd = accept4(l->fd[k], NULL, NULL, SOCK_CLOEXEC)) >= 0) {
			answer(fd, "429 Too Many Requests");
			close(fd);
		}
	}
}

// The first listener with a computer waiting, or -1; sleeps until there is one or it is time to look at usb0 again.
static int next_listener(const struct tm_listen *l, int setter, bool *setter_gone)
{
	struct pollfd p[TM_LISTEN_MAX + 1] = {{.fd = setter, .events = POLLIN}};
	for (unsigned k = 0; k < l->n; ++k) {
		p[k + 1] = (struct pollfd){.fd = l->fd[k], .events = POLLIN};
	}
	if (poll(p, l->n + 1, l->n > 0 ? LOOK_MS : LOOK_ABSENT_MS) <= 0) {
		return -1;
	}
	*setter_gone = p[0].revents != 0;       // it never speaks first: this is its end
	for (unsigned k = 0; k < l->n; ++k) {
		if (p[k + 1].revents != 0) {
			return l->fd[k];
		}
	}
	return -1;
}

static int run_reader(const struct tm_listen_config *cfg, int setter, const char *token)
{
	struct tm_listen listen;
	tm_listen_init(&listen);
	bool setter_gone = false;
	while (!setter_gone) {
		char note[160];
		if (tm_listen_refresh(&listen, cfg, note, sizeof note) && note[0] != '\0') {
			syslog(LOG_INFO, "%s", note);
		}
		int listener = next_listener(&listen, setter, &setter_gone);
		int fd = listener >= 0 ? accept4(listener, NULL, NULL, SOCK_CLOEXEC) : -1;
		if (fd >= 0) {
			setter_gone |= !serve(fd, setter, token);
			close(fd);
			rest(&listen);
		}
	}
	return 1;
}

// ---- the start -----------------------------------------------------------------------

static int refuse(const char *format, ...)
{
	va_list ap;
	va_start(ap, format);
	fputs(NAME ": ", stderr);
	vfprintf(stderr, format, ap);
	fputs(", not started\n", stderr);
	va_end(ap);
	return 1;
}

// The token the telemetry exporter asks for too: one word of printable characters. No file at all means that none is
// wanted. A file that is there and cannot be used is an error: a token meant to be asked for is never dropped.
static bool read_token(const char *path, char token[TOKEN_MAX], bool *wanted)
{
	struct stat st;
	*wanted = lstat(path, &st) == 0 || errno != ENOENT;
	if (!*wanted) {
		return true;
	}
	int fd = open(path, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
	if (fd < 0) {
		return false;
	}
	ssize_t n = fstat(fd, &st) == 0 && S_ISREG(st.st_mode) ? read(fd, token, TOKEN_MAX) : -1;
	close(fd);
	if (n <= 0 || n == (ssize_t)TOKEN_MAX) {
		return false;
	}
	n -= token[n - 1] == '\n';
	token[n] = '\0';
	for (ssize_t i = 0; i < n; ++i) {
		if (token[i] <= ' ' || token[i] > '~') {
			return false;
		}
	}
	return n > 0;
}

static bool read_port(const char *text, uint16_t *port)
{
	char *end;
	unsigned long v = strtoul(text, &end, 10);
	*port = (uint16_t)v;
	return text[0] >= '0' && text[0] <= '9' && *end == '\0' && v > 0 && v <= 65535;
}

int main(int argc, char **argv)
{
	static char token[TOKEN_MAX];
	struct tm_listen_config cfg = {.device = "usb0", .port = 9102, .link_local = true};
	const char *user = "clock", *token_file = NULL;
	bool wanted = false;
	int opt;
	while ((opt = getopt(argc, argv, "i:p:t:u:")) != -1) {
		switch (opt) {
		case 'i': cfg.device = optarg; break;
		case 'p':
			if (!read_port(optarg, &cfg.port)) return refuse("'%s' is not a port", optarg);
			break;
		case 't': token_file = optarg; break;
		case 'u': user = optarg; break;
		default:
			fputs("usage: board-clockd [-i DEVICE] [-p PORT] [-t TOKEN_FILE] [-u USER]\n", stderr);
			return 2;
		}
	}
	if (token_file != NULL && !read_token(token_file, token, &wanted)) {
		return refuse("no usable token in %s", token_file);
	}
	openlog(NAME, LOG_NDELAY, LOG_DAEMON);

	int pair[2];
	if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair) != 0) {
		return refuse("no socket pair: %s", strerror(errno));
	}
	pid_t reader = fork();
	if (reader < 0) {
		return refuse("no second process: %s", strerror(errno));
	}
	bool is_setter = reader > 0;
	close(pair[is_setter ? 1 : 0]);
	if (!clock_drop(user, is_setter)) {
		return refuse("the %s cannot become user %s", is_setter ? "setter" : "reader", user);
	}
	if (is_setter) {
		return run_setter(pair[0]);
	}
	// The reader ends with the setter at once, and leaves the port to the next start. Only now: a change of the user
	// takes this back
	(void)prctl(PR_SET_PDEATHSIG, SIGKILL);
	return run_reader(&cfg, pair[1], wanted ? token : NULL);
}
