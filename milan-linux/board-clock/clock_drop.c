// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// clock_drop.c - see clock_drop.h.

#define _GNU_SOURCE
#include "clock_drop.h"

#include <grp.h>
#include <linux/capability.h>
#include <pwd.h>
#include <stdint.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <unistd.h>

// Exactly these rights, and none a program started later could get back.
static bool keep_only(uint32_t caps)
{
	struct __user_cap_header_struct header = {.version = _LINUX_CAPABILITY_VERSION_3};
	struct __user_cap_data_struct data[_LINUX_CAPABILITY_U32S_3] = {{.effective = caps, .permitted = caps}};
	return syscall(SYS_capset, &header, data) == 0 && prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) == 0;
}

bool clock_drop(const char *user, bool may_set_clock)
{
	const struct passwd *pw = getpwnam(user);
	if (pw == NULL || pw->pw_uid == 0) {
		return false;
	}
	// a change of the user takes every right away, unless told to keep them for keep_only()
	return prctl(PR_SET_KEEPCAPS, 1, 0, 0, 0) == 0 && setgroups(0, NULL) == 0 &&
	       setresgid(pw->pw_gid, pw->pw_gid, pw->pw_gid) == 0 &&
	       setresuid(pw->pw_uid, pw->pw_uid, pw->pw_uid) == 0 &&
	       keep_only(may_set_clock ? 1u << CAP_SYS_TIME : 0u);
}
