// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm_thread.h - what a media thread keeps of each of its passes for
// media_tm.h, in its second build only: the raw values it has in hand, in a
// record in a ring. It judges nothing and adds nothing up. The main thread
// makes the sums, the windows, the faults and their causes of it, on CPU 0.
//
//   talker    a record a slot, 32 bytes
//   listener  a record a pass: a line with the pass and its first four PDUs, and
//             a line with the next eight, written only when they came
//
// Every pass runs the same instructions, with a fault or without, so none of
// them is new to the caches, and no pass costs more than its PDUs. The lines
// that a record will need are fetched two passes before.
//
// A ring has one writer, which never waits for the reader nor looks at it. A
// record not taken within MTM_RING passes is written over; the reader knows how
// many were, as it counts them too.

#ifndef MILAN_MEDIA_TM_THREAD_H
#define MILAN_MEDIA_TM_THREAD_H

#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define MTM_LINE 64u
#define MTM_RING 65536u                 // records: 8 s, at one every 125 us. The packet socket's passes come as its PDUs do
#define MTM_AHEAD 2u                    // the record whose lines a pass fetches, after its own
#define MTM_FIRST_PDUS 4u               // PDUs in a pass's first line
#define MTM_PDUS 12u                    // with those in its second; the ones past them are only counted

// ---- the records --------------------------------------------------------------------------------

// A PDU as one input took it: a stream bound to two inputs makes two
struct mtm_pdu {
	int32_t margin;                 // its presentation time less the time of its read; without tv it says nothing
	uint8_t seq;
	uint8_t gap;                    // sequence numbers from the one before to it, less 1: 0 in order, 255 the same again
	int8_t written;                 // of its frames, those the playout took; -1: it was idle; MTM_NOT_PLAYED
	uint8_t flags;                  // MTM_PDU_*
};
#define MTM_NOT_PLAYED INT8_MIN         // too early, another format, or the first ones without a stamp to place them by

#define MTM_PDU_INPUT 0x03u
#define MTM_PDU_TV 0x04u
#define MTM_PDU_TU 0x08u
#define MTM_PDU_SHORT 0x10u             // the playout took some of its frames, not all
#define MTM_PDU_BY_COUNT 0x20u          // placed by count, not by its timestamp, which is not judged (uncertain.h)
#define MTM_PDU_HELD_LATE 0x40u         // off the media clock, played where the last one left off, and late by its own stamp
#define MTM_PDU_LATE 0x80u              // counted as LATE_TIMESTAMP

struct mtm_pass {
	int64_t now;                    // gPTP time of the pass's first read, the receive stamp of the PDUs it found
	int64_t mono;                   // CLOCK_MONOTONIC_RAW of the same reading
	int32_t wake_late;              // after the tick
	int32_t drained;                // from the first gPTP reading after the wake to `now`
	uint32_t serial;                // the pass's number, its low half
	uint16_t pdus;                  // that the inputs took, those with no entry too
	uint8_t jumps;                  // gPTP time's steps so far, the low byte
	uint8_t flags;                  // MTM_PASS_*
	struct mtm_pdu pdu[MTM_FIRST_PDUS];
};

#define MTM_PASS_TICK 0x01u             // it waited for a tick. Else (the packet socket) wake_late and drained are 0
#define MTM_PASS_LOOPS 0x02u            // the loop owns its core
#define MTM_PASS_READS 0x04u            // some of its PDUs may be of another read than `now`: their margins are right, and no
                                        // PDU's own time is told. A mark on each PDU would cost every pass

struct mtm_slot {
	int64_t t;                      // the slot's gPTP time
	int32_t woke;                   // the wake after the time this slot was due: slots skipped before it are not in it
	int32_t work;                   // from the wake to the end of the send's accounting; 0 where the loop sleeps
	uint16_t level;                 // frames in the FIFO, as the wake saw it
	uint16_t pad;
	uint8_t pdus, sent;             // made, and taken by the interface
	uint8_t jumps;                  // gPTP time's steps so far, the low byte
	uint8_t flags;                  // MTM_SLOT_*
	uint32_t serial;                // the record's number, its low half
	uint32_t skipped;               // slots skipped just before this one; UINT32_MAX: so many, 6 days of them, or more
};

#define MTM_SLOT_LOOPS 0x01u            // the loop owns its core
#define MTM_SLOT_OUTPUT 0x02u           // an output streams: a skipped slot lost something
#define MTM_SLOT_TU 0x04u
#define MTM_SLOT_PLAYS 0x08u            // the USB host plays: the level is one
#define MTM_SLOT_FIRST 0x10u            // the talker's loop began with it: nothing of an earlier run goes on

_Static_assert(sizeof(struct mtm_pdu) == sizeof(uint64_t), "one store");
_Static_assert(sizeof(struct mtm_pass) == MTM_LINE && sizeof(struct mtm_slot) == MTM_LINE / 2u, "a record's lines");

