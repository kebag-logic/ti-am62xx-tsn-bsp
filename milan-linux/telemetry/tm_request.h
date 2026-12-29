// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_request.h - what a request asks for. The exporter serves one thing,
// GET /metrics; everything else is refused by its status. A pure function of
// the bytes received, so the host test feeds it any request.

#ifndef MILAN_TM_REQUEST_H
#define MILAN_TM_REQUEST_H

#include <stddef.h>

#define TM_REQUEST_MAX 1024u            // a request must arrive whole within 1 kB

enum tm_request {
	TM_REQ_INCOMPLETE,              // the header block has not ended yet
	TM_REQ_METRICS,                 // GET /metrics, authorised
	TM_REQ_BAD,                     // 400: not an HTTP/1.x request line
	TM_REQ_AUTH,                    // 401: a token is set and the request does not carry it
	TM_REQ_METHOD,                  // 405: not GET
	TM_REQ_NOT_FOUND,               // 404: not /metrics
};

// token: the bearer token of /data/etc/avb/telemetry.token, or NULL when
// none is set. The token is checked before anything else is told.
enum tm_request tm_request_parse(const char *buf, size_t len, const char *token);

#endif // MILAN_TM_REQUEST_H
