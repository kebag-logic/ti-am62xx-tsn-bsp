// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// clock_drop.h - the rights each of the service's two processes keeps.

#ifndef MILAN_CLOCK_DROP_H
#define MILAN_CLOCK_DROP_H

#include <stdbool.h>

// Become user for good, with no right of root's left but, if may_set_clock, that of setting the clock.
// False: not all of it was done, and the caller must end.
bool clock_drop(const char *user, bool may_set_clock);

#endif // MILAN_CLOCK_DROP_H
