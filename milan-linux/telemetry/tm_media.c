// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_media.c - the media plane's own report (catalogue 2.6): the talkers'
// USB side and slots, the listeners' alignment, the playout to the gadget,
// the lifetime media events, lock state and the media clock. All of it is
// the media block milan-mediad's main thread writes (src/media.h); nothing
// here touches a media thread.
//
// Index is the stream: talker k is STREAM_OUTPUT k, listener k STREAM_INPUT k,
// and the CRF input the STREAM_INPUT after the AAF inputs.
//
// A figure is shown only with evidence that something was measured, else it
// is left out: a gap in the graph, never a 0. A media thread starts each
// report interval's minimum at INT32_MAX: one still there had no sample, and
// neither did the maximum and average beside it. A thread that never ran
// leaves zeros, and one that stopped leaves its last interval: each figure
// below names what tells them from a reading.

#include "tm_collect.h"

#include "media_mode.h"
#include "uncertain.h"

static bool sampled(int32_t interval_min)
{
	return interval_min != INT32_MAX;
}

static unsigned n_talkers(const struct milan_media *m)
{
	return m->n_talkers < MILAN_MEDIA_MAX_AAF ? m->n_talkers : MILAN_MEDIA_MAX_AAF;
}

static unsigned n_listeners(const struct milan_media *m)
{
	return m->n_listeners < MILAN_MEDIA_MAX_AAF ? m->n_listeners : MILAN_MEDIA_MAX_AAF;
}

// Whether the diagnostics are on. Without them nothing counts the late slots,
// the lifetime events and the least and greatest of an interval: their fields
// hold a 0 or a sentinel that nobody measured.
static bool diagnosed(const struct milan_media *m)
{
	return m->diag_start_ns != 0u;
}

// ---- talkers -----------------------------------------------------------------------------

static void talker_counter(struct tm_body *b, const struct milan_media *m, const char *name,
			   uint64_t (*value)(const struct milan_media_talker *))
{
	tm_family(b, name, "counter");
	for (unsigned k = 0; k < n_talkers(m); ++k) {
		tm_u64(b, value(&m->talker[k]), "index=\"%u\"", k);
	}
}

static uint64_t t_underruns(const struct milan_media_talker *t) { return t->underruns; }
static uint64_t t_overruns(const struct milan_media_talker *t) { return t->overruns; }
static uint64_t t_late(const struct milan_media_talker *t) { return t->late; }
static uint64_t t_skipped(const struct milan_media_talker *t) { return t->skipped; }
static uint64_t t_send_errors(const struct milan_media_talker *t) { return t->send_errors; }

// The sends the kernel refused, each output's own: the CRF output's too, once
// a talker with one counts it.
static void send_errors(struct tm_body *b, const struct milan_media *m)
{
	talker_counter(b, m, "milan_talker_send_errors_total", t_send_errors);
	if (m->crf_tx.milan.valid != 0u) {
		tm_u64(b, m->crf_tx.send_errors, "index=\"%u\"", m->n_talkers);
	}
}

// Whether the talker's slots ever ran. One thread sends for every output, so
// one that streams, or one slot sent late, shows it. So do extrema that are
// not 0: a run starts its first interval with them at the sentinels, and the
// slots can run without a stream (talker.h run_always).
static bool slots_ran(const struct milan_media *m)
{
	bool ran = m->crf_tx.active;
	for (unsigned k = 0; k < n_talkers(m); ++k) {
		const struct milan_media_talker *t = &m->talker[k];
		ran |= t->active || t->late_worst_ns > 0 || t->level_min != 0 || t->level_max != 0;
	}
	return ran;
}

// Whether t's last interval is one of now: the talker reports every 50 ms
// while its slots run, and not after, though the block lives on.
static bool slots_run(const struct tm_snap *s, const struct milan_media_talker *t)
{
	return slots_ran(&s->media) && s->now_ns - (int64_t)t->milan.sample_ns <= TM_MEDIA_STALE_NS;
}

// The talker's FIFO of host frames (talker_fifo.h), one for all outputs: its
// target, a setting, and the last report interval's levels. A FIFO that ran
// dry reads 0 there. An average of 0 below a maximum is no average: the
// talker writes it when the interval ends dry.
static void talker_fifo(struct tm_body *b, const struct tm_snap *s)
{
	tm_family(b, "milan_talker_fifo_frames", "gauge");
	for (unsigned k = 0; k < n_talkers(&s->media); ++k) {
		const struct milan_media_talker *t = &s->media.talker[k];
		tm_i64(b, t->level_target, "index=\"%u\",stat=\"target\"", k);
		if (!slots_run(s, t) || !sampled(t->level_min)) {
			continue;
		}
		tm_i64(b, t->level_min, "index=\"%u\",stat=\"min\"", k);
		tm_i64(b, t->level_max, "index=\"%u\",stat=\"max\"", k);
		if (t->level_avg_milli > 0 || t->level_max == 0) {
			tm_fixed(b, t->level_avg_milli, 3, "index=\"%u\",stat=\"avg\"", k);
		}
	}
}

