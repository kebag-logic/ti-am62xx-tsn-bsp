// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// fixture_blocks.c - the four shared-memory blocks of the exporter's host
// test, with fixed values (test_exporter.py predicts every sample from them).
//
// usage: fixture-blocks PREFIX MODE [PID]
//   PREFIX     prepended to the names: "/t1-" gives /t1-milan-media and so on
//   PID        the timing block's writer, for a reader that looks at the real /proc
//   fresh      the media, timing, datapath and gPTP blocks, all current
//   stale-media    the media report 5 s old: the media source must go down
//   busy-media     the media block left in the middle of an update (odd seq)
//   no-media       no media block
//   clean          remove all four
//   future-media       the media report 10 s ahead: a clock it does not share
//   far-future-media   the media report at 2^63 ns: no age may be computed from it
//   media-no-time      no media report yet (milan-mediad has only begun)
//   diag-off           a milan-mediad with DIAG off: what only the diagnostics measure holds its zeros and sentinels
//   talker-only        the same without a listener and a CRF input (-r talker): their parts are all zeros
//   media-wrong-writer the media block's writer PID is flexptpd's (4244)
//   dp-wrong-writer    the datapath block's writer PID is milan-mediad's (4242)
//   media-old-version  the media block of the version before this one
//   partial-valid      FRAMES_TX of talker 0 and FRAMES_RX of listener 1 not valid
//   no-samples         a report interval without a sample: talker 0, listener 0, the
//                      CRF input and the playout; listener 1 never had a stream;
//                      talker 2's FIFO ran dry at the interval's end;
//                      no media mode, as from an older milan-mediad
//   idle               what a milan-mediad leaves that never had a stream: the talker's
//                      slots never ran, the inputs receive nothing, no playout
//   stopped            its streams have stopped: the last interval's values stay, the
//                      talker's report 3 s old, the playout not active
//   no-receive         no receive path opened, no CRF output: none of their counters valid
//   fifo-drained       the host stopped: the interval's one level is 0, after a late wake;
//                      outputs stream
//   fifo-resumed       the host came back at the interval's last slot, a late one: one
//                      level of 0; no output streams, the slots run on
//   fifo-empty-aaf     levels of 0 and no slot late: only that output 1 streams tells a run
//   fifo-empty-crf     the same with only the CRF output
//   crf-uncertain      the CRF input's last PDUs all marked uncertain: a margin, no step
//   crf-unlocked       the CRF input runs and is not locked yet: a rate from its first few steps
//   hold               a change of the grandmaster: input 1 holds by its talker's word, input 2's
//                      hold is lost, the CRF input holds by both and has no step judged, and
//                      the media clock's rate is held
//   true-zeros         paths that work, with 0 for a reading: slots on time, the CRF input's
//                      steps and rate exact, average errors and the gadget's queue of 0, a FIFO
//                      that ran low, no fault
//   loops              the streams run in the loops mode
//   listener-fault     the listener's AF_XDP socket alone did not open
//   socket-faults      neither AF_XDP socket did
//   gptp-moved         flexptpd's update counter moved by one
//   media-short        a media block that ends before its talkers
//   no-timing          no timing block (no AVB_MEDIA_TELEMETRY=1): the source is off, not down
//   stale-timing, timing-future, timing-wrong-writer, timing-old-version, timing-short
//                      as the media block's
//   timing-recent      published 1.5 s ago: still a reading of now
//   timing-quiet       no loops; the talker's slack stands still, its wake has no
//                      whole window, its FIFO an empty one; two faults, one of no PDU;
//                      no listener
//   timing-no-talker   a listener with four inputs, no talker and no loops
//   timing-slow-100, timing-slow-150
//                      the loops' slow pass set (AVB_LOOP_SLOW_US) to what a fixed threshold is
//   timing-loop-starts the loops have set no thresholds yet
//   timing-no-tick     as timing-no-talker, on the packet socket: no delay after a tick, no packets counted by it
//   timing-listener-stands, timing-talker-stands
//                      that side gave its last report 4 s ago, the other goes on
//   timing-busy        the timing block left in the middle of an update (odd seq)
//   timing-unpublished made, and nothing written yet
//   timing-other-size  its size field says 16 bytes
//   timing-bad-publication  published at -2^63 ns: no age may be computed from it
//   timing-bad-figures      the same time for a source's newest report and for a fault, and nine inputs
// The writer PIDs (4242 milan-mediad, 4243 milan-ctrld) are the processes
// of make-fixture-root.sh, so the exporter finds the writers alive. STREAM_INPUT
// 2's counters belong to its previous binding (media binds 3, datapath 4) and
// must read zero.

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "datapath.h"
#include "gptp_shm.h"
#include "media.h"
#include "media_mode.h"
#include "media_tm.h"
#include "shmblk.h"
#include "uncertain.h"

