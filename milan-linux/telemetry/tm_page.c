// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_page.c - see tm_page.h.

#include "tm_page.h"

const char *const tm_reject_names[TM_REJECTS] = {
	"bad_request", "not_found", "method", "auth", "limited", "full", "build", "timeout", "too_long", "reset",
	"gone",
};

// The snapshot is large (the media block alone is a few kB): static, as
// every buffer of the daemon.
static struct tm_snap snap;

bool tm_page_build(struct tm_body *b, struct tm_state *st, const struct tm_config *cfg)
{
	tm_body_reset(b);
	tm_snap_take(&snap, st, cfg);
	tm_collect_system(b, &snap);
	tm_collect_boot(b);
	tm_collect_daemons(b);
	tm_collect_gptp(b, &snap, cfg);
	tm_collect_streams(b, &snap, cfg);
	tm_collect_media(b, &snap);
	tm_collect_timing(b, &snap, cfg);
	tm_collect_net(b, &snap);
	// last: it reports the up flags the collectors above set
	tm_collect_self(b, &snap, st, cfg);
	return !b->failed;
}

size_t tm_page_tail(char *out, size_t cap, const struct tm_tail *tail)
{
	struct tm_body t;
	tm_body_init(&t, out, cap, TM_TAIL_LINES);
	tm_family(&t, "milan_exporter_scrapes_total", "counter");
	tm_u64(&t, tail->answers, NULL);
	tm_family(&t, "milan_exporter_rejected_total", "counter");
	for (unsigned k = 0; k < TM_REJECTS; ++k) {
		tm_u64(&t, tail->rejected[k], "reason=\"%s\"", tm_reject_names[k]);
	}
	tm_family(&t, "milan_exporter_accept_pauses_total", "counter");
	tm_u64(&t, tail->accept_pauses, NULL);
	tm_family(&t, "milan_exporter_cpu_pauses_total", "counter");
	tm_u64(&t, tail->cpu_pauses, NULL);
	tm_family(&t, "milan_exporter_cpu_paused_seconds_total", "counter");
	tm_fixed(&t, tail->cpu_paused_ns, 9, NULL);
	tm_family(&t, "milan_exporter_snapshot_age_seconds", "gauge");
	tm_fixed(&t, tail->age_ns, 9, NULL);
	return t.failed ? 0u : t.len;
}
