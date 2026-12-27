// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// tracing_switch.c - the audio tracing's switch (tracing_switch.h).

#define _GNU_SOURCE
#include "tracing_switch.h"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <syslog.h>
#include <unistd.h>

#include "diagnostics.h"

#define FILE_DEFAULT "/data/etc/avb/tracing.env"
#define COMMAND_DEFAULT "/usr/sbin/avb-tracing"
#define SWITCH_ON "AVB_MEDIA_TELEMETRY=1\n"     // the file's whole content (avb-tracing)
#define RUN_DEFAULT "/run/avb"
#define READ_MS 1000u                   // the command line may change the file too
#define GIVE_UP_MS 60000u               // a change takes a few seconds, unless another start holds it up

const struct led_place tracing_led_place = {"LED4", "kl:tracing", "/sys/firmware/devicetree/base/leds/led-4", true};

// Steadily lit: the press is seen. Quick and slow blinking: letting go now
// switches the tracing on, or off. A short flash every 3 s: it is on. Slowly on
// and off, 1.5 s each: the media service did not come back, there is no sound.
static const struct led_look look_held = {NULL, NULL};
static const struct led_look look_to_on = {"100", "100"};
static const struct led_look look_to_off = {"500", "500"};
static const struct led_look look_on = {"50", "2950"};
static const struct led_look look_down = {"1500", "1500"};

static const char *setting(const char *name, const char *otherwise)
{
	const char *value = getenv(name);
	return value != NULL && value[0] != 0 ? value : otherwise;
}

const char *tracing_led_path(void)
{
	return setting("AVB_TRACING_LED", "auto");
}

// Whether the file switches the tracing on: avb-tracing's own test. A missing
// file, or any other content, is off.
static bool file_on(const char *path)
{
	char text[sizeof SWITCH_ON + 1];
	int fd = open(path, O_RDONLY | O_CLOEXEC);
	if (fd < 0) {
		return false;
	}
	ssize_t n = read(fd, text, sizeof text);
	close(fd);
	return n == (ssize_t)strlen(SWITCH_ON) && memcmp(text, SWITCH_ON, (size_t)n) == 0;
}

void tracing_switch_open(struct tracing_switch *t)
{
	*t = (struct tracing_switch){
		.file = setting("AVB_TRACING_FILE", FILE_DEFAULT),
		.command = setting("AVB_TRACING_BIN", COMMAND_DEFAULT),
		.blocked = diagnostics_requested(),
	};
	snprintf(t->down_mark, sizeof t->down_mark, "%s/media-down", setting("AVB_RUN_DIR", RUN_DEFAULT));
}

// The command ended: the file says whether it switched, the log why not. A
// press that became long meanwhile will switch from what the file says now.
static void reap(struct tracing_switch *t)
{
	int status = 0;
	pid_t pid = waitpid(t->child, &status, WNOHANG);
	if (pid == 0 || (pid < 0 && errno == EINTR)) {
		return;
	}
	t->child = 0;
	t->read_at = 0;
	if (pid > 0 && WIFEXITED(status) && WEXITSTATUS(status) == 0) {
		syslog(LOG_NOTICE, "button: audio tracing %s", t->target ? "on" : "off");
	} else {
		syslog(LOG_ERR, "button: %s %s failed; its own log line says why", t->command,
		       t->target ? "on" : "off");
	}
	tracing_switch_offer(t);
}

// The commands given up are still this process's to collect once they end
static void reap_late(struct tracing_switch *t)
{
	for (size_t k = 0; k < TRACING_LATE_MAX; ++k) {
		if (t->late[k] > 0 && waitpid(t->late[k], NULL, WNOHANG) != 0) {
			t->late[k] = 0;
		}
	}
}

// With no place left it is not collected: a finished process's entry stays
// until this service ends, and does no harm.
static void remember_late(struct tracing_switch *t, pid_t pid)
{
	for (size_t k = 0; k < TRACING_LATE_MAX; ++k) {
		if (t->late[k] == 0) {
			t->late[k] = pid;
			return;
		}
	}
}

