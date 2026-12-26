// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm_print.h - the timing block (media_tm.h) as key=value lines, for
// `milan-dp -t`: what the telemetry page says, read on the board itself.

#ifndef MILAN_MEDIA_TM_PRINT_H
#define MILAN_MEDIA_TM_PRINT_H

#include <stdint.h>
#include <stdio.h>

#include "media_tm.h"

// m is current (media_tm_read.h media_tm_state). now_ns: CLOCK_MONOTONIC, for the ages. Times are ns.
void media_tm_print(FILE *out, const struct media_tm *m, int64_t now_ns);

#endif // MILAN_MEDIA_TM_PRINT_H
