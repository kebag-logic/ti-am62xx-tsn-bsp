// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_save_copy.c - the records of both rings, oldest first, while the media
// threads write on (tm_save.h).

#include <string.h>

#include "crc32.h"
#include "tm_save.h"

struct reading {
	uint64_t next, end;             // record numbers
	struct save_ring *said;
};

struct piece {
	struct save_part part;
	uint8_t bytes[SAVE_PIECE];
};
#define MOST 128u                       // records looked at for a piece, also when none of them is whole
#define LARGEST (sizeof(struct mtm_pass) + (MTM_PDUS - MTM_FIRST_PDUS) * sizeof(struct mtm_pdu))
_Static_assert(offsetof(struct piece, bytes) == sizeof(struct save_part), "one after the other, for the checksum");
_Static_assert(SAVE_PIECE >= LARGEST, "a record in a piece");

// The oldest record that is still so many away from the thread
static uint64_t oldest(uint64_t head, uint32_t away)
{
	return head > MTM_RING - away ? head - (MTM_RING - away) : 0u;
}

static uint64_t given_to(const struct save_rings *from, unsigned ring)
{
	if (ring == SAVE_SLOTS) {
		return from->slots != NULL ? atomic_load_explicit(&from->slots->head, memory_order_acquire) : 0u;
	}
	return from->passes != NULL ? atomic_load_explicit(&from->passes->head, memory_order_acquire) : 0u;
}

// A held-up copy goes on where the thread has not come near
static void stay_clear(struct reading *r, uint64_t head)
{
	const uint64_t clear = oldest(head, SAVE_CLEAR), from = clear < r->end ? clear : r->end;
	if (r->next < from) {
		r->said->gone += from - r->next;
		r->next = from;
	}
}

// Its bytes, 0: written over meanwhile
static uint32_t take(const struct save_rings *from, unsigned ring, uint64_t number, uint8_t *to)
{
	if (ring == SAVE_SLOTS) {
		struct mtm_slot s;
		const bool whole = mtm_take_slot(from->slots, number, &s) && s.serial == (uint32_t)number;
		memcpy(to, &s, sizeof s);
		return whole ? sizeof s : 0u;
	}
	struct mtm_pass p;
	struct mtm_pdu pdu[MTM_PDUS];
	const bool whole = mtm_take_pass(from->passes, number, &p, pdu) && p.serial == (uint32_t)number;
	const uint32_t more = p.pdus > MTM_FIRST_PDUS ? sizeof pdu - sizeof p.pdu : 0u;
	memcpy(to, &p, sizeof p);
	memcpy(to + sizeof p, &pdu[MTM_FIRST_PDUS], more);
	return whole ? (uint32_t)sizeof p + more : 0u;
}

static void fill(const struct save_rings *from, unsigned ring, struct reading *r, struct piece *out)
{
	out->part = (struct save_part){.ring = ring};
	stay_clear(r, given_to(from, ring));
	for (unsigned k = 0; k < MOST && r->next != r->end && out->part.bytes + LARGEST <= SAVE_PIECE; ++k) {
		const uint32_t n = take(from, ring, r->next++, &out->bytes[out->part.bytes]);
		out->part.bytes += n;
		r->said->gone += n == 0u;
	}
}

bool save_copy(const struct save_rings *from, struct save_ring said[SAVE_RINGS], const struct save_sink *to)
{
	struct reading reading[SAVE_RINGS];
	for (unsigned k = 0; k < SAVE_RINGS; ++k) {
		const uint64_t head = given_to(from, k);
		said[k] = (struct save_ring){.first = oldest(head, SAVE_START), .last = head};
		reading[k] = (struct reading){.next = said[k].first, .end = head, .said = &said[k]};
	}
	static struct piece out;
	for (;;) {
		// both threads give a record every 125 us, so the one with more left is the one further back in time
		uint64_t left[SAVE_RINGS];
		for (unsigned k = 0; k < SAVE_RINGS; ++k) {
			left[k] = reading[k].end - reading[k].next;
		}
		const unsigned ring = left[SAVE_PASSES] > left[SAVE_SLOTS] ? SAVE_PASSES : SAVE_SLOTS;
		if (left[ring] == 0u) {
			return true;
		}
		fill(from, ring, &reading[ring], &out);
		out.part.crc = crc32((const uint8_t *)&out, sizeof out.part + out.part.bytes);
		if (out.part.bytes != 0u && !to->put(to->ctx, &out, (uint32_t)sizeof out.part + out.part.bytes)) {
			return false;
		}
		to->pause(to->ctx);
	}
}
