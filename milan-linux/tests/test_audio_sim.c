// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_audio_sim.c - the simulated host's loop (audio_src.h audio_sim_loop), as
// milan-mediad -K and -k run it: frames recorded through the simulated sink,
// played back through the simulated source, one at a time. Each case runs in
// a process of its own, since a process has one loop.
//
//   - without a loop, there are no counts;
//   - no delay (-K alone, as before -k): each frame plays as soon as it is
//     recorded; an empty loop plays silence, counted once playback has begun;
//   - a 2 ms delay (96 frames): silence, uncounted, until 96 frames wait; then
//     the frames in order, 96 waiting at every read while recording keeps pace;
//   - the same loop run dry: silence, counted, until 96 frames wait again, then
//     the frames in order, none lost, the delay whole again;
//   - full: past the delay and its room, the newest frames are dropped, counted;
//   - each read of the counts starts the minimum level over.
//
// And the sink's recording (audio_sim_sink_open's `wav`), 32 channels as the
// network tests record:
//
//   - more than the recording holds in memory, written at once: every sample is
//     in the file, in order, and the header has their number;
//   - a file that takes nothing, a pipe no one reads, as a disk that stalls:
//     the sink still takes 100 ms of frames, and none is lost;
//   - the same file read only after 300 ms, and more frames than the recording
//     holds in memory: the sink waits, loses none, and says how long it waited.

#define _GNU_SOURCE
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include "audio_src.h"

#define CHANNELS 2u
#define DELAY 96u                       // 2 ms at 48 kHz, Milan's class A PTO
#define ROOM 4096u                      // audio_sim.c LOOP_SLACK_FRAMES
#define WAV_CHANNELS 32u
#define WAV_HEADER 44u

static int failures;
static struct audio_sink *rec;          // what the simulated host records
static struct audio_src *play;          // what it plays back
static uint32_t recorded;               // the last frame recorded: frame v carries v * CHANNELS + c

static void check(const char *what, int ok, const char *detail)
{
	printf("[%s] %s: %s\n", ok ? "PASS" : "FAIL", what, detail);
	if (!ok) {
		failures++;
	}
}

static void open_host(unsigned delay)
{
	if (audio_sim_loop(CHANNELS, delay) != 0) {
		fprintf(stderr, "no memory for the loop\n");
		exit(2);
	}
	rec = audio_sim_sink_open(CHANNELS, 48000, 0.0, NULL);
	play = audio_sim_open(CHANNELS, 48000, 0.0);
	if (rec == NULL || play == NULL) {
		fprintf(stderr, "no simulated host\n");
		exit(2);
	}
}

static void record(unsigned frames)
{
	for (unsigned f = 0; f < frames; ++f) {
		int32_t buf[CHANNELS];
		recorded++;
		for (unsigned c = 0; c < CHANNELS; ++c) {
			buf[c] = (int32_t)(recorded * CHANNELS + c);
		}
		rec->write(rec, buf, 1);
	}
}

// The next frame played back: its number, 0 for silence, -1 for a torn frame.
static long play_one(void)
{
	int32_t buf[CHANNELS];
	play->read(play, buf, 1);
	if (buf[0] == 0 && buf[CHANNELS - 1] == 0) {
		return 0;
	}
	uint32_t v = (uint32_t)buf[0] / CHANNELS;
	for (unsigned c = 0; c < CHANNELS; ++c) {
		if ((uint32_t)buf[c] != v * CHANNELS + c) {
			return -1;
		}
	}
	return (long)v;
}

static struct audio_sim_loop_counts counts(void)
{
	struct audio_sim_loop_counts n = {0};
	audio_sim_loop_counts(&n);
	return n;
}

// Plays `frames` frames; how many were silent, and whether the others were
// `*next`, `*next` + 1, ... (advancing `*next`).
static unsigned play_expect(unsigned frames, uint32_t *next, int *in_order)
{
	unsigned silent = 0;
	for (unsigned f = 0; f < frames; ++f) {
		long v = play_one();
		if (v == 0) {
			silent++;
		} else if (v == (long)*next) {
			(*next)++;
		} else {
			*in_order = 0;
		}
	}
	return silent;
}

