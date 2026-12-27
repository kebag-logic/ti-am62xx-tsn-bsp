// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_self.c - the exporter's account of itself (catalogue 2.8): which sources
// are up and how old they are, its read retries, what the last build cost,
// its own CPU and memory against its caps, its restarts.
//
// The counts that change with every answer (answers, refusals, the page's
// age) are not here: they are the page's tail (tm_page.c), written per answer.

#define _GNU_SOURCE
#include "tm_collect.h"

#include <fcntl.h>
#include <stdio.h>
#include <unistd.h>

#include "tm_read.h"
#include "tm_time.h"

static void sources(struct tm_body *b, const struct tm_snap *s, const struct tm_state *st)
{
	tm_family(b, "milan_exporter_source_up", "gauge");
	for (unsigned k = 0; k < TM_SOURCES; ++k) {
		if (s->off[k]) {
			continue;
		}
		tm_u64(b, s->up[k], "source=\"%s\"", tm_source_names[k]);
	}
	tm_family(b, "milan_exporter_source_age_seconds", "gauge");
	for (unsigned k = 0; k < TM_SOURCES; ++k) {
		if (s->age_ns[k] >= 0) {
			tm_fixed(b, s->age_ns[k], 9, "source=\"%s\"", tm_source_names[k]);
		}
	}
	tm_family(b, "milan_exporter_read_retries_total", "counter");
	for (unsigned k = 0; k < TM_SOURCES; ++k) {
		tm_u64(b, st->read_retries[k], "source=\"%s\"", tm_source_names[k]);
	}
}

// Our own resident memory: /proc/self, never the fixture tree of a test.
static bool resident_bytes(uint64_t *out)
{
	char text[128];
	int fd = open("/proc/self/statm", O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return false;
	}
	ssize_t n = read(fd, text, sizeof text - 1);
	close(fd);
	unsigned long size, resident;
	if (n <= 0) {
		return false;
	}
	text[n] = '\0';
	if (sscanf(text, "%lu %lu", &size, &resident) != 2) {
		return false;
	}
	*out = (uint64_t)resident * (uint64_t)sysconf(_SC_PAGESIZE);
	return true;
}

static void costs(struct tm_body *b, const struct tm_state *st)
{
	tm_family(b, "milan_exporter_cpu_seconds_total", "counter");
	tm_fixed(b, tm_cpu_ns(), 9, NULL);
	uint64_t rss;
	if (resident_bytes(&rss)) {
		tm_family(b, "milan_exporter_resident_bytes", "gauge");
		tm_u64(b, rss, NULL);
	}
	// the build before this one: this one's cost is known only once it is done
	tm_family(b, "milan_exporter_scrape_duration_seconds", "gauge");
	tm_fixed(b, st->last_build_ns, 9, NULL);
	tm_family(b, "milan_exporter_scrape_bytes", "gauge");
	tm_u64(b, st->last_answer_bytes, NULL);
}

void tm_collect_self(struct tm_body *b, const struct tm_snap *s, const struct tm_state *st,
		     const struct tm_config *cfg)
{
	sources(b, s, st);
	costs(b, st);
	tm_family(b, "milan_exporter_restarts_total", "counter");
	tm_u64(b, cfg->restarts, NULL);
	tm_family(b, "milan_exporter_read_overflows_total", "counter");
	tm_u64(b, tm_read_overflows, NULL);
	// the USB host's launcher finds a board by this family, and names it by
	// its model
	char version[64], model[32];
	tm_label_text(version, sizeof version, cfg->version);
	tm_board_model(model, sizeof model);
	tm_family(b, "milan_exporter_build_info", "gauge");
	tm_u64(b, 1, "version=\"%s\",model=\"%s\"", version, model);
}
