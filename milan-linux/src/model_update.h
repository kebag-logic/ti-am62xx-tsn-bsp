// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
#ifndef MILAN_MODEL_UPDATE_H
#define MILAN_MODEL_UPDATE_H

#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include "aecp_nvm.h"

struct model_update_target {
	void (*log)(const char *message);
};

// Before nvm_file_open, if journal is absent: name each other model's journal
// beside it once, at the warning level (none is carried: this model starts on
// its defaults in its own journal, and leaves the other files as they are),
// and give each image this model replaces on the board a blank journal of its
// own where it has none, for a fallback to it (model_update.c keep_previous).
// With journal present, only the latter. Return 0 or -errno. Nothing it
// returns stops milan-ctrld. Since 0x024B4C4250420205 and 0x024B4C534B000105
// (one stream port each way) no model carries a 24-channel predecessor's
// settings either.
int model_update_import(const char *journal, uint64_t model, const struct model_update_target *target);

#endif
