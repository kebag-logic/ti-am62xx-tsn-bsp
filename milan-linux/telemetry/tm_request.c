// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_request.c - see tm_request.h.

#define _GNU_SOURCE
#include "tm_request.h"

#include <stdbool.h>
#include <string.h>
#include <strings.h>

// Where the header block ends: after "\r\n\r\n", or "\n\n" from a lax client.
static bool header_end(const char *buf, size_t len)
{
	return memmem(buf, len, "\r\n\r\n", 4) != NULL || memmem(buf, len, "\n\n", 2) != NULL;
}

// A token compared in constant time, so its length and bytes cannot be
// guessed from how fast a wrong one is refused.
static bool same_token(const char *given, size_t given_len, const char *token)
{
	size_t len = strlen(token);
	unsigned diff = given_len != len;
	for (size_t i = 0; i < len; ++i) {
		diff |= (unsigned char)token[i] ^ (unsigned char)(i < given_len ? given[i] : 0);
	}
	return diff == 0;
}

// The "Authorization: Bearer <token>" header, its name and scheme in any case.
static bool authorised(const char *buf, size_t len, const char *token)
{
	static const char name[] = "authorization:";
	const char *end = buf + len;
	for (const char *line = buf; line < end;) {
		const char *eol = memchr(line, '\n', (size_t)(end - line));
		size_t n = (size_t)((eol != NULL ? eol : end) - line);
		if (n > sizeof name - 1 && strncasecmp(line, name, sizeof name - 1) == 0) {
			const char *v = line + sizeof name - 1;
			const char *v_end = line + n;
			while (v < v_end && (*v == ' ' || *v == '\t')) {
				++v;
			}
			while (v_end > v && (v_end[-1] == '\r' || v_end[-1] == ' ' || v_end[-1] == '\t')) {
				--v_end;
			}
			if ((size_t)(v_end - v) > 7 && strncasecmp(v, "Bearer ", 7) == 0) {
				return same_token(v + 7, (size_t)(v_end - v - 7), token);
			}
			return false;
		}
		if (eol == NULL) {
			break;
		}
		line = eol + 1;
	}
	return false;
}

// "GET /metrics HTTP/1.1": the three words of the request line.
struct request_line {
	const char *method, *target, *version;
	size_t method_len, target_len, version_len;
};

static bool split_request_line(const char *buf, size_t len, struct request_line *r)
{
	const char *eol = memchr(buf, '\n', len);
	size_t n = (size_t)(eol - buf);
	if (n > 0 && buf[n - 1] == '\r') {
		--n;
	}
	const char *sp1 = memchr(buf, ' ', n);
	const char *sp2 = sp1 != NULL ? memchr(sp1 + 1, ' ', n - (size_t)(sp1 + 1 - buf)) : NULL;
	if (sp1 == NULL || sp2 == NULL || sp1 == buf || sp2 == sp1 + 1) {
		return false;
	}
	r->method = buf;
	r->method_len = (size_t)(sp1 - buf);
	r->target = sp1 + 1;
	r->target_len = (size_t)(sp2 - sp1 - 1);
	r->version = sp2 + 1;
	r->version_len = n - (size_t)(sp2 + 1 - buf);
	return r->version_len == 8 && memcmp(r->version, "HTTP/1.", 7) == 0;
}

static bool is(const char *s, size_t len, const char *word)
{
	return len == strlen(word) && memcmp(s, word, len) == 0;
}

enum tm_request tm_request_parse(const char *buf, size_t len, const char *token)
{
	if (!header_end(buf, len)) {
		return TM_REQ_INCOMPLETE;
	}
	struct request_line r;
	if (!split_request_line(buf, len, &r)) {
		return TM_REQ_BAD;
	}
	if (token != NULL && !authorised(buf, len, token)) {
		return TM_REQ_AUTH;
	}
	if (!is(r.method, r.method_len, "GET")) {
		return TM_REQ_METHOD;
	}
	return is(r.target, r.target_len, "/metrics") ? TM_REQ_METRICS : TM_REQ_NOT_FOUND;
}
