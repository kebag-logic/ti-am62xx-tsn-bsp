// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// clock_request.h - the one request the service answers:
//
//	PUT /clock/1766829420 HTTP/1.1          UTC in whole seconds, ten digits, no body
//	Authorization: Bearer <token>           only when the board has a token file
//
// PUT and not GET: a web page open on the computer cannot send it unasked. A browser asks the board first, and the
// board refuses that question like any other request.

#ifndef MILAN_CLOCK_REQUEST_H
#define MILAN_CLOCK_REQUEST_H

#include <stddef.h>
#include <stdint.h>

enum clock_request {
	CLOCK_REQ_INCOMPLETE,           // its header block has not ended
	CLOCK_REQ_BAD,                  // anything but the request above
	CLOCK_REQ_AUTH,                 // no token, or a wrong one
	CLOCK_REQ_TIME                  // *utc_s is the time it carries
};

// token: the one required, or NULL for none.
enum clock_request clock_request_parse(const char *buf, size_t len, const char *token, int64_t *utc_s);

#endif // MILAN_CLOCK_REQUEST_H