enum fixture_mode {
	MODE_FRESH,
	MODE_STALE_MEDIA,
	MODE_BUSY_MEDIA,
	MODE_NO_MEDIA,
	MODE_CLEAN,
	MODE_FUTURE_MEDIA,
	MODE_FAR_FUTURE_MEDIA,
	MODE_MEDIA_NO_TIME,
	MODE_DIAG_OFF,
	MODE_MEDIA_WRONG_WRITER,
	MODE_DP_WRONG_WRITER,
	MODE_MEDIA_OLD_VERSION,
	MODE_PARTIAL_VALID,
	MODE_NO_SAMPLES,
	MODE_IDLE,
	MODE_STOPPED,
	MODE_TALKER_ONLY,
	MODE_NO_RECEIVE,
	MODE_FIFO_DRAINED,
	MODE_FIFO_RESUMED,
	MODE_FIFO_EMPTY_AAF,
	MODE_FIFO_EMPTY_CRF,
	MODE_CRF_UNCERTAIN,
	MODE_CRF_UNLOCKED,
	MODE_HOLD,
	MODE_TRUE_ZEROS,
	MODE_LOOPS,
	MODE_LISTENER_FAULT,
	MODE_SOCKET_FAULTS,
	MODE_GPTP_MOVED,
	MODE_MEDIA_SHORT,
	MODE_NO_TIMING,
	MODE_STALE_TIMING,
	MODE_TIMING_RECENT,
	MODE_TIMING_FUTURE,
	MODE_TIMING_WRONG_WRITER,
	MODE_TIMING_OLD_VERSION,
	MODE_TIMING_SHORT,
	MODE_TIMING_QUIET,
	MODE_TIMING_NO_TALKER,
	MODE_TIMING_SLOW_100,
	MODE_TIMING_SLOW_150,
	MODE_TIMING_LOOP_STARTS,
	MODE_TIMING_NO_TICK,
	MODE_TIMING_LISTENER_STANDS,
	MODE_TIMING_TALKER_STANDS,
	MODE_TIMING_BUSY,
	MODE_TIMING_UNPUBLISHED,
	MODE_TIMING_OTHER_SIZE,
	MODE_TIMING_BAD_PUBLICATION,
	MODE_TIMING_BAD_FIGURES,
	MODES
};

static const char *const mode_names[MODES] = {
	"fresh", "stale-media", "busy-media", "no-media", "clean", "future-media", "far-future-media", "media-no-time", "diag-off",
	"media-wrong-writer", "dp-wrong-writer", "media-old-version", "partial-valid", "no-samples", "idle",
	"stopped", "talker-only", "no-receive", "fifo-drained", "fifo-resumed", "fifo-empty-aaf", "fifo-empty-crf", "crf-uncertain",
	"crf-unlocked", "hold", "true-zeros", "loops", "listener-fault", "socket-faults", "gptp-moved", "media-short", "no-timing", "stale-timing",
	"timing-recent", "timing-future", "timing-wrong-writer", "timing-old-version", "timing-short", "timing-quiet",
	"timing-no-talker", "timing-slow-100", "timing-slow-150", "timing-loop-starts", "timing-no-tick", "timing-listener-stands",
	"timing-talker-stands",
	"timing-busy", "timing-unpublished", "timing-other-size", "timing-bad-publication", "timing-bad-figures",
};

static void usage(void)
{
	fprintf(stderr, "Usage: fixture-blocks PREFIX MODE [PID]\n");
}

static int make_name(char *out, size_t size, const char *prefix, const char *suffix)
{
	int len = snprintf(out, size, "%s%s", prefix, suffix);
	if (len < 0 || (size_t)len >= size) {
		fprintf(stderr, "fixture-blocks: cannot build shared-memory name\n");
		return -1;
	}
	return 0;
}

static int monotonic_now(uint64_t *out)
{
	struct timespec ts;
	if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
		return -1;
	}
	*out = (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
	return 0;
}

static int unlink_name(const char *name)
{
	// ENOENT is expected when cleaning a fixture that was never created.
	if (shm_unlink(name) != 0 && errno != ENOENT) {
		fprintf(stderr, "fixture-blocks: shm_unlink(%s): %s\n", name, strerror(errno));
		return -1;
	}
	return 0;
}

// What the media threads leave in the block when an interval had no sample.
static void no_samples(struct milan_media *m)
{
	m->talker[0].level_min = INT32_MAX;
	m->talker[0].level_max = INT32_MIN;
	m->talker[2].level_avg_milli = 0;
	m->listener[0].align_min_ns = INT32_MAX;
	m->listener[0].align_max_ns = INT32_MIN;
	m->listener[0].margin_min_ns = INT32_MAX;
	memset(&m->listener[1], 0, sizeof m->listener[1]);
	m->crf.margin_min_ns = INT32_MAX;
	m->crf.step_err_max_ns = 0;
	m->playout.err_min_ns = INT32_MAX;
	m->playout.err_max_ns = INT32_MIN;
	m->mode = MEDIA_MODE_UNSET;
}

// A milan-mediad that never had a stream: only its settings and what it can
// count are set.
static void idle(struct milan_media *m)
{
	for (unsigned k = 0; k < MILAN_MEDIA_MAX_AAF; ++k) {
		struct milan_media_talker *t = &m->talker[k];
		*t = (struct milan_media_talker){
			.pitch = 1000000, .level_target = 96, .pto_ns = 2000000,
			.milan = {.valid = MILAN_SO_VALID, .sample_ns = t->milan.sample_ns},
		};
		m->listener[k] = (struct milan_media_listener){.milan = {.valid = MILAN_SI_VALID}};
	}
	m->crf = (struct milan_media_crf){.margin_min_ns = INT32_MAX, .milan = {.valid = MILAN_SI_VALID}};
	m->crf_tx = (struct milan_media_crf_tx){.milan = {.valid = MILAN_SO_VALID}};
	m->playout = (struct milan_media_playout){0};
}

