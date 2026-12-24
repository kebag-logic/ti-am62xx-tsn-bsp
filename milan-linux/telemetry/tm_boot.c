// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_boot.c - how the board booted and what it runs: the boot stages rcS
// timed (/run/rcS.events, written only with DIAG on) and the build info.

#define _GNU_SOURCE
#include "tm_collect.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "tm_read.h"

#define MAX_STAGES 40u
#define STAGE_TEXT 80u

static char events[8192];

struct stage {
	char command[STAGE_TEXT];       // what rcS ran, as its event line names it
	uint64_t begin_ms;
	uint64_t end_ms;
	bool ended;
};

static struct stage stages[MAX_STAGES];

// "12.34" (seconds from /proc/uptime) as milliseconds, without floating point.
static bool uptime_ms(const char *text, uint64_t *out)
{
	char *end;
	uint64_t whole = strtoull(text, &end, 10);
	if (end == text) {
		return false;
	}
	uint64_t ms = whole * 1000u;
	if (*end == '.') {
		uint64_t scale = 100u;
		for (const char *p = end + 1; *p >= '0' && *p <= '9' && scale > 0; ++p, scale /= 10u) {
			ms += (uint64_t)(*p - '0') * scale;
		}
	}
	*out = ms;
	return true;
}

// The script a command line runs: the first word that names an init script
// (S95avb in "ordinary S95avb", or "./S51cgroups start"), else the first word.
static void stage_name(const char *command, char *out, size_t cap)
{
	char words[STAGE_TEXT];
	snprintf(words, sizeof words, "%.*s", (int)sizeof words - 1, command);
	char *save = NULL;
	char *first = NULL;
	for (char *w = strtok_r(words, " ", &save); w != NULL; w = strtok_r(NULL, " ", &save)) {
		char *base = strrchr(w, '/');
		base = base != NULL ? base + 1 : w;
		if (first == NULL) {
			first = base;
		}
		if (base[0] == 'S' && base[1] >= '0' && base[1] <= '9' && base[2] >= '0' && base[2] <= '9') {
			tm_label_text(out, cap, base);
			return;
		}
	}
	tm_label_text(out, cap, first != NULL ? first : "unknown");
}

// "<uptime> begin <command>" opens a stage, "<uptime> end=<rc> <command>"
// closes the open one of the same command.
static unsigned event_line(const char *line, unsigned n)
{
	uint64_t ms;
	const char *sp = strchr(line, ' ');
	if (sp == NULL || !uptime_ms(line, &ms)) {
		return n;
	}
	const char *what = sp + 1;
	if (strncmp(what, "begin ", 6) == 0) {
		if (n < MAX_STAGES) {
			snprintf(stages[n].command, sizeof stages[n].command, "%.*s", (int)STAGE_TEXT - 1, what + 6);
			stages[n].begin_ms = ms;
			stages[n].ended = false;
			++n;
		}
		return n;
	}
	const char *cmd = strncmp(what, "end=", 4) == 0 ? strchr(what, ' ') : NULL;
	if (cmd == NULL) {
		return n;
	}
	for (unsigned k = 0; k < n; ++k) {
		if (!stages[k].ended && strncmp(stages[k].command, cmd + 1, STAGE_TEXT - 1) == 0) {
			stages[k].end_ms = ms;
			stages[k].ended = true;
			break;
		}
	}
	return n;
}

// A script run twice in one boot gets "-2" on its second stage, so no two
// samples share a label set.
static void unique_name(const char names[][STAGE_TEXT], unsigned count, char *name, size_t cap)
{
	char base[STAGE_TEXT];
	snprintf(base, sizeof base, "%s", name);
	for (unsigned copy = 2; copy < 100u; ++copy) {
		bool clash = false;
		for (unsigned k = 0; k < count && !clash; ++k) {
			clash = strcmp(names[k], name) == 0;
		}
		if (!clash) {
			return;
		}
		snprintf(name, cap, "%.70s-%u", base, copy);
	}
}

static void collect_stages(struct tm_body *b)
{
	if (tm_readf(events, sizeof events, "/run/rcS.events") < 0) {
		return;
	}
	unsigned n = 0;
	char *next;
	for (char *line = events; line != NULL && *line != '\0'; line = next) {
		next = strchr(line, '\n');
		if (next != NULL) {
			*next++ = '\0';
		}
		n = event_line(line, n);
	}
	static char names[MAX_STAGES][STAGE_TEXT];
	unsigned named = 0;
	tm_family(b, "board_boot_stage_seconds", "gauge");
	for (unsigned k = 0; k < n; ++k) {
		if (!stages[k].ended || stages[k].end_ms < stages[k].begin_ms) {
			continue;
		}
		stage_name(stages[k].command, names[named], STAGE_TEXT);
		unique_name(names, named, names[named], STAGE_TEXT);
		tm_fixed(b, (int64_t)(stages[k].end_ms - stages[k].begin_ms), 3, "stage=\"%s\"", names[named]);
		++named;
	}
}

// A field of /etc/os-release, its quotes removed.
static void os_release(const char *text, const char *field, char *out, size_t cap)
{
	size_t n = strlen(field);
	const char *line = text;
	out[0] = '\0';
	while (*line != '\0') {
		if (strncmp(line, field, n) == 0 && line[n] == '=') {
			char value[96];
			const char *v = line + n + 1;
			size_t len = strcspn(v, "\n");
			snprintf(value, sizeof value, "%.*s", (int)len, v);
			char *q = value;
			if (*q == '"') {
				++q;
				q[strcspn(q, "\"")] = '\0';
			}
			tm_label_text(out, cap, q);
			return;
		}
		const char *eol = strchr(line, '\n');
		if (eol == NULL) {
			return;
		}
		line = eol + 1;
	}
}

bool tm_board_model(char *out, size_t cap)
{
	char raw[96];
	if (!tm_read_linef(raw, sizeof raw, "/run/board")) {
		out[0] = '\0';
		return false;
	}
	tm_label_text(out, cap, raw);
	return true;
}

// The version and build of the image, the board model board-detect.sh found,
// the kernel: what a reader needs to know which firmware a curve belongs to.
// The label is "model": "board" is the USB host's alias for the board.
static void collect_build_info(struct tm_body *b)
{
	char text[1024], raw[96];
	char version[64] = "", build[64] = "", model[32] = "", kernel[64] = "";
	if (tm_readf(text, sizeof text, "/etc/os-release") >= 0) {
		os_release(text, "VERSION_ID", version, sizeof version);
		os_release(text, "BUILD_ID", build, sizeof build);
	}
	tm_board_model(model, sizeof model);
	if (tm_read_linef(raw, sizeof raw, "/proc/sys/kernel/osrelease")) {
		tm_label_text(kernel, sizeof kernel, raw);
	}
	tm_family(b, "board_build_info", "gauge");
	tm_u64(b, 1, "version=\"%s\",build=\"%s\",model=\"%s\",kernel=\"%s\"", version, build, model, kernel);
}

void tm_collect_boot(struct tm_body *b)
{
	collect_stages(b);
	collect_build_info(b);
}
