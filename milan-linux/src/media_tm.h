// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm.h - the media threads' timing windows and their first and last
// faults, in POSIX shared memory (shmblk.h), for the telemetry exporter.
//
//   media thread --> a report every 50 ms, faults --> two rings --> main thread --> this block --> exporter
//   (media_tm_thread.h: sums and extremes in a pass)              (media_tm.c: windows, on CPU 0)
//
// milan-mediad writes it with AVB_MEDIA_TELEMETRY=1 and DIAG off only; its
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
#define MEDIA_TM_VERSION 1u

#define MTM_INPUTS 4u           // the listener's AAF inputs at most (media.h MILAN_MEDIA_MAX_AAF)

// What is measured. Every window is made of whole reports.
enum mtm_source {
	MTM_TALKER_SLACK,       // the slot's time less the reading after its send and accounting; slots that sent a PDU
	MTM_TALKER_WAKE,        // of the same slots, the first wake after the time it was due, before any slot is skipped: its
				// max alone
	MTM_TALKER_FIFO,        // frames of the USB host in the FIFO while it plays, not ns
	MTM_TALKER_WORK,        // the loop's pass from its wake to its accounting; with the loops only (milan-mediad -Z). From
				// bins of 1 us: min and max are their edges, the mean takes their middles. A pass over 255 us
				// counts as 256
	MTM_LISTENER_SLACK,     // the first input's, the others' after it: a PDU's presentation time less its receive
				// stamp, for the PDUs the input is placed and steered by (tv, not tu)
	MTM_LISTENER_DELAY = MTM_LISTENER_SLACK + MTM_INPUTS, // from the tick to the pass's first receive stamp: max and
				// mean. The few instructions between the wake's reading and the pass's first gPTP one are not
				// in it, nor what interrupts them
	MTM_LISTENER_DRAIN,     // frames that a pass found in the ring, the CRF input's too, not ns
	MTM_LISTENER_WORK,      // the loop's pass, as the talker's
	MTM_CLOCK_ERROR,        // how far a tracking step of the media clock moved it, one a step
	MTM_SOURCES
};

enum { MTM_1S, MTM_5S, MTM_WINDOWS };

// The newest whole reports back to at least the window's length. Those that are
// not one series are left out: a clock step, another stream, a report lost.
struct mtm_window {
	int64_t min, max, sum;  // of the reports that are in it
	uint32_t samples;       // 0: min, max and sum say nothing
	uint32_t covered_us;    // what these reports cover; 0: under half the window's length, so no window
	uint32_t left_out;      // reports of that time that are not in it
	uint32_t pad;
};

struct mtm_stat {
	int64_t end_ns;         // the newest report's end, CLOCK_MONOTONIC; 0 before the first
	uint64_t samples;       // in all reports taken, since the thread's start
	uint64_t left_out;      // reports left out,
	uint64_t lost;          // and of these, the ones that were written over before the main thread took them
	struct mtm_window window[MTM_WINDOWS];
};

enum mtm_fault_kind {
	MTM_LATE_SEND,          // a PDU of the slot was given to the interface over late_ns after the slot's time, and gPTP
	                        // time did not step meanwhile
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
	MTM_N_LATE_SHORT,       // shorter by over MTM_DELAY_UNSURE_NS, as the delay can be measured a little short
	MTM_N_LATE_UNKNOWN,     // between the two, or no delay known: not from the pass's first drain of the ring, a gPTP
	                        // step in its report, the report lost; or over the 16 faults that a pass looks into
	// and by the test that found them (enum mtm_late_test); one PDU may be in more than one, and one over those 16 is in none
	MTM_N_TEST,
	MTM_INPUT_COUNTS = MTM_N_TEST + 3u
};
#define MTM_DELAY_UNSURE_NS 1000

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
#define MTM_AFTER_STEP 0x400u   // gPTP time stepped in the report this falls into, or may have, the report being lost;
                                // or in one before it that the talker still catches up from

struct mtm_fault {
	int64_t taken_ns;       // CLOCK_MONOTONIC when the main thread took it, at a tick after it
	int64_t gptp_ns;        // the reading after the slot's send; the PDU's receive stamp
	int64_t presentation_ns;
	uint64_t stream_id;
	int64_t slack_ns;
	int64_t wake_late_ns;   // the talker's
	int64_t delay_ns;       // the listener's, from its tick to the PDU's stamp
	int64_t deficit_ns;     // how much sooner the PDU was needed, by the test that it missed by most
	uint32_t stamp;         // the PDU's own 32 bits of presentation_ns
	uint32_t missed;        // slots the talker skipped, or sequence numbers missing before the PDU
	int32_t written;        // of the late PDU's frames, those the playout still took; -1: it was idle
	uint16_t have;          // MTM_HAVE_*
	uint8_t kinds;          // what happened to this slot, or with this PDU: bit k, enum mtm_fault_kind k
	uint8_t index;          // the output, the CRF output after the AAF ones; or the input
	uint8_t seq;            // the PDU's: the one not taken, else the slot's first, which the skipped ones precede
	uint8_t last_seq;       // the one received before it
	uint8_t tests;          // bit k: enum mtm_late_test k
	uint8_t pad;
	uint32_t report;        // the low half of the serial of the thread's report it falls into
};

#define MTM_KEPT 4u

// One side's faults, over all its streams, each counted by kind. A pass makes
// one record at most, of its first fault, and so does the talker's slot, of all
// that went wrong in it. The first four and the last four that reached the main
// thread are kept.
struct mtm_side {
	uint64_t by_kind[MTM_FAULT_KINDS];
	uint64_t not_delivered; // faults with no record: over a pass's notes or the thread's quota, or a full ring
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

_Static_assert(MTM_INPUT_COUNTS - MTM_N_TEST == (int)MTM_LATE_TESTS, "a count for each test");
_Static_assert(sizeof(struct mtm_fault) == 88u, "a fault's record");
_Static_assert(sizeof(struct mtm_side) == 8u * (MTM_FAULT_KINDS + 2u) + 2u * MTM_KEPT * 88u, "a side's faults");
_Static_assert(sizeof(struct mtm_stat) == 112u, "a source's figures");
_Static_assert(sizeof(struct media_tm) == 88u + MTM_LOOPS * 56u + MTM_SOURCES * 112u + MTM_INPUTS * 64u +
						  2u * sizeof(struct mtm_side),
	       "a changed layout is a new MEDIA_TM_VERSION");

#endif // MILAN_MEDIA_TM_H
