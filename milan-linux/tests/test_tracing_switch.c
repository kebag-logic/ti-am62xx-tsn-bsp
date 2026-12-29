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
#include <signal.h>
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

// The stand-in: `body` with the verb in $1 and the file in $f. A new file each
// time: the shell of an earlier one still at work reads its own to the end.
static void stand_in(const char *body)
{
	char text[2 * PATH_MAX];
	assert(snprintf(text, sizeof text, "#!/bin/sh\nf='%s'\n%s\n", file, body) < (int)sizeof text);
	unlink(command);
	write_text(command, text);
	assert(chmod(command, 0755) == 0);
}

// What the LED shows, in words
static const char *shows(const struct tracing_switch *t, enum identify_hold hold)
{
	const struct led_look *look = tracing_switch_look(t, hold);
	return look == NULL ? "nothing" : look->delay_on == NULL ? "lit" :
		strcmp(look->delay_on, "100") == 0 ? "quick" : strcmp(look->delay_on, "500") == 0 ? "slow" :
		strcmp(look->delay_on, "1500") == 0 ? "down" : "flash";
}

static void expect(const struct tracing_switch *t, enum identify_hold hold, const char *want, const char *when)
{
	const char *got = shows(t, hold);
	if (strcmp(got, want) != 0) {
		printf("FAIL: %s: the LED shows %s, not %s\n", when, got, want);
		exit(1);
	}
}

// How many of the hung commands came to their end
static int lines_of_hung(void)
{
	char path[PATH_MAX + 8];
	snprintf(path, sizeof path, "%s.hung", file);
	int n = 0;
	FILE *f = fopen(path, "r");
	for (int c; f != NULL && (c = fgetc(f)) != EOF;) {
		n += c == '\n';
	}
	if (f != NULL) {
		fclose(f);
	}
	return n;
}

static void wait_done(struct tracing_switch *t)
{
	for (int k = 0; k < 3000 && t->child > 0; ++k) {        // 30 s: a busy host is no fault
		usleep(10000);
		tracing_switch_poll(t, 0);
	}
	assert(t->child == 0 && "the command did not end");
}

// Until the command is at its sleep, and so has its script open: the next
// stand_in() takes the script's name away
static void wait_asleep(pid_t pid)
{
	char path[64], children[32] = "";
	snprintf(path, sizeof path, "/proc/%d/task/%d/children", (int)pid, (int)pid);
	for (int k = 0; k < 3000 && children[0] == 0; ++k) {    // 30 s: a busy host is no fault
		usleep(10000);
		FILE *f = fopen(path, "r");
		assert(f != NULL && "the command has ended");
		if (fgets(children, sizeof children, f) == NULL) {
			children[0] = 0;
		}
		fclose(f);
	}
	assert(children[0] != 0 && "the command does not sleep");
}

static void long_press(struct tracing_switch *t, const char *pattern)
{
	expect(t, IDENTIFY_DOWN, "lit", "the button is down");
	tracing_switch_offer(t);
	expect(t, IDENTIFY_LONG, pattern, "held for 5 s");
	tracing_switch_run(t);
}

// A long press whose command is given up, 60 s after `now`; its PID
static pid_t hang(struct tracing_switch *t, uint64_t now)
{
	long_press(t, "slow");
	pid_t hung = t->child;
	wait_asleep(hung);
	tracing_switch_poll(t, now);
	tracing_switch_poll(t, now + 59999);
	assert(t->child == hung);
	tracing_switch_poll(t, now + 60000);
	assert(t->child == 0);
	return hung;
}