// How late the slots go out: the last report interval, and the worst since
// the talker started, with how late the thread woke for that slot: a late
// wake or slow work. With no slot late yet there is no such wake.
static void talker_lateness(struct tm_body *b, const struct tm_snap *s)
{
	talker_counter(b, &s->media, "milan_talker_late_total", t_late);
	tm_family(b, "milan_talker_late_seconds", "gauge");
	for (unsigned k = 0; k < n_talkers(&s->media); ++k) {
		const struct milan_media_talker *t = &s->media.talker[k];
		if (slots_run(s, t)) {
			tm_fixed(b, t->late_max_ns, 9, "index=\"%u\",stat=\"interval_max\"", k);
		}
		if (slots_ran(&s->media)) {
			tm_fixed(b, t->late_worst_ns, 9, "index=\"%u\",stat=\"worst\"", k);
		}
		if (t->late_worst_ns > 0) {
			tm_fixed(b, t->late_worst_wake_ns, 9, "index=\"%u\",stat=\"worst_wake\"", k);
		}
	}
}

static void talkers(struct tm_body *b, const struct tm_snap *s)
{
	const struct milan_media *m = &s->media;
	talker_counter(b, m, "milan_talker_underruns_total", t_underruns);
	talker_counter(b, m, "milan_talker_overruns_total", t_overruns);
	talker_counter(b, m, "milan_talker_skipped_total", t_skipped);
	send_errors(b, m);
	talker_fifo(b, s);
	if (diagnosed(m)) {
		talker_lateness(b, s);
	}
}

// ---- listeners ---------------------------------------------------------------------------

static void listener_counter(struct tm_body *b, const struct milan_media *m, const char *name,
			     uint64_t (*value)(const struct milan_media_listener *))
{
	tm_family(b, name, "counter");
	for (unsigned k = 0; k < n_listeners(m); ++k) {
		tm_u64(b, value(&m->listener[k]), "index=\"%u\"", k);
	}
}

static uint64_t l_underruns(const struct milan_media_listener *l) { return l->underruns; }
static uint64_t l_jumps(const struct milan_media_listener *l) { return l->jumps; }
static uint64_t l_xsk_drops(const struct milan_media_listener *l) { return l->xsk_drops; }

static bool counts_late(const struct milan_counters *c)
{
	return (c->valid & 1u << MILAN_SI_LATE_TIMESTAMP) != 0u;
}

// Every PDU the listener judged late, the CRF input's too. The Milan
// LATE_TIMESTAMP counts intervals that had one (media.h), not PDUs. An input
// with no receive path counts neither: its 0 would read as a healthy one.
static void late_pdus(struct tm_body *b, const struct milan_media *m)
{
	tm_family(b, "milan_listener_late_pdus_total", "counter");
	for (unsigned k = 0; k < n_listeners(m); ++k) {
		if (counts_late(&m->listener[k].milan)) {
			tm_u64(b, m->listener[k].late_timestamp, "index=\"%u\"", k);
		}
	}
	if (counts_late(&m->crf.milan)) {
		tm_u64(b, m->crf.late_timestamp, "index=\"%u\"", m->n_listeners);
	}
}

// Presentation error of the last report interval (when a frame reaches USB
// minus its presentation time) and the least margin of arrival.
static void listener_alignment(struct tm_body *b, const struct milan_media *m)
{
	tm_family(b, "milan_listener_align_seconds", "gauge");
	for (unsigned k = 0; k < n_listeners(m); ++k) {
		const struct milan_media_listener *l = &m->listener[k];
		if (!l->active || !sampled(l->align_min_ns)) {
			continue;
		}
		tm_fixed(b, l->align_min_ns, 9, "index=\"%u\",stat=\"min\"", k);
		tm_fixed(b, l->align_max_ns, 9, "index=\"%u\",stat=\"max\"", k);
		tm_fixed(b, l->align_avg_ns, 9, "index=\"%u\",stat=\"avg\"", k);
	}
	tm_family(b, "milan_listener_margin_min_seconds", "gauge");
	for (unsigned k = 0; k < n_listeners(m); ++k) {
		if (m->listener[k].active && sampled(m->listener[k].margin_min_ns)) {
			tm_fixed(b, m->listener[k].margin_min_ns, 9, "index=\"%u\"", k);
		}
	}
}

