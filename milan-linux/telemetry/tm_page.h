// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_page.h - the metrics page: the body one build makes, and the short tail
// written with each answer.
//
// The body is the same for every answer until the next build. The tail holds
// what differs per answer: the answer and refusal counts, and the body's age,
// so a client served a cached body knows how old it is. The tail's last line
// is always milan_exporter_snapshot_age_seconds: a page that does not end
// with it is not whole.

#ifndef MILAN_TM_PAGE_H
#define MILAN_TM_PAGE_H

#include <stddef.h>
#include <stdint.h>

#include "tm_body.h"
#include "tm_collect.h"

#define TM_PAGE_MAX_BYTES (256u * 1024u)        // body and tail; the expected page is about 60 kB
#define TM_PAGE_MAX_LINES 2000u                 // body and tail together
#define TM_TAIL_MAX_BYTES 2048u                 // bytes the tail may take of the 256 KiB
#define TM_TAIL_LINES 24u                       // lines the tail may take of the 2000
// The body's own caps: what the tail may take is kept free, so no answer
// can pass either cap whatever its tail holds.
#define TM_BODY_MAX_BYTES (TM_PAGE_MAX_BYTES - TM_TAIL_MAX_BYTES)
#define TM_BODY_MAX_LINES (TM_PAGE_MAX_LINES - TM_TAIL_LINES)

// Why a request got no page (milan_exporter_rejected_total{reason}).
enum tm_reject {
	TM_REJ_BAD,                     // 400: not an HTTP/1.x request
	TM_REJ_NOT_FOUND,               // 404: a path other than /metrics
	TM_REJ_METHOD,                  // 405: a method other than GET
	TM_REJ_AUTH,                    // 401: the token file is set and the bearer token is wrong
	TM_REJ_LIMITED,                 // 429: inside the limiter's wait
	TM_REJ_FULL,                    // 503: the connection table was full
	TM_REJ_BUILD,                   // 503: the build failed
	TM_REJ_TIMEOUT,                 // closed: no whole request within 2 s
	TM_REJ_TOO_LONG,                // 400, then closed: a request over 1 kB
	TM_REJ_RESET,                   // reset: the answer was not taken in its time
	TM_REJ_GONE,                    // closed: the client left before its answer was all taken
	TM_REJECTS
};
extern const char *const tm_reject_names[TM_REJECTS];

// Build the body: a snapshot, then every collector. False when the body hit
// a cap; it is then not served.
bool tm_page_build(struct tm_body *b, struct tm_state *st, const struct tm_config *cfg);

// What the tail reports: the server's counts, as they stand at this answer.
struct tm_tail {
	uint64_t answers;               // this one included
	uint64_t rejected[TM_REJECTS];
	uint64_t accept_pauses;         // the listener paused: no memory or no file for a connection
	uint64_t cpu_pauses;            // the loop stopped, over its CPU budget (tm_server.h)
	int64_t cpu_paused_ns;          // for this long in all
	int64_t age_ns;                 // the body's age
};

// The tail of one answer, into out: its length, 0 if it did not fit.
size_t tm_page_tail(char *out, size_t cap, const struct tm_tail *t);

#endif // MILAN_TM_PAGE_H
