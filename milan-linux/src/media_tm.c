// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_tm.c - milan-mediad's main thread's side of media_tm.h: it maps the
// media threads' rings, takes their records every 100 ms and writes the block.
// All of it runs on the housekeeping CPU.
//
// It only counts the records so far: those taken, those written over before it
// took them, and those whose number is not the one expected.

#define _GNU_SOURCE
#include "media_tm_roll.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

#include "media.h"
#include "shmblk.h"

struct mtm_passes *mtm_passes;
struct mtm_slots *mtm_slots;

// How far the main thread has come with a ring
struct feed {
	uint64_t next;                  // the serial it takes next
	uint64_t taken, lost, wrong;
};

static struct feed talker_feed, listener_feed;
static struct media_tm report;
static struct media_tm *block;

bool media_tm_requested(void)
{
	const char *v = getenv("AVB_MEDIA_TELEMETRY");
	return v != NULL && strcmp(v, "1") == 0;
}

// False when the name does not fit: cut short, it could be the media block's own
static bool block_name(char *out, size_t len, const char *media_name)
{
	int n = snprintf(out, len, "%s" MEDIA_TM_SUFFIX, media_name);
	return n > 0 && (size_t)n < len;
}

// ---- the rings' memory --------------------------------------------------------------------------

// Every page there before the thread runs, or a page fault would be in its pass. milan-mediad's mlockall keeps them
static void *ring_map(size_t size)
{
	void *p = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_POPULATE, -1, 0);
	return p != MAP_FAILED ? p : NULL;
}

static void rings_unmap(void)
{
	if (mtm_passes != NULL) {
		munmap(mtm_passes, sizeof *mtm_passes);
	}
	if (mtm_slots != NULL) {
		munmap(mtm_slots, sizeof *mtm_slots);
	}
	mtm_passes = NULL;
	mtm_slots = NULL;
}

static bool rings_map(bool talks, bool listens)
{
	mtm_slots = talks ? ring_map(sizeof *mtm_slots) : NULL;
	mtm_passes = listens ? ring_map(sizeof *mtm_passes) : NULL;
	if ((talks && mtm_slots == NULL) || (listens && mtm_passes == NULL)) {
		const int why = errno;
		rings_unmap();
		errno = why;
		return false;
	}
	return true;
}

bool media_tm_start(const char *media_name, const struct mtm_settings *set, void (*log)(int, const char *, ...))
{
	char name[96];
	(void)log;
	if (!block_name(name, sizeof name, media_name)) {
		errno = ENAMETOOLONG;
		return false;
	}
	if (!rings_map(set->talks, set->inputs != 0u)) {
		return false;
	}
	talker_feed = listener_feed = (struct feed){0};
	report = (struct media_tm){.size = sizeof report, .talks = set->talks, .inputs = set->inputs, .lead_ns = set->lead_ns,
				   .fixed_delay_ns = set->fixed_delay_ns, .late_ns = set->late_ns, .guard_ns = set->guard_ns,
				   .stop_ns = set->stop_ns, .loops = set->loops};
	block = shmblk_create(name, sizeof *block, MEDIA_TM_MAGIC, MEDIA_TM_VERSION);
	if (block == NULL) {
		const int why = errno;
		rings_unmap();
		errno = why;
	}
	return block != NULL;
}

void media_tm_remove(const char *media_name)
{
	char name[96];
	if (block_name(name, sizeof name, media_name)) {
		(void)shm_unlink(name);
	}
}

// ---- the records --------------------------------------------------------------------------------

// A record copied: false when it was written over. `number`: the one it carries
static bool take_slot(uint64_t serial, uint32_t *number)
{
	struct mtm_slot s;
	const bool kept = mtm_take_slot(mtm_slots, serial, &s);
	*number = s.serial;
	return kept;
}

static bool take_pass(uint64_t serial, uint32_t *number)
{
	struct mtm_pass p;
	struct mtm_pdu pdu[MTM_PDUS];
	const bool kept = mtm_take_pass(mtm_passes, serial, &p, pdu);
	*number = p.serial;
	return kept;
}

// Past the records written over, the one being written over now with them
static void skip_lost(struct feed *f, uint64_t head)
{
	if (head - f->next >= MTM_RING) {
		const uint64_t oldest = head - MTM_RING + 1u;
		f->lost += oldest - f->next;
		f->next = oldest;
	}
}

// All records given by now
static void take_ring(const _Atomic uint64_t *ring_head, struct feed *f, bool (*take)(uint64_t serial, uint32_t *number))
{
	const uint64_t head = atomic_load_explicit(ring_head, memory_order_acquire);
	skip_lost(f, head);
	while (f->next != head) {
		uint32_t number;
		if (!take(f->next, &number)) {
			skip_lost(f, atomic_load_explicit(ring_head, memory_order_acquire));
			if (head - f->next > MTM_RING) {
				return;         // even `head` is written over: the rest at the next tick
			}
			continue;
		}
		f->wrong += number != (uint32_t)f->next;
		f->taken++;
		f->next++;
	}
}

static void show(struct mtm_stat *s, const struct feed *f, int64_t now)
{
	s->end_ns = now;
	s->samples = f->taken;
	s->lost = f->lost;
	s->left_out = f->lost + f->wrong;
}

static void publish(int64_t now, int64_t gptp_now)
{
	report.published_ns = now;
	report.published_gptp_ns = gptp_now;
	shmblk_begin(block);
	memcpy((char *)block + sizeof(struct shmblk_hdr), (const char *)&report + sizeof(struct shmblk_hdr),
	       sizeof report - sizeof(struct shmblk_hdr));
	shmblk_end(block);
}

void media_tm_roll(struct loop *talker_loop, struct loop *listener_loop, int64_t now, int64_t gptp_now)
{
	(void)talker_loop;
	(void)listener_loop;
	if (mtm_slots != NULL) {
		take_ring(&mtm_slots->head, &talker_feed, take_slot);
		show(&report.stat[MTM_TALKER_SLACK], &talker_feed, now);
	}
	if (mtm_passes != NULL) {
		take_ring(&mtm_passes->head, &listener_feed, take_pass);
		show(&report.stat[MTM_LISTENER_SLACK], &listener_feed, now);
	}
	publish(now, gptp_now);
}
