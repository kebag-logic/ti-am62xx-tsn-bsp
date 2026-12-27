// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// identify_button.c - what a press of the identify key comes to. A press and a
// release count once they have held 50 ms; a repeat and the records from before
// a resync do not. Everything acts at the release, so a long press is never
// also a short one, and a key that is stuck does nothing.

#include "identify.h"

#include <string.h>

// The boards' identify keys, by evdev device name (IDENTIFY.md)
static const struct identify_source sources[] = {
	// PocketBeagle 2 USER button, gpio-keys in the Ethernet Cap tree
	{"pb2-identify", KEY_PROG1, true},
	// TPS65219 PMIC push button (drivers/input/misc/tps65219-pwrbutton.c).
	// Not the SK-AM62B-P1's SW5: that board has no identify key (-B none).
	// No long press: the PMIC cuts the power at one of 7.2 to 8.8 s.
	{"tps65219-pwrbutton", KEY_POWER, false},
};

const struct identify_source *identify_source_find(const char *name)
{
	for (size_t k = 0; k < sizeof sources / sizeof sources[0]; ++k) {
		if (strcmp(sources[k].name, name) == 0) {
			return &sources[k];
		}
	}
	return NULL;
}

void identify_button_event(struct identify_button *b, const struct input_event *e, uint64_t now)
{
	if (e->type == EV_SYN && e->code == SYN_DROPPED) {
		identify_button_lost(b);
		return;
	}
	// a record from before the last open or resync, which has its outcome
	if (now < b->since) {
		return;
	}
	// value 2 is a repeat
	if (!b->dropping && e->type == EV_KEY && e->code == b->code && (e->value == 0 || e->value == 1) &&
	    b->raw != (e->value != 0)) {
		b->raw = e->value != 0;
		b->since = now;
	}
}

// The key was let go: what the press it ends came to, by the kernel's stamps.
// `hold` may be ahead of them: it goes by the clock, also while the release is
// still unread.
static enum identify_action released(struct identify_button *b)
{
	enum identify_hold hold = b->hold;
	b->hold = IDENTIFY_UP;
	uint64_t ms = b->since - b->pressed_at;
	if (hold == IDENTIFY_LONG && ms >= IDENTIFY_LONG_MS) {
		return IDENTIFY_LONG_PRESS;
	}
	return hold != IDENTIFY_UP && ms < IDENTIFY_SHORT_MS ? IDENTIFY_SHORT_PRESS : IDENTIFY_NOTHING;
}

// The key is held on: whether that makes the press long, or stuck
static enum identify_action held(struct identify_button *b, uint64_t now)
{
	uint64_t ms = now - b->pressed_at;
	if (b->hold == IDENTIFY_DOWN && b->long_press && ms >= IDENTIFY_LONG_MS) {
		b->hold = IDENTIFY_LONG;
		return IDENTIFY_HELD_LONG;
	}
	if (b->hold == IDENTIFY_LONG && ms >= IDENTIFY_STUCK_MS) {
		b->hold = IDENTIFY_UP;
		return IDENTIFY_STUCK;
	}
	return IDENTIFY_NOTHING;
}

enum identify_action identify_button_tick(struct identify_button *b, uint64_t now)
{
	if (b->dropping || now < b->since) {
		return IDENTIFY_NOTHING;
	}
	if (b->stable == b->raw) {
		return held(b, now);
	}
	if (now - b->since < IDENTIFY_DEBOUNCE_MS) {
		return IDENTIFY_NOTHING;
	}
	b->stable = b->raw;
	if (!b->stable) {
		return released(b);
	}
	b->hold = IDENTIFY_DOWN;
	b->pressed_at = b->since;
	return held(b, now);
}

void identify_button_lost(struct identify_button *b)
{
	b->dropping = true;
	b->hold = IDENTIFY_UP;
}

void identify_button_resync(struct identify_button *b, bool down, uint64_t now)
{
	b->raw = down;
	b->stable = down;
	b->dropping = false;
	b->since = now;
	b->hold = IDENTIFY_UP;
}
