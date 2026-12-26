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
//     in the file before the sink closes, in order, and the header has their number;
//   - a file that takes nothing, a pipe no one reads, as a disk that stalls:
//     the sink still takes 100 ms of frames, and none is lost;
//   - the same file read only after 300 ms, and more frames than the recording
//     holds in memory: the sink waits, loses none, and says how long it waited
//     and how far the file was behind;
//   - a disk that refuses every write, and one that refuses from the middle of a
//     sample on and has room again later: the sink never waits for it, the file
//     ends at the refusal, the header counts what is in it, and the sink says why
//     and how many are not.

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#include "audio_src.h"

#define CHANNELS 2u
#define DELAY 96u                       // 2 ms at 48 kHz, Milan's class A PTO
#define ROOM 4096u                      // audio_sim.c LOOP_SLACK_FRAMES
#define WAV_CHANNELS 32u
#define WAV_HEADER 44u
#define CASE_SECONDS 20u                // a sink that waits for ever ends its case here, failed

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
static void temp_path(char *path, size_t size, const char *what)
{
	const char *dir = getenv("TMPDIR");
	snprintf(path, size, "%s/test_audio_sim.%ld.%s", dir != NULL ? dir : "/tmp", (long)getpid(), what);
	unlink(path);
}

// What the sink says from here on goes to a file, for said() to read.
static void listen_to_sink(void)
{
	char path[PATH_MAX];
	temp_path(path, sizeof path, "said");
	if (freopen(path, "w+", stderr) == NULL) {
		printf("no file for what the sink says: %s\n", path);
		exit(2);
	}
	unlink(path);
}

static void said(char *text, size_t size)
{
	rewind(stderr);
	size_t n = fread(text, 1, size - 1, stderr);
	text[n > 0 ? n - 1 : 0] = '\0';        // without the last line's end
}

// Waits until the file at `path` has `size` bytes, 5 s at most.
static bool grows_to(const char *path, unsigned long size)
{
	struct stat st;
	for (int i = 0; i < 500; ++i) {
		if (stat(path, &st) == 0 && (unsigned long)st.st_size == size) {
			return true;
		}
		usleep(10000);
	}
	return false;
}

