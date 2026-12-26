// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_timing.c - the timing windows and fault records milan-mediad's media
// threads measure (src/media_tm.h): how much time a slot had left, how late
// its thread woke, the host's FIFO, the media clock's steps, a loop's work;
// and the first and last faults, each with the PDU it hit.
//
// A window is the newest 1 s or 5 s of whole 50 ms buckets. It is left out
// when there is none (a source just started, a clock step, a bucket missed),
// when it held no sample, and when its source stands still: a gap, never an
// old figure. Slack is time left: negative is late.

#include "tm_collect.h"

#include <stdio.h>

#include "tm_token.h"

#define SOURCE_STALE_NS 2000000000LL    // a source's newest bucket, 50 or 100 ms long, is older: it stands still

static const char *const window_names[MTM_WINDOWS] = {[MTM_1S] = "1s", [MTM_5S] = "5s"};

static const struct {
	const char *source;             // the label of its window's own figures
	const char *family;
	unsigned decimals;              // of the family's unit: 9, ns as seconds; 0, frames
	const char *labels;             // before "window", or ""
} sources[MTM_SOURCES] = {
	[MTM_TALKER_SLACK] = {"talker_slack", "milan_talker_slack_seconds", 9, ""},
	[MTM_TALKER_WAKE] = {"talker_wake", "milan_talker_wake_late_seconds", 9, ""},
	[MTM_TALKER_FIFO] = {"talker_fifo", "milan_talker_fifo_window_frames", 0, ""},
	[MTM_TALKER_WORK] = {"talker_work", "milan_loop_work_seconds", 9, "loop=\"talker\","},
	[MTM_CLOCK_ERROR] = {"media_clock", "milan_media_clock_error_seconds", 9, ""},
};

static const char *const fault_names[MTM_FAULT_KINDS] = {
	[MTM_LATE_SEND] = "late_send", [MTM_SKIPPED] = "skipped", [MTM_SEND_ERROR] = "send_error",
};

// ---- the windows ------------------------------------------------------------------------------

// A source that this run has: a loop's work only with the loops
static bool measured(const struct media_tm *m, unsigned k)
{
	return m->stat[k].end_ns != 0 && (k != MTM_TALKER_WORK || m->loops != 0u);
}

static bool moving(const struct tm_snap *s, unsigned k)
{
	int64_t end = s->timing.stat[k].end_ns;
	return measured(&s->timing, k) && end <= s->now_ns && s->now_ns - end <= SOURCE_STALE_NS;
}

// A window's least, greatest and mean. The mean of whole frames has three
// decimals of its own.
static void window_figures(struct tm_body *b, unsigned k, unsigned at, const struct mtm_window *w)
{
	const char *labels = sources[k].labels, *window = window_names[at];
	unsigned decimals = sources[k].decimals;
	int64_t mean_scale = decimals == 0u ? 1000 : 1;
	tm_fixed(b, w->min, decimals, "%swindow=\"%s\",stat=\"min\"", labels, window);
	tm_fixed(b, w->max, decimals, "%swindow=\"%s\",stat=\"max\"", labels, window);
	tm_fixed(b, w->sum * mean_scale / (int64_t)w->samples, decimals == 0u ? 3u : decimals,
		 "%swindow=\"%s\",stat=\"avg\"", labels, window);
}

static void windows(struct tm_body *b, const struct tm_snap *s)
{
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		tm_family(b, sources[k].family, "gauge");
		for (unsigned at = 0; moving(s, k) && at < MTM_WINDOWS; ++at) {
			const struct mtm_window *w = &s->timing.stat[k].window[at];
			if (w->length_us != 0u && w->samples != 0u) {
				window_figures(b, k, at, w);
			}
		}
	}
}

// What the figures stand on: each window's true length and its samples
static void window_grounds(struct tm_body *b, const struct tm_snap *s)
{
	tm_family(b, "milan_timing_window_seconds", "gauge");
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		for (unsigned at = 0; moving(s, k) && at < MTM_WINDOWS; ++at) {
			if (s->timing.stat[k].window[at].length_us != 0u) {
				tm_fixed(b, s->timing.stat[k].window[at].length_us, 6, "source=\"%s\",window=\"%s\"",
					 sources[k].source, window_names[at]);
			}
		}
	}
	tm_family(b, "milan_timing_window_samples", "gauge");
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		for (unsigned at = 0; moving(s, k) && at < MTM_WINDOWS; ++at) {
			if (s->timing.stat[k].window[at].length_us != 0u) {
				tm_u64(b, s->timing.stat[k].window[at].samples, "source=\"%s\",window=\"%s\"",
				       sources[k].source, window_names[at]);
			}
		}
	}
	tm_family(b, "milan_timing_age_seconds", "gauge");
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		if (measured(&s->timing, k) && s->timing.stat[k].end_ns <= s->now_ns) {
			tm_fixed(b, s->now_ns - s->timing.stat[k].end_ns, 9, "source=\"%s\"", sources[k].source);
		}
	}
}

