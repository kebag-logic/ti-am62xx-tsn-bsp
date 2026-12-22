// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// usb_missed.c - see usb_missed.h.
#define _GNU_SOURCE
#include <glob.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "usb_missed.h"

// one decimal count from a sysfs file; 0, or -1 when it cannot be read
static int read_count(const char *dir, const char *name, long long *v)
{
	char path[512];
	if (snprintf(path, sizeof path, "%s/%s", dir, name) >= (int)sizeof path)
		return -1;
	FILE *f = fopen(path, "r");
	if (f == NULL)
		return -1;
	int ok = fscanf(f, "%lld", v) == 1;
	fclose(f);
	return ok ? 0 : -1;
}

int usb_missed_read(const char *sysfs, long long *in, long long *out)
{
	char pattern[512];
	if (snprintf(pattern, sizeof pattern, "%s/class/sound/card*/usb_in_missed", sysfs) >= (int)sizeof pattern)
		return -1;
	glob_t g;
	if (glob(pattern, 0, NULL, &g) != 0)
		return -1;
	int rc = -1;
	unsigned long best = 0;
	// glob sorts by name (card10 before card2): the card number decides
	for (size_t i = 0; i < g.gl_pathc; ++i) {
		char *dir = g.gl_pathv[i];
		*strrchr(dir, '/') = '\0';
		const char *card = strrchr(dir, '/') + 1 + strlen("card");
		char *end;
		unsigned long n = strtoul(card, &end, 10);
		long long a, b;
		if (end == card || *end != '\0' || (rc == 0 && n >= best))
			continue;
		if (read_count(dir, "usb_in_missed", &a) == 0 && read_count(dir, "usb_out_missed", &b) == 0) {
			*in = a;
			*out = b;
			best = n;
			rc = 0;
		}
	}
	globfree(&g);
	return rc;
}
