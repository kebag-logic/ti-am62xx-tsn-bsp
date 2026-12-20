// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// A port's run of USB channels from its default map (milan_ctrld.c usb_run).
//
// The rows, each {stream, stream channel, cluster offset, cluster channel},
// must be the port's clusters 0 up to the run, each once at channel 0, and in
// cluster order they must take every channel of every stream in order: from
// stream 0 channel 0, each row the next channel of the same stream, or once a
// stream's channels are all taken, channel 0 of the next. WIDTHS holds each
// stream's channel count, 0 for one that carries no audio channel (CRF): so
// the run is the sum of the widths, and no row names a CRF stream. These are
// the generator's default rows ({s, j, 8s + j, 0} on the one port each way).
// Anything else has no USB run milan-mediad could follow.

#ifndef MILAN_DEFAULT_RUN_H
#define MILAN_DEFAULT_RUN_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define DEFAULT_RUN_MAX 256u

// The run (the row count), or -1. CLUSTERS is the port's cluster count, WIDTHS
// the channel counts of its STREAMS streams.
static inline int default_run(const uint16_t (*rows)[4], size_t count, size_t clusters, const uint16_t *widths,
			      size_t streams)
{
	const uint16_t *at[DEFAULT_RUN_MAX] = {0};
	size_t total = 0;
	for (size_t s = 0; s < streams; ++s) {
		total += widths[s];
	}
	if (count > DEFAULT_RUN_MAX || count > clusters || count != total) {
		return -1;
	}
	for (size_t r = 0; r < count; ++r) {
		if (rows[r][2] >= count || rows[r][3] != 0u || at[rows[r][2]] != NULL || rows[r][0] >= streams ||
		    rows[r][1] >= widths[rows[r][0]]) {
			return -1;
		}
		at[rows[r][2]] = rows[r];
	}
	// every stream before the first row's is empty (CRF), and so is every one between two that follow
	for (size_t c = 0; c < count; ++c) {
		const uint16_t *x = at[c], *y = c > 0 ? at[c - 1] : NULL;
		bool next;
		if (y == NULL) {
			next = x[1] == 0u;
			for (size_t s = 0; s < x[0]; ++s) {
				next = next && widths[s] == 0u;
			}
		} else if (x[0] == y[0]) {
			next = x[1] == y[1] + 1u;
		} else {
			next = x[0] > y[0] && x[1] == 0u && y[1] + 1u == widths[y[0]];
			for (size_t s = (size_t)y[0] + 1u; s < x[0]; ++s) {
				next = next && widths[s] == 0u;
			}
		}
		if (!next) {
			return -1;
		}
	}
	return (int)count;
}

#endif
