// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_collect.h - what one build of the page reads, and the collectors that
// turn it into samples.
//
// A build first takes one snapshot of each shared-memory block (tm_snap),
// then runs the collectors in a fixed order. Each collector writes the
// families of one area (README.md, "The data path"). A source whose
// data is stale or absent is marked down and its families are left out, so
// Prometheus shows a gap and never a flat line.
//
//   /dev/shm/flexptpd.eth0  --+
//   /dev/shm/milan-media    --+--> tm_snap --> collectors --> tm_body --> page
//   /dev/shm/milan-media-tm --+                  ^
//   /dev/shm/milan-datapath --+                  |
//   /proc, /sys, /run  ----------------------------+

#ifndef MILAN_TM_COLLECT_H
#define MILAN_TM_COLLECT_H

#include <stdbool.h>
#include <stdint.h>

#include "datapath.h"
#include "gptp_shm.h"
#include "media.h"
#include "media_tm.h"
#include "tm_body.h"

// The sources the page is made of, each with its own up flag.
enum tm_source {
	TM_SRC_GPTP,                    // flexptpd's status block
	TM_SRC_MEDIA,                   // milan-mediad's media block
	TM_SRC_TIMING,                  // and its timing block, which a run may go without
	TM_SRC_DATAPATH,                // milan-ctrld's datapath block
	TM_SRC_SYSTEM,                  // /proc and /sys of the board
	TM_SRC_NET,                     // the interfaces' statistics in /sys/class/net
	TM_SOURCES
};
extern const char *const tm_source_names[TM_SOURCES];

// Freshness limits (design 3.6): the media and timing blocks are rewritten every 50 to
// 100 ms, so 2 s without a report means its writer has stopped; flexptpd
// counts an update at least every Sync interval, so 15 s of no movement
// means it has stopped.
#define TM_MEDIA_STALE_NS 2000000000LL
#define TM_GPTP_STALE_NS 15000000000LL

// Read tries per block: a writer in the middle of an update is let finish
// (1 ms apart) and given up on for this build after the last try.
#define TM_READ_TRIES 4

struct tm_config {
	const char *gptp_name;          // flexptpd's block, "flexptpd.eth0"
	bool identity;                  // AVB_TELEMETRY_IDENTITY=1: full identities, never the default
	uint32_t restarts;              // the supervisor's count of our restarts
	const char *version;            // this exporter's version (milan_exporter_build_info)
	int64_t gptp_stale_ns;          // TM_GPTP_STALE_NS; the host test shortens it
};

// What persists from one build to the next.
struct tm_state {
	bool gptp_seen;
	uint32_t gptp_updates;          // flexptpd's update counter at its last movement
	int64_t gptp_moved_ns;          // CLOCK_MONOTONIC of that movement
	uint64_t read_retries[TM_SOURCES];
	// the last build's own cost and the last answer's body, reported by the
	// next build: neither is known while its own page is written
	int64_t last_build_ns;
	uint64_t last_answer_bytes;     // the body and the tail of that answer
};

// One build's snapshot of the shared memory, and each source's verdict.
struct tm_snap {
	int64_t now_ns;                 // CLOCK_MONOTONIC when the build started
	bool up[TM_SOURCES];
	bool off[TM_SOURCES];           // this run is without the source: it is not down, it has no up flag
	int64_t age_ns[TM_SOURCES];     // -1: the source has no age
	struct milan_media media;
	struct media_tm timing;
	struct milan_dp dp;             // only the part before the maps is read (tm_snap.c)
	struct gptp_status gptp;
	uint32_t gptp_steps;            // the block header's PHC step counter
};

// Take the snapshot and decide which sources are up.
void tm_snap_take(struct tm_snap *s, struct tm_state *st, const struct tm_config *cfg);

// The collectors, in the order the page holds them. The system and net
// collectors set their own source's up flag.
void tm_collect_system(struct tm_body *b, struct tm_snap *s);
// The board's model, board-detect.sh's /run/board as label text ("" and
// false when unknown).
bool tm_board_model(char *out, size_t cap);
void tm_collect_boot(struct tm_body *b);
void tm_collect_daemons(struct tm_body *b);
void tm_collect_gptp(struct tm_body *b, const struct tm_snap *s, const struct tm_config *cfg);
void tm_collect_streams(struct tm_body *b, const struct tm_snap *s, const struct tm_config *cfg);
void tm_collect_media(struct tm_body *b, const struct tm_snap *s);
void tm_collect_timing(struct tm_body *b, const struct tm_snap *s, const struct tm_config *cfg);
void tm_collect_net(struct tm_body *b, struct tm_snap *s);
void tm_collect_self(struct tm_body *b, const struct tm_snap *s, const struct tm_state *st,
		     const struct tm_config *cfg);

// Whether process pid is named comm and has not exited (/proc/<pid>/stat): how
// a block's writer is checked alive without a signal.
bool tm_pid_is(uint32_t pid, const char *comm);

#endif // MILAN_TM_COLLECT_H
