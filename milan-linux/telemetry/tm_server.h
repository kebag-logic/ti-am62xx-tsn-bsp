// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_server.h - the exporter's one thread: listeners, the connection table,
// the answers (design 3.1, 3.5).
//
//   usb0 listener --accept--> table of 8 --request whole--> waiting, in order
//                              |  2 s, 1 kB                   |
//                              |  no free slot: 503           v
//                              |                  the one answer in flight:
//                              v                  page (cached or built), paced
//                           closed                at 2 Mbit/s, taken within its
//                                                 paced time + 1 s or reset
//
// It sleeps in ppoll() until a request comes. With no client it wakes every
// 5 s, to follow usb0 (tm_listen.h). Only one answer is in flight at a time.
//
// With beats on, a turn outside a CPU pause, 5 s or more after the last beat,
// writes an empty line to stdout. It says that the loop turns, not that a
// socket is open. The supervisor reads them: a loop held inside a turn, or in
// a CPU pause, answers nobody and falls silent. A pause outlasts
// the supervisor's limit only after a turn that cost over 0.6 s of CPU, far
// more than a build: the kernel's work on a full group, not the exporter's.
//
// What leaves the board is paced, all clients together: answers at
// 225000 B/s, refusals (429, 503, 4xx) at 25000 B/s of their own, 2 Mbit/s
// in all, each with a 40 ms burst. A refusal waits in its connection's slot
// until it is out; four spare slots hold the refusals of a full table.
//
// The process's whole CPU time is budgeted too: 2 % of CPU 0, the design's
// ceiling, builds included (they have their own limiter, tm_limit.h). Over
// it, the loop takes no connection and reads, builds and sends nothing. It
// still closes silent clients on time and finishes draining answers; the
// deadlines it would owe a client for its own pause move by the pause.

#ifndef MILAN_TM_SERVER_H
#define MILAN_TM_SERVER_H

#include <signal.h>

#include "tm_collect.h"
#include "tm_listen.h"

#define TM_CONN_SLOTS 8u                // connections that may wait at once
#define TM_SPARE_SLOTS 4u               // more, for the refusals of a full table alone
#define TM_CONN_TABLE (TM_CONN_SLOTS + TM_SPARE_SLOTS)
#define TM_ACCEPTS_PER_TURN 4u          // then the table is served before more are taken
#define TM_REQUEST_NS 2000000000LL      // a request has 2 s to arrive whole
#define TM_REFUSAL_NS 1000000000LL      // a refusal has 1 s to be taken, or the connection is reset
#define TM_ANSWER_GRACE_NS 1000000000LL // beyond its paced time, an answer has 1 s to be taken
#define TM_REFRESH_NS 5000000000LL      // how often usb0 is looked at again
#define TM_BEAT_NS 5000000000LL         // a beat for the supervisor, whose silence limit is 6 of them

#define TM_PACE_BYTES_PER_S 250000u     // 2 Mbit/s in all: 4 % of usb0's 50 Mbit/s cap
#define TM_PACE_REFUSAL_BYTES_PER_S 25000u      // of which refusals: about 250 a second
#define TM_PACE_ANSWER_BYTES_PER_S (TM_PACE_BYTES_PER_S - TM_PACE_REFUSAL_BYTES_PER_S)
#define TM_PACE_BURST_NS 40000000LL     // 40 ms of either sent at once: 9000 B of answer, 1000 B of refusals
#define TM_PACE_CHUNK 4096u             // an answer goes in pieces of this much at least

#define TM_CPU_NS_PER_S 20000000u       // the process's CPU: 2 % of one CPU (design 3.1, 5.1)
#define TM_CPU_BURST_NS 2500000000LL    // 2.5 s ahead at 2 %: 50 ms of CPU at once, more than a build

struct tm_server_config {
	struct tm_listen_config listen;
	struct tm_config page;
	const char *token;              // the bearer token, or NULL
	bool beats;                     // write the supervisor's beats to stdout
	unsigned cost_factor;           // TM_COST_FACTOR (tm_limit.h)
	unsigned body_lines;            // TM_BODY_MAX_LINES; the host test lowers it to make a build fail
	int64_t build_delay_ns;         // host test build only: each build takes this long more
	int64_t cpu_charge_ns;          // host test build only: each 404 counts this much CPU more
};

// Serve until *stop is set (SIGTERM). SIGTERM and SIGINT are blocked by the
// caller, and let in by wake_mask only while the loop sleeps, so a stop is
// never missed between the test of *stop and the sleep. Returns the
// process exit status.
int tm_server_run(const struct tm_server_config *cfg, const sigset_t *wake_mask, volatile sig_atomic_t *stop);

#endif // MILAN_TM_SERVER_H
