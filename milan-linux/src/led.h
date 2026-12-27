// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// led.h - one of the board's LEDs, borrowed: it shows what this program asks
// for, and gets the trigger and settings it had before back afterwards. Only
// the identify worker uses it (identify.c), so nothing here is locked.

#ifndef MILAN_LED_H
#define MILAN_LED_H

#include <limits.h>
#include <stdbool.h>
#include <stdint.h>

// Where an LED is: its label in the device tree, or else its node there,
// whatever number sysfs gave it
struct led_place {
	const char *name;               // the schematic's, for the log
	const char *label;
	const char *node;
	bool ours;                      // nothing else uses it: its own settings are off
};

// What an LED shows. Blinking is the kernel's (the timer trigger), so a busy
// CPU 0 does not disturb it.
struct led_look {
	const char *delay_on;           // ms, or NULL: steadily lit
	const char *delay_off;
};

struct led {
	const struct led_place *place;
	bool present;
	const struct led_look *shown;   // NULL: the LED's own settings
	uint64_t retry_at;              // after a failed write, ms
	bool failed;                    // the failure is logged already
	// the LED's settings from before, to give back
	bool saved;
	char path[PATH_MAX];
	char trigger[128];
	char brightness[32];
	char on[32];                    // the timer trigger's delay_on and delay_off
	char off[32];
	char invert[32];                // the heartbeat trigger's invert
};

// Find the LED: at `path`, a sysfs directory, or with "auto" at `place`. A
// missing one is logged once here, and led_follow leaves it alone. One of
// `ours` is put off: a killed process may have left it blinking.
void led_open(struct led *l, const char *path, const struct led_place *place);
// Show `want`, or with NULL give the LED its own settings back. Called every
// turn: it writes only on a change, and a failed write is tried again after a
// second.
void led_follow(struct led *l, const struct led_look *want, uint64_t now);
// Give the LED its own settings back, at the end
void led_close(struct led *l);

#endif // MILAN_LED_H
