// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// led.c - an LED of the board through its sysfs directory (led.h).

#define _GNU_SOURCE
#include "led.h"

#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <syslog.h>
#include <unistd.h>

#define RETRY_MS 1000u                  // a failed LED write is tried again after this

// Read dir/name's first line into buf (write_it false), or write buf to it.
// Return 0 on success or -1 on failure. System calls preserve errno;
// path truncation and short writes leave errno unspecified.
static int attribute(const char *dir, const char *name, char *buf, size_t size, bool write_it)
{
	char path[PATH_MAX];
	if (snprintf(path, sizeof path, "%s/%s", dir, name) >= (int)sizeof path) {
		return -1;
	}
	int fd = open(path, (write_it ? O_WRONLY | O_TRUNC : O_RDONLY) | O_CLOEXEC);
	if (fd < 0) {
		return -1;
	}
	ssize_t n = write_it ? write(fd, buf, strlen(buf)) : read(fd, buf, size - 1);
	int saved = errno;
	close(fd);
	errno = saved;
	if (n < 0 || (write_it && (size_t)n != strlen(buf))) {
		return -1;
	}
	if (!write_it) {
		buf[n] = 0;
		buf[strcspn(buf, "\n")] = 0;
	}
	return 0;
}

static int put(const char *dir, const char *name, const char *s)
{
	return attribute(dir, name, (char *)s, 0, true);
}

static int led_find(struct led *l, const char *led_path)
{
	if (strcmp(led_path, "auto") != 0) {
		if (strlen(led_path) >= sizeof l->path) {
			return -1;
		}
		strcpy(l->path, led_path);
		return 0;
	}
	glob_t g = {0};
	int result = -1;
	char target[PATH_MAX];
	bool have_target = realpath(l->place->node, target) != NULL;
	if (glob("/sys/class/leds/*", 0, NULL, &g) == 0) {
		for (size_t k = 0; k < g.gl_pathc; ++k) {
			char node[PATH_MAX];
			char resolved[PATH_MAX];
			const char *name = strrchr(g.gl_pathv[k], '/') + 1;
			bool match = strcmp(name, l->place->label) == 0;
			if (!match && have_target &&
			    snprintf(node, sizeof node, "%s/of_node", g.gl_pathv[k]) < (int)sizeof node) {
				match = realpath(node, resolved) != NULL && strcmp(resolved, target) == 0;
			}
			if (match) {
				snprintf(l->path, sizeof l->path, "%s", g.gl_pathv[k]);
				result = 0;
				break;
			}
		}
	}
	globfree(&g);
	if (result != 0) {
		errno = ENOENT;
	}
	return result;
}

// Give the LED back the trigger and settings it had before
static int led_restore(struct led *l)
{
	if (!l->saved) {
		return 0;
	}
	if (put(l->path, "trigger", l->trigger) != 0) {
		return -1;
	}
	if (strcmp(l->trigger, "none") == 0 && put(l->path, "brightness", l->brightness) != 0) {
		return -1;
	}
	if (strcmp(l->trigger, "timer") == 0 &&
	    (put(l->path, "delay_on", l->on) != 0 || put(l->path, "delay_off", l->off) != 0)) {
		return -1;
	}
	if (l->invert[0] != 0 && put(l->path, "invert", l->invert) != 0) {
		return -1;
	}
	l->saved = false;
	return 0;
}

// Keep the LED's trigger and settings, to give back later
static int led_save(struct led *l)
{
	char triggers[4096];
	if (attribute(l->path, "trigger", triggers, sizeof triggers, false) != 0) {
		return -1;
	}
	// the trigger in use is the bracketed one: "none [heartbeat] timer"
	char *start = strchr(triggers, '[');
	char *end = strchr(triggers, ']');
	if (start == NULL || end == NULL || end <= start || (size_t)(end - start) >= sizeof l->trigger) {
		return -1;
	}
	*end = 0;
	strcpy(l->trigger, start + 1);
	if (attribute(l->path, "brightness", l->brightness, sizeof l->brightness, false) != 0) {
		return -1;
	}
	l->invert[0] = 0;
	if (strcmp(l->trigger, "timer") == 0 &&
	    (attribute(l->path, "delay_on", l->on, sizeof l->on, false) != 0 ||
	     attribute(l->path, "delay_off", l->off, sizeof l->off, false) != 0)) {
		return -1;
	}
	if (strcmp(l->trigger, "heartbeat") == 0 &&
	    attribute(l->path, "invert", l->invert, sizeof l->invert, false) != 0) {
		return -1;
	}
	l->saved = true;
	return 0;
}

// Show a look, whatever the LED shows now
static int led_show(struct led *l, const struct led_look *look)
{
	if (look->delay_on == NULL) {
		return put(l->path, "trigger", "none") != 0 || put(l->path, "brightness", "1") != 0 ? -1 : 0;
	}
	if (put(l->path, "trigger", "timer") != 0 || put(l->path, "delay_on", look->delay_on) != 0 ||
	    put(l->path, "delay_off", look->delay_off) != 0) {
		return -1;
	}
	return 0;
}

// From one look to another the saved settings stay; from the LED's own they
// are saved afresh, since something else may have changed them meanwhile
static int led_change(struct led *l, const struct led_look *want)
{
	if (l->shown == NULL || want == NULL) {
		if (led_restore(l) != 0) {
			return -1;
		}
		if (want == NULL) {
			return 0;
		}
		if (led_save(l) != 0) {
			return -1;
		}
	}
	return led_show(l, want);
}

void led_open(struct led *l, const char *path, const struct led_place *place)
{
	char trigger[4096];
	*l = (struct led){.place = place};
	l->present = led_find(l, path) == 0 &&
		attribute(l->path, "trigger", trigger, sizeof trigger, false) == 0;
	if (!l->present) {
		syslog(LOG_ERR, "identify: %s unavailable (%s; expected %s or DT %s): %s", place->name, path,
		       place->label, place->node, strerror(errno));
	} else if (place->ours && (put(l->path, "trigger", "none") != 0 || put(l->path, "brightness", "0") != 0)) {
		syslog(LOG_ERR, "identify: %s cannot be put off (%s): %s", place->name, l->path, strerror(errno));
	}
}

void led_follow(struct led *l, const struct led_look *want, uint64_t now)
{
	bool settled = want == l->shown && (want != NULL || !l->saved);
	if (!l->present || settled || now < l->retry_at) {
		return;
	}
	if (led_change(l, want) == 0) {
		l->shown = want;
		l->failed = false;
		return;
	}
	if (!l->failed) {
		syslog(LOG_ERR, "identify: %s update failed (%s), retrying silently: %s", l->place->name, l->path,
		       strerror(errno));
		l->failed = true;
	}
	l->retry_at = now + RETRY_MS;
}

void led_close(struct led *l)
{
	if (led_restore(l) != 0) {
		syslog(LOG_ERR, "identify: %s restore failed: %s", l->place->name, strerror(errno));
	}
}
