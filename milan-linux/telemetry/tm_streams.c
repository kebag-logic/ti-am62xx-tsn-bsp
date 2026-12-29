// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_streams.c - the streams as a controller sees them (catalogue 2.3, 2.4):
// the Milan counters GET_COUNTERS serves, and the binding, format, SRP, MAAP
// and clock source state the control plane publishes in the datapath block.
//
// The counters follow the rules GET_COUNTERS follows (src/aecp_far.c):
// only quadlets marked valid are shown, never a zero for an absent one, and
// a STREAM_INPUT's counters that still belong to the previous binding read
// zero until milan-mediad has cleared them (Milan v1.2 5.3.8.10).

#include "tm_collect.h"

#include <stdio.h>

#include "tm_token.h"

// Label text of each quadlet (media.h; Milan v1.2 Tables 5.16 and 5.17).
// NULL: a quadlet the table leaves unused.
static const char *const input_counter_names[MILAN_COUNTERS] = {
	"MEDIA_LOCKED", "MEDIA_UNLOCKED", "STREAM_INTERRUPTED", "SEQ_NUM_MISMATCH", "MEDIA_RESET",
	"TIMESTAMP_UNCERTAIN", NULL, NULL, "UNSUPPORTED_FORMAT", "LATE_TIMESTAMP", "EARLY_TIMESTAMP", "FRAMES_RX",
};
static const char *const output_counter_names[MILAN_COUNTERS] = {
	"STREAM_START", "STREAM_STOP", "MEDIA_RESET", "TIMESTAMP_UNCERTAIN", "FRAMES_TX",
};

// ---- the Milan counters -----------------------------------------------------------------

// Which media program counts which stream (as src/aecp_far.c): the AAF
// streams first, then the CRF stream after them. NULL: none counts it.
static const struct milan_counters *input_counters(const struct milan_media *m, unsigned index)
{
	if (index < m->n_listeners && index < MILAN_MEDIA_MAX_AAF) {
		return &m->listener[index].milan;
	}
	return index == m->n_listeners ? &m->crf.milan : NULL;
}

static const struct milan_counters *output_counters(const struct milan_media *m, unsigned index)
{
	if (index < m->n_talkers && index < MILAN_MEDIA_MAX_AAF) {
		return &m->talker[index].milan;
	}
	return index == m->n_talkers ? &m->crf_tx.milan : NULL;
}

// True while the counters belong to the input's current binding. Without a
// current datapath block they are taken as they are, as GET_COUNTERS does.
static bool current_binding(const struct tm_snap *s, const struct milan_counters *c, unsigned sink)
{
	if (!s->up[TM_SRC_DATAPATH] || sink >= s->dp.n_sinks || sink >= MILAN_DP_MAX_SINKS) {
		return true;
	}
	return s->dp.sinks[sink].binds == c->binds;
}

static void input_counter_family(struct tm_body *b, const struct tm_snap *s)
{
	tm_family(b, "milan_stream_input_counter_total", "counter");
	for (unsigned k = 0; k <= MILAN_MEDIA_MAX_AAF; ++k) {
		const struct milan_counters *c = input_counters(&s->media, k);
		if (c == NULL) {
			continue;
		}
		bool current = current_binding(s, c, k);
		for (unsigned q = 0; q < MILAN_COUNTERS; ++q) {
			if ((c->valid & (1u << q)) && input_counter_names[q] != NULL) {
				tm_u64(b, current ? c->value[q] : 0u, "index=\"%u\",counter=\"%s\"", k,
				       input_counter_names[q]);
			}
		}
	}
}

static void output_counter_family(struct tm_body *b, const struct tm_snap *s)
{
	tm_family(b, "milan_stream_output_counter_total", "counter");
	for (unsigned k = 0; k <= MILAN_MEDIA_MAX_AAF; ++k) {
		const struct milan_counters *c = output_counters(&s->media, k);
		if (c == NULL) {
			continue;
		}
		for (unsigned q = 0; q < MILAN_COUNTERS; ++q) {
			if ((c->valid & (1u << q)) && output_counter_names[q] != NULL) {
				tm_u64(b, c->value[q], "index=\"%u\",counter=\"%s\"", k, output_counter_names[q]);
			}
		}
	}
}

static void valid_family(struct tm_body *b, const struct tm_snap *s)
{
	tm_family(b, "milan_stream_counters_valid", "gauge");
	for (unsigned k = 0; k <= MILAN_MEDIA_MAX_AAF; ++k) {
		const struct milan_counters *c = input_counters(&s->media, k);
		if (c != NULL) {
			tm_u64(b, c->valid, "descriptor=\"STREAM_INPUT\",index=\"%u\"", k);
		}
	}
	for (unsigned k = 0; k <= MILAN_MEDIA_MAX_AAF; ++k) {
		const struct milan_counters *c = output_counters(&s->media, k);
		if (c != NULL) {
			tm_u64(b, c->valid, "descriptor=\"STREAM_OUTPUT\",index=\"%u\"", k);
		}
	}
}

// The presentation time offset each output stamps (Milan v1.2 5.3.7.6).
static void pto_family(struct tm_body *b, const struct milan_media *m)
{
	tm_family(b, "milan_stream_output_pto_seconds", "gauge");
	for (unsigned k = 0; k < m->n_talkers && k < MILAN_MEDIA_MAX_AAF; ++k) {
		tm_fixed(b, m->talker[k].pto_ns, 9, "index=\"%u\"", k);
	}
	tm_fixed(b, m->crf_tx_pto_ns, 9, "index=\"%u\"", m->n_talkers);
}

