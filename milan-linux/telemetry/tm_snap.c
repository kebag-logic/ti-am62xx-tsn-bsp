// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_snap.c - one snapshot of the four shared-memory blocks, and the
// freshness rules that decide whether each is shown (design 3.2, 3.6).
//
// Every block is opened, copied and closed at each build; no mapping is kept,
// so a restarted daemon's new block is seen at the next build. The writers
// never wait for us: they bracket each update with a sequence counter, and a
// copy that meets an update is retried, at most TM_READ_TRIES times.

#define _GNU_SOURCE
#include "tm_collect.h"

#include <fcntl.h>
#include <stdatomic.h>
#include <stddef.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "media_tm_read.h"
#include "proc_runs.h"
#include "shmblk.h"
#include "tm_read.h"
#include "tm_time.h"

const char *const tm_source_names[TM_SOURCES] = {"gptp", "media", "timing", "datapath", "system", "net"};

// The datapath block's size depends on the board's model (its input maps
// have one row per cluster: 34 on the PocketBeagle 2, 36 on the SK). Nothing
// before the maps depends on it, and the exporter reads only that part, so
// one binary reads both boards' blocks. The sequence counter is in the
// header, so the part is as consistent as the whole.
#define TM_DP_READ_BYTES offsetof(struct milan_dp, input_maps)

// Let a writer that is in the middle of an update finish it. The writers
// share CPU 0 with us, so spinning would only delay them.
static void pause_1ms(void)
{
	struct timespec ts = {0, 1000000};
	nanosleep(&ts, NULL);
}

// Whether the block can be opened: it is there, and its mode lets us read it
static bool shm_opens(const char *name)
{
	int fd = shm_open(name, O_RDONLY | O_CLOEXEC, 0);
	if (fd < 0) {
		return false;
	}
	close(fd);
	return true;
}

// A block copy with retries. One that cannot be opened is not retried: it is down.
static bool read_block(const char *base, void *out, size_t size, uint32_t magic, uint32_t version,
		       uint64_t *retries)
{
	char name[96];
	if (!tm_shm_name(name, sizeof name, base)) {
		return false;
	}
	for (int t = 0; t < TM_READ_TRIES; ++t) {
		if (t > 0) {
			if (!shm_opens(name)) {
				return false;
			}
			++*retries;
			pause_1ms();
		}
		if (shmblk_read(name, out, size, magic, version)) {
			return true;
		}
	}
	return false;
}

// flexptpd's block has its own reader (gptp_shm.h), which maps it; the
// mapping is dropped again before this returns.
static bool read_gptp(const char *base, struct gptp_status *out, uint32_t *steps, uint64_t *retries)
{
	char name[96];
	struct gptp_shm g;
	if (!tm_shm_name(name, sizeof name, base) || gptp_shm_open(&g, name) != 0) {
		return false;
	}
	bool ok = false;
	for (int t = 0; t < TM_READ_TRIES && !ok; ++t) {
		if (t > 0) {
			if (g.block == NULL) {
				break;          // absent or another layout: nothing to retry
			}
			++*retries;
			pause_1ms();
		}
		ok = gptp_shm_read(&g, out);
	}
	if (ok) {
		*steps = atomic_load_explicit((const _Atomic uint32_t *)&g.block->steps, memory_order_relaxed);
	}
	gptp_shm_close(&g);
	return ok;
}

bool tm_pid_is(uint32_t pid, const char *comm)
{
	char stat[1024];
	return pid != 0u && tm_read_linef(stat, sizeof stat, "/proc/%u/stat", pid) && proc_stat_runs(stat, comm);
}