// ---- the rings ----------------------------------------------------------------------------------

#define MTM_WORDS (MTM_LINE / sizeof(uint64_t))
#define MTM_PASS_HEAD (offsetof(struct mtm_pass, pdu) / sizeof(uint64_t))
#define MTM_PASS_READ (offsetof(struct mtm_pass, wake_late) / sizeof(uint64_t))         // the words of the pass's read
#define MTM_SLOT_WORDS (sizeof(struct mtm_slot) / sizeof(uint64_t))

// What a ring in shared memory is, for a tool that copies it: the main thread's to write
struct mtm_ring_is {
	uint32_t magic;
	uint32_t records;
};
#define MTM_PASSES_MAGIC 0x31504D54u            // "TMP1"
#define MTM_SLOTS_MAGIC 0x32534D54u             // "TMS2"

struct mtm_passes {
	_Alignas(MTM_LINE) _Atomic uint64_t head;               // records given
	struct mtm_ring_is is;
	_Alignas(MTM_LINE) _Atomic uint64_t first[MTM_RING][MTM_WORDS];
	_Atomic uint64_t more[MTM_RING][MTM_WORDS];             // of the same record
};

struct mtm_slots {
	_Alignas(MTM_LINE) _Atomic uint64_t head;
	struct mtm_ring_is is;
	_Alignas(MTM_LINE) _Atomic uint64_t slot[MTM_RING][MTM_SLOT_WORDS];
};

_Static_assert(MTM_PASS_HEAD + MTM_FIRST_PDUS == MTM_WORDS && MTM_FIRST_PDUS + MTM_WORDS == MTM_PDUS, "no word unused");

// Mapped by media_tm_start, before the threads start
extern struct mtm_passes *mtm_passes;
extern struct mtm_slots *mtm_slots;

// ---- a thread's side ----------------------------------------------------------------------------

static inline int32_t mtm_ns(int64_t ns)
{
	return ns > INT32_MAX ? INT32_MAX : ns < INT32_MIN ? INT32_MIN : (int32_t)ns;
}

static inline uint32_t mtm_count(uint64_t n)
{
	return n < UINT32_MAX ? (uint32_t)n : UINT32_MAX;
}

// A record's word. The head orders them; atomic only for a reader that comes a ring's length late, which may meet the
// writer there. A test that keeps it from that takes them as plain ones, for ThreadSanitizer to judge the head's order
#ifndef MTM_STORE_WORD
#define MTM_STORE_WORD(to, word) atomic_store_explicit(to, word, memory_order_relaxed)
#define MTM_LOAD_WORD(from) atomic_load_explicit(from, memory_order_relaxed)
#endif

static inline void mtm_store(_Atomic uint64_t *to, const void *from, size_t words)
{
	for (size_t k = 0; k < words; ++k) {
		uint64_t word;
		memcpy(&word, (const char *)from + k * sizeof word, sizeof word);
		MTM_STORE_WORD(&to[k], word);
	}
}

// The record is the reader's. The next one is written after the head has moved on, for a reader that comes a ring's
// length late: finding a word of the new record in the old one's place, it then finds the head there too (mtm_kept)
static inline void mtm_give(_Atomic uint64_t *head, uint64_t serial)
{
	atomic_store_explicit(head, serial + 1u, memory_order_release);
#ifdef __aarch64__
	__asm__ volatile("dmb ishst" : : : "memory");           // stores only: no load waits for a line on its way
#else
	atomic_thread_fence(memory_order_release);
#endif
}

// The listener's record in hand
struct mtm_pass_writer {
	struct mtm_passes *ring;
	uint64_t serial;
	_Atomic uint64_t *at;           // the entry of the PDU in hand
	struct mtm_pdu pdu;             // and what is in it
	uint32_t pdus;                  // in this pass so far
	int32_t drained;
	uint8_t jumps;
	uint8_t reads;                  // MTM_PASS_READS, or 0
	_Atomic uint64_t spare;         // the entry of every PDU past the last place
};
_Static_assert(sizeof(struct mtm_pass_writer) <= MTM_LINE, "a line of the thread's own");

static inline void mtm_passes_begin(struct mtm_pass_writer *w, struct mtm_passes *ring)
{
	*w = (struct mtm_pass_writer){.ring = ring, .serial = atomic_load_explicit(&ring->head, memory_order_relaxed)};
}

// Every PDU, as soon as its margin is known: its entry, as if it was not played
static inline void mtm_pdu_in(struct mtm_pass_writer *w, struct mtm_pdu p)
{
	const uint64_t at = w->serial % MTM_RING;
	const uint32_t n = w->pdus++;
	_Atomic uint64_t *first = &w->ring->first[at][MTM_PASS_HEAD + n % MTM_FIRST_PDUS];
	_Atomic uint64_t *more = &w->ring->more[at][(n - MTM_FIRST_PDUS) % MTM_WORDS];
	_Atomic uint64_t *to = n < MTM_FIRST_PDUS ? first : more;
	w->at = n < MTM_PDUS ? to : &w->spare;
	p.written = MTM_NOT_PLAYED;
	w->pdu = p;
	mtm_store(w->at, &w->pdu, 1u);
}

