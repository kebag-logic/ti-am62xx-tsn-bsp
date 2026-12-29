// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// milan_telemetryd.c - the board's read-only telemetry exporter.
//
// It serves the board's state as a Prometheus page, GET /metrics, on usb0
// only, to the USB host's Prometheus (README.md beside this file). It runs
// only with DIAG or the audio tracing on (S98telemetry), as user telemetry on
// CPU 0 at SCHED_OTHER, and reads the Milan daemons' shared memory, /proc and /sys
// without ever waiting for, signalling or changing them.

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <unistd.h>

#include "tm_limit.h"
#include "tm_log.h"
#include "tm_page.h"
#include "tm_read.h"
#include "tm_server.h"

#ifndef TM_VERSION
#define TM_VERSION "unknown"
#endif

#define TOKEN_MAX 256u                  // the file: 255 bytes at most, its newline included

// The options of the host test build alone: the board's binary always reads
// the real /proc, /sys and shared memory, listens on usb0 and refuses root.
#ifdef TM_HOST_TEST
#define TEST_OPTIONS "i:r:s:F:G:M:D:C:"
#else
#define TEST_OPTIONS ""
#endif

static volatile sig_atomic_t stop;

static void on_signal(int sig)
{
	(void)sig;
	stop = 1;
}

static void usage(FILE *to)
{
	fputs("usage: milan-telemetryd [-p PORT] [-a ADDR]... [-L] [-g NAME] [-I] [-t FILE] [-n RESTARTS] [-b] [-P]\n"
	      "  -p PORT    the port (9101)\n"
	      "  -a ADDR    also listen on ADDR, which usb0 must hold (TDM8_USB0_IP); twice at most\n"
	      "  -L         not on usb0's IPv6 link-local address\n"
	      "  -g NAME    flexptpd's status block (flexptpd.eth0)\n"
	      "  -I         full identities instead of tokens (AVB_TELEMETRY_IDENTITY=1)\n"
	      "  -t FILE    require the bearer token FILE holds\n"
	      "  -n N       the restarts so far, from the supervisor\n"
	      "  -b         write an empty line to stdout every 5 s while the loop turns, for the supervisor\n"
	      "  -P         print one page to stdout and exit\n"
#ifdef TM_HOST_TEST
	      "host test build only:\n"
	      "  -i DEV     listen on DEV instead of usb0\n"
	      "  -r ROOT    read /proc, /sys, /run and /etc under ROOT; run as root too\n"
	      "  -s PREFIX  shared-memory names start with PREFIX (/)\n"
	      "  -F FACTOR  wait FACTOR x a build's CPU time before the next build (50)\n"
	      "  -G MS      gPTP is stale after MS without movement (15000)\n"
	      "  -M LINES   the body's line cap (1976): lower, to make a build fail\n"
	      "  -D MS      each build takes MS longer\n"
	      "  -C MS      each 404 counts MS more CPU against the budget\n"
#endif
	      , to);
}

// A whole decimal number in [min, max]: no sign, no trailing text.
static bool parse_number(const char *text, unsigned long min, unsigned long max, unsigned long *out)
{
	char *end;
	errno = 0;
	unsigned long v = strtoul(text, &end, 10);
	if (text[0] < '0' || text[0] > '9' || *end != '\0' || errno != 0 || v < min || v > max) {
		return false;
	}
	*out = v;
	return true;
}

// token68 (RFC 7235): letters, digits and -._~+/, then '=' padding only.
static bool is_token68(const char *s, size_t len)
{
	size_t body = strspn(s, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~+/");
	size_t end = body;
	while (end < len && s[end] == '=') {
		++end;
	}
	return body > 0 && end == len;          // a NUL inside stops both scans short
}

// The token file: one token68 word, and at most one newline after it. It is
// read to its end; anything else, an empty or overlong file included, stops
// the daemon: a token meant to be required is never cut or silently dropped.
static bool read_token(const char *path, char *out, size_t cap)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return false;
	}
	size_t len = 0;
	ssize_t n;
	while (len < cap && (n = read(fd, out + len, cap - len)) > 0) {
		len += (size_t)n;
	}
	bool failed = len < cap && n < 0;
	close(fd);
	if (failed || len == cap) {
		return false;                   // a read error, or no room left for the end: too long
	}
	if (len > 0 && out[len - 1] == '\n') {
		--len;
	}
	out[len] = '\0';
	return is_token68(out, len);
}

// The body as an answer would carry it, under the same caps, without a tail.
static int print_page(const struct tm_server_config *cfg)
{
	static char buf[TM_BODY_MAX_BYTES];
	static struct tm_state state;
	struct tm_body b;
	tm_body_init(&b, buf, sizeof buf, cfg->body_lines);
	if (!tm_page_build(&b, &state, &cfg->page)) {
		fputs("milan-telemetryd: the page hit its size or line cap\n", stderr);
		return 1;
	}
	return fwrite(buf, 1, b.len, stdout) == b.len ? 0 : 1;
}