// The media block is current while its writer lives and its report is under
// 2 s old. A report without a time is none: the writer has only begun.
static void judge_media(struct tm_snap *s, bool read)
{
	const struct milan_media *m = &s->media;
	if (!read || !tm_pid_is(m->writer_pid, "milan-mediad") || m->diag_snapshot_ns == 0u) {
		return;
	}
	// A report dated after now comes from a clock the exporter does not
	// share: stale, with no age, and compared before any subtraction, which
	// could overflow for a time far ahead.
	if (m->diag_snapshot_ns > (uint64_t)s->now_ns) {
		return;
	}
	s->age_ns[TM_SRC_MEDIA] = s->now_ns - (int64_t)m->diag_snapshot_ns;
	s->up[TM_SRC_MEDIA] = s->age_ns[TM_SRC_MEDIA] <= TM_MEDIA_STALE_NS;
}

// The timing block is there only while milan-mediad runs the threads that
// measure themselves (AVB_MEDIA_TELEMETRY); without it that is no fault. One
// that is there and cannot be read is.
static void judge_timing(struct tm_snap *s, bool read)
{
	const struct media_tm *m = &s->timing;
	char name[96];
	if (!read) {
		s->off[TM_SRC_TIMING] = tm_shm_name(name, sizeof name, "milan-media" MEDIA_TM_SUFFIX) && shmblk_absent(name);
		return;
	}
	enum media_tm_state state = media_tm_state(m, tm_pid_is(m->writer_pid, "milan-mediad"), s->now_ns);
	s->up[TM_SRC_TIMING] = state == MEDIA_TM_CURRENT;
	if (state == MEDIA_TM_CURRENT || state == MEDIA_TM_STALE) {
		s->age_ns[TM_SRC_TIMING] = s->now_ns - m->published_ns;
	}
}

// The datapath block changes only when the control plane does, so it has no
// age; it is current while milan-ctrld, its writer, lives.
static void judge_datapath(struct tm_snap *s, bool read)
{
	s->up[TM_SRC_DATAPATH] = read && tm_pid_is(s->dp.writer_pid, "milan-ctrld");
}

// flexptpd's block has neither a writer PID nor a time: it is current while
// its update counter moves. The first sight of it counts as a movement.
static void judge_gptp(struct tm_snap *s, struct tm_state *st, const struct tm_config *cfg, bool read)
{
	if (!read) {
		return;
	}
	if (!st->gptp_seen || s->gptp.updates != st->gptp_updates) {
		st->gptp_seen = true;
		st->gptp_updates = s->gptp.updates;
		st->gptp_moved_ns = s->now_ns;
	}
	s->age_ns[TM_SRC_GPTP] = s->now_ns - st->gptp_moved_ns;
	s->up[TM_SRC_GPTP] = s->age_ns[TM_SRC_GPTP] <= cfg->gptp_stale_ns;
}

void tm_snap_take(struct tm_snap *s, struct tm_state *st, const struct tm_config *cfg)
{
	memset(s, 0, sizeof *s);
	for (unsigned k = 0; k < TM_SOURCES; ++k) {
		s->age_ns[k] = -1;
	}
	bool media = read_block("milan-media", &s->media, sizeof s->media, MILAN_MEDIA_MAGIC,
				MILAN_MEDIA_VERSION, &st->read_retries[TM_SRC_MEDIA]);
	bool timing = read_block("milan-media" MEDIA_TM_SUFFIX, &s->timing, sizeof s->timing, MEDIA_TM_MAGIC,
				 MEDIA_TM_VERSION, &st->read_retries[TM_SRC_TIMING]);
	bool dp = read_block("milan-datapath", &s->dp, TM_DP_READ_BYTES, MILAN_DP_MAGIC, MILAN_DP_VERSION,
			     &st->read_retries[TM_SRC_DATAPATH]);
	bool gptp = read_gptp(cfg->gptp_name, &s->gptp, &s->gptp_steps, &st->read_retries[TM_SRC_GPTP]);
	// Sampled after the copies, so a snapshot written during them cannot
	// look as if it came from the future.
	s->now_ns = tm_mono_ns();

	judge_media(s, media);
	judge_timing(s, timing);
	judge_datapath(s, dp);
	judge_gptp(s, st, cfg, gptp);
}
