// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_timing.c - the timing windows and fault records milan-mediad's media
// threads measure (src/media_tm.h): how much time a slot, or a received PDU,
// had left, how late each thread was, the host's FIFO, the media clock's steps,
// a loop's work; each input's losses and late PDUs; and the first and last
// faults of the talker and of the listener, each with the PDU it hit.
//
// A window is made of the thread's reports, one every 50 ms, of the newest 1 s
// or 5 s. Reports that cannot be used (a clock step, another stream) are left
// out of it, and beside each window stands how much time it covers and how many
// were left out. There is none with under half of its time covered, without a
// sample, or when its source stands still: a gap, never an old figure. The page
// is read less often than a window is long, so windows do not join: the full
// history is in the totals and the fault records. Slack is time left: negative
// is late.

#include "tm_collect.h"

#include <stdio.h>
#include <string.h>

#include "tm_token.h"

_Static_assert(MTM_INPUTS == 4u, "a line of sources[] for each input");

#define SOURCE_STALE_NS 2000000000LL    // a source's newest report is older: it stands still

static const char *const window_names[MTM_WINDOWS] = {[MTM_1S] = "1s", [MTM_5S] = "5s"};

enum { MIN = 1, MAX = 2, AVG = 4, ALL = MIN | MAX | AVG };

static const struct {
	const char *source;             // the label of its window's own figures
	const char *family;
	unsigned decimals;              // of the family's unit: 9, ns as seconds; 0, frames
	const char *labels;             // before "window", or ""
	unsigned figures;               // those it measures (media_tm.h)
} sources[MTM_SOURCES] = {
	[MTM_TALKER_SLACK] = {"talker_slack", "milan_talker_slack_seconds", 9, "", ALL},
	[MTM_TALKER_WAKE] = {"talker_wake", "milan_talker_wake_late_seconds", 9, "", MAX},
	[MTM_TALKER_FIFO] = {"talker_fifo", "milan_talker_fifo_window_frames", 0, "", ALL},
	[MTM_TALKER_WORK] = {"talker_work", "milan_loop_work_seconds", 9, "loop=\"talker\",", ALL},
	[MTM_LISTENER_SLACK] = {"listener_slack_0", "milan_listener_slack_seconds", 9, "index=\"0\",", ALL},
	[MTM_LISTENER_SLACK + 1] = {"listener_slack_1", "milan_listener_slack_seconds", 9, "index=\"1\",", ALL},
	[MTM_LISTENER_SLACK + 2] = {"listener_slack_2", "milan_listener_slack_seconds", 9, "index=\"2\",", ALL},
	[MTM_LISTENER_SLACK + 3] = {"listener_slack_3", "milan_listener_slack_seconds", 9, "index=\"3\",", ALL},
	[MTM_LISTENER_DELAY] = {"listener_delay", "milan_listener_tick_to_drain_seconds", 9, "", MAX | AVG},
	[MTM_LISTENER_DRAIN] = {"listener_drain", "milan_listener_drain_frames", 0, "", ALL},
	[MTM_LISTENER_WORK] = {"listener_work", "milan_loop_work_seconds", 9, "loop=\"listener\",", ALL},
	[MTM_CLOCK_ERROR] = {"media_clock", "milan_media_clock_error_seconds", 9, "", ALL},
};

static const char *const fault_names[MTM_FAULT_KINDS] = {
	[MTM_LATE_SEND] = "late_send", [MTM_SKIPPED] = "skipped", [MTM_SEND_ERROR] = "send_error",
	[MTM_MISSING] = "missing", [MTM_BACK] = "back", [MTM_LATE] = "late", [MTM_EARLY] = "early", [MTM_STOPPED] = "stopped",
};

static const char *const test_names[MTM_LATE_TESTS] = {
	[MTM_TEST_HELD] = "held", [MTM_TEST_IDLE] = "idle", [MTM_TEST_SHORT] = "short_write",
};

static const char *const loop_names[MTM_LOOPS] = {[MTM_LOOP_TALKER] = "talker", [MTM_LOOP_LISTENER] = "listener"};

// ---- the windows ------------------------------------------------------------------------------

// Whether the listener reads its ring on a tick. On the packet socket it has
// none: no delay after it, and no count of what a pass found.
static bool ticks(const struct media_tm *m)
{
	return m->inputs != 0u && m->stat[MTM_LISTENER_DELAY].samples != 0u;
}

