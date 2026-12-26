// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// media_mode.h - how milan-mediad runs its streams, and why: as the two loops of -Z (loop.h), the release's way, or
// as threads that sleep between their slots. The threads are the loops' start-up fallback, and the one way for a
// talker or a listener alone.
//
// A fallback is never silent. The main thread says the mode once per start in the log, in a line that starts with
// MEDIA_MODE_TAG, and keeps it in the media block (media.h mode, mode_why, pto_short), where milan-dp, S95avb status
// and the telemetry exporter read it. While the threads run, an output's presentation time offset under
// MEDIA_MODE_PTO_MIN_NS is warned of, each time the shortest one changes.
//
// Nothing here runs on a media thread, and none of it changes what the loops or the threads do.

#ifndef MILAN_MEDIA_MODE_H
#define MILAN_MEDIA_MODE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "media.h"

// The prefix of every log line of this file: what a reader of the board's log looks for
#define MEDIA_MODE_TAG "media-mode:"

// The shortest presentation time offset the threads are run with: Milan's maximum, the board's default
#define MEDIA_MODE_PTO_MIN_NS 2000000u

// The environment milan-mediad starts again in after the loops failed, with the reason's name (media_mode_why_name)
// as its value. milan-bridge.sh sets it when it leaves -Z out itself: "earlier" after an earlier failure, "options"
// for AVB_RTC_POLL_CPU.
#define MEDIA_MODE_REFUSED_ENV "MILAN_MEDIAD_LOOPS_REFUSED"

// The values below are what readers take from the media block: append only, never renumber.

// The media block's mode. 0 is what a writer older than this field leaves.
enum media_mode {
	MEDIA_MODE_UNSET = 0,
	MEDIA_MODE_LOOPS = 1,
	MEDIA_MODE_THREADS = 2,
};

// Why the mode is what it is. The names (media_mode_why_name) are stable: the log, milan-dp and the exporter use them.
// A new reason goes after MEDIA_WHY_UNKNOWN.
enum media_mode_why {
	MEDIA_WHY_NONE = 0,           // as configured: the loops with -Z, the threads without it
	MEDIA_WHY_ONE_ROLE = 1,       // -Z without both a talker and a listener (-r)
	MEDIA_WHY_OPTIONS = 2,        // -Z without -x, three different CPUs, a SCHED_FIFO -P of 2 or more, or with -Y
	MEDIA_WHY_SHARED_POLL = 3,    // the interface's shared poll could not be set up (rtc_poll_socket_prepare)
	MEDIA_WHY_BIND = 4,           // a loop thread did not bind its socket within 2 s
	MEDIA_WHY_SOCKET_CHECKS = 5,  // the socket mode's checks failed (rtc_poll_start)
	MEDIA_WHY_BUSY_MODE = 6,      // a loop's socket did not go into busy mode
	MEDIA_WHY_EARLIER = 7,        // the loops failed at an earlier start since boot (/run/avb/loops-refused)
	MEDIA_WHY_UNKNOWN = 8,        // a reason without a name in this build
	MEDIA_WHY_ISOLATION = 9,      // the boot loader does not isolate the loops' CPUs (rtc_poll_isolated)
	MEDIA_WHY_COUNT
};

// "loops", "threads", "unset" for 0, "unknown" for a value a newer writer may leave
const char *media_mode_name(enum media_mode mode);
const char *media_mode_why_name(enum media_mode_why why);
// The reason a start without the loops was given, from MEDIA_MODE_REFUSED_ENV's value: NONE for NULL, UNKNOWN for a
// value without a name
enum media_mode_why media_mode_why_parse(const char *value);
// Why the loops did not start in this process, for the start without them; NONE until set
void media_mode_refused_set(enum media_mode_why why);
enum media_mode_why media_mode_refused(void);

// The shortest offset of no output: never short
#define MEDIA_MODE_PTO_NONE UINT32_MAX

// The shortest presentation time offset of the outputs the block reports: the AAF outputs', and the CRF output's when
// there is one. MEDIA_MODE_PTO_NONE when there is no output.
uint32_t media_mode_pto_min(const struct milan_media *m, bool crf_out);
// An offset too short for the mode: under MEDIA_MODE_PTO_MIN_NS while the threads run
bool media_mode_pto_short(enum media_mode mode, uint32_t pto_min);

// The mode's log line, MEDIA_MODE_TAG first, into buf; the syslog level it is said at in *level: LOG_WARNING for a
// fallback, LOG_NOTICE for threads as configured, LOG_INFO for the loops.
void media_mode_line(char *buf, size_t size, enum media_mode mode, enum media_mode_why why, int *level);
// The line for a change of the shortest offset while the threads run; false when it is not to be said: the
// threads do not run, or the offset is no more or no less short than at the last call. *said keeps the offset
// judged last, MEDIA_MODE_PTO_NONE at the start.
bool media_mode_pto_line(char *buf, size_t size, enum media_mode mode, uint32_t pto_min, uint32_t *said,
			 int *level);

#endif // MILAN_MEDIA_MODE_H
