// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm_print.c - the timing block as key=value lines (media_tm_print.h)

#include "media_tm_print.h"

#include <inttypes.h>
#include <stdbool.h>

#include "media_tm_names.h"
#include "media_tm_read.h"

static const char *const input_count_names[MTM_INPUT_COUNTS] = {
	[MTM_N_MISSING] = "missing", [MTM_N_BACK] = "back", [MTM_N_LATE_COVERS] = "late_covers",
	[MTM_N_LATE_SHORT] = "late_short", [MTM_N_LATE_UNKNOWN] = "late_unknown", [MTM_N_TEST + MTM_TEST_HELD] = "held",
	[MTM_N_TEST + MTM_TEST_IDLE] = "idle", [MTM_N_TEST + MTM_TEST_SHORT] = "short_write",
};

// How long ago `at` was. No field when it is no time that was
static void print_age(FILE *out, int64_t at, int64_t now_ns)
{
	if (media_tm_past(at, now_ns)) {
		fprintf(out, " age_ns:%" PRId64, now_ns - at);
	}
}

// A count's mean has three decimals of its own, that of times is a whole ns
static void print_mean(FILE *out, const struct mtm_window *w, unsigned source)
{
	if (media_tm_is_count(source)) {
		int64_t mean = media_tm_mean(w, 1000);
		uint64_t size = mean < 0 ? (uint64_t)0 - (uint64_t)mean : (uint64_t)mean;
		fprintf(out, "avg:%s%" PRIu64 ".%03u ", mean < 0 ? "-" : "", size / 1000u, (unsigned)(size % 1000u));
	} else {
		fprintf(out, "avg:%" PRId64 " ", media_tm_mean(w, 1));
	}
}

// The figures the source measures, when there are any, and what they stand on: without figures that says why
static void print_window(FILE *out, const struct mtm_window *w, unsigned source, unsigned at)
{
	fprintf(out, "%s_%s=", mtm_source_names[source], mtm_window_names[at]);
	bool filled = media_tm_filled(w);
	if (filled && media_tm_measures(source, MEDIA_TM_MIN)) {
		fprintf(out, "min:%" PRId64 " ", w->min);
	}
	if (filled && media_tm_measures(source, MEDIA_TM_AVG)) {
		print_mean(out, w, source);
	}
	if (filled && media_tm_measures(source, MEDIA_TM_MAX)) {
		fprintf(out, "max:%" PRId64 " ", w->max);
	}
	fprintf(out, "samples:%u covered_us:%u reports_left_out:%u\n", filled ? w->samples : 0u, w->covered_us, w->left_out);
}

// A source's totals, then a line for each window while it still reports
static void print_source(FILE *out, const struct media_tm *m, unsigned source, int64_t now_ns)
{
	const struct mtm_stat *s = &m->stat[source];
	fprintf(out, "%s=samples:%" PRIu64 " reports_left_out:%" PRIu64 " records_lost:%" PRIu64, mtm_source_names[source],
		s->samples, s->left_out, s->lost);
	print_age(out, s->end_ns, now_ns);
	fprintf(out, "\n");
	for (unsigned at = 0; media_tm_moving(m, source, now_ns) && at < MTM_WINDOWS; ++at) {
		print_window(out, &s->window[at], source, at);
	}
}

static void print_loop(FILE *out, const struct media_tm *m, unsigned loop)
{
	const struct mtm_loop *l = &m->loop[loop];
	if (!media_tm_loop_runs(m, loop)) {
		return;
	}
	fprintf(out, "loop_%s=passes:%" PRIu64, mtm_loop_names[loop], l->passes);
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		if (!media_tm_threshold_repeats(l, k)) {
			fprintf(out, " over_%" PRId64 "_ns:%" PRIu64, l->over_ns[k], l->passes_over[k]);
		}
	}
	fprintf(out, "\n");
}

static void print_input(FILE *out, const struct media_tm *m, unsigned input)
{
	fprintf(out, "input%u=", input);
	for (unsigned k = 0; k < MTM_INPUT_COUNTS; ++k) {
		fprintf(out, "%s%s:%" PRIu64, k == 0u ? "" : " ", input_count_names[k], m->input[input][k]);
	}
	fprintf(out, "\n");
}

// The names of the bits set, with a comma between them
static void print_bits(FILE *out, const char *key, unsigned bits, const char *const *names, unsigned n)
{
	fprintf(out, "%s:", key);
	const char *comma = "";
	for (unsigned k = 0; k < n; ++k) {
		if ((bits & 1u << k) != 0u) {
			fprintf(out, "%s%s", comma, names[k]);
			comma = ",";
		}
	}
}