static void listeners(struct tm_body *b, const struct milan_media *m)
{
	listener_counter(b, m, "milan_listener_underruns_total", l_underruns);
	listener_counter(b, m, "milan_listener_jumps_total", l_jumps);
	listener_counter(b, m, "milan_listener_xsk_drops_total", l_xsk_drops);
	late_pdus(b, m);
	listener_alignment(b, m);
}

// ---- rate adaptation, playout ------------------------------------------------------------

// The pitch a path last wrote, 1000000 = nominal, as a ratio. Each path writes
// the nominal one as it starts: a 0 is a path that never ran.
static void rate_ratio(struct tm_body *b, uint32_t pitch, const char *path, unsigned index)
{
	if (pitch != 0u) {
		tm_fixed(b, pitch, 6, "path=\"%s\",index=\"%u\"", path, index);
	}
}

static void rate_ratios(struct tm_body *b, const struct milan_media *m)
{
	tm_family(b, "milan_usb_rate_ratio", "gauge");
	for (unsigned k = 0; k < n_talkers(m); ++k) {
		rate_ratio(b, m->talker[k].pitch, "capture", k);
	}
	for (unsigned k = 0; k < n_listeners(m); ++k) {
		rate_ratio(b, m->listener[k].pitch, "playback", k);
	}
	rate_ratio(b, m->playout.pitch, "playout", 0);
}

// A playout that stopped keeps its last figures in the block, and one that
// never ran has a post of 0.
static void playout(struct tm_body *b, const struct milan_media_playout *p)
{
	tm_scalar_u64(b, "milan_playout_underruns_total", "counter", p->underruns);
	tm_scalar_u64(b, "milan_playout_frames_total", "counter", p->frames);
	tm_scalar_u64(b, "milan_playout_placements_total", "counter", p->placements);
	tm_scalar_u64(b, "milan_playout_jumps_total", "counter", p->jumps);
	if (p->active && sampled(p->err_min_ns)) {
		tm_family(b, "milan_playout_error_seconds", "gauge");
		tm_fixed(b, p->err_min_ns, 9, "stat=\"min\"");
		tm_fixed(b, p->err_max_ns, 9, "stat=\"max\"");
		tm_fixed(b, p->err_avg_ns, 9, "stat=\"avg\"");
	}
	// from a frame's presentation time to the USB host, held constant
	if (p->post_ns > 0) {
		tm_scalar_seconds(b, "milan_playout_post_seconds", p->post_ns);
	}
	if (p->active) {
		tm_scalar_i64(b, "milan_playout_queue_frames", p->queue_frames);
	}
}

// ---- events, lock, clocks ----------------------------------------------------------------

// The lifetime diagnostics (media.h media_diag_kind), names as milan-dp
// prints them. Path k is AAF stream k; the last path is the CRF input.
static const char *const event_names[MEDIA_DIAG_KINDS] = {
	"rx_ring_under", "rx_ring_over", "rx_seq_gap",   "rx_late_drop",
	"tx_ring_under", "tx_ring_over", "capture_xrun", "playback_xrun",
};

static void events(struct tm_body *b, const struct milan_media *m)
{
	tm_family(b, "milan_media_events_total", "counter");
	for (unsigned p = 0; p < MILAN_MEDIA_DIAG_PATHS; ++p) {
		for (unsigned k = 0; k < MEDIA_DIAG_KINDS; ++k) {
			tm_u64(b, m->diag[p][k].count, "path=\"%u\",event=\"%s\"", p, event_names[k]);
		}
	}
}

static void locks(struct tm_body *b, const struct milan_media *m)
{
	tm_family(b, "milan_media_locked", "gauge");
	for (unsigned k = 0; k < n_talkers(m); ++k) {
		tm_u64(b, m->talker[k].locked, "descriptor=\"STREAM_OUTPUT\",index=\"%u\"", k);
	}
	for (unsigned k = 0; k < n_listeners(m); ++k) {
		tm_u64(b, m->listener[k].locked, "descriptor=\"STREAM_INPUT\",index=\"%u\"", k);
	}
	tm_u64(b, m->crf.locked, "descriptor=\"STREAM_INPUT\",index=\"%u\"", m->n_listeners);
}

// An input's hold through uncertain gPTP time (uncertain.h): 0 none, 1 it holds, 2 it lasted too long and is
// unlocked. And whose time it is: the talker's (tu), this system's own.
static void hold(struct tm_body *b, uint8_t state, uint8_t reason, unsigned index)
{
	tm_u64(b, state, "descriptor=\"STREAM_INPUT\",index=\"%u\",reason=\"%s\"", index, hold_reason_name(reason));
}

