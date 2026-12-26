// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm_print.c - the timing block as key=value lines (media_tm_print.h)

#include "media_tm_print.h"

#include <inttypes.h>
#include <stdbool.h>

#include "media_tm_names.h"

static const char *const input_count_names[MTM_INPUT_COUNTS] = {
	[MTM_N_MISSING] = "missing", [MTM_N_BACK] = "back", [MTM_N_LATE_COVERS] = "late_covers",
	[MTM_N_LATE_SHORT] = "late_short", [MTM_N_LATE_UNKNOWN] = "late_unknown", [MTM_N_TEST + MTM_TEST_HELD] = "held",
	[MTM_N_TEST + MTM_TEST_IDLE] = "idle", [MTM_N_TEST + MTM_TEST_SHORT] = "short_write", [MTM_N_PASS] = "passes_0",
	[MTM_N_PASS + 1] = "passes_1", [MTM_N_PASS + 2] = "passes_2", [MTM_N_PASS + 3] = "passes_3_or_more",
};

// A source's totals, then a line for each window it has now. A window without
// samples is left out: its figures would say nothing.
static void print_source(FILE *out, const struct mtm_stat *s, const char *name, int64_t now_ns)
{
	fprintf(out, "%s=samples:%" PRIu64 " left_out:%" PRIu64 " buckets_missed:%" PRIu64 " age_ns:%" PRId64 "\n", name,
		s->samples, s->left_out, s->missed, now_ns - s->end_ns);
	for (unsigned at = 0; at < MTM_WINDOWS; ++at) {
		const struct mtm_window *w = &s->window[at];
		if (w->length_us != 0u && w->samples != 0u) {
			fprintf(out, "%s_%s=min:%" PRId64 " avg:%" PRId64 " max:%" PRId64 " samples:%u length_us:%u\n", name,
				mtm_window_names[at], w->min, w->sum / (int64_t)w->samples, w->max, w->samples, w->length_us);
		}
	}
}

static void print_loop(FILE *out, const struct mtm_loop *l, const char *name)
{
	fprintf(out, "loop_%s=passes:%" PRIu64, name, l->passes);
	for (unsigned k = 0; k < MTM_OVER; ++k) {
		fprintf(out, " over_%" PRId64 "_ns:%" PRIu64, l->over_ns[k], l->passes_over[k]);
	}
	fprintf(out, "\n");
}

// The names of the bits set, with a comma between them
static void print_bits(FILE *out, const char *key, unsigned bits, const char *const *names, unsigned n)
{
	fprintf(out, " %s:", key);
	const char *comma = "";
	for (unsigned k = 0; k < n; ++k) {
		if ((bits & 1u << k) != 0u) {
			fprintf(out, "%s%s", comma, names[k]);
			comma = ",";
		}
	}
}

// Only the fields that the record has (MTM_HAVE_*)
static void print_fault(FILE *out, const struct mtm_fault *f, const char *side, const char *end, unsigned k, int64_t now_ns)
{
	fprintf(out, "%s_fault_%s_%u=age_ns:%" PRId64, side, end, k + 1u, now_ns - f->taken_ns);
	print_bits(out, "kinds", f->kinds, mtm_fault_names, MTM_FAULT_KINDS);
	fprintf(out, " after_time_step:%u", (f->have & MTM_AFTER_STEP) != 0u);
	if ((f->have & MTM_HAVE_STREAM) != 0u) {
		fprintf(out, " index:%u stream_id:%016" PRIx64, f->index, f->stream_id);
	}
	if ((f->have & MTM_HAVE_PDU) != 0u) {
		fprintf(out, " seq:%u sent:%u time_sure:%u", f->seq, (f->have & MTM_SENT) != 0u, (f->have & MTM_TIME_SURE) != 0u);
	}
	if ((f->have & MTM_HAVE_STAMP) != 0u) {
		fprintf(out, " presentation_ns:%" PRId64, f->presentation_ns);
	}
	if ((f->have & MTM_HAVE_SLACK) != 0u) {
		fprintf(out, " slack_ns:%" PRId64, f->slack_ns);
	}
	if ((f->have & MTM_HAVE_WAKE) != 0u) {
		fprintf(out, " wake_late_ns:%" PRId64, f->wake_late_ns);
	}
	if ((f->kinds & 1u << MTM_SKIPPED) != 0u) {
		fprintf(out, " skipped_slots:%u", f->missed);
	}
	if ((f->have & MTM_HAVE_DELAY) != 0u) {
		fprintf(out, " delay_ns:%" PRId64, f->delay_ns);
	}
	if ((f->have & MTM_HAVE_LAST_SEQ) != 0u) {
		fprintf(out, " last_seq:%u missing:%u", f->last_seq, f->missed);
	}
	if ((f->have & MTM_HAVE_LATE) != 0u) {
		fprintf(out, " deficit_ns:%" PRId64 " frames_taken:%d", f->deficit_ns, f->written);
		print_bits(out, "tests", f->tests, mtm_test_names, MTM_LATE_TESTS);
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
	fprintf(out, "records:%" PRIu64 " not_delivered:%" PRIu64 "\n", s->delivered, s->not_delivered);
	for (unsigned k = 0; k < 2u * MTM_KEPT && k < s->delivered; ++k) {
		bool last = k >= MTM_KEPT;
		print_fault(out, last ? &s->last[k - MTM_KEPT] : &s->first[k], name, last ? "last" : "first", k % MTM_KEPT, now_ns);
	}
}

void media_tm_print(FILE *out, const struct media_tm *m, int64_t now_ns)
{
	fprintf(out, "timing_writer_pid=%u\ntiming_age_ns=%" PRId64 "\nloops=%u\ntalks=%u\ninputs=%u\n", m->writer_pid,
		now_ns - m->published_ns, m->loops, m->talks, m->inputs);
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		if (m->stat[k].end_ns != 0) {
			print_source(out, &m->stat[k], mtm_source_names[k], now_ns);
		}
	}
	if (m->talks != 0u) {
		fprintf(out, "talker_settings=lead_ns:%" PRId64 " fixed_delay_ns:%" PRId64 " late_ns:%" PRId64 "\n", m->lead_ns,
			m->fixed_delay_ns, m->late_ns);
		if (m->loops != 0u) {
			print_loop(out, &m->loop[MTM_LOOP_TALKER], mtm_loop_names[MTM_LOOP_TALKER]);
		}
		print_side(out, &m->talker, "talker", 0, MTM_TALKER_KINDS, now_ns);
	}
	if (m->inputs != 0u) {
		fprintf(out, "listener_settings=guard_ns:%" PRId64 " stop_ns:%" PRId64 "\n", m->guard_ns, m->stop_ns);
		if (m->loops != 0u) {
			print_loop(out, &m->loop[MTM_LOOP_LISTENER], mtm_loop_names[MTM_LOOP_LISTENER]);
		}
		for (unsigned i = 0; i < m->inputs && i < MTM_INPUTS; ++i) {
			fprintf(out, "input%u=", i);
			for (unsigned k = 0; k < MTM_INPUT_COUNTS; ++k) {
				fprintf(out, "%s%s:%" PRIu64, k == 0u ? "" : " ", input_count_names[k], m->input[i][k]);
			}
			fprintf(out, "\n");
		}
		print_side(out, &m->listener, "listener", MTM_TALKER_KINDS, MTM_FAULT_KINDS, now_ns);
	}
}
