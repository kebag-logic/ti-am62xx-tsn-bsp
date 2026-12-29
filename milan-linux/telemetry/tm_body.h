// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_body.h - the metrics page under construction, in the Prometheus text
// format 0.0.4: "# TYPE" lines and samples, no "# HELP" lines, no timestamps.
//
// The page is built into a fixed buffer with fixed caps on its size and line
// count. Running past either marks the body failed instead of cutting it, so
// a build either yields a whole page or none (the daemon then answers 503).
//
// Samples are written one family at a time: tm_family() names the family,
// then each tm_*() sample call adds a line to it. The "# TYPE" line is written
// with the first sample, so a family with no sample leaves no trace.

#ifndef MILAN_TM_BODY_H
#define MILAN_TM_BODY_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define TM_NAME_MAX 96u                 // the longest metric name we emit, with room to spare

struct tm_body {
	char *buf;
	size_t cap;
	size_t len;
	unsigned lines;
	unsigned max_lines;
	bool failed;                    // a cap was hit or a line did not fit: the page is unusable
	char family[TM_NAME_MAX];
	const char *type;
	bool typed;                     // the current family's "# TYPE" line is written
};

void tm_body_init(struct tm_body *b, char *buf, size_t cap, unsigned max_lines);
void tm_body_reset(struct tm_body *b);

// Start a family: "counter" or "gauge". Its samples must follow before the
// next family starts, as the format wants a family's lines together.
void tm_family(struct tm_body *b, const char *name, const char *type);

// One sample of the current family. labels is a printf format for the text
// between the braces (NULL: none), e.g. "index=\"%u\"". Free text inside a
// label must go through tm_label_text() first.
void tm_u64(struct tm_body *b, uint64_t value, const char *labels, ...)
	__attribute__((format(printf, 3, 4)));
void tm_i64(struct tm_body *b, int64_t value, const char *labels, ...)
	__attribute__((format(printf, 3, 4)));
// value x 10^-decimals, printed exactly: nanoseconds as seconds with
// decimals 9, a pitch in millionths as a ratio with decimals 6. Doubles would
// round a boot time or a 12.000000001 s offset.
void tm_fixed(struct tm_body *b, int64_t value, unsigned decimals, const char *labels, ...)
	__attribute__((format(printf, 4, 5)));
void tm_f64(struct tm_body *b, double value, const char *labels, ...)
	__attribute__((format(printf, 3, 4)));

// A family of one unlabelled sample, the most common shape on the page.
void tm_scalar_u64(struct tm_body *b, const char *name, const char *type, uint64_t value);
void tm_scalar_i64(struct tm_body *b, const char *name, int64_t value);         // a gauge
void tm_scalar_seconds(struct tm_body *b, const char *name, int64_t ns);        // a gauge

// Copy text into out as safe label content: letters, digits, '_', '-', '.'
// and ':' are kept, anything else becomes '_'. Names read from /proc can hold
// any byte, and a quote or a newline would break the page.
void tm_label_text(char *out, size_t cap, const char *text);

#endif // MILAN_TM_BODY_H