// And after the playout took it, or did not
static inline void mtm_pdu_played(struct mtm_pass_writer *w, long written, uint8_t flags)
{
	w->pdu.written = (int8_t)written;
	w->pdu.flags |= flags;
	mtm_store(w->at, &w->pdu, 1u);
}

// The pass's first read of the ring: its gPTP time and the raw clock's, `drain` the gPTP time after its wake. What the
// inputs took already, from the socket or while a binding changed, is of a read before it
static inline void mtm_pass_read(struct mtm_pass_writer *w, int64_t now, int64_t mono, int64_t drain, uint32_t jumps)
{
	const int64_t read[] = {now, mono};
	mtm_store(w->ring->first[w->serial % MTM_RING], read, MTM_PASS_READ);
	w->drained = mtm_ns(now - drain);
	w->jumps = (uint8_t)jumps;
	w->reads = w->pdus != 0u ? MTM_PASS_READS : 0u;
}

// One more read in the same pass: the first one found as much as it takes
static inline void mtm_pass_read_again(struct mtm_pass_writer *w)
{
	w->reads = MTM_PASS_READS;
}

static inline void mtm_pass_end(struct mtm_pass_writer *w, int64_t wake_late, uint8_t flags)
{
	struct mtm_passes *ring = w->ring;
	const uint64_t serial = w->serial;
	const struct mtm_pass p = {.wake_late = mtm_ns(wake_late), .drained = w->drained, .serial = (uint32_t)serial,
				   .pdus = (uint16_t)(w->pdus < UINT16_MAX ? w->pdus : UINT16_MAX), .jumps = w->jumps,
				   .flags = (uint8_t)(flags | w->reads)};
	mtm_store(&ring->first[serial % MTM_RING][MTM_PASS_READ], &p.wake_late, MTM_PASS_HEAD - MTM_PASS_READ);
	mtm_give(&ring->head, serial);
	w->serial = serial + 1u;
	w->pdus = 0;
	__builtin_prefetch(ring->first[(serial + 1u + MTM_AHEAD) % MTM_RING], 1, 3);
	__builtin_prefetch(ring->more[(serial + 1u + MTM_AHEAD) % MTM_RING], 1, 3);
}

// The talker's slot, all of it at once
static inline void mtm_slot_end(struct mtm_slots *ring, struct mtm_slot s)
{
	const uint64_t serial = atomic_load_explicit(&ring->head, memory_order_relaxed);
	s.serial = (uint32_t)serial;
	mtm_store(ring->slot[serial % MTM_RING], &s, MTM_SLOT_WORDS);
	mtm_give(&ring->head, serial);
	__builtin_prefetch(ring->slot[(serial + 1u + MTM_AHEAD) % MTM_RING], 1, 3);
}

// ---- the main thread's side ---------------------------------------------------------------------

static inline void mtm_copy(void *to, const _Atomic uint64_t *from, size_t words)
{
	for (size_t k = 0; k < words; ++k) {
		uint64_t word = MTM_LOAD_WORD(&from[k]);
		memcpy((char *)to + k * sizeof word, &word, sizeof word);
	}
}

// Whether what was just copied of record `serial` is all of it: the writer has not come round to its place meanwhile
static inline bool mtm_kept(const _Atomic uint64_t *head, uint64_t serial)
{
	atomic_thread_fence(memory_order_acquire);
	return atomic_load_explicit(head, memory_order_relaxed) - serial < MTM_RING;
}

// Record `serial`, one given already, with the entries of its first MTM_PDUS PDUs. False when it was written over
static inline bool mtm_take_pass(const struct mtm_passes *ring, uint64_t serial, struct mtm_pass *p, struct mtm_pdu pdu[MTM_PDUS])
{
	mtm_copy(p, ring->first[serial % MTM_RING], MTM_WORDS);
	memcpy(pdu, p->pdu, sizeof p->pdu);
	if (p->pdus > MTM_FIRST_PDUS) {
		mtm_copy(&pdu[MTM_FIRST_PDUS], ring->more[serial % MTM_RING], MTM_WORDS);
	}
	return mtm_kept(&ring->head, serial);
}

static inline bool mtm_take_slot(const struct mtm_slots *ring, uint64_t serial, struct mtm_slot *s)
{
	mtm_copy(s, ring->slot[serial % MTM_RING], MTM_SLOT_WORDS);
	return mtm_kept(&ring->head, serial);
}

#endif // MILAN_MEDIA_TM_THREAD_H