// The streams run, and the diagnostics' code in the media threads does not
static void diag_off(struct milan_media *m)
{
	m->diag_start_ns = 0;
	memset(m->diag, 0, sizeof m->diag);
	for (unsigned k = 0; k < MILAN_MEDIA_MAX_AAF; ++k) {
		struct milan_media_talker *t = &m->talker[k];
		t->late = 0;
		t->late_max_ns = t->late_worst_ns = t->late_worst_wake_ns = 0;
		t->level_min = INT32_MAX;
		t->level_max = INT32_MIN;
		t->milan.sample_ns = 0;
		struct milan_media_listener *l = &m->listener[k];
		l->align_min_ns = l->margin_min_ns = INT32_MAX;
		l->align_max_ns = INT32_MIN;
		l->align_avg_ns = 0;
	}
	m->crf.margin_min_ns = INT32_MAX;
	m->crf.step_err_max_ns = 0;
	m->crf.milan.sample_ns = 0;
	m->playout.err_min_ns = INT32_MAX;
	m->playout.err_max_ns = INT32_MIN;
}

// Nothing listens and nothing plays: milan-mediad never writes those parts
static void talker_only(struct milan_media *m)
{
	diag_off(m);
	m->n_listeners = 0;
	memset(m->listener, 0, sizeof m->listener);
	memset(&m->crf, 0, sizeof m->crf);
	memset(&m->playout, 0, sizeof m->playout);
}

static void stopped(struct milan_media *m, uint64_t now)
{
	for (unsigned k = 0; k < MILAN_MEDIA_MAX_AAF; ++k) {
		m->talker[k].active = 0;
		m->talker[k].milan.sample_ns = now - 3000000000ULL;
		m->listener[k].active = 0;
	}
	m->crf.active = 0;
	m->crf_tx.active = 0;
	m->playout.active = 0;
}

static void no_receive(struct milan_media *m)
{
	memset(m->listener, 0, sizeof m->listener);
	memset(&m->crf, 0, sizeof m->crf);
	m->crf.margin_min_ns = INT32_MAX;
	memset(&m->crf_tx, 0, sizeof m->crf_tx);
}

// The FIFO's levels all 0 in a talker that runs, its slots late by late_ns
// at most after a wake late by wake_ns.
static void fifo_at_zero(struct milan_media *m, int32_t late_ns, int32_t wake_ns)
{
	for (unsigned k = 0; k < MILAN_MEDIA_MAX_AAF; ++k) {
		struct milan_media_talker *t = &m->talker[k];
		t->level_min = 0;
		t->level_max = 0;
		t->level_avg_milli = 0;
		t->late_max_ns = late_ns;
		t->late_worst_ns = late_ns;
		t->late_worst_wake_ns = wake_ns;
	}
}

// The outputs that stream: talker number only alone, or none past the last.
static void one_output(struct milan_media *m, unsigned only, bool crf)
{
	for (unsigned k = 0; k < MILAN_MEDIA_MAX_AAF; ++k) {
		m->talker[k].active = k == only;
	}
	m->crf_tx.active = crf;
}

static void true_zeros(struct milan_media *m)
{
	for (unsigned k = 0; k < MILAN_MEDIA_MAX_AAF; ++k) {
		m->talker[k].level_min = 0;
		m->talker[k].late_max_ns = 0;
		m->talker[k].late_worst_ns = 0;
		m->listener[k].align_avg_ns = 0;
		m->listener[k].margin_min_ns = 0;
	}
	m->crf.step_err_max_ns = 0;
	m->crf.margin_min_ns = 0;
	m->crf.timestamp_uncertain = 0;
	m->crf.rate_ppb = 0;
	m->playout.err_avg_ns = 0;
	m->playout.queue_frames = 0;
	m->faults = 0;
}

// What a mode changes in the figures of the fresh block.
static void change_figures(struct milan_media *m, enum fixture_mode mode, uint64_t now)
{
	switch (mode) {
	case MODE_NO_SAMPLES:
		no_samples(m);
		break;
	case MODE_DIAG_OFF:
		diag_off(m);
		break;
	case MODE_IDLE:
		idle(m);
		break;
	case MODE_STOPPED:
		stopped(m, now);
		break;
	case MODE_TALKER_ONLY:
		talker_only(m);
		break;
	case MODE_NO_RECEIVE:
		no_receive(m);
		break;
	case MODE_FIFO_DRAINED:
		fifo_at_zero(m, 75000, 200000);
		break;
	case MODE_FIFO_RESUMED:
		fifo_at_zero(m, 875000, 1000000);
		one_output(m, MILAN_MEDIA_MAX_AAF, false);
		break;
	case MODE_FIFO_EMPTY_AAF:
		fifo_at_zero(m, 0, 0);
		one_output(m, 1, false);
		break;
	case MODE_FIFO_EMPTY_CRF:
		fifo_at_zero(m, 0, 0);
		one_output(m, MILAN_MEDIA_MAX_AAF, true);
		break;
	case MODE_CRF_UNLOCKED:
		m->crf.locked = 0;
		break;
	case MODE_HOLD:
		m->listener[1].hold = HOLD_ON;
		m->listener[1].hold_reason = HOLD_BY_TALKER;
		m->listener[2].hold = HOLD_LOST;
		m->listener[2].hold_reason = HOLD_BY_US;
		m->crf.hold = HOLD_ON;
		m->crf.hold_reason = HOLD_BY_TALKER | HOLD_BY_US;
		m->crf.step_err_max_ns = 0;
		m->clock.hold = HOLD_ON;
		break;
	case MODE_CRF_UNCERTAIN:
		m->crf.step_err_max_ns = 0;
		break;
	case MODE_TRUE_ZEROS:
		true_zeros(m);
		break;
	case MODE_LOOPS:
		m->mode = MEDIA_MODE_LOOPS;
		m->mode_why = MEDIA_WHY_NONE;
		m->pto_short = 0;
		m->faults = MEDIA_FAULT_NAPI;
		break;
	case MODE_LISTENER_FAULT:
		m->faults = MEDIA_FAULT_LISTENER_XSK;
		break;
	case MODE_SOCKET_FAULTS:
		m->faults = MEDIA_FAULT_TALKER_XSK | MEDIA_FAULT_LISTENER_XSK;
		break;
	default:
		break;
	}
}

