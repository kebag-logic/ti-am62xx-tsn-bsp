// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_ethtool.h - a network driver's own counters (ETHTOOL_GSTATS), by the
// names the driver gives them (ethtool -S). They need no privilege to read.
//
// One reading at a time, in static buffers. The names are read once and again
// only when their number changes: they are most of what the kernel copies.

#ifndef MILAN_TM_ETHTOOL_H
#define MILAN_TM_ETHTOOL_H

#include <stdbool.h>
#include <stdint.h>

// The most counters a driver may have here: the board's has under 200.
#define TM_ETHTOOL_MAX 512u

// Read every counter of dev. False, with no counter to find, when the device
// or its driver has none, or more than TM_ETHTOOL_MAX.
bool tm_ethtool_read(const char *dev);
// One counter of the last reading. False when the driver has none by that name.
bool tm_ethtool_value(const char *name, uint64_t *out);

#endif // MILAN_TM_ETHTOOL_H
