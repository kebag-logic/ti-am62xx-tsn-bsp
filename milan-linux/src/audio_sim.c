// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// audio_sim.c - a simulated USB host for the host tests (see audio_src.h).
//
// Frames arrive whole microframes at a time, on the host's bus clock, which
// runs host_ppm fast against CLOCK_TAI (the tests' gPTP time). The rate
// follows the pitch from the next avail on, as the host follows the
// gadget's feedback. The content is the counting ramp, so a capture of the
// stream can be checked bit for bit; or, looped (audio_sim_loop), what the
// simulated host recorded from the sink, so a peer plays back what it receives.
//
// AUDIO_SIM_HOST_PAUSE=PATH: while PATH exists the host sends nothing, as a
// host that stopped playing (looked at every 10 ms); it starts again afresh,
// the ramp going on from its last frame.

#define _GNU_SOURCE
#include <endian.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "audio_src.h"
#include "gptp_time.h"

// The loop: the sink's frames, in the order written, for the source to play
// back `delay` frames later (audio_src.h). One writer (the playout), one reader
// (the talker).
#define LOOP_SLACK_FRAMES 4096u         // room past the delay before frames are dropped
static struct {
	bool on;
	unsigned channels;
	unsigned delay;                 // frames the source waits for before it plays back
	unsigned size;                  // frames the buffer holds: delay + LOOP_SLACK_FRAMES
	bool playing;                   // the delay has filled since the loop last ran dry
	bool begun;                     // playback has begun once
	pthread_mutex_t lock;
	int32_t *buf;
	uint64_t head, tail;            // frames written, frames read
	uint64_t level_min;             // the least head - tail seen while playing, since the last read
	uint64_t dropped, silence;
} loop = {.lock = PTHREAD_MUTEX_INITIALIZER, .level_min = UINT64_MAX};

int audio_sim_loop(unsigned channels, unsigned delay_frames)
{
	loop.size = delay_frames + LOOP_SLACK_FRAMES;
	loop.buf = calloc((size_t)loop.size * channels, sizeof(int32_t));
	if (loop.buf == NULL) {
		return -1;
	}
	loop.channels = channels;
	loop.delay = delay_frames;
	loop.on = true;
	return 0;
}

bool audio_sim_loop_counts(struct audio_sim_loop_counts *out)
{
	if (!loop.on) {
		return false;
	}
	pthread_mutex_lock(&loop.lock);
	*out = (struct audio_sim_loop_counts){
		.delay = loop.delay,
		.level = loop.head - loop.tail,
		.level_min = loop.level_min == UINT64_MAX ? loop.head - loop.tail : loop.level_min,
		.silence = loop.silence,
		.dropped = loop.dropped,
	};
	loop.level_min = UINT64_MAX;
	pthread_mutex_unlock(&loop.lock);
	return true;
}

static void loop_put(const int32_t *buf, unsigned frames)
{
	pthread_mutex_lock(&loop.lock);
	for (unsigned f = 0; f < frames; ++f) {
		if (loop.head - loop.tail >= loop.size) {
			loop.dropped++;
			continue;
		}
		memcpy(&loop.buf[(loop.head % loop.size) * loop.channels], &buf[(size_t)f * loop.channels],
		       sizeof(int32_t) * loop.channels);
		loop.head++;
	}
	pthread_mutex_unlock(&loop.lock);
}

// Each frame: the one recorded `delay` frames of playback ago, or silence while
// the delay fills, first or again after the loop ran dry.
static void loop_get(int32_t *buf, unsigned frames)
{
	pthread_mutex_lock(&loop.lock);
	for (unsigned f = 0; f < frames; ++f) {
		uint64_t level = loop.head - loop.tail;
		if (!loop.playing && level > 0 && level >= loop.delay) {
			loop.playing = loop.begun = true;
		}
		if (!loop.playing || level == 0) {
			memset(&buf[(size_t)f * loop.channels], 0, sizeof(int32_t) * loop.channels);
			if (loop.begun) {
				loop.silence++;
				loop.playing = false;       // dry: fill the delay again
			}
			continue;
		}
		loop.level_min = level < loop.level_min ? level : loop.level_min;
		memcpy(&buf[(size_t)f * loop.channels], &loop.buf[(loop.tail % loop.size) * loop.channels],
		       sizeof(int32_t) * loop.channels);
		loop.tail++;
	}
	pthread_mutex_unlock(&loop.lock);
}