static int write_media(const char *name, enum fixture_mode mode)
{
	uint64_t now;
	if (monotonic_now(&now) != 0) {
		fprintf(stderr, "fixture-blocks: clock_gettime: %s\n", strerror(errno));
		return -1;
	}
	struct milan_media *m;
	size_t media_size = sizeof *m;
	uint32_t media_version = MILAN_MEDIA_VERSION;
	switch (mode) {
	case MODE_MEDIA_OLD_VERSION:
		media_version = MILAN_MEDIA_VERSION - 1u;
		break;
	case MODE_MEDIA_SHORT:
		media_size = offsetof(struct milan_media, talker);
		break;
	default:
		break;
	}
	m = shmblk_create(name, media_size, MILAN_MEDIA_MAGIC, media_version);
	if (m == NULL) {
		fprintf(stderr, "fixture-blocks: shmblk_create(%s) failed\n", name);
		return -1;
	}
	if (mode == MODE_MEDIA_SHORT) {
		// only the fields before the talkers are inside the mapping
		shmblk_begin(m);
		m->writer_pid = 4242;
		m->diag_snapshot_ns = now;
		shmblk_end(m);
		return 0;
	}
	shmblk_begin(m);
	m->writer_pid = 4242;
	m->diag_start_ns = now - 60000000000ULL;
	m->diag_snapshot_ns = now;
	switch (mode) {
	case MODE_STALE_MEDIA:
		m->diag_snapshot_ns = now - 5000000000ULL;
		break;
	case MODE_FUTURE_MEDIA:
		m->diag_snapshot_ns = now + 10000000000ULL;
		break;
	case MODE_FAR_FUTURE_MEDIA:
		m->diag_snapshot_ns = UINT64_C(1) << 63;
		break;
	case MODE_MEDIA_NO_TIME:
		m->diag_snapshot_ns = 0;
		break;
	case MODE_MEDIA_WRONG_WRITER:
		m->writer_pid = 4244;
		break;
	default:
		break;
	}
	for (unsigned p = 0; p < MILAN_MEDIA_DIAG_PATHS; ++p) {
		for (unsigned k = 0; k < (unsigned)MEDIA_DIAG_KINDS; ++k) {
			m->diag[p][k].count = 1000 * p + k;
			m->diag[p][k].last_ns = now;
		}
	}
	m->gptp_rate_ppb = -1234;
	m->gptp_residual_ns = 56;
	m->gptp_calibrated = 1;
	m->n_talkers = 4;
	m->n_listeners = 4;
	for (unsigned k = 0; k < MILAN_MEDIA_MAX_AAF; ++k) {
		struct milan_media_talker *t = &m->talker[k];
		t->active = 1;
		t->locked = (k == 3) ? 0 : 1;
		t->transport = 1;
		t->pitch = 1000000 + 10 * k;
		t->stream_id = 0x0200000000000000ULL + k;
		t->dest_mac = 0x91e0f0000e00ULL + k;
		t->frames_tx = 8000000 + k;
		t->underruns = 100 + k;
		t->overruns = 200 + k;
		t->late = 300 + k;
		t->send_errors = 400 + k;
		t->skipped = 500 + k;
		t->level_target = 96;
		t->level_min = 90 + k;
		t->level_max = 110 + k;
		t->level_avg_milli = 100500 + k;
		t->late_max_ns = 20000 + k;
		t->late_worst_ns = 40000 + k;
		t->late_worst_wake_ns = 30000 + k;
		t->pto_ns = 2000000;
		t->milan.valid = MILAN_SO_VALID;
		t->milan.sample_ns = now;
		t->milan.binds = 0;
		for (unsigned q = 0; q < 5; ++q) {
			t->milan.value[q] = 10 * k + q;
		}
	}
	if (mode == MODE_PARTIAL_VALID) {
		m->talker[0].milan.valid &= ~(1u << MILAN_SO_FRAMES_TX);
	}
	for (unsigned k = 0; k < MILAN_MEDIA_MAX_AAF; ++k) {
		struct milan_media_listener *l = &m->listener[k];
		l->active = 1;
		l->locked = 1;
		l->pitch = 999990 - (int32_t)k;
		l->stream_id = 0x0200000000000100ULL + k;
		l->frames_rx = 9000000 + k;
		l->jumps = 600 + k;
		l->underruns = 700 + k;
		l->xsk_drops = 800 + k;
		l->late_timestamp = 900 + k;
		l->align_min_ns = -1000 - (int32_t)k;
		l->align_max_ns = 1000 + (int32_t)k;
		l->align_avg_ns = (int32_t)k;
		l->margin_min_ns = 500000 + (int32_t)k;
		l->milan.valid = MILAN_SI_VALID;
		l->milan.binds = k + 1;
		for (unsigned q = 0; q < MILAN_COUNTERS; ++q) {
			l->milan.value[q] = 100 * k + q;
		}
	}
	if (mode == MODE_PARTIAL_VALID) {
		m->listener[1].milan.valid &= ~(1u << MILAN_SI_FRAMES_RX);
	}
	m->crf.active = 1;
	m->crf.locked = 1;
	m->crf.stream_id = 0x0200000000000200ULL;
	m->crf.grid_breaks = 7;
	m->crf.rate_ppb = 33;
	m->crf.late_timestamp = 904;
	m->crf.timestamp_uncertain = 45;
	m->crf.step_err_max_ns = 120;
	m->crf.margin_min_ns = 1500000;
	m->crf.milan.valid = MILAN_SI_VALID;
	m->crf.milan.sample_ns = now;
	m->crf.milan.binds = 9;
	for (unsigned q = 0; q < MILAN_COUNTERS; ++q) {
		m->crf.milan.value[q] = 1000 + q;
	}
	m->crf_tx.active = 1;
	m->crf_tx.stream_id = 0x0200000000000300ULL;
	m->crf_tx.send_errors = 13;
	m->crf_tx.milan.valid = MILAN_SO_VALID;
	for (unsigned q = 0; q < 5; ++q) {
		m->crf_tx.milan.value[q] = 2000 + q;
	}
	m->clock.source = 1;
	m->clock.locked = 1;
	m->clock.rate_ppb = -77;
	m->clock.restarts = 3;
	m->playout.active = 1;
	m->playout.locked = 1;
	m->playout.pitch = 1000020;
	m->playout.frames = 123456789;
	m->playout.underruns = 11;
	m->playout.placements = 12;
	m->playout.jumps = 13;
	m->playout.err_min_ns = -250;
	m->playout.err_max_ns = 250;
	m->playout.err_avg_ns = 5;
	m->playout.queue_frames = 192;
	m->playout.post_ns = 1000000;
	m->mode = MEDIA_MODE_THREADS;
	m->mode_why = MEDIA_WHY_BIND;
	m->pto_short = 1;
	m->faults = MEDIA_FAULT_TALKER_XSK;
	change_figures(m, mode, now);
	m->crf_tx_pto_ns = 2500000;
	// busy-media deliberately remains inside the update and leaves seq odd.
	if (mode != MODE_BUSY_MEDIA) {
		shmblk_end(m);
	}
	return 0;
}