static void source_counter(struct tm_body *b, const struct media_tm *m, const char *name,
			   uint64_t (*value)(const struct mtm_stat *))
{
	tm_family(b, name, "counter");
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		if (measured(m, k)) {
			tm_u64(b, value(&m->stat[k]), "source=\"%s\"", sources[k].source);
		}
	}
}

static uint64_t stat_samples(const struct mtm_stat *s) { return s->samples; }
static uint64_t stat_left_out(const struct mtm_stat *s) { return s->left_out; }
static uint64_t stat_missed(const struct mtm_stat *s) { return s->missed; }

// ---- the loop and the settings ----------------------------------------------------------------

// Threshold k can equal one before it: the slow pass's is a setting (AVB_LOOP_SLOW_US), the others are fixed
static bool threshold_repeats(const struct media_tm *m, unsigned k)
{
	for (unsigned before = 0; before < k; ++before) {
		if (m->over_ns[before] == m->over_ns[k]) {
			return true;
		}
	}
	return false;
}

static void loop_passes(struct tm_body *b, const struct media_tm *m)
{
	if (m->loops == 0u || m->over_ns[0] == 0) {
		return;                 // no loop, or one that counts nothing yet
	}
	tm_family(b, "milan_loop_passes_total", "counter");
	tm_u64(b, m->passes, "loop=\"talker\"");
	tm_family(b, "milan_loop_passes_over_total", "counter");
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		if (threshold_repeats(m, k)) {
			continue;
		}
		tm_u64(b, m->passes_over[k], "loop=\"talker\",threshold_us=\"%lld\"", (long long)m->over_ns[k] / 1000);
	}
}

static void settings(struct tm_body *b, const struct media_tm *m)
{
	tm_scalar_seconds(b, "milan_talker_lead_seconds", m->lead_ns);
	tm_scalar_seconds(b, "milan_talker_fixed_delay_seconds", m->fixed_delay_ns);
	tm_scalar_seconds(b, "milan_talker_late_limit_seconds", m->late_ns);
}

// ---- the faults -------------------------------------------------------------------------------

static void fault_counts(struct tm_body *b, const struct mtm_side *side)
{
	tm_family(b, "milan_talker_fault_slots_total", "counter");
	for (unsigned k = 0; k < MTM_FAULT_KINDS; ++k) {
		tm_u64(b, side->by_kind[k], "kind=\"%s\"", fault_names[k]);
	}
	uint64_t kept = side->delivered < 2u * MTM_KEPT ? side->delivered : 2u * MTM_KEPT;
	tm_family(b, "milan_fault_records_total", "counter");
	tm_u64(b, kept, "side=\"talker\",state=\"kept\"");
	tm_u64(b, side->delivered - kept, "side=\"talker\",state=\"left_out\"");
	tm_u64(b, side->not_delivered, "side=\"talker\",state=\"not_delivered\"");
}

// Kept record r: the first ones, then the last ones, oldest first. NULL: there
// is none. rank gets its label.
static const struct mtm_fault *record(const struct mtm_side *side, unsigned r, char rank[16])
{
	bool last = r >= MTM_KEPT;
	snprintf(rank, 16, "%s_%u", last ? "last" : "first", r % MTM_KEPT + 1u);
	if (r >= side->delivered) {
		return NULL;
	}
	return last ? &side->last[r - MTM_KEPT] : &side->first[r];
}

// One family with a sample of each record that has the field (enum MTM_HAVE_*,
// 0: every record has it)
static void record_family(struct tm_body *b, const struct mtm_side *side, const char *name, unsigned have,
			  unsigned decimals, int64_t (*value)(const struct mtm_fault *))
{
	tm_family(b, name, "gauge");
	for (unsigned r = 0; r < 2u * MTM_KEPT; ++r) {
		char rank[16];
		const struct mtm_fault *f = record(side, r, rank);
		if (f != NULL && (f->have & have) == have) {
			tm_fixed(b, value(f), decimals, "side=\"talker\",rank=\"%s\"", rank);
		}
	}
}