// Without an end to the wait, a command that hangs would block the button for
// good. It is left alone: it may be in the middle of a restart.
static void give_up(struct tracing_switch *t)
{
	syslog(LOG_ERR, "button: %s %s is still at work after %u s: no longer waited for", t->command,
	       t->target ? "on" : "off", GIVE_UP_MS / 1000u);
	remember_late(t, t->child);
	t->child = 0;
	t->read_at = 0;
	tracing_switch_offer(t);
}

void tracing_switch_poll(struct tracing_switch *t, uint64_t now)
{
	reap_late(t);
	if (t->child > 0) {
		reap(t);
	}
	if (t->child > 0 && t->give_up_at == 0) {
		t->give_up_at = now + GIVE_UP_MS;
	} else if (t->child > 0 && now >= t->give_up_at) {
		give_up(t);
	}
	if (now >= t->read_at) {
		t->on = file_on(t->file);
		t->down = access(t->down_mark, F_OK) == 0;
		t->read_at = now + READ_MS;
	}
}

void tracing_switch_offer(struct tracing_switch *t)
{
	if (t->child == 0) {
		t->target = !file_on(t->file);
	}
}

// The command in a session of its own, with no signal blocked or ignored and
// nothing of this process's to write to: it outlives this process if the
// service stops.
// It starts from this thread, so on CPU 0 and best effort, and with a clean
// environment, as a user's command line has none of this service's settings.
static int start_command(struct tracing_switch *t, const char *verb)
{
	char *const argv[] = {(char *)t->command, (char *)verb, NULL};
	char *const env[] = {"PATH=/usr/sbin:/usr/bin:/sbin:/bin", NULL};
	sigset_t none, all;
	sigemptyset(&none);
	sigfillset(&all);
	posix_spawnattr_t attr;
	int rc = posix_spawnattr_init(&attr);
	if (rc != 0) {
		return rc;
	}
	posix_spawn_file_actions_t files;
	rc = posix_spawn_file_actions_init(&files);
	if (rc == 0) {
		rc = posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSID | POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF);
		rc = rc != 0 ? rc : posix_spawnattr_setsigmask(&attr, &none);
		rc = rc != 0 ? rc : posix_spawnattr_setsigdefault(&attr, &all);
		for (int fd = 0; rc == 0 && fd <= 2; ++fd) {
			rc = posix_spawn_file_actions_addopen(&files, fd, "/dev/null", O_RDWR, 0);
		}
		rc = rc != 0 ? rc : posix_spawn(&t->child, t->command, &files, &attr, argv, env);
		posix_spawn_file_actions_destroy(&files);
	}
	posix_spawnattr_destroy(&attr);
	return rc;
}

void tracing_switch_run(struct tracing_switch *t)
{
	const char *verb = t->target ? "on" : "off";
	if (t->blocked) {
		syslog(LOG_WARNING, "button: diagnostics are on (avb-diag), audio tracing stays as it is");
		return;
	}
	if (t->child > 0) {
		syslog(LOG_WARNING, "button: the last change is still at work, this press is ignored");
		return;
	}
	t->give_up_at = 0;
	int rc = start_command(t, verb);
	if (rc != 0) {
		t->child = 0;
		syslog(LOG_ERR, "button: %s %s: %s", t->command, verb, strerror(rc));
	}
}

const struct led_look *tracing_switch_look(const struct tracing_switch *t, enum identify_hold hold)
{
	if (t->child > 0) {
		return t->target ? &look_to_on : &look_to_off;
	}
	if (hold == IDENTIFY_DOWN) {
		return &look_held;
	}
	if (t->blocked) {
		return NULL;
	}
	if (hold == IDENTIFY_LONG) {
		return t->target ? &look_to_on : &look_to_off;
	}
	if (t->down) {
		return &look_down;
	}
	return t->on ? &look_on : NULL;
}