struct sim {
	struct audio_src src;
	double rate;
	double bus;                     // 1 + host_ppm * 1e-6
	_Atomic long asked;             // the pitch set_pitch asked for, by the talker's thread
	long pitch;                     // the pitch the host sends at. This and all below are of the thread that calls avail and read
	int64_t t_start;                // CLOCK_TAI ns of microframe 0 of the bus clock
	double frames_at_change;        // frames sent up to the last pitch change
	int64_t uframe_at_change;       // the microframe of that change
	uint64_t consumed;              // frames taken
	uint64_t ramp_n;                // the ramp counter of the next frame
	uint32_t ramp_wrap;             // N: frames before the ramp wraps
	unsigned shift;                 // the ramp's samples shifted left by this
	const char *pause;              // AUDIO_SIM_HOST_PAUSE, NULL for none
	int64_t pause_seen;             // when it was last looked at
	bool paused;
	bool goes;                      // audio_sim_src_gone_after: its device goes
	unsigned long gone_in;          // after this many more calls of avail
};

static int64_t tai_now(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_TAI, &ts);
	return ts_ns(&ts);
}

// For a length of time: CLOCK_TAI can step
static int64_t mono_now(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts_ns(&ts);
}

// The bus clock's microframe at `t`; the grid never moves, as a host's SOFs do not.
static int64_t uframe_at(const struct sim *s, int64_t t)
{
	return (int64_t)floor((double)(t - s->t_start) * s->bus / 125000.0);
}

// Frames the host has sent by `t`: 48 000 * pitch per second of bus time,
// delivered at each microframe boundary of the bus clock.
static double sent_by(const struct sim *s, int64_t t)
{
	return s->frames_at_change +
	       (double)(uframe_at(s, t) - s->uframe_at_change) * (s->rate * (double)s->pitch / 1e6) / 8000.0;
}

// The pitch asked for last, from `now` on. With the loops one thread sets the pitch and another takes the frames
// (audio_ring.h), so only the taker changes what the frames are counted by: a look between two of these fields would
// count the time since the last change twice
static void follow_pitch(struct sim *s, int64_t now)
{
	long pitch = atomic_load_explicit(&s->asked, memory_order_relaxed);
	if (pitch == s->pitch) {
		return;
	}
	s->frames_at_change = sent_by(s, now);
	s->uframe_at_change = uframe_at(s, now);
	s->pitch = pitch;
}

#define PAUSE_POLL_NS 10000000

static long sim_avail(struct audio_src *src)
{
	struct sim *s = (struct sim *)src;
	if (s->goes && s->gone_in-- == 0) {
		src->gone = true;
	}
	if (src->gone) {
		return 0;
	}
	int64_t now = tai_now();
	follow_pitch(s, now);
	double sent = floor(sent_by(s, now));
	if (s->pause != NULL && now - s->pause_seen >= PAUSE_POLL_NS) {
		s->pause_seen = now;
		s->paused = access(s->pause, F_OK) == 0;
	}
	if (s->paused) {
		// what it would have sent is never owed: it resumes on fresh frames
		s->consumed = sent > (double)s->consumed ? (uint64_t)sent : s->consumed;
		return 0;
	}
	return sent > (double)s->consumed ? (long)(sent - (double)s->consumed) : 0;
}

static long sim_read(struct audio_src *src, int32_t *buf, unsigned frames)
{
	struct sim *s = (struct sim *)src;
	if (src->gone) {
		return -ENODEV;
	}
	if (loop.on && loop.channels == src->channels) {
		loop_get(buf, frames);
		s->consumed += frames;
		return frames;
	}
	for (unsigned f = 0; f < frames; ++f) {
		uint32_t n = (uint32_t)(s->ramp_n % s->ramp_wrap);
		for (unsigned c = 0; c < src->channels; ++c) {
			buf[f * src->channels + c] = (int32_t)((n * src->channels + c) << s->shift);
		}
		s->ramp_n++;
	}
	s->consumed += frames;
	return frames;
}

static int sim_set_pitch(struct audio_src *src, long pitch)
{
	struct sim *s = (struct sim *)src;
	if (pitch < src->pitch_min) {
		pitch = src->pitch_min;
	} else if (pitch > src->pitch_max) {
		pitch = src->pitch_max;
	}
	atomic_store_explicit(&s->asked, pitch, memory_order_relaxed);
	return 0;
}

static void sim_close(struct audio_src *src)
{
	free(src);
}

