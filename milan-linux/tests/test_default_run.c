// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
// default_run.h: the generator's default rows {s, j, 8s + j, 0} give a USB run
// of 32. Swapped channels or streams, a stream channel taken twice, the next
// stream before a stream's last channel, a row naming the CRF stream, a
// truncated map, a cluster channel past 0 and a run longer than the port are
// refused.

#include <stdio.h>
#include <string.h>

#include "default_run.h"

static unsigned failures;

static void expect(const char *what, int got, int want)
{
	if (got != want) {
		++failures;
	}
	printf("%s %s: %d, want %d\n", got == want ? "PASS" : "FAIL", what, got, want);
}

static void defaults(uint16_t (*rows)[4], unsigned streams, unsigned width)
{
	for (unsigned s = 0; s < streams; ++s) {
		for (unsigned j = 0; j < width; ++j) {
			uint16_t *r = rows[s * width + j];
			r[0] = (uint16_t)s;
			r[1] = (uint16_t)j;
			r[2] = (uint16_t)(s * width + j);
			r[3] = 0;
		}
	}
}

int main(void)
{
	// four 8-channel AAF streams, then the CRF stream: the models' STREAM_INPUTs and STREAM_OUTPUTs
	const uint16_t widths[5] = {8, 8, 8, 8, 0};
	uint16_t rows[32][4], copy[32][4];
	defaults(rows, 4, 8);
	expect("defaults, 34 clusters", default_run(rows, 32, 34, widths, 5), 32);
	expect("defaults, 36 clusters", default_run(rows, 32, 36, widths, 5), 32);
	expect("defaults, 31 clusters", default_run(rows, 32, 31, widths, 5), -1);
	expect("defaults without the CRF stream counted", default_run(rows, 32, 34, widths, 4), 32);

	memcpy(copy, rows, sizeof rows);
	for (unsigned k = 0; k < 4; ++k) { // rows in another order, the same mapping
		uint16_t t[4];
		memcpy(t, copy[k], sizeof t);
		memcpy(copy[k], copy[31 - k], sizeof t);
		memcpy(copy[31 - k], t, sizeof t);
	}
	expect("defaults, rows reversed in part", default_run(copy, 32, 34, widths, 5), 32);

	expect("31 rows: stream 3's channel 7 missing", default_run(rows, 31, 34, widths, 5), -1);
	expect("no rows", default_run(rows, 0, 34, widths, 5), -1);

	memcpy(copy, rows, sizeof rows);
	copy[3][1] = 4;
	copy[4][1] = 3;
	expect("channels 3 and 4 of stream 0 swapped", default_run(copy, 32, 34, widths, 5), -1);

	memcpy(copy, rows, sizeof rows);
	for (unsigned j = 0; j < 8; ++j) {
		copy[8 + j][0] = 2;
		copy[16 + j][0] = 1;
	}
	expect("streams 1 and 2 swapped", default_run(copy, 32, 34, widths, 5), -1);

	memcpy(copy, rows, sizeof rows);
	copy[9][0] = 1;
	copy[9][1] = 0;
	expect("stream 1 channel 0 on two clusters", default_run(copy, 32, 34, widths, 5), -1);

	memcpy(copy, rows, sizeof rows);
	copy[0][0] = 1;
	expect("first row not stream 0 channel 0", default_run(copy, 32, 34, widths, 5), -1);

	// stream 0's channel 7 left out, stream 1 from cluster 7: 32 rows, the next stream before the last channel
	memcpy(copy, rows, sizeof rows);
	for (unsigned c = 7; c < 32; ++c) {
		copy[c][0] = (uint16_t)((c + 1) / 8);
		copy[c][1] = (uint16_t)((c + 1) % 8);
	}
	copy[31][0] = 3;
	copy[31][1] = 7; // cluster 31 takes stream 3 channel 7 twice over: refused for that as well
	expect("stream 1 begun before stream 0's channel 7", default_run(copy, 32, 34, widths, 5), -1);

	memcpy(copy, rows, sizeof rows);
	copy[31][0] = 4;
	copy[31][1] = 0;
	expect("stream 3 channel 7 replaced by the CRF stream's channel 0", default_run(copy, 32, 34, widths, 5), -1);

	memcpy(copy, rows, sizeof rows);
	copy[5][2] = 32;
	expect("a cluster past the run", default_run(copy, 32, 34, widths, 5), -1);

	memcpy(copy, rows, sizeof rows);
	copy[5][2] = 6;
	expect("a cluster twice", default_run(copy, 32, 34, widths, 5), -1);

	memcpy(copy, rows, sizeof rows);
	copy[5][3] = 1;
	expect("cluster channel 1", default_run(copy, 32, 34, widths, 5), -1);

	memcpy(copy, rows, sizeof rows);
	copy[8][0] = 0;
	copy[8][1] = 8;
	expect("stream 0 channel 8, past its 8 channels", default_run(copy, 32, 34, widths, 5), -1);

	const uint16_t narrow[9] = {4, 4, 4, 4, 4, 4, 4, 4, 0};
	defaults(copy, 8, 4);
	expect("eight four-channel streams", default_run(copy, 32, 34, narrow, 9), 32);
	expect("eight four-channel streams read as four of 8", default_run(copy, 32, 34, widths, 5), -1);

	const uint16_t gap[3] = {8, 0, 8}; // a CRF stream between two AAF ones: skipped
	uint16_t two[16][4];
	defaults(two, 2, 8);
	for (unsigned j = 0; j < 8; ++j) {
		two[8 + j][0] = 2;
	}
	expect("streams 0 and 2 around an empty stream 1", default_run(two, 16, 34, gap, 3), 16);

	printf("%s: %u failures\n", failures ? "FAIL" : "PASS", failures);
	return failures != 0;
}