// Fault k: its values tell it from the others
static struct mtm_fault timing_fault(unsigned k, int64_t now)
{
	return (struct mtm_fault){
		.taken_ns = now - 1000000000LL * (int64_t)(100 - k),
		.presentation_ns = 1700000000123456789LL + k,
		.slack_ns = -2000000 - (int64_t)k,
		.wake_late_ns = 1900000 + (int64_t)k,
		.missed = k % 2u != 0u ? 10u + k : 0u,
		.kinds = (uint8_t)(1u << MTM_LATE_SEND | (k % 2u != 0u ? 1u << MTM_SKIPPED : 0u)),
		.have = (uint16_t)(MTM_HAVE_STAMP | MTM_HAVE_SLACK | MTM_HAVE_WAKE | (k == 3u ? MTM_AFTER_STEP : MTM_TIME_SURE)),
	};
}

static void timing_quiet(struct media_tm *m, int64_t now)
{
	m->loops = 0;
	m->stat[MTM_TALKER_SLACK].end_ns = now - 3000000000LL;
	for (unsigned w = 0; w < MTM_WINDOWS; ++w) {
		m->stat[MTM_TALKER_WAKE].window[w].covered_us = 0;      // whatever the rest of it says
		m->stat[MTM_TALKER_FIFO].window[w].samples = 0;
		m->stat[MTM_TALKER_FIFO].window[w].min = INT64_MAX;
		m->stat[MTM_TALKER_FIFO].window[w].max = INT64_MIN;
	}
	memset(&m->stat[MTM_CLOCK_ERROR], 0, sizeof m->stat[0]);        // no report yet
	m->talker.found = 2;
	m->talker.first[1].have = MTM_HAVE_WAKE;
	m->talker.first[1].kinds = 1u << MTM_SEND_ERROR;
}

// The listener's kept faults, one of each make: a loss, a step back in another
// subtype, a late PDU that the delay covers, an early one, and four late ones
// with less and less known
static struct mtm_fault listener_fault(unsigned k, int64_t now)
{
	static const uint8_t kinds[8] = {1u << MTM_MISSING, 1u << MTM_BACK, 1u << MTM_LATE | 1u << MTM_MISSING, 1u << MTM_EARLY,
					 1u << MTM_LATE, 1u << MTM_LATE, 1u << MTM_LATE, 1u << MTM_LATE};
	const uint16_t pdu = MTM_HAVE_PDU, stamp = pdu | MTM_HAVE_STAMP | MTM_HAVE_SLACK;
	const uint16_t have[8] = {stamp | MTM_HAVE_LAST_SEQ | MTM_HAVE_DELAY | MTM_TIME_SURE, pdu | MTM_HAVE_LAST_SEQ,
				  stamp | MTM_HAVE_LAST_SEQ | MTM_HAVE_DELAY | MTM_HAVE_LATE | MTM_TIME_SURE,
				  stamp | MTM_HAVE_DELAY | MTM_TIME_SURE, stamp | MTM_HAVE_DELAY | MTM_HAVE_LATE | MTM_TIME_SURE,
				  stamp | MTM_HAVE_LATE | MTM_TIME_SURE, stamp | MTM_HAVE_LATE,
				  (stamp & ~MTM_HAVE_SLACK) | MTM_HAVE_LATE | MTM_AFTER_STEP};
	return (struct mtm_fault){
		.taken_ns = now - 1000000000LL * (50 - (int64_t)k), .gptp_ns = 1700000100000000000LL + k,
		.presentation_ns = 1700000100000020000LL + k, .slack_ns = 20000 - (int64_t)k,
		.delay_ns = 80000 + k, .deficit_ns = 833 + k, .missed = 40 + k, .written = (int32_t)k - 6, .have = have[k],
		.kinds = kinds[k], .index = (uint8_t)(k % 3u), .seq = (uint8_t)(100u + k), .last_seq = (uint8_t)(50u + k),
		.tests = k == 2u ? 1u << MTM_TEST_HELD | 1u << MTM_TEST_SHORT : k > 3u ? 1u << MTM_TEST_IDLE : 0u,
	};
}