static void holds(struct tm_body *b, const struct milan_media *m)
{
	tm_family(b, "milan_media_hold", "gauge");
	for (unsigned k = 0; k < n_listeners(m); ++k) {
		hold(b, m->listener[k].hold, m->listener[k].hold_reason, k);
	}
	hold(b, m->crf.hold, m->crf.hold_reason, m->n_listeners);
}

// The CRF input's last report interval. Each PDU gives it a margin, and a
// step error too, unless its timestamp is marked uncertain: an interval of
// those alone reads as a step error of 0, and so does one in a hold. So a 0 is
// left out in a hold, and when the count of uncertain PDUs rose since the
// report judged before.
//
// Judged once for each report, by its stamp: a page built again from the same
// report says the same. A count that went back is a new milan-mediad's, or a
// new receive path's: it rose from 0.
static bool step_measured(const struct milan_media_crf *crf)
{
	static struct {
		uint64_t sample_ns, uncertain;
		bool rose;
	} judged;
	if (crf->milan.sample_ns != judged.sample_ns) {
		uint64_t before = crf->timestamp_uncertain < judged.uncertain ? 0u : judged.uncertain;
		judged.rose = crf->timestamp_uncertain != before;
		judged.uncertain = crf->timestamp_uncertain;
		judged.sample_ns = crf->milan.sample_ns;
	}
	return crf->step_err_max_ns != 0 || (!judged.rose && crf->hold == HOLD_NONE);
}

static void crf_timing(struct tm_body *b, const struct milan_media_crf *crf)
{
	bool measured = step_measured(crf);     // for each report, one that shows no figure too
	if (!crf->active || !sampled(crf->margin_min_ns)) {
		return;
	}
	if (measured) {
		tm_scalar_seconds(b, "milan_crf_step_error_max_seconds", crf->step_err_max_ns);
	}
	tm_scalar_seconds(b, "milan_crf_margin_min_seconds", crf->margin_min_ns);
}

static void clocks(struct tm_body *b, const struct milan_media *m)
{
	tm_scalar_u64(b, "milan_media_clock_locked", "gauge", m->clock.locked);
	tm_scalar_i64(b, "milan_media_clock_rate_ppb", m->clock.rate_ppb);
	// 1: the rate of before the hold of the input followed, not measured now
	tm_scalar_u64(b, "milan_media_clock_rate_held", "gauge", m->clock.hold != HOLD_NONE);
	tm_scalar_u64(b, "milan_media_clock_restarts_total", "counter", m->clock.restarts);
	// measured over a locked run (media.h): without one a 0 would read as a perfect match
	if (m->crf.locked) {
		tm_scalar_i64(b, "milan_crf_rate_ppb", m->crf.rate_ppb);
	}
	tm_scalar_u64(b, "milan_crf_grid_breaks_total", "counter", m->crf.grid_breaks);
	crf_timing(b, &m->crf);
}

// What keeps the streams from running as configured (media.h MEDIA_FAULT_*), one series each: 0 is a reading.
static void media_faults(struct tm_body *b, uint8_t faults)
{
	tm_family(b, "milan_media_fault", "gauge");
	tm_u64(b, (faults & MEDIA_FAULT_NAPI) != 0u, "fault=\"napi\"");
	tm_u64(b, (faults & MEDIA_FAULT_TALKER_XSK) != 0u, "fault=\"talker_xsk\"");
	tm_u64(b, (faults & MEDIA_FAULT_LISTENER_XSK) != 0u, "fault=\"listener_xsk\"");
}

// How the streams run, and why (media_mode.h): a fallback to the threads must
// not pass unseen. A daemon that predates the field says nothing.
static void media_mode(struct tm_body *b, const struct milan_media *m)
{
	if (m->mode == MEDIA_MODE_UNSET) {
		return;
	}
	tm_family(b, "milan_media_mode_info", "gauge");
	tm_u64(b, 1, "mode=\"%s\",why=\"%s\"", media_mode_name((enum media_mode)m->mode),
	       media_mode_why_name((enum media_mode_why)m->mode_why));
	tm_scalar_u64(b, "milan_media_pto_short", "gauge", m->pto_short);
	media_faults(b, m->faults);
}

void tm_collect_media(struct tm_body *b, const struct tm_snap *s)
{
	if (!s->up[TM_SRC_MEDIA]) {
		return;
	}
	const struct milan_media *m = &s->media;
	talkers(b, s);
	listeners(b, m);
	rate_ratios(b, m);
	playout(b, &m->playout);
	if (diagnosed(m)) {
		events(b, m);
	}
	locks(b, m);
	holds(b, m);
	clocks(b, m);
	media_mode(b, m);
}