static void case_recording(void)
{
	char d[200], path[PATH_MAX];
	const unsigned frames = 72000;  // 1.5 s: more than the recording holds in memory
	const unsigned long samples = (unsigned long)frames * WAV_CHANNELS;
	uint8_t header[WAV_HEADER] = {0};
	temp_path(path, sizeof path, "wav");
	struct audio_sink *snk = audio_sim_sink_open(WAV_CHANNELS, 48000, 0.0, path);
	if (snk == NULL) {
		check("recording: the sink opens", 0, path);
		return;
	}
	record_ramp(snk, frames);
	// the network tests read the file's size while it grows
	bool grown = grows_to(path, WAV_HEADER + samples * 4u);
	check("recording: all of it is in the file while the sink is still open", grown, path);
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
	temp_path(path, sizeof path, "wav");
	struct audio_sink *snk = mkfifo(path, 0600) == 0 ? audio_sim_sink_open(WAV_CHANNELS, 48000, 0.0, path) : NULL;
	if (snk == NULL) {
		check("stalled file: the sink opens", 0, path);
		return;
	}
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

// Fills the pipe `path` until it takes no more: how many bytes that took.
static unsigned long fill_pipe(const char *path)
{
	unsigned long bytes = 0;
	int fd = open(path, O_WRONLY | O_NONBLOCK);
	while (fd >= 0 && write(fd, "", 1) == 1) {
		bytes++;
	}
	close(fd);
	return bytes;
}

// A process that reads the pipe `path` from 300 ms on: exits 0 when it holds a header, `filler` bytes
// and the whole ramp.
static pid_t late_reader(const char *path, unsigned long filler, unsigned long samples)
{
	pid_t pid = fork();
	if (pid == 0) {
		uint8_t header[WAV_HEADER];
		usleep(300000);
		FILE *f = fopen(path, "rb");
		bool whole = f != NULL && fread(header, 1, sizeof header, f) == sizeof header;
		while (whole && filler-- > 0) {
			whole = fgetc(f) != EOF;
		}
		whole = whole && ramp_length(f, samples) == samples;
		// the header again, from the sink's close: read, so that it does not stay in the pipe
		_exit(whole && fread(header, 1, sizeof header, f) == sizeof header ? 0 : 1);
	}
	return pid;
}

static void case_recording_waits(void)
{
	char d[400], path[PATH_MAX], text[PATH_MAX + 200];
	const unsigned frames = 52800;  // 1.1 s, the recording holds 1 s
	const unsigned long samples = (unsigned long)frames * WAV_CHANNELS;
	unsigned long times = 0;
	long long ms = 0, behind = 0;
	int status = -1;
	temp_path(path, sizeof path, "wav");
	listen_to_sink();
	struct audio_sink *snk = mkfifo(path, 0600) == 0 ? audio_sim_sink_open(WAV_CHANNELS, 48000, 0.0, path) : NULL;
	if (snk == NULL) {
		check("full recording: the sink opens", 0, path);
		return;
	}
	// a pipe with no room at all: the oldest sample waits in memory too, where one too many would replace it
	pid_t reader = late_reader(path, fill_pipe(path), samples);
	record_ramp(snk, frames);
	snk->close(snk);
	waitpid(reader, &status, 0);
	said(text, sizeof text);
	const char *count = strstr(text, "waited ");
	bool told = count != NULL && sscanf(count, "waited %lu times for a slow disk, %lld ms in all; the file was %lld ms",
					    &times, &ms, &behind) == 3;
	snprintf(d, sizeof d, "the file %s; %lu waits, %lld ms, %lld ms behind", status == 0 ? "whole" : "NOT whole",
		 times, ms, behind);
	check("full recording: the sink waits for the file, loses nothing and says so",
	      status == 0 && told && times > 0 && ms >= 100 && behind >= 1000, d);
	unlink(path);
}

// Whether the sink said that the disk refused a write for `why`, and `lost` of `samples` are not in the file.
static bool told_refused(char *text, size_t size, int why, unsigned long lost, unsigned long samples)
{
	char line[200];
	said(text, size);
	snprintf(line, sizeof line, "the disk refused a write: %s; %lu of %lu samples are not in the file", strerror(why),
		 lost, samples);
	return strstr(text, line) != NULL;
}

static void case_recording_refused(void)
{
	char text[400];
	const unsigned frames = 52800;  // more than the recording holds in memory: the sink must not wait for room
	const unsigned long samples = (unsigned long)frames * WAV_CHANNELS;
	listen_to_sink();
	struct audio_sink *snk = audio_sim_sink_open(WAV_CHANNELS, 48000, 0.0, "/dev/full");
	if (snk == NULL) {
		check("full disk: the sink opens", 0, "/dev/full");
		return;
	}
	record_ramp(snk, frames);
	snk->close(snk);
	bool told = told_refused(text, sizeof text, ENOSPC, samples, samples);
	check("full disk: the sink goes on, and says why and that no sample is in the file", told, text);
}

static void case_recording_cut(void)
{
	char d[200], path[PATH_MAX], text[PATH_MAX + 400];
	const unsigned frames = 4800;
	const unsigned long samples = (unsigned long)frames * WAV_CHANNELS, room = 100000;
	uint8_t header[WAV_HEADER] = {0};
	struct rlimit was, limit;
	temp_path(path, sizeof path, "wav");
	listen_to_sink();
	// the file's size limited to `room` samples and half of the next: the write past it is refused
	signal(SIGXFSZ, SIG_IGN);
	getrlimit(RLIMIT_FSIZE, &was);
	limit = (struct rlimit){.rlim_cur = WAV_HEADER + room * 4u + 2u, .rlim_max = was.rlim_max};
	setrlimit(RLIMIT_FSIZE, &limit);
	struct audio_sink *snk = audio_sim_sink_open(WAV_CHANNELS, 48000, 0.0, path);
	if (snk == NULL) {
		check("disk that fills up: the sink opens", 0, path);
		return;
	}
	record_ramp(snk, frames);
	// room again, once the write has been refused: what follows must not land behind the lost samples
	bool full = grows_to(path, limit.rlim_cur);
	sleep(1);
	setrlimit(RLIMIT_FSIZE, &was);
	record_ramp(snk, frames);
	snk->close(snk);
	FILE *f = fopen(path, "rb");
	bool whole = f != NULL && fread(header, 1, sizeof header, f) == sizeof header;
	unsigned long good = whole ? ramp_length(f, samples) : 0;
	bool ends = grows_to(path, limit.rlim_cur);
	snprintf(d, sizeof d, "%lu samples, header %u bytes of data, %s", good, le32(&header[40]),
		 ends ? "nothing after them" : "MORE after them");
	check("disk that fills up, then has room: the file is whole up to there and ends, its header says where",
	      full && good == room && ends && le32(&header[40]) == room * 4u, d);
	bool told = told_refused(text, sizeof text, EFBIG, 2 * samples - room, 2 * samples);
	check("disk that fills up: the sink says why, and how many samples are not in the file", told, text);
	if (f != NULL) {
		fclose(f);
	}
	unlink(path);
}

// Runs a case in a child process: the loop is the process's own.
static void run(void (*fn)(void))
{
	fflush(stdout);
	pid_t pid = fork();
	if (pid == 0) {
		alarm(CASE_SECONDS);
		fn();
		fflush(stdout);
		_exit(failures > 0 ? 1 : 0);
	}
	int status = 0;
	if (pid < 0 || waitpid(pid, &status, 0) != pid || !WIFEXITED(status) || WEXITSTATUS(status) != 0) {
		failures++;
	}
	if (WIFSIGNALED(status)) {
		printf("[FAIL] a case ended by signal %d (%d: it took over %u s)\n", WTERMSIG(status), SIGALRM, CASE_SECONDS);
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
	run(case_recording_refused);
	run(case_recording_cut);
	printf("test_audio_sim: %s\n", failures == 0 ? "PASS" : "FAIL");
	return failures == 0 ? 0 : 1;
}
