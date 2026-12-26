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
// media threads are then second builds (talker_tm.c, listener_tm.c). Without it
// they run the plain ones, which hold none of this, and there is no block.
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
#define MEDIA_TM_VERSION 2u

#define MTM_INPUTS 4u           // the listener's AAF inputs at most (media.h MILAN_MEDIA_MAX_AAF)

// What is measured. The talker's: one sample a slot. The listener's: one a
// PDU for the slack, one a pass for the others.
enum mtm_source {
	MTM_TALKER_SLACK,       // the slot's time less the reading after its send and accounting; slots that sent a PDU
	MTM_TALKER_WAKE,        // the slot's first wake after the time it was due, before any slot is skipped
	MTM_TALKER_FIFO,        // frames of the USB host in the FIFO while it plays, not ns
	MTM_TALKER_WORK,        // the loop's pass from its wake to its accounting, with the pacing after a late wake; with the
	                        // loops only (milan-mediad -Z)
	MTM_LISTENER_SLACK,     // the first input's, the others' after it: a PDU's presentation time less its receive
				// stamp, for the PDUs the input is placed and steered by (tv, not tu)
	MTM_LISTENER_DELAY = MTM_LISTENER_SLACK + MTM_INPUTS, // from the tick to a reading right after the pass's first
				// receive stamp, so never too short
	MTM_LISTENER_WORK,      // the loop's pass, as the talker's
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
	int64_t end_ns;         // the newest bucket's end, CLOCK_MONOTONIC; 0 while that is not known exactly
	uint64_t samples;       // since the thread's start, with their signed sum
	int64_t sum;
	uint64_t left_out;      // samples that lay across a discontinuity seen
	uint64_t missed;        // buckets a full ring lost; the two totals above hold them all the same
	uint32_t generation;    // names a continuous series, 0 before the first: a window never spans two. A step, another
	                        // stream, a hold or another clock starts the next, and several before its first sample start one
	uint32_t pad;
	struct mtm_window window[MTM_WINDOWS];
};

enum mtm_fault_kind {
	MTM_LATE_SEND,          // a PDU of the slot was given to the interface over late_ns after the slot's time
	MTM_SKIPPED,            // slots not sent, owed after a wake too late for them
	MTM_SEND_ERROR,         // the interface did not take a PDU
	MTM_TALKER_KINDS,
	MTM_MISSING = MTM_TALKER_KINDS, // sequence numbers missing before a PDU: a step of 2 to 127
	MTM_BACK,               // any other step but 1: the same number again, or one from before
	MTM_LATE,               // LATE_TIMESTAMP
	MTM_EARLY,              // EARLY_TIMESTAMP
	MTM_STOPPED,            // nothing to play for the listener's interrupt_ns
	MTM_FAULT_KINDS
};

// Each input's counts since the thread's start
enum mtm_input_count {
	MTM_N_MISSING,          // sequence numbers, not steps
	MTM_N_BACK,
	// late PDUs, by whether the listener's own delay was as long as what they were short of
	MTM_N_LATE_COVERS,
	MTM_N_LATE_SHORT,
	MTM_N_LATE_UNKNOWN,     // no delay known: not from the pass's first drain of the ring, or gPTP time stepped in it
	// and by the test that found them (enum mtm_late_test); one PDU may be in more than one
	MTM_N_TEST,
	MTM_N_PASS = MTM_N_TEST + 3u,   // passes on a tick that found 0, 1, 2 and 3 or more of its PDUs
	MTM_INPUT_COUNTS = MTM_N_PASS + 4u
};

// How the listener found a PDU late (listener.c pdu_in)
enum mtm_late_test {
	MTM_TEST_HELD,          // held off the media clock, its own time already past
	MTM_TEST_IDLE,          // the playout idle, and its time past by more than the playout ever waits
	MTM_TEST_SHORT,         // the playout had taken its frames, and it came within the guard
	MTM_LATE_TESTS
};

// Which of a fault's fields hold something
#define MTM_HAVE_STREAM 0x001u  // stream_id and index
#define MTM_HAVE_PDU 0x002u     // seq
#define MTM_HAVE_STAMP 0x004u   // stamp and presentation_ns
#define MTM_HAVE_SLACK 0x008u   // the talker's only of a slot that sent a PDU
#define MTM_HAVE_WAKE 0x010u
#define MTM_HAVE_DELAY 0x020u
#define MTM_HAVE_LAST_SEQ 0x040u // last_seq and missed: a step in the sequence
#define MTM_HAVE_LATE 0x080u    // deficit_ns, tests and written
#define MTM_SENT 0x100u         // that PDU was given to the interface; the talker's only
#define MTM_TIME_SURE 0x200u    // the PDU did not carry tu, and no step is in the times beside it: gPTP time had held
#define MTM_AFTER_STEP 0x400u   // gPTP time stepped in this slot or pass, or in a slot before it that the talker still
                                // catches up from

