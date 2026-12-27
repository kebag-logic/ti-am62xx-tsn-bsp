// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tracing_switch.h - the audio tracing's switch, from the USER button's side
// (identify.c, docs/audio-tracing.md). The switch is one file under /data, and
// one command changes it, avb-tracing: a long press runs that command, and the
// file alone says what the switch is. Only the identify worker calls this.

#ifndef MILAN_TRACING_SWITCH_H
#define MILAN_TRACING_SWITCH_H

#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <sys/types.h>

#include "identify.h"
#include "led.h"

#define TRACING_LATE_MAX 4u             // commands given up and still at work, each after a wait of its own

struct tracing_switch {
	const char *file;               // AVB_TRACING_FILE, or the board's
	const char *command;            // AVB_TRACING_BIN, or the board's
	bool blocked;                   // DIAG is on: the threads cannot trace, nothing is changed
	char down_mark[PATH_MAX];       // milan-bridge.sh's: there while the media service has not come back
	bool on;                        // the file's word, read each second
	bool down;                      // the mark is there, looked for each second
	uint64_t read_at;               // when to read it again, ms
	bool target;                    // what the long press under way switches to
	pid_t child;                    // the command at work, or 0
	uint64_t give_up_at;            // when it is no longer waited for, ms; 0: just started
	pid_t late[TRACING_LATE_MAX];   // the ones given up, each until it ends, or 0
};

// The LED of the switch, LED4, which nothing else on the board uses
extern const struct led_place tracing_led_place;
// "auto", or the sysfs directory AVB_TRACING_LED names
const char *tracing_led_path(void);

void tracing_switch_open(struct tracing_switch *t);
// Each turn of the worker: read the file, and see whether the command ended
void tracing_switch_poll(struct tracing_switch *t, uint64_t now);
// The press has become long: settle what letting go will switch to
void tracing_switch_offer(struct tracing_switch *t);
// The long press was let go: run the command. It does not wait for it.
void tracing_switch_run(struct tracing_switch *t);
// What the LED shows with a press this far; NULL: its own settings
const struct led_look *tracing_switch_look(const struct tracing_switch *t, enum identify_hold hold);

#endif // MILAN_TRACING_SWITCH_H
