// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// milan_telemetryd.c - the board's read-only telemetry exporter.
//
// It serves the board's state as a Prometheus page, GET /metrics, on usb0
// only, to the USB host's Prometheus (README.md beside this file). It runs
// only with DIAG on (S98telemetry), as user telemetry on CPU 0 at
// SCHED_OTHER, and reads the Milan daemons' shared memory, /proc and /sys
// without ever waiting for, signalling or changing them.

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <signal.h>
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

#define TOKEN_MAX 256u

static volatile sig_atomic_t stop;

static void on_signal(int sig)
{
	(void)sig;
	stop = 1;
}

static void usage(FILE *to)
{
	fputs("usage: milan-telemetryd [-i DEV] [-p PORT] [-a ADDR]... [-L] [-g NAME] [-I] [-t FILE]\n"
	      "                        [-n RESTARTS] [-P] [-r ROOT] [-s PREFIX] [-F FACTOR]\n"
	      "  -i DEV     listen on this device only (usb0)\n"
	      "  -p PORT    the port (9101)\n"
	      "  -a ADDR    also listen on ADDR, which DEV must hold (TDM8_USB0_IP); twice at most\n"
	      "  -L         not on DEV's IPv6 link-local address\n"
	      "  -g NAME    flexptpd's status block (flexptpd.eth0)\n"
	      "  -I         full identities instead of tokens (AVB_TELEMETRY_IDENTITY=1)\n"
	      "  -t FILE    require the bearer token FILE holds\n"
	      "  -n N       the restarts so far, from the supervisor\n"
	      "  -P         print one page to stdout and exit\n"
	      "host tests only:\n"
	      "  -r ROOT    read /proc, /sys, /run and /etc under ROOT\n"
	      "  -s PREFIX  shared-memory names start with PREFIX (/)\n"
	      "  -F FACTOR  wait FACTOR x a build's CPU time before the next build (50)\n",
	      to);
}

// The token file: one token68 word (RFC 7235), its newline allowed. Anything
// else, an empty file included, stops the daemon: a token that was meant to
// be required is never silently dropped.
static bool read_token(const char *path, char *out, size_t cap)
{
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return false;
	}
	ssize_t n = read(fd, out, cap - 1);
	close(fd);
	if (n <= 0) {
		return false;
	}
	out[n] = '\0';
	out[strcspn(out, "\r\n")] = '\0';
	size_t len = strlen(out);
	return len > 0 && strspn(out, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~+/=") == len;
}

static int print_page(const struct tm_config *cfg)
{
	static char buf[TM_PAGE_MAX_BYTES];
	static struct tm_state state;
	struct tm_body b;
	tm_body_init(&b, buf, sizeof buf, TM_PAGE_MAX_LINES);
	if (!tm_page_build(&b, &state, cfg)) {
		fputs("milan-telemetryd: the page hit its size or line cap\n", stderr);
		return 1;
	}
	return fwrite(buf, 1, b.len, stdout) == b.len ? 0 : 1;
}

static void catch_signals(void)
{
	struct sigaction sa = {.sa_handler = on_signal};
	sigemptyset(&sa.sa_mask);
	sigaction(SIGTERM, &sa, NULL);
	sigaction(SIGINT, &sa, NULL);
	signal(SIGPIPE, SIG_IGN);
	signal(SIGHUP, SIG_IGN);
}

int main(int argc, char **argv)
{
	static char token[TOKEN_MAX];
	struct tm_server_config cfg = {
		.listen = {.device = "usb0", .port = 9101, .link_local = true},
		.page = {.gptp_name = "flexptpd.eth0", .version = TM_VERSION},
		.cost_factor = TM_COST_FACTOR,
	};
	const char *root = NULL, *token_file = NULL;
	bool once = false;
	int opt;
	while ((opt = getopt(argc, argv, "i:p:a:Lg:It:n:Pr:s:F:h")) != -1) {
		switch (opt) {
		case 'i': cfg.listen.device = optarg; break;
		case 'p': cfg.listen.port = (uint16_t)strtoul(optarg, NULL, 10); break;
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
		case 'n': cfg.page.restarts = (uint32_t)strtoul(optarg, NULL, 10); break;
		case 'P': once = true; break;
		case 'r': root = optarg; break;
		case 's': tm_read_set_shm_prefix(optarg); break;
		case 'F': cfg.cost_factor = (unsigned)strtoul(optarg, NULL, 10); break;
		case 'h': usage(stdout); return 0;
		default: usage(stderr); return 2;
		}
	}
	if (optind != argc || cfg.listen.port == 0) {
		usage(stderr);
		return 2;
	}
	if (root != NULL) {
		tm_read_set_root(root);
	}
	if (once) {
		return print_page(&cfg.page);
	}
	tm_log_open("milan-telemetryd", root != NULL);
	// S98telemetry starts it as user telemetry; as root it would serve the
	// board with every privilege, so it does not start (a test root aside)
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
	catch_signals();
	return tm_server_run(&cfg, &stop);
}