struct mtm_fault {
	int64_t taken_ns;       // CLOCK_MONOTONIC when the main thread took it, at a tick after it
	int64_t gptp_ns;        // the reading after the slot's send; the PDU's receive stamp
	int64_t presentation_ns;
	uint64_t stream_id;
	int64_t slack_ns;
	int64_t wake_late_ns;   // the talker's
	int64_t delay_ns;       // the listener's, from its tick to after the stamp
	int64_t deficit_ns;     // how much sooner the PDU was needed, by the test that it missed by most
	uint32_t stamp;         // the PDU's own 32 bits of presentation_ns
	uint32_t missed;        // slots the talker skipped, or sequence numbers missing before the PDU
	int32_t written;        // of the late PDU's frames, those the playout still took; -1: it was idle
	uint16_t have;          // MTM_HAVE_*
	uint8_t kinds;          // what happened to this slot or PDU: bit k, enum mtm_fault_kind k
	uint8_t index;          // the output, the CRF output after the AAF ones; or the input
	uint8_t seq;            // the PDU's: the one not taken, else the slot's first, which the skipped ones precede
	uint8_t last_seq;       // the one received before it
	uint8_t tests;          // bit k: enum mtm_late_test k
	uint8_t pass_pdus;      // the input's PDUs in this pass, with this one; 255 at most
	uint8_t pad[4];
};

#define MTM_KEPT 4u

// One side's faults, over all its streams: every slot, or PDU of an input,
// counted by kind. It leaves one record; of a run of late ones, or of early
// ones, only the first does. The first four and the last four that reached the
// main thread are kept.
struct mtm_side {
	uint64_t by_kind[MTM_FAULT_KINDS];
	uint64_t not_delivered; // records lost: over the thread's quota, or a full ring
	uint64_t delivered;     // of these, those past the first and last four are not in this block
	struct mtm_fault first[MTM_KEPT];
	struct mtm_fault last[MTM_KEPT];        // oldest first, without those in first[]
};

#define MTM_OVER 3u

// One loop's passes, with the loops (milan-mediad -Z)
struct mtm_loop {
	int64_t over_ns[MTM_OVER];      // the thresholds, of lateness and work together
	uint64_t passes;
	uint64_t passes_over[MTM_OVER];
};

enum { MTM_LOOP_TALKER, MTM_LOOP_LISTENER, MTM_LOOPS };

struct media_tm {
	uint32_t magic;
	uint32_t version;
	uint32_t seq;           // odd while milan-mediad writes
	uint32_t writer_pid;
	uint32_t size;          // of this struct
	uint32_t loops;         // 1: the threads own their cores (milan-mediad -Z)
	uint32_t talks;         // 1: a talker measures
	uint32_t inputs;        // the listener's inputs, 0 without one
	int64_t published_ns;   // CLOCK_MONOTONIC
	int64_t published_gptp_ns;
	// the settings the figures depend on
	int64_t lead_ns;        // a slot's PDUs are planned this long before its time
	int64_t fixed_delay_ns;
	int64_t late_ns;
	int64_t guard_ns;       // a PDU stamped less ahead of its receive stamp than this is late
	int64_t stop_ns;        // an input with nothing to play for this long stops
	struct mtm_loop loop[MTM_LOOPS];
	struct mtm_stat stat[MTM_SOURCES];
	uint64_t input[MTM_INPUTS][MTM_INPUT_COUNTS];
	struct mtm_side talker, listener;
};

_Static_assert(MTM_N_PASS - MTM_N_TEST == (int)MTM_LATE_TESTS, "a count for each test");
_Static_assert(sizeof(struct mtm_fault) == 88u, "a fault's record");
_Static_assert(sizeof(struct mtm_side) == 8u * (MTM_FAULT_KINDS + 2u) + 2u * MTM_KEPT * 88u, "a side's faults");
_Static_assert(sizeof(struct mtm_stat) == 112u, "a source's figures");
_Static_assert(sizeof(struct media_tm) == 88u + MTM_LOOPS * 56u + MTM_SOURCES * 112u + MTM_INPUTS * 96u +
						  2u * sizeof(struct mtm_side),
	       "a changed layout is a new MEDIA_TM_VERSION");

#endif // MILAN_MEDIA_TM_H
