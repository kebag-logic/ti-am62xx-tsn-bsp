// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_save.h - the parts of avb-tm-save, which keeps what the media threads
// recorded (media_tm_thread.h) when a fault comes.
//
//   the block, the media block, /sys --> tm_save_watch.c: has a count of faults moved?
//   the two rings                    --> tm_save_copy.c: their records in a file, at a pace of its own
//                                        tm_save_file.c: the file's number, name and place, whole or not at all
//
// It only reads what the audio needs, never waits for it, and nothing of the
// audio waits for this.

#ifndef MILAN_TM_SAVE_H
#define MILAN_TM_SAVE_H

#include <stdbool.h>
#include <stdint.h>

#include "media.h"
#include "media_tm.h"
#include "media_tm_thread.h"

// ---- the causes ---------------------------------------------------------------------------------

enum save_cause {
	SAVE_TALKER_FAULT,              // a slot sent late, skipped, or refused
	SAVE_LISTENER_FAULT,            // a PDU missing, out of order, late or early
	SAVE_UNDERRUN,                  // the talker's FIFO ran dry while its streams ran
	SAVE_UNLOCKED,                  // an input lost its media lock, or its stream stopped
	SAVE_USB_MISSED,                // a USB audio packet the gadget missed
	SAVE_CAUSES
};
extern const char *const save_cause_names[SAVE_CAUSES];

struct save_counts {
	uint64_t n[SAVE_CAUSES];        // since the last look, or gathered over some
};

// One start of milan-mediad. It can start again in the same process, so the PID alone does not tell: each start makes new
// rings
struct save_run {
	uint32_t pid;
	uint64_t ring;                  // the first ring's file, by its inode; 0: there is none
};
bool save_same_run(const struct save_run *a, const struct save_run *b);
struct save_run save_run_of(const char *media_name, const struct media_tm *tm);

struct save_watch {
	const char *media_name, *sysfs;
	struct milan_media media;       // as the last look found them
	struct media_tm tm;
	long long usb_in, usb_out;
	bool usb;                       // the two counts were there
	struct save_run run;            // whose counts these are, 0 before the first look
	int64_t since_ns;               // that look's time
};
// What came since the last look. Nothing in the first SAVE_SETTLE_NS after milan-mediad started, and no lock lost by an
// input that was bound afresh or unbound. False while there is no recording to save from
bool save_watch_look(struct save_watch *w, int64_t now_ns, struct save_counts *c);
// The settings and counts milan-mediad publishes. False: there are none, or none yet
bool save_block_read(const char *media_name, struct media_tm *tm);
void save_counts_add(struct save_counts *to, const struct save_counts *c);
#define SAVE_SETTLE_NS 10000000000LL

// ---- a file -------------------------------------------------------------------------------------

#define SAVE_MAGIC 0x3146544Du          // "MTF1"
#define SAVE_FORMAT 1u

enum { SAVE_SLOTS, SAVE_PASSES, SAVE_RINGS };

enum save_gptp {
	SAVE_GPTP_UNLOCKED,
	SAVE_GPTP_LOCKED,               // to another board's clock
	SAVE_GPTP_GRANDMASTER,          // this board's clock is the network's: there is nothing to lock to
	SAVE_GPTP_UNKNOWN               // no flexptpd, or its status could not be read
};

struct save_ring {
	uint64_t first, last;           // the first record's number and the one after the last's
	uint64_t gone;                  // of these, those written over before they were copied
};

// Little-endian, as the board. The records follow in parts, each a struct save_part and its records; the rings take turns
struct save_head {
	uint32_t magic;
	uint32_t format;
	uint32_t crc;                   // crc32.h, of this head with 0 here
	uint32_t head_size;
	uint64_t size;                  // of the whole file
	uint32_t slot_size, pass_size, pdu_size, first_pdus;
	uint64_t number;                // of the fault, 0: made by hand
	uint32_t gptp_is;               // enum save_gptp
	uint32_t pad;
	int64_t uptime_ns;              // CLOCK_BOOTTIME, at the end of the recording
	int64_t gptp_ns;
	int64_t wall_ns;                // 0: nobody set the clock
	int64_t lead_ns, fixed_delay_ns, late_ns, guard_ns, early_ns;   // media_tm.h
	uint64_t cause[SAVE_CAUSES];
	uint64_t not_saved;             // faults since the file before that have none
	struct save_ring ring[SAVE_RINGS];
	char boot_id[40];
	char version[64];               // of the image
};
_Static_assert(sizeof(struct save_head) == 320u, "a changed layout is a new SAVE_FORMAT");

// The records of one ring. A pass's further PDUs come after it, when it has them
struct save_part {
	uint32_t ring;
	uint32_t bytes;                 // of its records
	uint32_t crc;                   // of this, with 0 here, and them
	uint32_t pad;
};

// ---- the copy -----------------------------------------------------------------------------------

#define SAVE_CLEAR 1024u                // records: no nearer to the thread than this, whose lines it has fetched
#define SAVE_START (2u * SAVE_CLEAR)    // where the copy begins: the thread comes nearer until the pace has gained on it
#define SAVE_PIECE 4096u                // bytes, with a pause after each: the memory is busy for a moment only

struct save_rings {
	const struct mtm_slots *slots;  // NULL: no such thread
	const struct mtm_passes *passes;
};
// Where the copy takes its bytes to. False ends it
struct save_sink {
	bool (*put)(void *ctx, const void *bytes, uint32_t n);
	void (*pause)(void *ctx);
	void *ctx;
};
// All that the rings hold up to now, but for SAVE_START records at their old end, the two in turn by their age
bool save_copy(const struct save_rings *from, struct save_ring said[SAVE_RINGS], const struct save_sink *to);

// ---- the places ---------------------------------------------------------------------------------

#define SAVE_PATH 256u

struct save_place {
	const char *dir;
	unsigned keep;                  // files; the oldest goes before a new one is made
	uint64_t spare_bytes;           // left free, or nothing is written
	unsigned spare_percent;
};
// What a file is called by: no two have the same, on any board, card or start
struct save_id {
	uint64_t number;                // rises over the files that are there
	char boot[9];                   // how the kernel's boot id begins
};
struct save_files {
	unsigned n;
	struct save_id oldest;
	uint64_t newest;                // number
};
struct save_files save_files_in(const char *dir);
// The next number: over every file in both places, and over the last one given since the board started
uint64_t save_next_number(const char *ram, const char *card);
// Removes what an earlier run left unfinished
void save_tidy(const char *dir);
// Room for a file of `bytes`: the oldest go, but only when that is enough
bool save_make_room(const struct save_place *p, uint64_t bytes);
bool save_name(char path[SAVE_PATH], const char *dir, const struct save_id *id, bool part);
// The part gets its name once all of it is on the card, and has it after a power cut
bool save_finish(int fd, const char *dir, const struct save_id *id);

#endif // MILAN_TM_SAVE_H
