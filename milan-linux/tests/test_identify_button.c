// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_identify_button.c - what a press of the USER button comes to, by how
// long it is held (IDENTIFY.md, "The button"). Times are given to the logic, so
// the test takes none: each case is a list of key records and the actions
// wanted from them, once with the worker awake every 10 ms, as it is, and once
// asleep to the end of the list, as a busy CPU 0 may leave it.

#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "identify.h"

enum { UP = 0, DOWN = 1, REPEAT = 2, DROPPED = 100, RESYNC_UP, RESYNC_DOWN, LOOK };

struct record {
	uint64_t at;
	int what;
};

struct press_case {
	const char *name;
	struct record records[8];       // ends at the first with at = 0
	uint64_t end;                   // looked at until then
	const char *want;               // the actions, one letter each (letter())
};

static char letter(enum identify_action a)
{
	switch (a) {
	case IDENTIFY_SHORT_PRESS: return 'I';
	case IDENTIFY_HELD_LONG: return 'h';
	case IDENTIFY_LONG_PRESS: return 'T';
	case IDENTIFY_STUCK: return 's';
	case IDENTIFY_NOTHING: break;
	}
	return '?';
}

static const struct press_case cases[] = {
	{"a tap", {{100, DOWN}, {250, UP}}, 9000, "I"},
	{"a contact that chatters", {{100, DOWN}, {110, UP}, {120, DOWN}, {300, UP}, {310, DOWN}, {320, UP}}, 9000, "I"},
	{"a spike under 50 ms", {{100, DOWN}, {149, UP}}, 9000, ""},
	{"let go just under 1 s", {{100, DOWN}, {1099, UP}}, 9000, "I"},
	{"let go at 1 s", {{100, DOWN}, {1100, UP}}, 9000, ""},
	{"let go just under 5 s", {{100, DOWN}, {5099, UP}}, 9000, ""},
	{"let go at 5 s", {{100, DOWN}, {5100, UP}}, 9000, "hT"},
	{"held 8 s, with repeats", {{100, DOWN}, {600, REPEAT}, {3000, REPEAT}, {8100, UP}}, 9000, "hT"},
	{"let go just under 30 s", {{100, DOWN}, {30099, UP}}, 40000, "hT"},
	{"stuck: let go at 30 s", {{100, DOWN}, {30100, UP}}, 40000, "hs"},
	{"stuck for good", {{100, DOWN}}, 100000, "hs"},
	{"a tap after a stuck press", {{100, DOWN}, {50000, UP}, {60000, DOWN}, {60200, UP}}, 70000, "hsI"},
	{"two long presses", {{100, DOWN}, {6000, UP}, {7000, DOWN}, {13000, UP}}, 20000, "hThT"},
	{"a chatter in a long press", {{100, DOWN}, {3000, UP}, {3020, DOWN}, {6000, UP}}, 9000, "hT"},
	{"held since before the start", {{100, RESYNC_DOWN}, {9000, UP}}, 12000, ""},
	{"the same, then a tap", {{100, RESYNC_DOWN}, {9000, UP}, {10000, DOWN}, {10200, UP}}, 12000, "I"},
	{"records lost in a long press", {{100, DOWN}, {6000, DROPPED}, {6010, RESYNC_DOWN}, {7000, UP}}, 9000, "h"},
	{"a press and a release from before a resync", {{5000, RESYNC_UP}, {4000, DOWN}, {4200, UP}}, 9000, ""},
	{"a tap, its release read after 5 s", {{100, DOWN}, {5200, LOOK}, {300, UP}}, 9000, "hI"},
	{"a press of 3 s, its release read after 5 s", {{100, DOWN}, {5200, LOOK}, {3100, UP}}, 9000, "h"},
	{"the release lost", {{100, DOWN}, {3000, DROPPED}, {3010, RESYNC_UP}}, 40000, ""},
};

static void give(struct identify_button *b, const struct record *r)
{
	struct input_event e = {.type = EV_KEY, .code = KEY_PROG1, .value = r->what};
	switch (r->what) {
	case DROPPED:
		e = (struct input_event){.type = EV_SYN, .code = SYN_DROPPED};
		identify_button_event(b, &e, r->at);
		assert(b->hold == IDENTIFY_UP);         // at once: the LED must not wait for the resync
		break;
	case LOOK:              // the worker goes by the clock while a record is still unread
		break;
	case RESYNC_UP:
	case RESYNC_DOWN:
		identify_button_resync(b, r->what == RESYNC_DOWN, r->at);
		break;
	default:
		identify_button_event(b, &e, r->at);
	}
}

static void collect(struct identify_button *b, uint64_t now, char *got, size_t size)
{
	enum identify_action a;
	while ((a = identify_button_tick(b, now)) != IDENTIFY_NOTHING) {
		size_t n = strlen(got);
		assert(n + 1 < size);
		got[n] = letter(a);
		got[n + 1] = 0;
	}
}

// Run a case with the worker awake every `step` ms; 0: only at its records,
// read late in one batch, and at the end
static bool passes(const struct press_case *c, unsigned step, bool long_press, const char *want)
{
	struct identify_button b = {.code = KEY_PROG1, .long_press = long_press};
	char got[16] = "";
	uint64_t now = 0;
	for (const struct record *r = c->records; r < c->records + 8 && r->at != 0; ++r) {
		for (; step != 0 && now < r->at; now += step) {
			collect(&b, now, got, sizeof got);
		}
		collect(&b, r->at, got, sizeof got);
		give(&b, r);
	}
	for (; step != 0 && now < c->end; now += step) {
		collect(&b, now, got, sizeof got);
	}
	collect(&b, c->end, got, sizeof got);
	bool ok = strcmp(got, want) == 0;
	printf("%s: %s, %s%s: \"%s\"%s%s\n", ok ? "PASS" : "FAIL", c->name, step ? "awake" : "read late",
	       long_press ? "" : ", a key without a long press", got, ok ? "" : ", wanted ", ok ? "" : want);
	return ok;
}

int main(void)
{
	unsigned failed = 0;
	for (size_t k = 0; k < sizeof cases / sizeof cases[0]; ++k) {
		failed += !passes(&cases[k], 10, true, cases[k].want);
		failed += !passes(&cases[k], 0, true, cases[k].want);
	}
	// a PMIC's power key: the board loses its power in a long press
	const struct press_case power = {"held 8 s", {{100, DOWN}, {8100, UP}}, 40000, ""};
	failed += !passes(&power, 10, false, "");
	return failed != 0;
}
