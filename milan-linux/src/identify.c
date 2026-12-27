// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// identify.c - the USER button (IDENTIFY.md): a worker thread on CPU 0,
// SCHED_OTHER, reads the board's identify key (-b: pb2-identify or
// tps65219-pwrbutton, identify_source_find; none with -B none) and drives two
// LEDs. A long press switches the audio tracing (tracing_switch.h). For a short
// one, Identify, the control loop alone toggles CONTROL_IDENTIFY
// (identify_service), and the AECP core notifies every registered controller
// (IEEE 1722.1-2021 7.3.4, 7.5.2; Milan v1.2 5.3.12, 5.4.5.2). LED3 blinks at
// five times the heartbeat's idle rate while IDENTIFY is on, and gets its
// trigger back after.

#define _GNU_SOURCE
#include "identify.h"

#include <errno.h>
#include <fcntl.h>
#include <glob.h>
#include <poll.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <syslog.h>
#include <time.h>
#include <unistd.h>

#include "aecp.h"
#include "led.h"
#include "thread_end.h"
#include "tracing_switch.h"

// The heartbeat trigger's idle period (ledtrig-heartbeat.c: 300 + 6720 / 7 =
// 1260 ms) over five, in equal halves: 126 ms on, 126 ms off
#define BLINK_HALF_MS "126"
#define RETRY_MS 1000u                  // a missing input is looked for again after this
#define POLL_MS 10                      // the worker's longest wait for a key event

static pthread_t worker;
static struct thread_end worker_end;    // the worker has ended (identify_stop_within)
static bool started;
static const char *input_path;          // -B: "auto", an evdev path (a glob pattern), or "none": no key
static const struct identify_source *source; // -b: the evdev device's name and its key
static const char *led_path;            // -I: "auto" or an LED's sysfs directory
static atomic_bool stopping;
static atomic_bool desired;             // the control loop's IDENTIFY, for the worker's LED
static atomic_uint presses;             // the worker's short presses the control loop has not toggled yet

// The LED of Identify: schematic LED3, on a tree without the label its node
static const struct led_place identify_led_place = {"LED3", "kl:identify", "/sys/firmware/devicetree/base/leds/led-3", false};
static const struct led_look identify_look = {BLINK_HALF_MS, BLINK_HALF_MS};

// What the worker thread alone holds
struct worker {
	int fd;                         // the evdev device, or -1
	bool missing;                   // its absence is logged already
	uint64_t retry_input;
	struct identify_button button;
	struct led identify_led;
	struct led tracing_led;
	struct tracing_switch tracing;
};

static uint64_t now_ms(void)
{
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return (uint64_t)t.tv_sec * 1000u + (uint64_t)t.tv_nsec / 1000000u;
}

// Start over from the key's state now: a key held at the open or at a resync
// is no new press
static bool key_state(int fd, struct identify_button *b)
{
	unsigned char keys[(KEY_MAX + 8) / 8] = {0};
	if (ioctl(fd, EVIOCGKEY(sizeof keys), keys) < 0) {
		return false;
	}
	identify_button_resync(b, (keys[b->code / 8] & (1u << (b->code % 8))) != 0, now_ms());
	return true;
}

// The source's evdev device among input_path's matches, its records
// stamped on CLOCK_MONOTONIC; -1 for none
static int input_open(struct identify_button *b)
{
	glob_t g = {0};
	int fd = -1;
	const char *pattern = strcmp(input_path, "auto") == 0 ? "/dev/input/event*" : input_path;
	if (glob(pattern, 0, NULL, &g) == 0) {
		for (size_t k = 0; k < g.gl_pathc; ++k) {
			fd = open(g.gl_pathv[k], O_RDONLY | O_NONBLOCK | O_CLOEXEC);
			if (fd < 0) {
				continue;
			}
			char name[128] = {0};
			int clock_id = CLOCK_MONOTONIC;
			if (ioctl(fd, EVIOCGNAME(sizeof name), name) >= 0 && strcmp(name, source->name) == 0 &&
			    ioctl(fd, EVIOCSCLOCKID, &clock_id) == 0 && key_state(fd, b)) {
				break;
			}
			close(fd);
			fd = -1;
		}
	}
	globfree(&g);
	return fd;
}

static void input_retry(struct worker *w, uint64_t now)
{
	if (w->fd >= 0 || now < w->retry_input || strcmp(input_path, "none") == 0) {
		return;
	}
	w->fd = input_open(&w->button);
	w->retry_input = now + RETRY_MS;
	if (w->fd >= 0) {
		syslog(LOG_INFO, "identify: %s evdev reader on CPU 0, SCHED_OTHER", source->name);
	} else if (!w->missing) {
		syslog(LOG_WARNING, "identify: waiting for %s evdev device", source->name);
	}
	w->missing = w->fd < 0;
}

static void input_close(struct worker *w)
{
	close(w->fd);
	w->fd = -1;
	identify_button_lost(&w->button);
}

// Do what the press has come to by `now`
static void act(struct worker *w, uint64_t now)
{
	enum identify_action action;
	while ((action = identify_button_tick(&w->button, now)) != IDENTIFY_NOTHING) {
		switch (action) {
		case IDENTIFY_SHORT_PRESS:
			atomic_fetch_add(&presses, 1);
			break;
		case IDENTIFY_HELD_LONG:
			tracing_switch_offer(&w->tracing);
			break;
		case IDENTIFY_LONG_PRESS:
			tracing_switch_run(&w->tracing);
			break;
		case IDENTIFY_STUCK:
			syslog(LOG_WARNING, "button: held for %u s, taken as stuck: nothing is switched",
			       IDENTIFY_STUCK_MS / 1000u);
			break;
		case IDENTIFY_NOTHING:
			break;
		}
	}
}