static void case_no_loop(void)
{
	struct audio_sim_loop_counts n;
	check("without a loop, no counts", !audio_sim_loop_counts(&n), "audio_sim_loop_counts false");
}

static void case_no_delay(void)
{
	char d[160];
	uint32_t next = 1;
	int in_order = 1;
	open_host(0);
	unsigned silent = play_expect(1, &next, &in_order);
	struct audio_sim_loop_counts n = counts();
	snprintf(d, sizeof d, "%u silent, %llu counted", silent, (unsigned long long)n.silence);
	check("no delay: before any frame is recorded, silence, not counted", silent == 1 && n.silence == 0, d);

	record(10);
	silent = play_expect(10, &next, &in_order);
	n = counts();
	snprintf(d, sizeof d, "%u silent, next %u, least level %llu", silent, next, (unsigned long long)n.level_min);
	check("no delay: 10 frames recorded play back at once, in order", silent == 0 && in_order && next == 11 &&
	      n.level_min == 1, d);

	silent = play_expect(1, &next, &in_order);
	n = counts();
	snprintf(d, sizeof d, "%u silent, %llu counted", silent, (unsigned long long)n.silence);
	check("no delay: an empty loop plays silence, counted", silent == 1 && n.silence == 1, d);

	record(5);
	silent = play_expect(1, &next, &in_order);
	n = counts();
	snprintf(d, sizeof d, "%u silent, next %u, least level %llu", silent, next, (unsigned long long)n.level_min);
	check("no delay: the next frame plays as soon as it is recorded, and the least level starts over",
	      silent == 0 && in_order && next == 12 && n.level_min == 5, d);
}

static void case_delay(void)
{
	char d[200];
	uint32_t next = 1;
	int in_order = 1;
	open_host(DELAY);
	record(DELAY - 1);
	unsigned silent = play_expect(20, &next, &in_order);
	struct audio_sim_loop_counts n = counts();
	snprintf(d, sizeof d, "%u of 20 silent, %llu counted, level %llu, delay %u", silent,
		 (unsigned long long)n.silence, (unsigned long long)n.level, n.delay);
	check("2 ms delay: silence, not counted, while 95 frames wait", silent == 20 && n.silence == 0 &&
	      n.level == DELAY - 1 && n.delay == DELAY, d);

	unsigned short_reads = 0;
	record(1);
	for (unsigned i = 0; i < 1000; ++i) {
		if (counts().level < DELAY) {
			short_reads++;
		}
		silent += play_expect(1, &next, &in_order);
		record(1);
	}
	n = counts();
	snprintf(d, sizeof d, "%u silent, %u reads under 96 waiting, frames 1..%u %s, %llu counted", silent - 20,
		 short_reads, next - 1, in_order ? "in order" : "OUT OF ORDER", (unsigned long long)n.silence);
	check("2 ms delay: once 96 wait, 1000 frames play back in order, 96 waiting at every read",
	      silent == 20 && short_reads == 0 && in_order && next == 1001 && n.silence == 0, d);

	// recording stops: the 96 waiting play out, then the loop is dry
	silent = play_expect(DELAY, &next, &in_order);
	unsigned dry = play_expect(9, &next, &in_order);
	n = counts();
	snprintf(d, sizeof d, "%u silent in the 96 waiting, then %u of 9, %llu counted", silent, dry,
		 (unsigned long long)n.silence);
	check("2 ms delay: run dry, the loop plays silence, counted", silent == 0 && dry == 9 && n.silence == 9, d);

	record(DELAY - 1);
	silent = play_expect(5, &next, &in_order);
	n = counts();
	snprintf(d, sizeof d, "%u of 5 silent, %llu counted", silent, (unsigned long long)n.silence);
	check("2 ms delay: after running dry, silence while the delay fills again", silent == 5 && n.silence == 14, d);

	record(1);
	uint32_t resumed = next;
	silent = play_expect(DELAY, &next, &in_order);
	n = counts();
	snprintf(d, sizeof d, "from frame %u: %u silent, next %u, %s, least level %llu", resumed, silent, next,
		 in_order ? "in order" : "OUT OF ORDER", (unsigned long long)n.level_min);
	check("2 ms delay: with 96 waiting again, playback resumes at the next frame, none lost",
	      resumed == recorded - DELAY + 1 && silent == 0 && in_order && next == recorded + 1 && n.level_min == 1, d);
}

