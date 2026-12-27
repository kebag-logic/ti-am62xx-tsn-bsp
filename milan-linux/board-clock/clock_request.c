// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// clock_request.c - see clock_request.h.

#include "clock_request.h"

#include <string.h>

#include "tm_request.h"

#define PATH "PUT /clock/"
#define DIGITS 10u                      // the years 2001 to 2286

enum clock_request clock_request_parse(const char *buf, size_t len, const char *token, int64_t *utc_s)
{
	// The exporter's own check of the header block and the token. It serves GET alone, so a whole, well-formed
	// request with the right token and another method is TM_REQ_METHOD to it
	switch (tm_request_parse(buf, len, token)) {
	case TM_REQ_INCOMPLETE:
		return CLOCK_REQ_INCOMPLETE;
	case TM_REQ_AUTH:
		return CLOCK_REQ_AUTH;
	case TM_REQ_METHOD:
		break;
	default:
		return CLOCK_REQ_BAD;
	}
	const size_t path = sizeof PATH - 1u;
	if (len <= path + DIGITS || memcmp(buf, PATH, path) != 0 || buf[path + DIGITS] != ' ') {
		return CLOCK_REQ_BAD;
	}
	int64_t v = 0;
	for (size_t i = path; i < path + DIGITS; ++i) {
		if (buf[i] < '0' || buf[i] > '9') {
			return CLOCK_REQ_BAD;
		}
		v = v * 10 + (buf[i] - '0');
	}
	*utc_s = v;
	return CLOCK_REQ_TIME;
}