// ---- the datapath block ------------------------------------------------------------------

static unsigned n_sinks(const struct milan_dp *dp)
{
	return dp->n_sinks < MILAN_DP_MAX_SINKS ? dp->n_sinks : MILAN_DP_MAX_SINKS;
}

static unsigned n_sources(const struct milan_dp *dp)
{
	return dp->n_sources < MILAN_DP_MAX_SOURCES ? dp->n_sources : MILAN_DP_MAX_SOURCES;
}

// A STREAM_INPUT's binding (Milan v1.2 5.3.8.2, 5.3.8.7). Field offsets are
// read through accessors so each family is one loop.
static void sink_family(struct tm_body *b, const struct milan_dp *dp, const char *name, const char *type,
			uint64_t (*value)(const struct milan_dp_sink *))
{
	tm_family(b, name, type);
	for (unsigned k = 0; k < n_sinks(dp); ++k) {
		tm_u64(b, value(&dp->sinks[k]), "index=\"%u\"", k);
	}
}

static uint64_t sink_bound(const struct milan_dp_sink *k) { return k->bound; }
static uint64_t sink_listening(const struct milan_dp_sink *k) { return k->listening; }
static uint64_t sink_started(const struct milan_dp_sink *k) { return k->started; }
static uint64_t sink_binds(const struct milan_dp_sink *k) { return k->binds; }

static void source_family(struct tm_body *b, const struct milan_dp *dp, const char *name,
			  uint64_t (*value)(const struct milan_dp_source *))
{
	tm_family(b, name, "gauge");
	for (unsigned k = 0; k < n_sources(dp); ++k) {
		tm_u64(b, value(&dp->sources[k]), "index=\"%u\"", k);
	}
}

static uint64_t source_declared(const struct milan_dp_source *s) { return s->declared; }
static uint64_t source_licensed(const struct milan_dp_source *s) { return s->licensed; }
static uint64_t source_reserved_bps(const struct milan_dp_source *s)
{
	return (uint64_t)s->reserved_octets * MILAN_DP_CLASS_A_BPS_PER_OCTET;
}
static uint64_t source_dest_valid(const struct milan_dp_source *s) { return s->dest_mac_valid; }

// The input's format (Milan v1.2 5.4.2.7) and the talker it is bound to, as
// a token: "it changed" without the stream ID.
static void sink_info(struct tm_body *b, const struct milan_dp *dp, bool identity)
{
	tm_family(b, "milan_stream_input_format_info", "gauge");
	for (unsigned k = 0; k < n_sinks(dp); ++k) {
		tm_u64(b, 1, "index=\"%u\",format=\"%016llx\"", k, (unsigned long long)dp->sinks[k].format);
	}
	tm_family(b, "milan_stream_input_talker_info", "gauge");
	for (unsigned k = 0; k < n_sinks(dp); ++k) {
		if (dp->sinks[k].stream_id == 0u) {
			continue;               // no talker: no identity to show
		}
		char talker[TM_IDENTITY_TEXT];
		tm_identity_text(talker, dp->sinks[k].stream_id, identity);
		tm_u64(b, 1, "index=\"%u\",talker=\"%s\"", k, talker);
	}
}

// SRP's SR class Domain (IEEE 802.1Q-2018 35.2.2.8.7), MAAP, the clock source
// and the class A idle slope SRP set for the shaper (34.3).
static void interface_state(struct tm_body *b, const struct milan_dp *dp)
{
	tm_scalar_u64(b, "milan_srp_enabled", "gauge", dp->srp);
	tm_family(b, "milan_srp_domain_info", "gauge");
	tm_u64(b, 1, "vid=\"%u\",priority=\"%u\",adopted=\"%u\"", dp->sr_vid, dp->sr_priority, dp->sr_adopted);
	tm_scalar_u64(b, "milan_maap_valid", "gauge", dp->maap_valid);
	tm_scalar_u64(b, "milan_maap_count", "gauge", dp->maap_count);
	tm_scalar_u64(b, "milan_clock_source", "gauge", dp->clock_source);
	tm_scalar_u64(b, "milan_clock_source_changes_total", "counter", dp->clock_changes);
	tm_scalar_u64(b, "milan_map_changes_total", "counter", dp->map_seq);
	tm_scalar_u64(b, "milan_class_a_idle_slope_bits_per_second", "gauge", dp->idle_slope_bps);
}

void tm_collect_streams(struct tm_body *b, const struct tm_snap *s, const struct tm_config *cfg)
{
	if (s->up[TM_SRC_MEDIA]) {
		input_counter_family(b, s);
		output_counter_family(b, s);
		valid_family(b, s);
		pto_family(b, &s->media);
	}
	if (!s->up[TM_SRC_DATAPATH]) {
		return;
	}
	const struct milan_dp *dp = &s->dp;
	sink_family(b, dp, "milan_stream_input_binds_total", "counter", sink_binds);
	sink_family(b, dp, "milan_stream_input_bound", "gauge", sink_bound);
	sink_family(b, dp, "milan_stream_input_listening", "gauge", sink_listening);
	sink_family(b, dp, "milan_stream_input_started", "gauge", sink_started);
	sink_info(b, dp, cfg->identity);
	source_family(b, dp, "milan_stream_output_declared", source_declared);
	source_family(b, dp, "milan_stream_output_licensed", source_licensed);
	source_family(b, dp, "milan_stream_output_reserved_bits_per_second", source_reserved_bps);
	source_family(b, dp, "milan_stream_output_dest_valid", source_dest_valid);
	interface_state(b, dp);
}