static void case_full(void)
{
	char d[160];
	uint32_t next = 1;
	int in_order = 1;
	open_host(DELAY);
	record(DELAY + ROOM + 5);
	struct audio_sim_loop_counts n = counts();
	unsigned silent = play_expect(1, &next, &in_order);
	snprintf(d, sizeof d, "%llu dropped, level %llu, first played %s", (unsigned long long)n.dropped,
		 (unsigned long long)n.level, silent == 0 && in_order ? "frame 1" : "not frame 1");
	check("full: past the delay and its 4096 frames of room, the newest 5 are dropped, counted",
	      n.dropped == 5 && n.level == DELAY + ROOM && silent == 0 && in_order, d);
}

static uint32_t le32(const uint8_t *b)
{
	return (uint32_t)b[0] | (uint32_t)b[1] << 8 | (uint32_t)b[2] << 16 | (uint32_t)b[3] << 24;
}

// Writes frames to the sink, 480 at a time: sample i of them all carries i + 1.
static void record_ramp(struct audio_sink *snk, unsigned frames)
{
	static int32_t buf[480 * WAV_CHANNELS];
	uint32_t v = 1;
	for (unsigned done = 0; done < frames; done += 480) {
		for (size_t i = 0; i < 480 * WAV_CHANNELS; ++i) {
			buf[i] = (int32_t)v++;
		}
		snk->write(snk, buf, 480);
	}
}

// The samples of record_ramp() read from f, up to the first wrong or missing one.
static unsigned long ramp_length(FILE *f, unsigned long samples)
{
	uint8_t b[4];
	unsigned long i = 0;
	while (i < samples && fread(b, 1, sizeof b, f) == sizeof b && le32(b) == i + 1) {
		i++;
	}
	return i;
}

// A path of its own for a case's file; the case removes it.
static void temp_path(char *path, size_t size)
{
	const char *dir = getenv("TMPDIR");
	snprintf(path, size, "%s/test_audio_sim.%ld", dir != NULL ? dir : "/tmp", (long)getpid());
	unlink(path);
}

static void case_recording(void)
{
	char d[160], path[PATH_MAX];
	const unsigned frames = 72000;  // 1.5 s: more than the recording holds in memory
	const unsigned long samples = (unsigned long)frames * WAV_CHANNELS;
	uint8_t header[WAV_HEADER] = {0};
	temp_path(path, sizeof path);
	struct audio_sink *snk = audio_sim_sink_open(WAV_CHANNELS, 48000, 0.0, path);
	if (snk == NULL) {
		check("recording: the sink opens", 0, path);
		return;
	}
	record_ramp(snk, frames);
	snk->close(snk);
	FILE *f = fopen(path, "rb");
	bool whole = f != NULL && fread(header, 1, sizeof header, f) == sizeof header;
	unsigned long good = whole ? ramp_length(f, samples) : 0;
	bool ended = whole && fgetc(f) == EOF;
	snprintf(d, sizeof d, "%lu of %lu samples, header %u bytes of data, %s", good, samples, le32(&header[40]),
		 ended ? "nothing after them" : "NOT the end of the file");
	check("recording: 1.5 s written at once is whole in the file", good == samples && ended &&
	      memcmp(header, "RIFF", 4) == 0 && le32(&header[40]) == samples * 4u, d);
	if (f != NULL) {
		fclose(f);
	}
	unlink(path);
}