struct audio_src *audio_sim_open(unsigned channels, unsigned rate, double host_ppm)
{
	struct sim *s = calloc(1, sizeof *s);
	if (s == NULL) {
		return NULL;
	}
	s->src = (struct audio_src){
		.avail = sim_avail,
		.read = sim_read,
		.set_pitch = sim_set_pitch,
		.close = sim_close,
		.channels = channels,
		.pitch_min = 750000,
		.pitch_max = 1005000,
	};
	s->rate = rate;
	s->bus = 1.0 + host_ppm * 1e-6;
	s->asked = s->pitch = 1000000;
	s->t_start = tai_now();
	s->ramp_wrap = (uint32_t)((1ull << 32) / channels);
	s->pause = getenv("AUDIO_SIM_HOST_PAUSE");
	return &s->src;
}

struct audio_src *audio_sim_codec_open(unsigned channels, unsigned rate, double ppm, unsigned shift)
{
	struct audio_src *src = audio_sim_open(channels, rate, ppm);
	if (src != NULL) {
		struct sim *s = (struct sim *)src;
		s->shift = shift;
		s->ramp_wrap = (uint32_t)((1ull << (32u - shift)) / channels);
		s->pause = NULL;            // a codec: the host's pause is not its
		src->pitch_min = src->pitch_max = 1000000;
	}
	return src;
}

void audio_sim_src_gone_after(struct audio_src *src, unsigned long calls)
{
	struct sim *s = (struct sim *)src;
	s->goes = true;
	s->gone_in = calls;
}

// ---- the recording: what the sink was given, in a WAV file -------------------

// The playout's thread hands its samples over in memory and a thread of the
// recording's own writes them to the file. The playout must start the sink
// within 1 ms of the clock read it places by (playout.c, RESET_NS), and keep a
// queue of a few ms filled: it can wait for neither the formatting nor a disk.
#define RECORD_SECONDS 1u               // what the ring holds: the longest disk stall seen on a busy host was 0.7 s
#define RECORD_POLL_US 2000u            // the file trails the sink by about this
#define RECORD_STACK (128u * 1024u)     // the thread's stack, locked whole under mlockall()

struct recording {
	int fd;
	unsigned channels, rate;
	uint32_t *ring;                 // samples, little-endian as in the file
	uint64_t size;                  // samples the ring holds
	_Atomic uint64_t head, tail;    // samples handed over (the playout), samples dealt with (the thread)
	atomic_bool closing;
	pthread_t thread;
	char *path;                     // named in the lines at the close
	unsigned long waits;            // calls that found the ring full
	int64_t waited_ns;              // and how long they waited for the file, in all
	uint64_t behind_max;            // the most samples handed over and not in the file yet
	uint64_t written;               // samples in the file
	int error;                      // errno of the first write the disk refused, 0 for none
};

// Writes all of it, or what the disk takes: the bytes written. The first refusal is kept.
static size_t record_write(struct recording *r, const void *data, size_t bytes)
{
	size_t done = 0;
	while (done < bytes) {
		ssize_t n = write(r->fd, (const uint8_t *)data + done, bytes - done);
		if (n < 0 && errno == EINTR) {
			continue;
		}
		if (n <= 0) {
			int why = n < 0 ? errno : EIO;
			r->error = r->error != 0 ? r->error : why;
			break;
		}
		done += (size_t)n;
	}
	return done;
}

static uint8_t *put_le(uint8_t *p, uint32_t v, unsigned bytes)
{
	for (unsigned i = 0; i < bytes; ++i) {
		*p++ = (uint8_t)(v >> (8 * i));
	}
	return p;
}

#define WAV_HEADER 44u

// The header at the file's start, with the samples that are in the file so far
static void record_header(struct recording *r)
{
	uint8_t h[WAV_HEADER], *p = h;
	uint32_t data = (uint32_t)(r->written * 4u);
	p = mempcpy(p, "RIFF", 4);
	p = put_le(p, WAV_HEADER - 8u + data, 4);
	p = mempcpy(p, "WAVEfmt ", 8);
	p = put_le(p, 16, 4);
	p = put_le(p, 1, 2);                                    // PCM
	p = put_le(p, r->channels, 2);
	p = put_le(p, r->rate, 4);
	p = put_le(p, r->rate * r->channels * 4u, 4);
	p = put_le(p, r->channels * 4u, 2);
	p = put_le(p, 32, 2);
	p = mempcpy(p, "data", 4);
	put_le(p, data, 4);
	(void)lseek(r->fd, 0, SEEK_SET);                        // a pipe has no start: there it follows the samples
	(void)record_write(r, h, sizeof h);                     // a refusal is in r->error
}