static void timing_listener(struct media_tm *m, int64_t now)
{
	for (unsigned i = 0; i < MTM_INPUTS; ++i) {
		for (unsigned k = 0; k < MTM_INPUT_COUNTS; ++k) {
			m->input[i][k] = 1000u * (i + 1u) + k;
		}
	}
	for (unsigned k = MTM_TALKER_KINDS; k < MTM_FAULT_KINDS; ++k) {
		m->listener.by_kind[k] = 600 + k;
	}
	m->listener.found = 8;
	m->listener.unseen = 2;
	for (unsigned k = 0; k < MTM_KEPT; ++k) {
		m->listener.first[k] = listener_fault(k, now);
		m->listener.last[k] = listener_fault(MTM_KEPT + k, now);
	}
}

// The loops' thresholds as loop_prof.c sets them, the first a setting: equal ones count the same passes
static void timing_thresholds(struct media_tm *m, enum fixture_mode mode)
{
	int64_t slow_us = mode == MODE_TIMING_SLOW_100 ? 100 : mode == MODE_TIMING_SLOW_150 ? 150 : 60;
	const int64_t us[MTM_OVER] = {slow_us, 100, 150};
	for (unsigned l = 0; l < MTM_LOOPS && mode != MODE_TIMING_LOOP_STARTS; ++l) {
		m->loop[l].passes = 70000 + l;
		for (unsigned k = 0; k < MTM_OVER; ++k) {
			m->loop[l].over_ns[k] = us[k] * 1000;
			m->loop[l].passes_over[k] = (uint64_t)(200 - us[k]) + 10u * l;
		}
	}
}

// The reports have no delay and no drain, their windows no sample. Of input 1's reports the newest are left out: too
// little of its last second is covered for a window, samples or not, not of its last 5 s
static void timing_no_tick(struct media_tm *m)
{
	for (unsigned k = MTM_LISTENER_DELAY; k <= MTM_LISTENER_DRAIN; ++k) {
		struct mtm_stat *s = &m->stat[k];
		*s = (struct mtm_stat){.end_ns = s->end_ns, .window = {{INT64_MAX, INT64_MIN, 0, 0, 1000100, 0, 0},
								       {INT64_MAX, INT64_MIN, 0, 0, 5000500, 0, 0}}};
	}
	struct mtm_window *one = m->stat[MTM_LISTENER_SLACK + 1].window;
	one[MTM_1S].covered_us = 0;
	one[MTM_1S].left_out = 12;
	one[MTM_5S].covered_us = 4400000;
	one[MTM_5S].left_out = 12;
}

// Every source of one thread, from FIRST up to END, its totals as they were
static void timing_side_stands(struct media_tm *m, int64_t now, unsigned first, unsigned end)
{
	for (unsigned k = first; k < end; ++k) {
		m->stat[k].end_ns = now - 4000000000LL;
	}
}

// How far from now the block is dated
static int64_t timing_shift(enum fixture_mode mode)
{
	switch (mode) {
	case MODE_STALE_TIMING:
		return -5000000000LL;
	case MODE_TIMING_RECENT:
		return -1500000000LL;
	case MODE_TIMING_FUTURE:
		return 10000000000LL;
	default:
		return 0;
	}
}

// What no milan-mediad writes, and no reader may compute with
static void timing_bad(struct media_tm *m, enum fixture_mode mode)
{
	if (mode == MODE_TIMING_OTHER_SIZE) {
		m->size = 16;
	} else if (mode == MODE_TIMING_BAD_PUBLICATION) {
		m->published_ns = INT64_MIN;
	} else if (mode == MODE_TIMING_BAD_FIGURES) {
		m->stat[MTM_TALKER_WAKE].end_ns = INT64_MIN;
		m->talker.first[1].taken_ns = INT64_MIN;
		m->inputs = 9;
	}
}