static void case_recording_stalled(void)
{
	char d[160], path[PATH_MAX];
	const unsigned frames = 4800;   // 100 ms, 600 KiB: a pipe holds 64
	const unsigned long samples = (unsigned long)frames * WAV_CHANNELS;
	uint8_t header[WAV_HEADER];
	temp_path(path, sizeof path);
	struct audio_sink *snk = mkfifo(path, 0600) == 0 ? audio_sim_sink_open(WAV_CHANNELS, 48000, 0.0, path) : NULL;
	if (snk == NULL) {
		check("stalled file: the sink opens", 0, path);
		return;
	}
	alarm(20);                      // a sink that waits for the file never returns: the case ends here, failed
	record_ramp(snk, frames);
	FILE *f = fopen(path, "rb");
	bool whole = f != NULL && fread(header, 1, sizeof header, f) == sizeof header;
	unsigned long good = whole ? ramp_length(f, samples) : 0;
	snprintf(d, sizeof d, "%lu of %lu samples once the file is read", good, samples);
	check("stalled file: the sink takes 100 ms of frames, none lost", good == samples, d);
	snk->close(snk);
	if (f != NULL) {
		fclose(f);
	}
	unlink(path);
}

// A process that reads the pipe `path` from 300 ms on: exits 0 when it holds the whole ramp.
static pid_t late_reader(const char *path, unsigned long samples)
{
	pid_t pid = fork();
	if (pid == 0) {
		uint8_t header[WAV_HEADER];
		usleep(300000);
		FILE *f = fopen(path, "rb");
		bool whole = f != NULL && fread(header, 1, sizeof header, f) == sizeof header &&
			     ramp_length(f, samples) == samples;
		// the header again, from the sink's close: read, so that it does not stay in the pipe
		_exit(whole && fread(header, 1, sizeof header, f) == sizeof header ? 0 : 1);
	}
	return pid;
}

static void case_recording_waits(void)
{
	char d[320], path[PATH_MAX], said[PATH_MAX + 8], line[256] = "";
	const unsigned frames = 52800;  // 1.1 s, the recording holds 1 s
	unsigned long times = 0;
	long long ms = 0;
	int status = -1;
	temp_path(path, sizeof path);
	snprintf(said, sizeof said, "%s.said", path);
	alarm(20);
	struct audio_sink *snk = mkfifo(path, 0600) == 0 && freopen(said, "w+", stderr) != NULL ?
				 audio_sim_sink_open(WAV_CHANNELS, 48000, 0.0, path) : NULL;
	if (snk == NULL) {
		check("full recording: the sink opens", 0, path);
		return;
	}
	pid_t reader = late_reader(path, (unsigned long)frames * WAV_CHANNELS);
	record_ramp(snk, frames);
	snk->close(snk);
	waitpid(reader, &status, 0);
	rewind(stderr);
	const char *count = fgets(line, sizeof line, stderr) != NULL ? strstr(line, "waited ") : NULL;
	bool told = count != NULL &&
		    sscanf(count, "waited %lu times for a slow disk, %lld ms", &times, &ms) == 2;
	snprintf(d, sizeof d, "the file %s; %lu waits, %lld ms", status == 0 ? "whole" : "NOT whole", times, ms);
	check("full recording: the sink waits for the file, loses nothing and says so",
	      status == 0 && told && times > 0 && ms >= 100, d);
	unlink(said);
	unlink(path);
}

// Runs a case in a child process: the loop is the process's own.
static void run(void (*fn)(void))
{
	fflush(stdout);
	pid_t pid = fork();
	if (pid == 0) {
		fn();
		fflush(stdout);
		_exit(failures > 0 ? 1 : 0);
	}
	int status = 0;
	if (pid < 0 || waitpid(pid, &status, 0) != pid || !WIFEXITED(status) || WEXITSTATUS(status) != 0) {
		failures++;
	}
}

int main(void)
{
	run(case_no_loop);
	run(case_no_delay);
	run(case_delay);
	run(case_full);
	run(case_recording);
	run(case_recording_stalled);
	run(case_recording_waits);
	printf("test_audio_sim: %s\n", failures == 0 ? "PASS" : "FAIL");
	return failures == 0 ? 0 : 1;
}