int main(int argc, char **argv)
{
	assert(argc == 2);
	snprintf(file, sizeof file, "%s/tracing.env", argv[1]);
	snprintf(command, sizeof command, "%s/avb-tracing", argv[1]);
	setenv("AVB_TRACING_FILE", file, 1);
	setenv("AVB_TRACING_BIN", command, 1);
	setenv("AVB_RUN_DIR", argv[1], 1);
	setenv("AVB_DIAGNOSTICS", "0", 1);
	struct tracing_switch t;
	tracing_switch_open(&t);
	tracing_switch_poll(&t, 0);
	expect(&t, IDENTIFY_UP, "nothing", "no file");

	// on, then off, each by the command alone. It runs in a session of its
	// own, with nothing of this process's environment, and no signal
	// blocked or ignored, as this process has SIGHUP and SIGINT (the last
	// digits), and none of its output.
	sigset_t blocked;
	sigemptyset(&blocked);
	sigaddset(&blocked, SIGHUP);
	assert(sigprocmask(SIG_BLOCK, &blocked, NULL) == 0);
	assert(signal(SIGINT, SIG_IGN) != SIG_ERR);
	stand_in("grep -q '^SigBlk:.*0$' /proc/self/status && grep -q '^SigIgn:.*[014589cd]$' /proc/self/status || exit 9\n"
		 "[ \"$(readlink /proc/$$/fd/1 /proc/$$/fd/2 | sort -u)\" = /dev/null ] || exit 9\n"
		 "[ -z \"${AVB_TRACING_FILE:-}\" ] && [ \"$(ps -o sid= -p $$ | tr -d ' ')\" = $$ ] || exit 9\n"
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

	// a second long press while the command is at work: once it has ended, the
	// LED shows what letting go will do from there
	long_press(&t, "quick");
	tracing_switch_offer(&t);
	wait_done(&t);
	expect(&t, IDENTIFY_LONG, "slow", "held on when the command ended");
	tracing_switch_run(&t);
	wait_done(&t);
	expect(&t, IDENTIFY_UP, "nothing", "off by the second press");
	puts("PASS: a press held while the last change ends switches from what that change made");

	// a press that becomes long after the command has written the file, but is
	// still at work: the LED goes on saying what the command does
	stand_in("echo AVB_MEDIA_TELEMETRY=1 > \"$f\"; sleep 1");
	long_press(&t, "quick");
	for (int k = 0; k < 3000 && !t.on; ++k) {
		usleep(1000);
		t.read_at = 0;
		tracing_switch_poll(&t, 0);
	}
	assert(t.on && t.child > 0);
	tracing_switch_offer(&t);
	expect(&t, IDENTIFY_LONG, "quick", "held while the command for on is at work");
	wait_done(&t);

	// a command that hangs is given up after 60 s, and the next press counts;
	// the command itself is left to its work, and so is a second one
	stand_in("k=0; while [ ! -e \"$f.go\" ] && [ $k -lt 1200 ]; do sleep 0.1; k=$((k + 1)); done\n"
		 "echo ended >> \"$f.hung\"");
	pid_t hung[2] = {hang(&t, 1000), hang(&t, 101000)};
	expect(&t, IDENTIFY_UP, "flash", "the hung commands given up: as the file says");
	// a press that became long before the give-up switches from the file's word then
	long_press(&t, "slow");
	pid_t third = t.child;
	wait_asleep(third);
	tracing_switch_poll(&t, 201000);
	write_text(file, "AVB_MEDIA_TELEMETRY=0\n");
	tracing_switch_offer(&t);
	tracing_switch_poll(&t, 261000);
	assert(t.child == 0);
	expect(&t, IDENTIFY_LONG, "quick", "held on when the command was given up");
	write_text(file, "AVB_MEDIA_TELEMETRY=1\n");
	t.read_at = 0;
	tracing_switch_poll(&t, 262000);
	stand_in("echo AVB_MEDIA_TELEMETRY=0 > \"$f\"");
	long_press(&t, "slow");
	wait_done(&t);
	expect(&t, IDENTIFY_UP, "nothing", "off by the press after a hung command");
	char go[PATH_MAX + 8];
	snprintf(go, sizeof go, "%s.go", file);
	write_text(go, "");
	for (int k = 0; k < 3000 && kill(third, 0) + kill(hung[0], 0) + kill(hung[1], 0) != -3; ++k) {
		usleep(10000);
		tracing_switch_poll(&t, 0);
	}
	assert(kill(third, 0) + kill(hung[0], 0) + kill(hung[1], 0) == -3 && "a hung command is left a zombie");
	assert(lines_of_hung() == 3 && "a command given up was cut off");
	puts("PASS: a command that hangs is given up after 60 s and blocks nothing");

	// the media service did not come back: shown until it does
	write_text(t.down_mark, "");
	tracing_switch_poll(&t, 0);
	t.read_at = 0;
	tracing_switch_poll(&t, 0);
	expect(&t, IDENTIFY_UP, "down", "the media service is down");
	expect(&t, IDENTIFY_DOWN, "lit", "the media service is down, the button too");
	assert(unlink(t.down_mark) == 0);
	t.read_at = 0;
	tracing_switch_poll(&t, 0);
	expect(&t, IDENTIFY_UP, "nothing", "the media service is back");
	puts("PASS: LED4 shows that the media service did not come back");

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