// A source that this run has: its thread runs, a loop's work only with the
// loops, a slack for each of its inputs, a delay only with a tick
static bool measured(const struct media_tm *m, unsigned k)
{
	if (m->stat[k].end_ns == 0 || ((k == MTM_TALKER_WORK || k == MTM_LISTENER_WORK) && m->loops == 0u)) {
		return false;
	}
	if (k < MTM_LISTENER_SLACK) {
		return m->talks != 0u;
	}
	if (k < MTM_LISTENER_SLACK + MTM_INPUTS) {
		return k - MTM_LISTENER_SLACK < m->inputs;
	}
	if (k == MTM_LISTENER_DELAY || k == MTM_LISTENER_DRAIN) {
		return ticks(m);
	}
	return k == MTM_CLOCK_ERROR || m->inputs != 0u;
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
	if ((sources[k].figures & MIN) != 0u) {
		tm_fixed(b, w->min, decimals, "%swindow=\"%s\",stat=\"min\"", labels, window);
	}
	if ((sources[k].figures & MAX) != 0u) {
		tm_fixed(b, w->max, decimals, "%swindow=\"%s\",stat=\"max\"", labels, window);
	}
	if ((sources[k].figures & AVG) != 0u) {
		tm_fixed(b, w->sum * mean_scale / (int64_t)w->samples, decimals == 0u ? 3u : decimals,
			 "%swindow=\"%s\",stat=\"avg\"", labels, window);
	}
}

static void source_windows(struct tm_body *b, const struct tm_snap *s, unsigned k)
{
	for (unsigned at = 0; moving(s, k) && at < MTM_WINDOWS; ++at) {
		const struct mtm_window *w = &s->timing.stat[k].window[at];
		if (w->covered_us != 0u && w->samples != 0u) {
			window_figures(b, k, at, w);
		}
	}
}

// Sources before k have its family
static bool family_seen(unsigned k)
{
	unsigned before = 0;
	while (before < k && strcmp(sources[before].family, sources[k].family) != 0) {
		before++;
	}
	return before < k;
}

// Family by family, since a page may not come back to one
static void windows(struct tm_body *b, const struct tm_snap *s)
{
	for (unsigned first = 0; first < MTM_SOURCES; ++first) {
		if (family_seen(first)) {
			continue;
		}
		tm_family(b, sources[first].family, "gauge");
		for (unsigned k = first; k < MTM_SOURCES; ++k) {
			if (strcmp(sources[k].family, sources[first].family) == 0) {
				source_windows(b, s, k);
			}
		}
	}
}

static void window_ground(struct tm_body *b, const struct tm_snap *s, const char *family, unsigned decimals,
			  int64_t (*value)(const struct mtm_window *))
{
	tm_family(b, family, "gauge");
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		for (unsigned at = 0; moving(s, k) && at < MTM_WINDOWS; ++at) {
			tm_fixed(b, value(&s->timing.stat[k].window[at]), decimals, "source=\"%s\",window=\"%s\"",
				 sources[k].source, window_names[at]);
		}
	}
}

static int64_t window_covered(const struct mtm_window *w) { return w->covered_us; }
static int64_t window_left_out(const struct mtm_window *w) { return w->left_out; }
static int64_t window_samples(const struct mtm_window *w) { return w->covered_us != 0u ? w->samples : 0u; }

