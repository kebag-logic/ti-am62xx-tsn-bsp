// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// dp_prefix.c - the layout of the datapath block's part before its maps, the
// only part the exporter reads (tm_snap.c), under one board's shape header.
// make check builds it with each board's header and compares the two: one
// exporter binary serves both boards only while they print the same.

#include <stddef.h>
#include <stdio.h>

#include "datapath.h"

int main(void)
{
	printf("input_maps %zu sources %zu sinks %zu writer_pid %zu\n", offsetof(struct milan_dp, input_maps),
	       offsetof(struct milan_dp, sources), offsetof(struct milan_dp, sinks),
	       offsetof(struct milan_dp, writer_pid));
	return 0;
}
