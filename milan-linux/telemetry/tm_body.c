// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_body.c - see tm_body.h.

#include "tm_body.h"

#include <inttypes.h>
#include <math.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void tm_body_init(struct tm_body *b, char *buf, size_t cap, unsigned max_lines)
{
	memset(b, 0, sizeof *b);
	b->buf = buf;
	b->cap = cap;
	b->max_lines = max_lines;
}

void tm_body_reset(struct tm_body *b)
{
	tm_body_init(b, b->buf, b->cap, b->max_lines);
}

// Append formatted text. Text that does not fit fails the body, and nothing
// after a failure is written, so a failed body is never mistaken for a short one.
static void put_v(struct tm_body *b, const char *fmt, va_list ap)
{
	if (b->failed) {
		return;
	}
	size_t room = b->cap - b->len;
	int n = vsnprintf(b->buf + b->len, room, fmt, ap);
	if (n < 0 || (size_t)n >= room) {
		b->failed = true;
		return;
	}
	b->len += (size_t)n;
}

static void put(struct tm_body *b, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void put(struct tm_body *b, const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	put_v(b, fmt, ap);
	va_end(ap);
}

static void count_line(struct tm_body *b)
{
	if (++b->lines > b->max_lines) {
		b->failed = true;
	}
}

void tm_family(struct tm_body *b, const char *name, const char *type)
{
	if (strlen(name) >= sizeof b->family) {
		b->failed = true;
		return;
	}
	strcpy(b->family, name);
	b->type = type;
	b->typed = false;
}

// Everything of a sample line before its value: the family's "# TYPE" line
// if this is its first sample, then the name and the labels.
static void sample_head(struct tm_body *b, const char *labels, va_list ap)
{
	if (b->family[0] == '\0') {
		b->failed = true;               // a sample outside a family: a bug, never a page
		return;
	}
	if (!b->typed) {
		put(b, "# TYPE %s %s\n", b->family, b->type);
		count_line(b);
		b->typed = true;
	}
	put(b, "%s", b->family);
	if (labels != NULL && labels[0] != '\0') {
		put(b, "{");
		put_v(b, labels, ap);
		put(b, "}");
	}
	count_line(b);
}

void tm_u64(struct tm_body *b, uint64_t value, const char *labels, ...)
{
	va_list ap;
	va_start(ap, labels);
	sample_head(b, labels, ap);
	va_end(ap);
	put(b, " %" PRIu64 "\n", value);
}

void tm_i64(struct tm_body *b, int64_t value, const char *labels, ...)
{
	va_list ap;
	va_start(ap, labels);
	sample_head(b, labels, ap);
	va_end(ap);
	put(b, " %" PRId64 "\n", value);
}

// The fraction's digits without its trailing zeros: 0.5, not 0.500000000.
static void put_fixed(struct tm_body *b, int64_t value, unsigned decimals)
{
	static const uint64_t pow10[] = {1u, 10u, 100u, 1000u, 10000u, 100000u, 1000000u, 10000000u,
					 100000000u, 1000000000u};
	if (decimals >= sizeof pow10 / sizeof pow10[0]) {
		b->failed = true;
		return;
	}
	// the magnitude as unsigned, so INT64_MIN does not overflow
	uint64_t mag = value < 0 ? (uint64_t)0 - (uint64_t)value : (uint64_t)value;
	uint64_t whole = mag / pow10[decimals];
	uint64_t frac = mag % pow10[decimals];
	put(b, " %s%" PRIu64, value < 0 ? "-" : "", whole);
	if (frac != 0u) {
		char digits[21];        // any uint64_t: 20 digits and the end
		snprintf(digits, sizeof digits, "%0*" PRIu64, (int)decimals, frac);
		size_t n = strlen(digits);
		while (n > 0 && digits[n - 1] == '0') {
			digits[--n] = '\0';
		}
		put(b, ".%s", digits);
	}
	put(b, "\n");
}

void tm_fixed(struct tm_body *b, int64_t value, unsigned decimals, const char *labels, ...)
{
	va_list ap;
	va_start(ap, labels);
	sample_head(b, labels, ap);
	va_end(ap);
	put_fixed(b, value, decimals);
}

void tm_f64(struct tm_body *b, double value, const char *labels, ...)
{
	va_list ap;
	va_start(ap, labels);
	sample_head(b, labels, ap);
	va_end(ap);
	if (isnan(value)) {
		put(b, " NaN\n");
		return;
	}
	if (isinf(value)) {
		put(b, " %sInf\n", value < 0 ? "-" : "+");
		return;
	}
	// the shortest digits that read back as the same double: gPTP's rate
	// ratios need all of them, a tuning of 3.5 ppb needs two
	char text[32];
	for (int digits = 15; digits <= 17; ++digits) {
		snprintf(text, sizeof text, "%.*g", digits, value);
		if (strtod(text, NULL) == value) {
			break;
		}
	}
	put(b, " %s\n", text);
}

void tm_scalar_u64(struct tm_body *b, const char *name, const char *type, uint64_t value)
{
	tm_family(b, name, type);
	tm_u64(b, value, NULL);
}

void tm_scalar_i64(struct tm_body *b, const char *name, int64_t value)
{
	tm_family(b, name, "gauge");
	tm_i64(b, value, NULL);
}

void tm_scalar_seconds(struct tm_body *b, const char *name, int64_t ns)
{
	tm_family(b, name, "gauge");
	tm_fixed(b, ns, 9, NULL);
}

void tm_label_text(char *out, size_t cap, const char *text)
{
	if (cap == 0) {
		return;
	}
	size_t n = 0;
	for (; text[n] != '\0' && n + 1 < cap; ++n) {
		char c = text[n];
		bool keep = (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
			    c == '_' || c == '-' || c == '.' || c == ':';
		out[n] = keep ? c : '_';
	}
	out[n] = '\0';
}