// What the figures stand on, also where there is no window: 0 s covered, and why
static void window_grounds(struct tm_body *b, const struct tm_snap *s)
{
	window_ground(b, s, "milan_timing_window_covered_seconds", 6, window_covered);
	window_ground(b, s, "milan_timing_window_reports_left_out", 0, window_left_out);
	window_ground(b, s, "milan_timing_window_samples", 0, window_samples);
	tm_family(b, "milan_timing_age_seconds", "gauge");
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		if (measured(&s->timing, k) && s->timing.stat[k].end_ns != 0 && s->timing.stat[k].end_ns <= s->now_ns) {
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
static uint64_t stat_lost(const struct mtm_stat *s) { return s->lost; }

// ---- the loops and the settings ---------------------------------------------------------------

// Whether this run has the loop, and it counts already
static bool runs(const struct media_tm *m, unsigned loop)
{
	bool there = loop == MTM_LOOP_TALKER ? m->talks != 0u : m->inputs != 0u;
	return m->loops != 0u && there && m->loop[loop].over_ns[0] != 0;
}

// Threshold k can equal one before it: the slow pass's is a setting (AVB_LOOP_SLOW_US), the others are fixed
static bool threshold_repeats(const struct mtm_loop *l, unsigned k)
{
	for (unsigned before = 0; before < k; ++before) {
		if (l->over_ns[before] == l->over_ns[k]) {
			return true;
		}
	}
	return false;
}

static void loop_passes(struct tm_body *b, const struct media_tm *m)
{
	tm_family(b, "milan_loop_passes_total", "counter");
	for (unsigned l = 0; l < MTM_LOOPS; ++l) {
		if (runs(m, l)) {
			tm_u64(b, m->loop[l].passes, "loop=\"%s\"", loop_names[l]);
		}
	}
	tm_family(b, "milan_loop_passes_over_total", "counter");
	for (unsigned l = 0; l < MTM_LOOPS; ++l) {
		for (unsigned k = 0; runs(m, l) && k < MTM_OVER; ++k) {
			if (!threshold_repeats(&m->loop[l], k)) {
				tm_u64(b, m->loop[l].passes_over[k], "loop=\"%s\",threshold_us=\"%lld\"", loop_names[l],
				       (long long)m->loop[l].over_ns[k] / 1000);
			}
		}
	}
}

static void settings(struct tm_body *b, const struct media_tm *m)
{
	if (m->talks != 0u) {
		tm_scalar_seconds(b, "milan_talker_lead_seconds", m->lead_ns);
		tm_scalar_seconds(b, "milan_talker_fixed_delay_seconds", m->fixed_delay_ns);
		tm_scalar_seconds(b, "milan_talker_late_limit_seconds", m->late_ns);
	}
	if (m->inputs != 0u) {
		tm_scalar_seconds(b, "milan_listener_guard_seconds", m->guard_ns);
		tm_scalar_seconds(b, "milan_listener_stop_seconds", m->stop_ns);
	}
}

// ---- the inputs -------------------------------------------------------------------------------

static const struct {
	const char *family;
	const char *label;              // after "index", or ""
} counts[MTM_INPUT_COUNTS] = {
	[MTM_N_MISSING] = {"milan_listener_missing_sequence_numbers_total", ""},
	[MTM_N_BACK] = {"milan_listener_sequence_back_total", ""},
	[MTM_N_LATE_COVERS] = {"milan_listener_late_by_delay_total", ",delay=\"covers\""},
	[MTM_N_LATE_SHORT] = {"milan_listener_late_by_delay_total", ",delay=\"short\""},
	[MTM_N_LATE_UNKNOWN] = {"milan_listener_late_by_delay_total", ",delay=\"unknown\""},
	[MTM_N_TEST + MTM_TEST_HELD] = {"milan_listener_late_by_test_total", ",test=\"held\""},
	[MTM_N_TEST + MTM_TEST_IDLE] = {"milan_listener_late_by_test_total", ",test=\"idle\""},
	[MTM_N_TEST + MTM_TEST_SHORT] = {"milan_listener_late_by_test_total", ",test=\"short_write\""},
};

// The counts of one family are side by side
static void input_counts(struct tm_body *b, const struct media_tm *m)
{
	for (unsigned k = 0; k < MTM_INPUT_COUNTS; ++k) {
		if (k == 0u || strcmp(counts[k].family, counts[k - 1u].family) != 0) {
			tm_family(b, counts[k].family, "counter");
		}
		for (unsigned i = 0; i < m->inputs && i < MTM_INPUTS; ++i) {
			tm_u64(b, m->input[i][k], "index=\"%u\"%s", i, counts[k].label);
		}
	}
}

// ---- the faults -------------------------------------------------------------------------------

enum { TALKER, LISTENER, SIDES };

static const char *const side_names[SIDES] = {[TALKER] = "talker", [LISTENER] = "listener"};

// The side's faults, NULL when this run does not have it
static const struct mtm_side *side_of(const struct media_tm *m, unsigned side)
{
	if (side == TALKER) {
		return m->talks != 0u ? &m->talker : NULL;
	}
	return m->inputs != 0u ? &m->listener : NULL;
}

static void fault_counts(struct tm_body *b, const struct media_tm *m)
{
	tm_family(b, "milan_talker_fault_slots_total", "counter");
	for (unsigned k = 0; m->talks != 0u && k < MTM_TALKER_KINDS; ++k) {
		tm_u64(b, m->talker.by_kind[k], "kind=\"%s\"", fault_names[k]);
	}
	tm_family(b, "milan_listener_faults_total", "counter");
	for (unsigned k = MTM_TALKER_KINDS; m->inputs != 0u && k < MTM_FAULT_KINDS; ++k) {
		tm_u64(b, m->listener.by_kind[k], "kind=\"%s\"", fault_names[k]);
	}
	tm_family(b, "milan_fault_records_total", "counter");
	for (unsigned at = 0; at < SIDES; ++at) {
		const struct mtm_side *side = side_of(m, at);
		if (side == NULL) {
			continue;
		}
		uint64_t kept = side->delivered < 2u * MTM_KEPT ? side->delivered : 2u * MTM_KEPT;
		tm_u64(b, kept, "side=\"%s\",state=\"kept\"", side_names[at]);
		tm_u64(b, side->delivered - kept, "side=\"%s\",state=\"left_out\"", side_names[at]);
		tm_u64(b, side->not_delivered, "side=\"%s\",state=\"not_delivered\"", side_names[at]);
	}
}

#define RECORDS (SIDES * 2u * MTM_KEPT)

// Kept record r of both sides: of each the first ones, then the last ones,
// oldest first. NULL: there is none. `who` gets its labels.
static const struct mtm_fault *record(const struct media_tm *m, unsigned r, char who[48])
{
	const struct mtm_side *side = side_of(m, r / (2u * MTM_KEPT));
	const char *name = side_names[r / (2u * MTM_KEPT)];
	r %= 2u * MTM_KEPT;
	bool last = r >= MTM_KEPT;
	snprintf(who, 48, "side=\"%s\",rank=\"%s_%u\"", name, last ? "last" : "first", r % MTM_KEPT + 1u);
	if (side == NULL || r >= side->delivered) {
		return NULL;
	}
	return last ? &side->last[r - MTM_KEPT] : &side->first[r];
}

// One family with a sample of each record that has the field (MTM_HAVE_*)
static void record_family(struct tm_body *b, const struct media_tm *m, const char *name, unsigned have,
			  unsigned decimals, int64_t (*value)(const struct mtm_fault *))
{
	tm_family(b, name, "gauge");
	for (unsigned r = 0; r < RECORDS; ++r) {
		char who[48];
		const struct mtm_fault *f = record(m, r, who);
		if (f != NULL && (f->have & have) == have) {
			tm_fixed(b, value(f), decimals, "%s", who);
		}
	}
}

static int64_t fault_slack(const struct mtm_fault *f) { return f->slack_ns; }
static int64_t fault_wake(const struct mtm_fault *f) { return f->wake_late_ns; }
static int64_t fault_delay(const struct mtm_fault *f) { return f->delay_ns; }
static int64_t fault_deficit(const struct mtm_fault *f) { return f->deficit_ns; }
static int64_t fault_missed(const struct mtm_fault *f) { return f->missed; }
static int64_t fault_written(const struct mtm_fault *f) { return f->written; }
static int64_t fault_after_step(const struct mtm_fault *f) { return (f->have & MTM_AFTER_STEP) != 0u; }
static int64_t fault_seq(const struct mtm_fault *f) { return f->seq; }
static int64_t fault_last_seq(const struct mtm_fault *f) { return f->last_seq; }
static int64_t fault_time_s(const struct mtm_fault *f) { return f->presentation_ns / 1000000000; }
static int64_t fault_time_ns(const struct mtm_fault *f) { return f->presentation_ns % 1000000000; }

// A 1 for each bit of the record's that is set, by its name
static void record_bits(struct tm_body *b, const struct media_tm *m, const char *family, const char *label,
			const char *const *names, unsigned n, uint8_t (*bits)(const struct mtm_fault *))
{
	tm_family(b, family, "gauge");
	for (unsigned r = 0; r < RECORDS; ++r) {
		char who[48];
		const struct mtm_fault *f = record(m, r, who);
		for (unsigned k = 0; f != NULL && k < n; ++k) {
			if ((bits(f) & 1u << k) != 0u) {
				tm_u64(b, 1, "%s,%s=\"%s\"", who, label, names[k]);
			}
		}
	}
}

static uint8_t fault_kinds(const struct mtm_fault *f) { return f->kinds; }
static uint8_t fault_tests(const struct mtm_fault *f) { return f->tests; }

static void fault_ages(struct tm_body *b, const struct tm_snap *s)
{
	tm_family(b, "milan_fault_age_seconds", "gauge");
	for (unsigned r = 0; r < RECORDS; ++r) {
		char who[48];
		const struct mtm_fault *f = record(&s->timing, r, who);
		if (f != NULL && f->taken_ns <= s->now_ns) {
			tm_fixed(b, s->now_ns - f->taken_ns, 9, "%s", who);
		}
	}
}

// Which PDU: the same one in two boards' records has the same stream,
// presentation time and sequence number, the talker sent it, and both clocks
// were sure. Only the talker knows whether it was sent.
// A double cannot hold that time in nanoseconds: it is given in two parts.
static void fault_pdus(struct tm_body *b, const struct media_tm *m, bool identity)
{
	tm_family(b, "milan_fault_pdu_info", "gauge");
	for (unsigned r = 0; r < RECORDS; ++r) {
		char who[48], stream[TM_IDENTITY_TEXT];
		const struct mtm_fault *f = record(m, r, who);
		if (f == NULL || (f->have & MTM_HAVE_STREAM) == 0u) {
			continue;
		}
		tm_identity_text(stream, f->stream_id, identity);
		const char *sent = r >= 2u * MTM_KEPT ? "" : (f->have & MTM_SENT) != 0u ? ",sent=\"1\"" : ",sent=\"0\"";
		tm_u64(b, 1, "%s,index=\"%u\",stream=\"%s\"%s,time_sure=\"%u\"", who, f->index, stream, sent,
		       (f->have & MTM_TIME_SURE) != 0u);
	}
	record_family(b, m, "milan_fault_sequence", MTM_HAVE_PDU, 0, fault_seq);
	record_family(b, m, "milan_fault_last_sequence", MTM_HAVE_LAST_SEQ, 0, fault_last_seq);
	record_family(b, m, "milan_fault_presentation_seconds", MTM_HAVE_STAMP, 0, fault_time_s);
	record_family(b, m, "milan_fault_presentation_nanoseconds", MTM_HAVE_STAMP, 0, fault_time_ns);
}

// A talker's record always says how many slots were skipped, 0 also in a slot whose times a step took
static void skipped_slots(struct tm_body *b, const struct media_tm *m)
{
	tm_family(b, "milan_fault_skipped_slots", "gauge");
	for (unsigned r = 0; r < 2u * MTM_KEPT; ++r) {
		char who[48];
		const struct mtm_fault *f = record(m, r, who);
		if (f != NULL) {
			tm_fixed(b, f->missed, 0, "%s", who);
		}
	}
}

static void faults(struct tm_body *b, const struct tm_snap *s, bool identity)
{
	const struct media_tm *m = &s->timing;
	fault_counts(b, m);
	record_bits(b, m, "milan_fault_kind", "kind", fault_names, MTM_FAULT_KINDS, fault_kinds);
	fault_ages(b, s);
	record_family(b, m, "milan_fault_after_time_step", 0, 0, fault_after_step);
	record_family(b, m, "milan_fault_slack_seconds", MTM_HAVE_SLACK, 9, fault_slack);
	record_family(b, m, "milan_fault_wake_late_seconds", MTM_HAVE_WAKE, 9, fault_wake);
	skipped_slots(b, m);
	record_family(b, m, "milan_fault_tick_to_drain_seconds", MTM_HAVE_DELAY, 9, fault_delay);
	record_family(b, m, "milan_fault_deficit_seconds", MTM_HAVE_LATE, 9, fault_deficit);
	record_bits(b, m, "milan_fault_late_test", "test", test_names, MTM_LATE_TESTS, fault_tests);
	record_family(b, m, "milan_fault_frames_taken", MTM_HAVE_LATE, 0, fault_written);
	record_family(b, m, "milan_fault_missing_sequence_numbers", MTM_HAVE_LAST_SEQ, 0, fault_missed);
	fault_pdus(b, m, identity);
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
	source_counter(b, m, "milan_timing_reports_left_out_total", stat_left_out);
	source_counter(b, m, "milan_timing_reports_lost_total", stat_lost);
	loop_passes(b, m);
	settings(b, m);
	input_counts(b, m);
	faults(b, s, cfg->identity);
}