// Which packet it was. A talker's record is of a slot, so it names no input and no sequence number
static void print_pdu(FILE *out, const struct mtm_fault *f)
{
	if ((f->have & MTM_HAVE_PDU) != 0u) {
		fprintf(out, " input:%u seq:%u", f->index, f->seq);
	}
	fprintf(out, " time_sure:%u", (f->have & MTM_TIME_SURE) != 0u);
	if ((f->have & MTM_HAVE_STAMP) != 0u) {
		fprintf(out, " presentation_ns:%" PRId64, f->presentation_ns);
	}
}

// Only the fields that the record has (MTM_HAVE_*)
static void print_fault(FILE *out, const struct mtm_fault *f, bool talker, int64_t now_ns)
{
	print_bits(out, "kinds", f->kinds, mtm_fault_names, MTM_FAULT_KINDS);
	print_age(out, f->taken_ns, now_ns);
	fprintf(out, " after_time_step:%u", (f->have & MTM_AFTER_STEP) != 0u);
	print_pdu(out, f);
	if ((f->have & MTM_HAVE_SLACK) != 0u) {
		fprintf(out, " slack_ns:%" PRId64, f->slack_ns);
	}
	if ((f->have & MTM_HAVE_WAKE) != 0u) {
		fprintf(out, " wake_late_ns:%" PRId64, f->wake_late_ns);
	}
	if (talker) {
		fprintf(out, " skipped_slots:%u", f->missed);
	}
	if ((f->have & MTM_HAVE_DELAY) != 0u) {
		fprintf(out, " tick_to_drain_ns:%" PRId64, f->delay_ns);
	}
	if ((f->have & MTM_HAVE_LAST_SEQ) != 0u) {
		fprintf(out, " last_seq:%u missing:%u", f->last_seq, f->missed);
	}
	if ((f->have & MTM_HAVE_LATE) != 0u) {
		fprintf(out, " deficit_ns:%" PRId64 " frames_taken:%d", f->deficit_ns, f->written);
		print_bits(out, " tests", f->tests, mtm_test_names, MTM_LATE_TESTS);
	}
	fprintf(out, "\n");
}

// The side's counts of its own kinds, first to end - 1, then its kept records
static void print_side(FILE *out, const struct mtm_side *s, const char *name, unsigned first, unsigned end, int64_t now_ns)
{
	fprintf(out, "%s_faults=", name);
	for (unsigned k = first; k < end; ++k) {
		fprintf(out, "%s:%" PRIu64 " ", mtm_fault_names[k], s->by_kind[k]);
	}
	fprintf(out, "records:%" PRIu64 "\n", s->found);
	for (unsigned k = 0; k < 2u * MTM_KEPT && k < s->found; ++k) {
		bool last = k >= MTM_KEPT;
		fprintf(out, "%s_fault_%s_%u=", name, last ? "last" : "first", k % MTM_KEPT + 1u);
		print_fault(out, last ? &s->last[k - MTM_KEPT] : &s->first[k], first == 0u, now_ns);
	}
}

void media_tm_print(FILE *out, const struct media_tm *m, int64_t now_ns)
{
	fprintf(out, "timing_writer_pid=%u\ntiming_age_ns=%" PRId64 "\nloops=%u\ntalks=%u\ninputs=%u\n", m->writer_pid,
		now_ns - m->published_ns, m->loops, m->talks, m->inputs);
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		if (media_tm_measured(m, k)) {
			print_source(out, m, k, now_ns);
		}
	}
	if (m->talks != 0u) {
		fprintf(out, "talker_settings=lead_ns:%" PRId64 " fixed_delay_ns:%" PRId64 " late_ns:%" PRId64 "\n", m->lead_ns,
			m->fixed_delay_ns, m->late_ns);
		print_loop(out, m, MTM_LOOP_TALKER);
		print_side(out, &m->talker, "talker", 0, MTM_TALKER_KINDS, now_ns);
	}
	if (m->inputs != 0u) {
		fprintf(out, "listener_settings=guard_ns:%" PRId64 " early_ns:%" PRId64 "\n", m->guard_ns, m->early_ns);
		print_loop(out, m, MTM_LOOP_LISTENER);
		for (unsigned i = 0; i < m->inputs && i < MTM_INPUTS; ++i) {
			print_input(out, m, i);
		}
		print_side(out, &m->listener, "listener", MTM_TALKER_KINDS, MTM_FAULT_KINDS, now_ns);
		fprintf(out, "listener_unseen_pdus=%" PRIu64 "\n", m->listener.unseen);
	}
}
