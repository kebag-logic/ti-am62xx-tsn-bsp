// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_request.c - see tm_request.h.

#define _GNU_SOURCE
#include "tm_request.h"

#include <stdbool.h>
#include <string.h>
#include <strings.h>

// The length of the first request's header block, its blank line included:
// up to "\r\n\r\n", or "\n\n" from a lax client. 0 while it has not ended.
// Bytes past it belong to no decision: a client cannot change the answer to
// its first request by what it sends after it, or by how TCP cuts it.
static size_t header_block(const char *buf, size_t len)
{
	for (size_t i = 0; i + 1 < len; ++i) {
		if (buf[i] != '\n') {
			continue;
		}
		if (buf[i + 1] == '\n') {
			return i + 2;
		}
		if (buf[i + 1] == '\r' && i + 2 < len && buf[i + 2] == '\n') {
			return i + 3;
		}
	}
	return 0;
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

// The "Authorization: Bearer <token>" header, its name and scheme in any
// case, among the header lines: after the request line, within the block.
static bool authorised(const char *headers, size_t len, const char *token)
{
	static const char name[] = "authorization:";
	const char *end = headers + len;
	for (const char *line = headers; line < end;) {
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

// The request line is the block's first line, which header_block() found
// ends with a newline.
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
	return true;
}

static bool is(const char *s, size_t len, const char *word)
{
	return len == strlen(word) && memcmp(s, word, len) == 0;
}

enum tm_request tm_request_parse(const char *buf, size_t len, const char *token)
{
	size_t block = header_block(buf, len);
	if (block == 0) {
		return TM_REQ_INCOMPLETE;
	}
	struct request_line r;
	if (!split_request_line(buf, block, &r) ||
	    !(is(r.version, r.version_len, "HTTP/1.1") || is(r.version, r.version_len, "HTTP/1.0"))) {
		return TM_REQ_BAD;
	}
	const char *headers = (const char *)memchr(buf, '\n', block) + 1;
	if (token != NULL && !authorised(headers, block - (size_t)(headers - buf), token)) {
		return TM_REQ_AUTH;
	}
	if (!is(r.method, r.method_len, "GET")) {
		return TM_REQ_METHOD;
	}
	return is(r.target, r.target_len, "/metrics") ? TM_REQ_METRICS : TM_REQ_NOT_FOUND;
}
