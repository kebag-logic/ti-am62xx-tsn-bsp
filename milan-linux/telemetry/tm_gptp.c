// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_gptp.c - the gPTP families (catalogue 2.2): flexptpd's port, servo and
// message counters from its status block (src/gptp_shm.h), the values a
// controller reads with GET_AVB_INFO, and the PHC model milan-mediad keeps.

#include "tm_collect.h"
#include "tm_token.h"

// The double gauges: flexptpd's rate ratios and tuning.
static void one_f64(struct tm_body *b, const char *name, double value)
{
	tm_family(b, name, "gauge");
	tm_f64(b, value, NULL);
}

static void port(struct tm_body *b, const struct gptp_status *g)
{
	tm_scalar_u64(b, "milan_gptp_port_state", "gauge", g->port_state);   // enum gptp_port_state
	tm_scalar_u64(b, "milan_gptp_link_up", "gauge", g->link_up);
	tm_scalar_u64(b, "milan_gptp_as_capable", "gauge", g->as_capable);
	tm_scalar_u64(b, "milan_gptp_gm_present", "gauge", g->gm_present);
	tm_scalar_u64(b, "milan_gptp_locked", "gauge", g->locked);
}

static void servo(struct tm_body *b, const struct gptp_status *g)
{
	tm_scalar_seconds(b, "milan_gptp_offset_seconds", g->time_error_ns);
	tm_scalar_seconds(b, "milan_gptp_path_delay_seconds", g->mean_link_delay_ns);
	one_f64(b, "milan_gptp_neighbor_rate_ratio", g->neighbor_rate_ratio);
	one_f64(b, "milan_gptp_rate_ratio", g->rate_ratio);
	one_f64(b, "milan_gptp_tuning_ppb", g->tuning_ppb);
}

// The grandmaster as a token by default (tm_token.h); is_self compares the
// identities on the board, so it needs no identity on the page.
static void grandmaster(struct tm_body *b, const struct gptp_status *g, bool identity)
{
	char gm[TM_IDENTITY_TEXT];
	uint64_t id = gptp_status_grandmaster(g);
	tm_identity_text(gm, id, identity);
	tm_family(b, "milan_gptp_gm_info", "gauge");
	tm_u64(b, 1, "gm=\"%s\"", gm);
	tm_scalar_u64(b, "milan_gptp_gm_is_self", "gauge", id == g->own_identity);
	tm_scalar_u64(b, "milan_gptp_gm_changes_total", "counter", g->gm_changes);
	tm_scalar_u64(b, "milan_gptp_steps_removed", "gauge", g->steps_removed);
	// the path's identities stay on the board; its length tells the hops
	tm_scalar_u64(b, "milan_gptp_path_trace_length", "gauge", g->path_trace_n);
}

static void messages(struct tm_body *b, const struct gptp_status *g)
{
	tm_scalar_u64(b, "milan_gptp_sync_rx_total", "counter", g->sync_rx);
	tm_scalar_u64(b, "milan_gptp_sync_timeouts_total", "counter", g->sync_timeouts);
	tm_scalar_u64(b, "milan_gptp_announce_rx_total", "counter", g->announce_rx);
	tm_scalar_u64(b, "milan_gptp_announce_timeouts_total", "counter", g->announce_timeouts);
	tm_scalar_u64(b, "milan_gptp_pdelay_lost_total", "counter", g->pdelay_lost);
	tm_scalar_u64(b, "milan_gptp_pdelay_multiple_total", "counter", g->pdelay_multiple);
	tm_scalar_u64(b, "milan_gptp_tx_timestamps_lost_total", "counter", g->tx_timestamps_lost);
	tm_scalar_u64(b, "milan_gptp_updates_total", "counter", g->updates);
}

void tm_collect_gptp(struct tm_body *b, const struct tm_snap *s, const struct tm_config *cfg)
{
	if (s->up[TM_SRC_GPTP]) {
		const struct gptp_status *g = &s->gptp;
		port(b, g);
		servo(b, g);
		grandmaster(b, g, cfg->identity);
		messages(b, g);
		// the header counts +1 as a step begins and +1 once it is done
		// (gptp_shm.h): the steps done are half of it, rounded down
		tm_scalar_u64(b, "milan_gptp_phc_steps_total", "counter", s->gptp_steps / 2u);
	}
	// milan-mediad's model of the PHC against CLOCK_MONOTONIC_RAW (media.h)
	if (s->up[TM_SRC_MEDIA] && s->media.gptp_calibrated) {
		tm_scalar_i64(b, "milan_gptp_phc_rate_ppb", s->media.gptp_rate_ppb);
		tm_scalar_seconds(b, "milan_gptp_phc_residual_seconds", s->media.gptp_residual_ns);
	}
}