static int write_timing(const char *name, enum fixture_mode mode, uint32_t writer)
{
	const bool alone = mode == MODE_TIMING_NO_TALKER || mode == MODE_TIMING_NO_TICK;        // the listener
	uint64_t clock;
	if (monotonic_now(&clock) != 0) {
		fprintf(stderr, "fixture-blocks: clock_gettime: %s\n", strerror(errno));
		return -1;
	}
	int64_t now = (int64_t)clock;
	// a shorter block is another inode: an old one of the whole size would stay as long as it is
	if (unlink_name(name) != 0) {
		return -1;
	}
	size_t size = mode == MODE_TIMING_SHORT ? offsetof(struct media_tm, stat) : sizeof(struct media_tm);
	struct media_tm *m = shmblk_create(name, size, MEDIA_TM_MAGIC,
					   mode == MODE_TIMING_OLD_VERSION ? MEDIA_TM_VERSION - 1u : MEDIA_TM_VERSION);
	if (m == NULL) {
		fprintf(stderr, "fixture-blocks: shmblk_create(%s) failed\n", name);
		return -1;
	}
	if (mode == MODE_TIMING_UNPUBLISHED) {
		m->writer_pid = writer;
		return 0;
	}
	shmblk_begin(m);
	m->writer_pid = mode == MODE_TIMING_WRONG_WRITER ? 4244 : writer;
	m->size = (uint32_t)size;
	m->talks = !alone;
	m->loops = !alone;
	m->inputs = mode == MODE_TIMING_QUIET ? 0 : alone ? 4 : 3;
	m->published_ns = now + timing_shift(mode);
	m->lead_ns = 3000000;
	m->fixed_delay_ns = 125000;
	m->late_ns = 50000;
	m->guard_ns = 20833;
	m->early_ns = 10000000;
	timing_thresholds(m, mode);
	if (mode == MODE_TIMING_SHORT) {
		shmblk_end(m);
		return 0;
	}
	for (unsigned k = 0; k < MTM_SOURCES; ++k) {
		struct mtm_stat *s = &m->stat[k];
		s->end_ns = now - 40000000;
		s->samples = 1000000 + k;
		s->left_out = 20 + k;
		s->lost = 30 + k;
		for (unsigned w = 0; w < MTM_WINDOWS; ++w) {
			// the mean is 1000 (k + 1) + 1/2, less for the talker's slack
			uint32_t samples = 8000u * (w == MTM_1S ? 1u : 5u);
			int64_t mean = 1000 * (int64_t)(k + 1u);
			s->window[w] = (struct mtm_window){.min = -mean - w, .max = 3 * mean + w, .samples = samples,
							   .sum = mean * samples + samples / 2u,
							   .covered_us = w == MTM_1S ? 1000100u : 4950500u, .left_out = w};
		}
	}
	m->stat[MTM_TALKER_SLACK].window[MTM_1S].sum = -7 * 8000;
	m->stat[MTM_TALKER_FIFO].window[MTM_1S].sum += 7;       // a mean of 3000.500875
	m->stat[MTM_TALKER_FIFO].window[MTM_5S].sum += 39;      // and 3000.500975
	for (unsigned k = 0; k < MTM_TALKER_KINDS; ++k) {
		m->talker.by_kind[k] = 500 + k;
	}
	m->talker.found = 11;
	for (unsigned k = 0; k < MTM_KEPT; ++k) {
		m->talker.first[k] = timing_fault(k, now);
		m->talker.last[k] = timing_fault(7u + k, now);
	}
	timing_listener(m, now);
	if (mode == MODE_TIMING_QUIET) {
		timing_quiet(m, now);
	} else if (mode == MODE_TIMING_NO_TICK) {
		timing_no_tick(m);
	} else if (mode == MODE_TIMING_LISTENER_STANDS) {
		timing_side_stands(m, now, MTM_LISTENER_SLACK, MTM_CLOCK_ERROR);
	} else if (mode == MODE_TIMING_TALKER_STANDS) {
		timing_side_stands(m, now, MTM_TALKER_SLACK, MTM_LISTENER_SLACK);
	}
	timing_bad(m, mode);
	if (mode != MODE_TIMING_BUSY) {
		shmblk_end(m);
	}
	return 0;
}

static int write_datapath(const char *name, enum fixture_mode mode)
{
	struct milan_dp *dp = shmblk_create(name, sizeof *dp, MILAN_DP_MAGIC, MILAN_DP_VERSION);
	if (dp == NULL) {
		fprintf(stderr, "fixture-blocks: shmblk_create(%s) failed\n", name);
		return -1;
	}
	shmblk_begin(dp);
	dp->writer_pid = mode == MODE_DP_WRONG_WRITER ? 4242 : 4243;
	dp->entity_id = 0x0200000000000001ULL;
	dp->mac = 0x020000000001ULL;
	dp->gm_id = 0x0200000000000002ULL;
	dp->link_up = 1;
	dp->maap_valid = 1;
	dp->srp = 1;
	dp->maap_count = 8;
	dp->maap_base = 0x91e0f0000e00ULL;
	dp->n_sources = 5;
	dp->n_sinks = 5;
	for (unsigned k = 0; k < 5; ++k) {
		struct milan_dp_source *s = &dp->sources[k];
		s->stream_id = 0x0200000000000000ULL + k;
		s->dest_mac = 0x91e0f0000e00ULL + k;
		s->vlan_id = 2;
		s->dest_mac_valid = 1;
		s->licensed = (k % 2 == 0);
		s->declared = 1;
		// three AAF outputs of 8 channels, a Talker Failed, and the CRF output
		s->reserved_octets = k < 3 ? 259 : k == 3 ? 0 : 88;
		s->pto_ns = 2000000;
		s->pto_set = 0;
	}
	for (unsigned k = 0; k < 5; ++k) {
		struct milan_dp_sink *s = &dp->sinks[k];
		s->stream_id = 0x0200000000000400ULL + k;
		s->dest_mac = 0x91e0f0000f00ULL + k;
		s->vlan_id = 2;
		s->listening = (k == 3) ? 0 : 1;
		s->bound = (k == 3) ? 0 : 1;
		if (k == 2) {
			s->binds = 4;
		} else if (k == 4) {
			s->binds = 9;
		} else {
			s->binds = k + 1;
		}
		s->format = 0x0205022000806000ULL + k;
		s->started = (k == 3) ? 0 : 1;
	}
	dp->clock_source = 1;
	dp->clock_changes = 5;
	dp->idle_slope_bps = (3 * 259 + 88) * MILAN_DP_CLASS_A_BPS_PER_OCTET;
	dp->sr_vid = 2;
	dp->sr_priority = 3;
	dp->sr_adopted = 0;
	dp->n_ports = 1;
	dp->map_seq = 17;
	shmblk_end(dp);
	return 0;
}

