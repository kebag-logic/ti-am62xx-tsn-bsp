// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_media_mode.c - how milan-mediad says the mode it runs in (media_mode.h): the stable names, the reason carried
// over a start without the loops, the shortest presentation time offset, the log lines and their levels.
#include "../src/media_mode.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <syslog.h>

int main(void)
{
	assert(strcmp(media_mode_name(MEDIA_MODE_LOOPS), "loops") == 0);
	assert(strcmp(media_mode_name(MEDIA_MODE_THREADS), "threads") == 0);
	assert(strcmp(media_mode_name(MEDIA_MODE_UNSET), "unset") == 0);

	static const char *const why_names[MEDIA_WHY_COUNT] = {
		"none",
		"one-role",
		"options",
		"shared-poll",
		"bind",
		"socket-checks",
		"busy-mode",
		"earlier",
		"unknown",
	};
	for (unsigned w = MEDIA_WHY_NONE; w <= MEDIA_WHY_UNKNOWN; ++w) {
		assert(strcmp(media_mode_why_name((enum media_mode_why)w), why_names[w]) == 0);
	}
	assert(strcmp(media_mode_why_name(MEDIA_WHY_COUNT), "unknown") == 0);

	assert(media_mode_why_parse(NULL) == MEDIA_WHY_NONE);
	for (unsigned w = MEDIA_WHY_ONE_ROLE; w <= MEDIA_WHY_UNKNOWN; ++w) {
		assert(media_mode_why_parse(media_mode_why_name((enum media_mode_why)w)) ==
		       (enum media_mode_why)w);
	}
	assert(media_mode_why_parse("none") == MEDIA_WHY_UNKNOWN);
	assert(media_mode_why_parse("1") == MEDIA_WHY_UNKNOWN);
	assert(media_mode_why_parse("") == MEDIA_WHY_UNKNOWN);
	assert(media_mode_why_parse("BIND") == MEDIA_WHY_UNKNOWN);

	static struct milan_media m;
	assert(media_mode_pto_min(&m, false) == UINT32_MAX);
	m.crf_tx_pto_ns = 1500000u;
	assert(media_mode_pto_min(&m, true) == 1500000u);

	memset(&m, 0, sizeof m);
	m.n_talkers = 2u;
	m.talker[0].pto_ns = 2000000u;
	m.talker[1].pto_ns = 1000000u;
	assert(media_mode_pto_min(&m, false) == 1000000u);
	m.talker[2].pto_ns = 5u;
	assert(media_mode_pto_min(&m, false) == 1000000u);

	memset(&m, 0, sizeof m);
	m.n_talkers = 9u;
	for (unsigned i = 0; i < MILAN_MEDIA_MAX_AAF; ++i) {
		m.talker[i].pto_ns = 3000000u;
	}
	assert(media_mode_pto_min(&m, false) == 3000000u);

	assert(media_mode_pto_short(MEDIA_MODE_THREADS, 1999999u));
	assert(!media_mode_pto_short(MEDIA_MODE_THREADS, 2000000u));
	assert(!media_mode_pto_short(MEDIA_MODE_LOOPS, 1000000u));
	assert(!media_mode_pto_short(MEDIA_MODE_THREADS, UINT32_MAX));

	char buf[320];
	int level = 0;
	media_mode_line(buf, sizeof buf, MEDIA_MODE_LOOPS, MEDIA_WHY_NONE, &level);
	assert(strncmp(buf, MEDIA_MODE_TAG, strlen(MEDIA_MODE_TAG)) == 0);
	assert(level == LOG_INFO);
	assert(strstr(buf, "mode=loops why=none") != NULL);

	media_mode_line(buf, sizeof buf, MEDIA_MODE_THREADS, MEDIA_WHY_NONE, &level);
	assert(strncmp(buf, MEDIA_MODE_TAG, strlen(MEDIA_MODE_TAG)) == 0);
	assert(level == LOG_NOTICE);
	assert(strstr(buf, "mode=threads why=none") != NULL);

	media_mode_line(buf, sizeof buf, MEDIA_MODE_THREADS, MEDIA_WHY_ONE_ROLE, &level);
	assert(strncmp(buf, MEDIA_MODE_TAG, strlen(MEDIA_MODE_TAG)) == 0);
	assert(level == LOG_NOTICE);
	assert(strstr(buf, "why=one-role") != NULL);

	for (unsigned w = MEDIA_WHY_OPTIONS; w <= MEDIA_WHY_UNKNOWN; ++w) {
		char want[80];
		int n = snprintf(want, sizeof want, "mode=threads why=%s",
				 media_mode_why_name((enum media_mode_why)w));
		assert(n > 0 && (size_t)n < sizeof want);
		media_mode_line(buf, sizeof buf, MEDIA_MODE_THREADS, (enum media_mode_why)w, &level);
		assert(strncmp(buf, MEDIA_MODE_TAG, strlen(MEDIA_MODE_TAG)) == 0);
		assert(level == LOG_WARNING);
		assert(strstr(buf, want) != NULL);
		assert(strstr(buf, "fallback") != NULL);
		assert(strlen(buf) < sizeof buf - 1u);  // not cut
	}

	media_mode_line(buf, sizeof buf, MEDIA_MODE_THREADS, (enum media_mode_why)200, &level);
	assert(strncmp(buf, MEDIA_MODE_TAG, strlen(MEDIA_MODE_TAG)) == 0);
	assert(level == LOG_WARNING);
	assert(strstr(buf, "why=unknown") != NULL);

	uint32_t said = 0u;
	assert(!media_mode_pto_line(buf, sizeof buf, MEDIA_MODE_LOOPS, 1000000u, &said, &level));
	assert(said == 0u);
	assert(!media_mode_pto_line(buf, sizeof buf, MEDIA_MODE_THREADS, 2000000u, &said, &level));
	assert(said == 2000000u);
	assert(media_mode_pto_line(buf, sizeof buf, MEDIA_MODE_THREADS, 1000000u, &said, &level));
	assert(level == LOG_WARNING);
	assert(strstr(buf, "pto_ns=1000000") != NULL);
	assert(!media_mode_pto_line(buf, sizeof buf, MEDIA_MODE_THREADS, 1000000u, &said, &level));
	assert(media_mode_pto_line(buf, sizeof buf, MEDIA_MODE_THREADS, 1500000u, &said, &level));
	assert(level == LOG_WARNING);
	assert(strstr(buf, "pto_ns=1500000") != NULL);
	assert(media_mode_pto_line(buf, sizeof buf, MEDIA_MODE_THREADS, 2000000u, &said, &level));
	assert(level == LOG_NOTICE);
	assert(strstr(buf, "pto_ns=2000000") != NULL);
	assert(!media_mode_pto_line(buf, sizeof buf, MEDIA_MODE_THREADS, 2500000u, &said, &level));
	said = 0u;
	assert(media_mode_pto_line(buf, sizeof buf, MEDIA_MODE_THREADS, 1000000u, &said, &level));

	puts("test_media_mode: ok");
	return 0;
}