static int64_t fault_slack(const struct mtm_fault *f) { return f->slack_ns; }
static int64_t fault_wake(const struct mtm_fault *f) { return f->wake_late_ns; }
static int64_t fault_slots(const struct mtm_fault *f) { return f->slots; }
static int64_t fault_after_step(const struct mtm_fault *f) { return (f->have & MTM_AFTER_STEP) != 0u; }
static int64_t fault_seq(const struct mtm_fault *f) { return f->seq; }
static int64_t fault_time_s(const struct mtm_fault *f) { return f->presentation_ns / 1000000000; }
static int64_t fault_time_ns(const struct mtm_fault *f) { return f->presentation_ns % 1000000000; }

static void fault_kinds(struct tm_body *b, const struct mtm_side *side)
{
	tm_family(b, "milan_fault_kind", "gauge");
	for (unsigned r = 0; r < 2u * MTM_KEPT; ++r) {
		char rank[16];
		const struct mtm_fault *f = record(side, r, rank);
		for (unsigned k = 0; f != NULL && k < MTM_FAULT_KINDS; ++k) {
			if ((f->kinds & 1u << k) != 0u) {
				tm_u64(b, 1, "side=\"talker\",rank=\"%s\",kind=\"%s\"", rank, fault_names[k]);
			}
		}
	}
}

static void fault_ages(struct tm_body *b, const struct mtm_side *side, int64_t now_ns)
{
	tm_family(b, "milan_fault_age_seconds", "gauge");
	for (unsigned r = 0; r < 2u * MTM_KEPT; ++r) {
		char rank[16];
		const struct mtm_fault *f = record(side, r, rank);
		if (f != NULL && f->taken_ns <= now_ns) {
			tm_fixed(b, now_ns - f->taken_ns, 9, "side=\"talker\",rank=\"%s\"", rank);
		}
	}
}

// Which PDU: the same one in two boards' records has the same stream,
// presentation time and sequence number, was sent, and both clocks were sure.
// A double cannot hold that time in nanoseconds: it is given in two parts.
static void fault_pdus(struct tm_body *b, const struct mtm_side *side, bool identity)
{
	tm_family(b, "milan_fault_pdu_info", "gauge");
	for (unsigned r = 0; r < 2u * MTM_KEPT; ++r) {
		char rank[16], stream[TM_IDENTITY_TEXT];
		const struct mtm_fault *f = record(side, r, rank);
		if (f == NULL || (f->have & MTM_HAVE_PDU) == 0u) {
			continue;
		}
		tm_identity_text(stream, f->stream_id, identity);
		tm_u64(b, 1, "side=\"talker\",rank=\"%s\",index=\"%u\",stream=\"%s\",sent=\"%u\",time_sure=\"%u\"", rank,
		       f->index, stream, (f->have & MTM_SENT) != 0u, (f->have & MTM_TIME_SURE) != 0u);
	}
	record_family(b, side, "milan_fault_sequence", MTM_HAVE_PDU, 0, fault_seq);
	record_family(b, side, "milan_fault_presentation_seconds", MTM_HAVE_PDU, 0, fault_time_s);
	record_family(b, side, "milan_fault_presentation_nanoseconds", MTM_HAVE_PDU, 0, fault_time_ns);
}

static void faults(struct tm_body *b, const struct tm_snap *s, bool identity)
{
	const struct mtm_side *side = &s->timing.talker;
	fault_counts(b, side);
	fault_kinds(b, side);
	fault_ages(b, side, s->now_ns);
	record_family(b, side, "milan_fault_slack_seconds", MTM_HAVE_SLACK, 9, fault_slack);
	record_family(b, side, "milan_fault_wake_late_seconds", MTM_HAVE_WAKE, 9, fault_wake);
	record_family(b, side, "milan_fault_skipped_slots", 0, 0, fault_slots);
	record_family(b, side, "milan_fault_after_time_step", 0, 0, fault_after_step);
	fault_pdus(b, side, identity);
}

void tm_collect_timing(struct tm_body *b, const struct tm_snap *s, const struct tm_config *cfg)
{
	if (!s->up[TM_SRC_TIMING]) {
		return;
	}
	const struct media_tm *m = &s->timing;
	windows(b, s);
	window_grounds(b, s);
	source_counter(b, m, "milan_timing_samples_total", stat_samples);
	source_counter(b, m, "milan_timing_samples_left_out_total", stat_left_out);
	source_counter(b, m, "milan_timing_buckets_missed_total", stat_missed);
	loop_passes(b, m);
	settings(b, m);
	faults(b, s, cfg->identity);
}