static int write_gptp(const char *name, enum fixture_mode mode)
{
	int fd = shm_open(name, O_RDWR | O_CREAT, 0644);
	if (fd < 0) {
		fprintf(stderr, "fixture-blocks: shm_open(%s): %s\n", name, strerror(errno));
		return -1;
	}
	if (ftruncate(fd, (off_t)sizeof(struct gptp_shm_block)) != 0) {
		int saved_errno = errno;
		close(fd);
		fprintf(stderr, "fixture-blocks: ftruncate(%s): %s\n", name, strerror(saved_errno));
		return -1;
	}
	void *mapping = mmap(NULL, sizeof(struct gptp_shm_block), PROT_READ | PROT_WRITE,
	                     MAP_SHARED, fd, 0);
	if (mapping == MAP_FAILED) {
		int saved_errno = errno;
		close(fd);
		fprintf(stderr, "fixture-blocks: mmap(%s): %s\n", name, strerror(saved_errno));
		return -1;
	}
	if (close(fd) != 0) {
		int saved_errno = errno;
		munmap(mapping, sizeof(struct gptp_shm_block));
		fprintf(stderr, "fixture-blocks: close(%s): %s\n", name, strerror(saved_errno));
		return -1;
	}
	struct gptp_shm_block *block = mapping;
	// Zero first so every unspecified gPTP field remains zero.
	memset(block, 0, sizeof *block);
	memcpy(block->magic, GPTP_SHM_MAGIC, sizeof GPTP_SHM_MAGIC);
	block->layout = GPTP_SHM_LAYOUT;
	block->size = (uint32_t)sizeof(struct gptp_status);
	block->steps = 4;
	struct gptp_status *s = &block->status;
	s->version = 3;
	s->updates = mode == MODE_GPTP_MOVED ? 1001 : 1000;
	s->port_state = GPTP_PORT_SLAVE;
	s->link_up = 1;
	s->as_capable = 1;
	s->gm_present = 1;
	s->locked = 1;
	s->domain = 0;
	s->own_identity = 0x0200000000000001ULL;
	s->gm_identity = 0x0200000000000002ULL;
	s->steps_removed = 1;
	s->gm_changes = 2;
	s->mean_link_delay_ns = 512;
	s->neighbor_rate_ratio = 1.0000001;
	s->rate_ratio = 0.9999998;
	s->time_error_ns = -12;
	s->tuning_ppb = 3.5;
	s->sync_rx = 80000;
	s->sync_timeouts = 1;
	s->announce_rx = 10000;
	s->announce_timeouts = 2;
	s->pdelay_lost = 3;
	s->pdelay_multiple = 4;
	s->signaling_rx = 0;
	s->tx_timestamps_lost = 5;
	s->path_trace_n = 2;
	s->path_trace[0] = 0x0200000000000002ULL;
	s->path_trace[1] = 0x0200000000000001ULL;
	// Publish seq last with release ordering so readers never see partial status.
	atomic_store_explicit((_Atomic uint32_t *)&block->seq, 2u, memory_order_release);
	if (munmap(block, sizeof *block) != 0) {
		fprintf(stderr, "fixture-blocks: munmap(%s): %s\n", name, strerror(errno));
		return -1;
	}
	return 0;
}

static int clean(const char *media_name, const char *timing_name, const char *datapath_name, const char *gptp_name)
{
	const char *names[4] = { media_name, timing_name, datapath_name, gptp_name };
	int result = 0;
	for (size_t i = 0; i < 4; ++i) {
		if (unlink_name(names[i]) != 0) {
			result = -1;
		}
	}
	return result;
}

int main(int argc, char **argv)
{
	if (argc != 3 && argc != 4) {
		usage();
		return 2;
	}
	enum fixture_mode mode = MODE_FRESH;
	while (mode < MODES && strcmp(argv[2], mode_names[mode]) != 0) {
		++mode;
	}
	if (mode == MODES) {
		usage();
		return 2;
	}
	if (argv[1][0] != '/') {
		usage();
		return 2;
	}
	uint32_t timing_writer = argc == 4 ? (uint32_t)strtoul(argv[3], NULL, 10) : 4242u;
	char media_name[256];
	char timing_name[256];
	char datapath_name[256];
	char gptp_name[256];
	if (make_name(media_name, sizeof media_name, argv[1], "milan-media") != 0 ||
	    make_name(timing_name, sizeof timing_name, argv[1], "milan-media" MEDIA_TM_SUFFIX) != 0 ||
	    make_name(datapath_name, sizeof datapath_name, argv[1], "milan-datapath") != 0 ||
	    make_name(gptp_name, sizeof gptp_name, argv[1], "flexptpd.eth0") != 0) {
		usage();
		return 2;
	}
	if (mode == MODE_CLEAN) {
		if (clean(media_name, timing_name, datapath_name, gptp_name) != 0) {
			return 1;
		}
		return 0;
	}
	if (mode == MODE_NO_MEDIA) {
		if (unlink_name(media_name) != 0) {
			return 1;
		}
	} else {
		if (write_media(media_name, mode) != 0) {
			return 1;
		}
	}
	if (mode == MODE_NO_TIMING ? unlink_name(timing_name) != 0 : write_timing(timing_name, mode, timing_writer) != 0) {
		return 1;
	}
	if (write_datapath(datapath_name, mode) != 0) {
		return 1;
	}
	if (write_gptp(gptp_name, mode) != 0) {
		return 1;
	}
	return 0;
}