// The records waiting on the device. The kernel's stamps count, not the time
// they are read: a press and its release read late in one batch still count.
static void input_read(struct worker *w)
{
	struct input_event e[32];
	ssize_t n = read(w->fd, e, sizeof e);
	if (n < 0 && (errno == EAGAIN || errno == EINTR)) {
		return;
	}
	if (n <= 0 || n % (ssize_t)sizeof e[0] != 0) {
		input_close(w);
		return;
	}
	for (size_t k = 0; k < (size_t)n / sizeof e[0]; ++k) {
		if (w->button.dropping && e[k].type == EV_SYN && e[k].code == SYN_REPORT) {
			// after SYN_DROPPED: the key's state now, and the
			// records still queued from before it dropped
			if (!key_state(w->fd, &w->button)) {
				input_close(w);
			}
			return;
		}
		uint64_t at = (uint64_t)e[k].time.tv_sec * 1000u + (uint64_t)e[k].time.tv_usec / 1000u;
		if (!(e[k].type == EV_SYN && e[k].code == SYN_DROPPED)) {
			act(w, at);
		}
		identify_button_event(&w->button, &e[k], at);
	}
}

// Wait at most POLL_MS for the key, and take what it reports
static void input_wait(struct worker *w)
{
	struct pollfd p = {.fd = w->fd, .events = POLLIN};
	if (poll(&p, 1, POLL_MS) <= 0) {
		return;
	}
	if ((p.revents & (POLLERR | POLLHUP | POLLNVAL)) != 0) {
		input_close(w);
	} else if ((p.revents & POLLIN) != 0) {
		input_read(w);
	}
}

static void *run(void *unused)
{
	(void)unused;
	pthread_setname_np(pthread_self(), "milan-identify");
	static struct worker w;         // static: the exit may leave this thread running (thread_end.h)
	w = (struct worker){.fd = -1, .button = {.code = source->code, .long_press = source->long_press}};
	// without a button only the command switches the tracing, and no LED shows it
	bool switches = strcmp(input_path, "none") != 0 && source->long_press;
	led_open(&w.identify_led, led_path, &identify_led_place);
	if (switches) {
		tracing_switch_open(&w.tracing);
		led_open(&w.tracing_led, tracing_led_path(), &tracing_led_place);
	}

	while (!atomic_load(&stopping)) {
		uint64_t now = now_ms();
		input_retry(&w, now);
		led_follow(&w.identify_led, atomic_load(&desired) ? &identify_look : NULL, now);
		if (switches) {
			tracing_switch_poll(&w.tracing, now);
			led_follow(&w.tracing_led, tracing_switch_look(&w.tracing, w.button.hold), now);
		}
		input_wait(&w);
		if (w.fd >= 0) {
			act(&w, now_ms());
		}
	}

	if (w.fd >= 0) {
		close(w.fd);
	}
	led_close(&w.identify_led);
	led_close(&w.tracing_led);
	thread_end_mark(&worker_end);
	return NULL;
}

int identify_start(const char *input, const struct identify_source *src, const char *led)
{
	if (src == NULL) {
		errno = EINVAL;
		return -1;
	}
	input_path = input;
	source = src;
	led_path = led;

	// CPU 0 and SCHED_OTHER whatever the creating thread runs at: the worker
	// never runs beside the audio threads, and fails to start rather than
	// run elsewhere
	pthread_attr_t attr;
	pthread_attr_init(&attr);
	cpu_set_t cpus;
	CPU_ZERO(&cpus);
	CPU_SET(0, &cpus);
	struct sched_param normal = {.sched_priority = 0};
	int rc = pthread_attr_setaffinity_np(&attr, sizeof cpus, &cpus);
	if (rc == 0) {
		rc = pthread_attr_setschedpolicy(&attr, SCHED_OTHER);
	}
	if (rc == 0) {
		rc = pthread_attr_setschedparam(&attr, &normal);
	}
	if (rc == 0) {
		rc = pthread_attr_setinheritsched(&attr, PTHREAD_EXPLICIT_SCHED);
	}
	bool end_made = false;
	if (rc == 0) {
		rc = thread_end_init(&worker_end);
		end_made = rc == 0;
	}
	if (rc == 0) {
		rc = pthread_create(&worker, &attr, run, NULL);
	}
	pthread_attr_destroy(&attr);
	if (rc != 0 && end_made) {
		pthread_cond_destroy(&worker_end.cv);
		pthread_mutex_destroy(&worker_end.mu);
	}
	if (rc != 0) {
		errno = rc;
		return -1;
	}
	started = true;
	return 0;
}

void identify_service(struct aecp *a, uint16_t index)
{
	if (!started) {
		return;
	}
	// a press the AECP core cannot take now (busy) waits for the next turn
	if (atomic_load(&presses) != 0 && aecp_identify_toggle(a, index)) {
		atomic_fetch_sub(&presses, 1);
	}
	atomic_store(&desired, a->identify != 0);
}

void identify_request_stop(void)
{
	atomic_store(&stopping, true);
}

int identify_stop_within(unsigned budget_ms)
{
	if (!started) {
		return 0;
	}
	atomic_store(&stopping, true);
	started = false;
	return thread_join_within(worker, &worker_end, budget_ms);
}

void identify_stop(void)
{
	(void)identify_stop_within(THREAD_END_FOREVER);
}