// The n samples of the ring from `tail` on, into the file. After a refused write
// nothing more is written: a recording that went on past the lost samples would
// look like a playout that skipped them
static void record_samples(struct recording *r, uint64_t tail, uint64_t n)
{
	if (r->error != 0) {
		return;
	}
	r->written += record_write(r, &r->ring[tail % r->size], n * sizeof r->ring[0]) / sizeof r->ring[0];
	uint64_t behind = atomic_load_explicit(&r->head, memory_order_relaxed) - tail;
	r->behind_max = behind > r->behind_max ? behind : r->behind_max;
}

// Writes what was handed over, until the recording closes and all of it is in
// the file. At once, not through a buffer: the tests read the file's size while it grows
static void *record_main(void *arg)
{
	struct recording *r = arg;
	(void)pthread_setname_np(pthread_self(), "sim-record");
	for (;;) {
		// read before head: nothing is handed over once it is set
		bool closing = atomic_load_explicit(&r->closing, memory_order_acquire);
		uint64_t tail = atomic_load_explicit(&r->tail, memory_order_relaxed);
		uint64_t n = atomic_load_explicit(&r->head, memory_order_acquire) - tail;
		if (n == 0) {
			if (closing) {
				return NULL;
			}
			usleep(RECORD_POLL_US);
			continue;
		}
		uint64_t to_end = r->size - tail % r->size;
		n = n < to_end ? n : to_end;
		record_samples(r, tail, n);
		atomic_store_explicit(&r->tail, tail + n, memory_order_release);
	}
}

// Waits until the ring has room again, and counts it
static void record_wait(struct recording *r, uint64_t head)
{
	int64_t from = mono_now();
	while (head - atomic_load_explicit(&r->tail, memory_order_acquire) >= r->size) {
		usleep(RECORD_POLL_US);
	}
	r->waited_ns += mono_now() - from;
}

// Hands n samples over. A full ring is waited for, not dropped into: a gap in
// the recording would be blamed on the playout. The wait makes the playout
// late all the same, so record_close() says it
static void record_put(struct recording *r, const int32_t *buf, size_t n)
{
	uint64_t head = atomic_load_explicit(&r->head, memory_order_relaxed);
	bool waited = false;
	for (size_t i = 0; i < n; ++i, ++head) {
		if (head - atomic_load_explicit(&r->tail, memory_order_acquire) >= r->size) {
			atomic_store_explicit(&r->head, head, memory_order_release);
			record_wait(r, head);
			waited = true;
		}
		r->ring[head % r->size] = htole32((uint32_t)buf[i]);
	}
	atomic_store_explicit(&r->head, head, memory_order_release);
	r->waits += waited ? 1u : 0u;
}

static void record_free(struct recording *r)
{
	free(r->path);
	free(r->ring);
	free(r);
}

// The network tests print these lines beside their result, and fail on the second
// (tests/recording.sh)
static void record_tell(const struct recording *r)
{
	uint64_t given = atomic_load(&r->head);
	fprintf(stderr, "recording: %s: the simulated card waited %lu times for a slow disk, %lld ms in all; "
		"the file was %llu ms behind at most\n", r->path, r->waits, (long long)(r->waited_ns / 1000000),
		(unsigned long long)(r->behind_max / r->channels * 1000u / r->rate));
	if (r->error != 0) {
		fprintf(stderr, "recording: %s: the disk refused a write: %s; %llu of %llu samples are not in the file\n",
			r->path, strerror(r->error), (unsigned long long)(given - r->written), (unsigned long long)given);
	}
}

static void record_close(struct recording *r)
{
	atomic_store_explicit(&r->closing, true, memory_order_release);
	pthread_join(r->thread, NULL);
	record_header(r);
	if (close(r->fd) != 0 && r->error == 0) {
		r->error = errno;
	}
	record_tell(r);
	record_free(r);
}

static struct recording *record_open(const char *path, unsigned channels, unsigned rate)
{
	struct recording *r = calloc(1, sizeof *r);
	if (r == NULL) {
		return NULL;
	}
	r->path = strdup(path);
	r->channels = channels;
	r->rate = rate;
	r->size = (uint64_t)RECORD_SECONDS * rate * channels;
	r->ring = calloc(r->size, sizeof r->ring[0]);
	r->fd = r->ring != NULL && r->path != NULL ? open(path, O_RDWR | O_CREAT | O_TRUNC | O_CLOEXEC, 0666) : -1;
	if (r->fd >= 0) {
		record_header(r);
		// the process's signals are its other threads' to take
		sigset_t all, was;
		sigfillset(&all);
		pthread_sigmask(SIG_SETMASK, &all, &was);
		pthread_attr_t attr;
		pthread_attr_init(&attr);
		pthread_attr_setstacksize(&attr, RECORD_STACK);
		int rc = pthread_create(&r->thread, &attr, record_main, r);
		pthread_attr_destroy(&attr);
		pthread_sigmask(SIG_SETMASK, &was, NULL);
		if (rc == 0) {
			return r;
		}
		close(r->fd);
	}
	record_free(r);
	return NULL;
}

