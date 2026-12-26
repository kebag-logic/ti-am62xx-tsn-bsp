// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_mode.c - the mode's names, reasons and log lines (media_mode.h)

#include "media_mode.h"

#include <stdio.h>
#include <string.h>
#include <syslog.h>

static const struct {
	const char *name;
	const char *text;
} WHY[MEDIA_WHY_COUNT] = {
	[MEDIA_WHY_NONE] = {"none", ""},
	[MEDIA_WHY_ONE_ROLE] = {"one-role", "-Z needs both the talker and the listener"},
	[MEDIA_WHY_OPTIONS] = {"options", "-Z needs -x, three different CPUs in -a -b -A, a SCHED_FIFO -P of 2 or more, "
		"and no -Y"},
	[MEDIA_WHY_SHARED_POLL] = {"shared-poll", "the interface's shared poll could not be set up"},
	[MEDIA_WHY_BIND] = {"bind", "a loop thread did not bind its socket within 2 s"},
	[MEDIA_WHY_SOCKET_CHECKS] = {"socket-checks", "the socket mode's checks failed"},
	[MEDIA_WHY_BUSY_MODE] = {"busy-mode", "a loop's socket did not go into busy mode"},
	[MEDIA_WHY_EARLIER] = {"earlier", "the loops failed at an earlier start since boot"},
	[MEDIA_WHY_ISOLATION] = {"isolation", "the boot loader's command line does not isolate the loops' CPUs: install the "
		"released boot loader"},
	[MEDIA_WHY_UNKNOWN] = {"unknown", "a reason this build has no name for"},
};

const char *media_mode_name(enum media_mode mode)
{
	switch (mode) {
	case MEDIA_MODE_LOOPS: return "loops";
	case MEDIA_MODE_THREADS: return "threads";
	case MEDIA_MODE_UNSET: return "unset";
	default: return "unknown";
	}
}

const char *media_mode_why_name(enum media_mode_why why)
{
	return why < MEDIA_WHY_COUNT ? WHY[why].name : WHY[MEDIA_WHY_UNKNOWN].name;
}

enum media_mode_why media_mode_why_parse(const char *value)
{
	if (value == NULL) {
		return MEDIA_WHY_NONE;
	}
	// "none" is no reason to start without the loops
	for (unsigned w = MEDIA_WHY_ONE_ROLE; w < MEDIA_WHY_COUNT; ++w) {
		if (strcmp(value, WHY[w].name) == 0) {
			return (enum media_mode_why)w;
		}
	}
	return MEDIA_WHY_UNKNOWN;
}

// A static of this file, which links after the media threads' objects: their data keeps its place
static enum media_mode_why refused;

void media_mode_refused_set(enum media_mode_why why)
{
	refused = why;
}

enum media_mode_why media_mode_refused(void)
{
	return refused;
}

uint32_t media_mode_pto_min(const struct milan_media *m, bool crf_out)
{
	uint32_t min = crf_out ? m->crf_tx_pto_ns : MEDIA_MODE_PTO_NONE;
	for (unsigned i = 0; i < m->n_talkers && i < MILAN_MEDIA_MAX_AAF; ++i) {
		if (m->talker[i].pto_ns < min) {
			min = m->talker[i].pto_ns;
		}
	}
	return min;
}

bool media_mode_pto_short(enum media_mode mode, uint32_t pto_min)
{
	return mode == MEDIA_MODE_THREADS && pto_min < MEDIA_MODE_PTO_MIN_NS;
}

void media_mode_line(char *buf, size_t size, enum media_mode mode, enum media_mode_why why, int *level)
{
	if (why >= MEDIA_WHY_COUNT) {
		why = MEDIA_WHY_UNKNOWN;
	}
	const char *name = WHY[why].name;
	const char *text = WHY[why].text;
	if (mode == MEDIA_MODE_LOOPS) {
		*level = LOG_INFO;
		snprintf(buf, size, MEDIA_MODE_TAG " mode=loops why=%s: the talker and the listener run as loops (-Z)", name);
	} else if (why == MEDIA_WHY_NONE) {
		*level = LOG_NOTICE;
		snprintf(buf, size, MEDIA_MODE_TAG " mode=threads why=%s: as configured, without -Z", name);
	} else if (why == MEDIA_WHY_ONE_ROLE) {
		*level = LOG_NOTICE;
		snprintf(buf, size, MEDIA_MODE_TAG " mode=threads why=%s: %s; the one role runs on threads", name, text);
	} else {
		*level = LOG_WARNING;
		snprintf(buf, size, MEDIA_MODE_TAG " mode=threads why=%s: the loops' fallback: %s; the streams run on "
			 "threads until the next S95avb restart or boot, which tries the loops again", name, text);
	}
}

bool media_mode_pto_line(char *buf, size_t size, enum media_mode mode, uint32_t pto_min, uint32_t *said,
			 int *level)
{
	if (mode != MEDIA_MODE_THREADS) {
		return false;
	}
	uint32_t before = *said;
	*said = pto_min;
	bool short_now = media_mode_pto_short(mode, pto_min);
	bool short_before = media_mode_pto_short(mode, before);
	if (short_now && pto_min != before) {
		*level = LOG_WARNING;
		snprintf(buf, size, MEDIA_MODE_TAG " mode=threads pto_ns=%u: an output's presentation time offset is under "
			 "%u ns while the streams run on threads: its listeners may count late PDUs; set %u ns or more "
			 "(AVB_PTO_NS, or the controller's SET_STREAM_INFO)", pto_min, MEDIA_MODE_PTO_MIN_NS,
			 MEDIA_MODE_PTO_MIN_NS);
		return true;
	}
	if (!short_now && short_before) {
		*level = LOG_NOTICE;
		snprintf(buf, size, MEDIA_MODE_TAG " mode=threads pto_ns=%u: every output's presentation time offset is "
			 "%u ns or more again", pto_min, MEDIA_MODE_PTO_MIN_NS);
		return true;
	}
	return false;
}