// SIGTERM and SIGINT set stop. They are blocked but while the server
// sleeps (tm_server.h): wake_mask is the mask it sleeps with.
static void catch_signals(sigset_t *wake_mask)
{
	struct sigaction sa = {.sa_handler = on_signal};
	sigemptyset(&sa.sa_mask);
	sigaction(SIGTERM, &sa, NULL);
	sigaction(SIGINT, &sa, NULL);
	signal(SIGPIPE, SIG_IGN);
	signal(SIGHUP, SIG_IGN);
	sigset_t stops;
	sigemptyset(&stops);
	sigaddset(&stops, SIGTERM);
	sigaddset(&stops, SIGINT);
	sigprocmask(SIG_BLOCK, &stops, wake_mask);
	sigdelset(wake_mask, SIGTERM);
	sigdelset(wake_mask, SIGINT);
}

#ifdef TM_HOST_TEST
static bool parse_ms(const char *text, int64_t *out_ns)
{
	unsigned long v;
	if (!parse_number(text, 0, 3600000, &v)) {
		return false;
	}
	*out_ns = (int64_t)v * 1000000LL;
	return true;
}
#endif

int main(int argc, char **argv)
{
	static char token[TOKEN_MAX];
	struct tm_server_config cfg = {
		.listen = {.device = "usb0", .port = 9101, .link_local = true},
		.page = {.gptp_name = "flexptpd.eth0", .version = TM_VERSION, .gptp_stale_ns = TM_GPTP_STALE_NS},
		.cost_factor = TM_COST_FACTOR,
		.body_lines = TM_BODY_MAX_LINES,
	};
	const char *root = NULL, *token_file = NULL;
	bool once = false;
	unsigned long v;
	int opt;
	while ((opt = getopt(argc, argv, "p:a:Lg:It:n:bPh" TEST_OPTIONS)) != -1) {
		switch (opt) {
		case 'p':
			if (!parse_number(optarg, 1, 65535, &v)) {
				usage(stderr);
				return 2;
			}
			cfg.listen.port = (uint16_t)v;
			break;
		case 'a':
			if (cfg.listen.n_extra == TM_LISTEN_MAX - 1) {
				usage(stderr);
				return 2;
			}
			cfg.listen.extra[cfg.listen.n_extra++] = optarg;
			break;
		case 'L': cfg.listen.link_local = false; break;
		case 'g': cfg.page.gptp_name = optarg; break;
		case 'I': cfg.page.identity = true; break;
		case 't': token_file = optarg; break;
		case 'n':
			if (!parse_number(optarg, 0, UINT32_MAX, &v)) {
				usage(stderr);
				return 2;
			}
			cfg.page.restarts = (uint32_t)v;
			break;
		case 'b': cfg.beats = true; break;
		case 'P': once = true; break;
#ifdef TM_HOST_TEST
		case 'i': cfg.listen.device = optarg; break;
		case 'r': root = optarg; break;
		case 's': tm_read_set_shm_prefix(optarg); break;
		case 'F':
			if (!parse_number(optarg, 1, 1000000, &v)) {
				usage(stderr);
				return 2;
			}
			cfg.cost_factor = (unsigned)v;
			break;
		case 'G':
			if (!parse_ms(optarg, &cfg.page.gptp_stale_ns)) {
				usage(stderr);
				return 2;
			}
			break;
		case 'M':
			if (!parse_number(optarg, 1, TM_BODY_MAX_LINES, &v)) {
				usage(stderr);
				return 2;
			}
			cfg.body_lines = (unsigned)v;
			break;
		case 'D':
			if (!parse_ms(optarg, &cfg.build_delay_ns)) {
				usage(stderr);
				return 2;
			}
			break;
		case 'C':
			if (!parse_ms(optarg, &cfg.cpu_charge_ns)) {
				usage(stderr);
				return 2;
			}
			break;
#endif
		case 'h': usage(stdout); return 0;
		default: usage(stderr); return 2;
		}
	}
	if (optind != argc) {
		usage(stderr);
		return 2;
	}
	if (root != NULL) {
		tm_read_set_root(root);
	}
	if (once) {
		return print_page(&cfg);
	}
	tm_log_open("milan-telemetryd", root != NULL);
	// S98telemetry starts it as user telemetry; as root it would serve the
	// board with every privilege, so it does not start. Only the host test
	// build, given a test root, runs as root (in a user namespace).
	if (geteuid() == 0 && root == NULL) {
		fputs("milan-telemetryd: refusing to run as root\n", stderr);
		return 1;
	}
	if (token_file != NULL) {
		if (!read_token(token_file, token, sizeof token)) {
			fprintf(stderr, "milan-telemetryd: %s: not one token\n", token_file);
			return 1;
		}
		cfg.token = token;
	}
	(void)prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
	sigset_t wake_mask;
	catch_signals(&wake_mask);
	return tm_server_run(&cfg, &wake_mask, &stop);
}