// ---- the sink: a host taking the gadget's IN packets -------------------------

struct sim_sink {
	struct audio_sink snk;
	double rate;
	double bus;
	long pitch;
	int64_t t_start;
	int64_t uframe;                 // the last microframe the host took
	double owed;                    // fraction of a frame the next packet carries
	uint64_t queued;                // frames written, not yet taken
	unsigned latency;               // frames the delay counts beyond them while it runs
	bool running;
	struct recording *wav;          // NULL: not recorded
};

static int64_t sink_uframe(const struct sim_sink *k, int64_t t)
{
	return (int64_t)floor((double)(t - k->t_start) * k->bus / 125000.0);
}

// Every microframe since the last call takes its packet of frames: what is
// queued, or silence (an underrun) when nothing is.
static void sink_advance(struct sim_sink *k)
{
	int64_t now = sink_uframe(k, tai_now());
	if (!k->running) {
		k->uframe = now;
		return;
	}
	for (; k->uframe < now; ++k->uframe) {
		k->owed += k->rate * (double)k->pitch / 1e6 / 8000.0;
		uint64_t take = (uint64_t)k->owed;
		k->owed -= (double)take;
		if (take > k->queued) {
			k->snk.underruns++;
			take = k->queued;
		}
		k->queued -= take;
	}
}

static long sink_delay(struct audio_sink *snk)
{
	struct sim_sink *k = (struct sim_sink *)snk;
	sink_advance(k);
	return (long)k->queued + (k->running ? (long)k->latency : 0);
}

static long sink_write(struct audio_sink *snk, const int32_t *buf, unsigned frames)
{
	struct sim_sink *k = (struct sim_sink *)snk;
	sink_advance(k);
	k->queued += frames;
	if (loop.on && loop.channels == snk->channels) {
		loop_put(buf, frames);
	}
	if (k->wav != NULL) {
		record_put(k->wav, buf, (size_t)frames * snk->channels);
	}
	return frames;
}

static int sink_start(struct audio_sink *snk)
{
	struct sim_sink *k = (struct sim_sink *)snk;
	sink_advance(k);
	k->running = true;
	return 0;
}

static void sink_stop(struct audio_sink *snk)
{
	struct sim_sink *k = (struct sim_sink *)snk;
	sink_advance(k);
	k->running = false;
	k->queued = 0;
}

static int sink_set_pitch(struct audio_sink *snk, long pitch)
{
	struct sim_sink *k = (struct sim_sink *)snk;
	sink_advance(k);
	k->pitch = pitch < snk->pitch_min ? snk->pitch_min : pitch > snk->pitch_max ? snk->pitch_max : pitch;
	return 0;
}

static void sink_close(struct audio_sink *snk)
{
	struct sim_sink *k = (struct sim_sink *)snk;
	if (k->wav != NULL) {
		record_close(k->wav);
	}
	free(k);
}

struct audio_sink *audio_sim_sink_open(unsigned channels, unsigned rate, double host_ppm, const char *wav)
{
	struct sim_sink *k = calloc(1, sizeof *k);
	if (k == NULL) {
		return NULL;
	}
	k->snk = (struct audio_sink){
		.delay = sink_delay,
		.write = sink_write,
		.start = sink_start,
		.stop = sink_stop,
		.set_pitch = sink_set_pitch,
		.close = sink_close,
		.channels = channels,
		.pitch_min = 750000,
		.pitch_max = 1005000,
	};
	k->rate = rate;
	k->bus = 1.0 + host_ppm * 1e-6;
	k->pitch = 1000000;
	k->t_start = tai_now();
	if (wav != NULL) {
		k->wav = record_open(wav, channels, rate);
		if (k->wav == NULL) {
			free(k);
			return NULL;
		}
	}
	return &k->snk;
}

void audio_sim_sink_latency(struct audio_sink *snk, unsigned frames)
{
	((struct sim_sink *)snk)->latency = frames;
}
