// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm.h - the media threads' timing windows and their first and last
// faults, in POSIX shared memory (shmblk.h), for the telemetry exporter.
//
//   media thread --> buckets of 50 ms, faults --> its ring --> main thread --> this block --> exporter
//   (media_tm_thread.h: stores to its own memory)   (media_tm.c: windows, on CPU 0)
//
// milan-mediad writes it with DIAG on only, unless AVB_MEDIA_TELEMETRY=0; its
// media threads are then second builds (talker_tm.c). Without it they run the
// plain ones, which hold none of this, and there is no block.
//
// Slack is a deadline minus the event: positive is time left. Times are ns.

#ifndef MILAN_MEDIA_TM_H
#define MILAN_MEDIA_TM_H

#include <stdint.h>

// The block's name is the media block's (media.h) and this
#define MEDIA_TM_SUFFIX "-tm"
#define MEDIA_TM_MAGIC 0x314D544Du              // "MTM1"
// A changed offset, unit or meaning is a new version. A byte that was reserved
// may get a meaning without one, if 0 in it says "absent".
#define MEDIA_TM_VERSION 1u

// What is measured. One sample a slot, but the clock's.
enum mtm_source {
	MTM_TALKER_SLACK,       // the slot's time less the reading after its send and accounting; slots that sent a PDU
	MTM_TALKER_WAKE,        // the slot's first wake after the time it was due, before any slot is skipped
	MTM_TALKER_FIFO,        // frames of the USB host in the FIFO while it plays, not ns
	MTM_TALKER_WORK,        // the loop's pass from its wake to its accounting, with the pacing after a late wake; with the
	                        // loops only (milan-mediad -Z)
	MTM_CLOCK_ERROR,        // how far a tracking step of the media clock moved it, one a step
	MTM_SOURCES
};

enum { MTM_1S, MTM_5S, MTM_WINDOWS };

// The newest whole buckets that cover at least the window's length, of one
// generation and with none missing between them.
struct mtm_window {
	int64_t min, max, sum;
	uint32_t samples;       // 0: min, max and sum say nothing
	uint32_t length_us;     // what the buckets cover; 0: no such window now
};

struct mtm_stat {
	int64_t end_ns;         // the newest bucket's end, CLOCK_MONOTONIC; 0 before the first
	uint64_t samples;       // since the thread's start, with their signed sum
	int64_t sum;
	uint64_t left_out;      // samples that lay across a discontinuity seen
	uint64_t missed;        // buckets a full ring lost; the two totals above hold them all the same
	uint32_t generation;    // counts the discontinuities seen (a step, another stream, a hold, another clock): a window
	                        // never spans one
	uint32_t pad;
	struct mtm_window window[MTM_WINDOWS];
};

enum mtm_fault_kind {
	MTM_LATE_SEND,          // a PDU of the slot was given to the interface over late_ns after the slot's time
	MTM_SKIPPED,            // slots not sent, owed after a wake too late for them
	MTM_SEND_ERROR,         // the interface did not take a PDU
	MTM_FAULT_KINDS
};

// Which of a fault's fields hold something
#define MTM_HAVE_PDU 0x01u      // stream_id, presentation_ns, stamp, index and seq
#define MTM_HAVE_SLACK 0x02u    // only of a slot that sent a PDU
#define MTM_HAVE_WAKE 0x04u
#define MTM_SENT 0x08u          // that PDU was given to the interface
#define MTM_TIME_SURE 0x10u     // the PDU did not carry tu, and no step is in the slot's times: gPTP time had held
#define MTM_AFTER_STEP 0x20u    // gPTP time stepped in this slot, or in one before it that the thread still catches up from

struct mtm_fault {
	int64_t taken_ns;       // CLOCK_MONOTONIC when the main thread took it, at a tick after it
	int64_t gptp_ns;        // the reading after the slot's send
	int64_t presentation_ns;
	uint64_t stream_id;
	int64_t slack_ns;
	int64_t wake_late_ns;
	uint32_t stamp;         // the PDU's own 32 bits of presentation_ns
	uint32_t slots;         // how many were skipped
	uint8_t kinds;          // what happened in this slot: bit k, enum mtm_fault_kind k
	uint8_t have;           // MTM_HAVE_*
	uint8_t index;          // the output, the CRF output after the AAF ones
	uint8_t seq;            // the PDU's: the one not taken, else the slot's first, which the skipped ones precede
	uint8_t pad[4];
};

#define MTM_KEPT 4u

// One side's faults, over all its streams: every slot counted by kind. A slot
// leaves one record, of a run of late slots only the first. The first four and
// the last four that reached the main thread are kept.
struct mtm_side {
	uint64_t by_kind[MTM_FAULT_KINDS];
	uint64_t not_delivered; // records lost: over the thread's quota, or a full ring
	uint64_t delivered;     // of these, those past the first and last four are not in this block
	struct mtm_fault first[MTM_KEPT];
	struct mtm_fault last[MTM_KEPT];        // oldest first, without those in first[]
};

#define MTM_OVER 3u

struct media_tm {
	uint32_t magic;
	uint32_t version;
	uint32_t seq;           // odd while milan-mediad writes
	uint32_t writer_pid;
	uint32_t size;          // of this struct
	uint32_t loops;         // 1: the threads own their cores (milan-mediad -Z)
	int64_t published_ns;   // CLOCK_MONOTONIC
	int64_t published_gptp_ns;
	// the settings the figures depend on
	int64_t lead_ns;        // a slot's PDUs are planned this long before its time
	int64_t fixed_delay_ns;
	int64_t late_ns;
	int64_t over_ns[MTM_OVER];      // the loop's thresholds, of lateness and work together
	uint64_t passes;                // the talker loop's, with the loops
	uint64_t passes_over[MTM_OVER];
	struct mtm_stat stat[MTM_SOURCES];
	struct mtm_side talker;
};

_Static_assert(sizeof(struct mtm_fault) == 64u, "a fault's record");
_Static_assert(sizeof(struct mtm_stat) == 112u, "a source's figures");
_Static_assert(sizeof(struct media_tm) == 120u + MTM_SOURCES * 112u + 8u * (MTM_FAULT_KINDS + 2u) + 2u * MTM_KEPT * 64u,
	       "a changed layout is a new MEDIA_TM_VERSION");

#endif // MILAN_MEDIA_TM_H
