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
// It sleeps in poll() until a request comes. With no client it wakes every
// 5 s, to follow usb0 (tm_listen.h). Only one answer is in flight at a time,
// so the pacing bounds all clients together; refusals (429, 503, 4xx) are a
// few bytes and are sent at once, outside that slot.

#ifndef MILAN_TM_SERVER_H
#define MILAN_TM_SERVER_H

#include <signal.h>

#include "tm_collect.h"
#include "tm_listen.h"

#define TM_CONN_SLOTS 8u                // connections that may wait at once
#define TM_REQUEST_NS 2000000000LL      // a request has 2 s to arrive whole
#define TM_PACE_BYTES_PER_S 250000u     // 2 Mbit/s: 4 % of usb0's 50 Mbit/s cap
#define TM_ANSWER_GRACE_NS 1000000000LL // beyond its paced time, an answer has 1 s to be taken
#define TM_REFRESH_NS 5000000000LL      // how often usb0 is looked at again

struct tm_server_config {
	struct tm_listen_config listen;
	struct tm_config page;
	const char *token;              // the bearer token, or NULL
	unsigned cost_factor;           // TM_COST_FACTOR (tm_limit.h)
};

// Serve until *stop is set (SIGTERM). Returns the process exit status.
int tm_server_run(const struct tm_server_config *cfg, volatile sig_atomic_t *stop);

#endif // MILAN_TM_SERVER_H
