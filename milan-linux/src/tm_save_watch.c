// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tm_save_watch.c - whether something went wrong since the last look, from
// counts that are kept anyway (tm_save.h). No line of a ring is read for it.

#include <stdio.h>

#include "shmblk.h"
#include "tm_save.h"
#include "usb_missed.h"

const char *const save_cause_names[SAVE_CAUSES] = {
	[SAVE_TALKER_FAULT] = "a slot sent late, skipped or refused",
	[SAVE_LISTENER_FAULT] = "a packet missing, out of order, late or early",
	[SAVE_UNDERRUN] = "too few frames from the USB host",
	[SAVE_UNLOCKED] = "an input lost its lock or its stream",
	[SAVE_USB_MISSED] = "a USB audio packet missed",
};

void save_counts_add(struct save_counts *to, const struct save_counts *c)
{
	for (unsigned k = 0; k < SAVE_CAUSES; ++k) {
		to->n[k] += c->n[k];
	}
}

// A count that went back started over: it says nothing of what came between
static uint64_t since(uint64_t now, uint64_t before)
{
	return now > before ? now - before : 0u;
}

static bool same_binding(const struct milan_media_listener *a, const struct milan_media_listener *b)
{
	return a->milan.binds == b->milan.binds && a->stream_id == b->stream_id;
}

// An unbinding unlocks an input too, and leaves it inactive; an interruption is counted for no unbinding
static uint64_t locks_lost(const struct milan_media *now, const struct milan_media *before)
{
	uint64_t lost = 0;
	for (unsigned i = 0; i < now->n_listeners && i < MILAN_MEDIA_MAX_AAF; ++i) {
		const struct milan_media_listener *a = &now->listener[i], *b = &before->listener[i];
		if (same_binding(a, b)) {
			lost += since(a->stream_interrupted, b->stream_interrupted);
			lost += a->active != 0u ? since(a->media_unlocked, b->media_unlocked) : 0u;
		}
	}
	return lost;
}

// Every output repeats the one FIFO's count
static uint64_t underruns(const struct milan_media *now, const struct milan_media *before)
{
	return now->n_talkers != 0u ? since(now->talker[0].underruns, before->talker[0].underruns) : 0u;
}

bool save_block_read(const char *media_name, struct media_tm *tm)
{
	char block[96];
	return snprintf(block, sizeof block, "%s" MEDIA_TM_SUFFIX, media_name) < (int)sizeof block &&
	       shmblk_read(block, tm, sizeof *tm, MEDIA_TM_MAGIC, MEDIA_TM_VERSION) && tm->published_ns != 0;
}

bool save_watch_look(struct save_watch *w, int64_t now_ns, struct save_counts *c)
{
	static struct milan_media media;
	static struct media_tm tm;
	*c = (struct save_counts){{0}};
	if (!save_block_read(w->media_name, &tm) || !milan_media_read(w->media_name, &media)) {
		return false;
	}
	long long in = 0, out = 0;
	const bool usb = usb_missed_read(w->sysfs, &in, &out) == 0;
	if (tm.writer_pid != w->pid) {
		w->pid = tm.writer_pid;
		w->since_ns = now_ns;
	}
	if (now_ns - w->since_ns >= SAVE_SETTLE_NS) {
		c->n[SAVE_TALKER_FAULT] = since(tm.talker.found, w->tm.talker.found);
		c->n[SAVE_LISTENER_FAULT] = since(tm.listener.found, w->tm.listener.found);
		c->n[SAVE_UNDERRUN] = underruns(&media, &w->media);
		c->n[SAVE_UNLOCKED] = locks_lost(&media, &w->media);
		c->n[SAVE_USB_MISSED] = usb && w->usb ? since((uint64_t)in, (uint64_t)w->usb_in) +
							since((uint64_t)out, (uint64_t)w->usb_out) : 0u;
	}
	w->tm = tm;
	w->media = media;
	w->usb = usb;
	w->usb_in = in;
	w->usb_out = out;
	return true;
}
