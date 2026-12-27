// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_tracing_switch.c - the audio tracing's switch from the button's side
// (tracing_switch.h), with a stand-in for avb-tracing that writes the file, or
// fails.
//
// usage: test_tracing_switch DIRECTORY (empty; it writes its files there)

#define _GNU_SOURCE
#include <assert.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "tracing_switch.h"

static char file[PATH_MAX];
static char command[PATH_MAX];

static void write_text(const char *path, const char *text)
{
	FILE *f = fopen(path, "w");
	assert(f != NULL && fputs(text, f) >= 0 && fclose(f) == 0);
}

// The stand-in: `body` with the verb in $1 and the file in $f
static void stand_in(const char *body)
{
	char text[2 * PATH_MAX];
	assert(snprintf(text, sizeof text, "#!/bin/sh\nf='%s'\n%s\n", file, body) < (int)sizeof text);
	write_text(command, text);
	assert(chmod(command, 0755) == 0);
}

// What the LED shows, in words
static const char *shows(const struct tracing_switch *t, enum identify_hold hold)
{
	const struct led_look *look = tracing_switch_look(t, hold);
	return look == NULL ? "nothing" : look->delay_on == NULL ? "lit" :
		strcmp(look->delay_on, "100") == 0 ? "quick" : strcmp(look->delay_on, "500") == 0 ? "slow" : "flash";
}

static void expect(const struct tracing_switch *t, enum identify_hold hold, const char *want, const char *when)
{
	const char *got = shows(t, hold);
	if (strcmp(got, want) != 0) {
		printf("FAIL: %s: the LED shows %s, not %s\n", when, got, want);
		exit(1);
	}
}

static void wait_done(struct tracing_switch *t)
{
	for (int k = 0; k < 500 && t->child > 0; ++k) {
		usleep(10000);
		tracing_switch_poll(t, 0);
	}
	assert(t->child == 0 && "the command did not end");
}

static void long_press(struct tracing_switch *t, const char *pattern)
{
	expect(t, IDENTIFY_DOWN, "lit", "the button is down");
	tracing_switch_offer(t);
	expect(t, IDENTIFY_LONG, pattern, "held for 5 s");
	tracing_switch_run(t);
}

int main(int argc, char **argv)
{
	assert(argc == 2);
	snprintf(file, sizeof file, "%s/tracing.env", argv[1]);
	snprintf(command, sizeof command, "%s/avb-tracing", argv[1]);
	setenv("AVB_TRACING_FILE", file, 1);
	setenv("AVB_TRACING_BIN", command, 1);
	setenv("AVB_DIAGNOSTICS", "0", 1);
	struct tracing_switch t;
	tracing_switch_open(&t);
	tracing_switch_poll(&t, 0);
	expect(&t, IDENTIFY_UP, "nothing", "no file");

	// on, then off, each by the command alone. It runs in a session of its
	// own, with nothing of this process's environment.
	stand_in("[ -z \"${AVB_TRACING_FILE:-}\" ] && [ \"$(ps -o sid= -p $$ | tr -d ' ')\" = $$ ] || exit 9\n"
		 "sleep 0.2; echo AVB_MEDIA_TELEMETRY=$([ \"$1\" = on ] && echo 1 || echo 0) > \"$f\"");
	long_press(&t, "quick");
	expect(&t, IDENTIFY_UP, "quick", "the command at work");
	pid_t first = t.child;
	assert(first > 0);
	tracing_switch_offer(&t);
	tracing_switch_run(&t);
	assert(t.child == first && "a press while the command is at work starts no second one");
	wait_done(&t);
	expect(&t, IDENTIFY_UP, "flash", "tracing on");
	long_press(&t, "slow");
	wait_done(&t);
	expect(&t, IDENTIFY_UP, "nothing", "tracing off");
	puts("PASS: a long press switches on, the next one off, by the command alone; the LED follows the file");

	// a user's command line changes the file: seen within a second
	write_text(file, "AVB_MEDIA_TELEMETRY=1\n");
	tracing_switch_poll(&t, 500);
	tracing_switch_poll(&t, 1500);
	expect(&t, IDENTIFY_UP, "flash", "switched on from the command line");
	// only the exact line is on, as avb-tracing reads it
	const char *others[] = {"", "AVB_MEDIA_TELEMETRY=0\n", "AVB_MEDIA_TELEMETRY=1", "AVB_MEDIA_TELEMETRY=1\nX=1\n",
				"AVB_MEDIA_TELEMETRY=10\n"};
	for (size_t k = 0; k < sizeof others / sizeof others[0]; ++k) {
		write_text(file, others[k]);
		tracing_switch_poll(&t, 10000 * (k + 1));
		expect(&t, IDENTIFY_UP, "nothing", others[k]);
	}
	puts("PASS: a change from the command line is seen; any other content is off");

	// a command that fails, or is missing: the LED shows what the file says
	stand_in("exit 1");
	long_press(&t, "quick");
	wait_done(&t);
	expect(&t, IDENTIFY_UP, "nothing", "the command failed");
	assert(unlink(command) == 0);
	long_press(&t, "quick");
	assert(t.child == 0);
	expect(&t, IDENTIFY_UP, "nothing", "no command");
	puts("PASS: a failed or missing command changes nothing, and the LED says so");

	// diagnostics on: the threads cannot trace, nothing is switched or shown
	stand_in("echo ran > \"$f\"");
	write_text(file, "AVB_MEDIA_TELEMETRY=1\n");
	setenv("AVB_DIAGNOSTICS", "1", 1);
	tracing_switch_open(&t);
	tracing_switch_poll(&t, 0);
	expect(&t, IDENTIFY_UP, "nothing", "diagnostics on");
	long_press(&t, "nothing");
	assert(t.child == 0);
	puts("PASS: with diagnostics on a long press changes nothing");
	return 0;
}
