// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// playout.h - the listeners' way to the USB host: every AAF input writes its
// frames into one ring, at the media clock frame its presentation time names,
// and one thread writes the ring to the gadget's playback PCM on that clock.
//
// The media clock is the board's (media_clock.h), the talker's too: frame f is
// presented at gPTP time time_of(f), on INTERNAL f x 1e9 / 48 000 ns, and
// following a media clock input that input's sample f. An input's PDU stamped
// T carries frames from f = frame_at(T) on, into its own run of the USB
// channels. The writer and each listener map them on their own view of it. A
// stream on the same media clock lands exactly 6 frames after its previous
// PDU; one that lands within a frame of it is held there, so jitter of its
// timestamps cannot move a sample. Farther off, it is placed afresh (a jump).
//
// The writer takes frame f at f's presentation time (PTO401 R4, option B,
// 1722-2016 4.3.3: the media interface's own delay is outside Tbuf) and keeps
// queue_ns of frames queued in the gadget beyond its USB IN requests
// (in_flight_ns). The gadget sends at 48 000 x pitch / 1e6 frames/s of USB
// time; the servo moves the pitch until each frame reaches the host
// post_ns = in_flight_ns + queue_ns after its presentation time: a constant,
// the same at every placement, not aligned with other listeners' outputs. An error past 1 ms is not steered: the playout is placed
// again. A frame no input wrote is silence. A frame that arrives after the
// writer took it is not played (the input counts it late).
//
// A codec's delay also counts what its path holds past its PCM buffer (a rate
// converter's taps, the serial port's FIFO): a constant the frames written do
// not show, that would be a presentation error from the placement on. With
// measure_latency, the first measurement after a placement takes it: that
// many frames are skipped, and the 1 ms reset applies from there.
//
// A playout started with no sink is not placed: it keeps its inputs' demand
// (playout_want), but refuses their writes (-1) and its writer touches nothing
// until playout_attach hands it one, a codec that registered after the streams
// started. The writer takes it up at its next tick through one atomic pointer,
// no lock, and makes its first placement with it: the ring is cleared before
// running is published, so no input has written it before, and none writes it
// while it is cleared.
//
// A failure (an error past 1 ms, an underrun) stops the PCM. The writer places
// the playout again at its next tick when the failure came at least 1 s after
// the last placement (an isolated miss: the silence is about the stall and the
// stream's PTO), else 100 ms later (a host that does not take the frames).
// The last input to stop listening (playout_want) ends the 100 ms wait.
// Each placement clears the ring, and no write may straddle it: the writer
// closes a gate at the failure, places only at the first due tick at which no
// write that found the gate open is still in progress, and opens it again with
// a new generation. Admission is per call: a call that read the gate open, and
// at the same generation again after announcing itself, lands whole in that
// generation, even if it ends after the gate closed (the placement waits for
// it); any other call is refused (-1) and writes nothing. A PDU received before
// a failure whose call starts after the next placement lands whole in it.
// Neither side waits for the other: the writer looks once a tick, and a write
// adds two atomic loads and two stores (playout.c, enter).
//
// A frame is played whole or silent, never in part (#151). Each input writes
// its own row of commit records, one a ring slot: a frame's cells, then the
// outputs it stored, then, after one release fence for the write's run of
// frames, the frame's number; the writer's acquire of that number orders the
// copy after the cells and outputs. The writer copies, of each frame, the
// outputs of each row that committed that very frame, and writes no cell: a
// write held between two stores, or not yet committed, is silence. A frame is
// committed at most once on a row and on an output in a generation (the first
// commit wins: a later write is trimmed, before any store, to its frames past
// the last one committed there, the rest counted late), and frame g's slot is
// written again, for g + ring, only once the writer has finished copying g
// (done > g): a frame h is written only if h < done + ring, and a write further
// ahead counts as past the ring. A stream placed back within what it wrote
// ahead (a media clock restart, a step back) is silent on each output until it
// passes the last frame committed there, at most a ring past done.
//
// Contracts: one playout's writes (playout_write_span, playout_write_record,
// playout_write_row, playout_write_map and playout_write_map_row alike) come from
// one thread at a time, each call returning before the next starts (the
// listener; the jack is a playout of its own).
// playout_want is called from one thread. Every writer has stopped before
// playout_stop.

#ifndef MILAN_PLAYOUT_H
#define MILAN_PLAYOUT_H

#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "audio_src.h"
#include "gptp_time.h"
#include "media.h"
#include "media_clock.h"
#include "shmblk.h"

#define PLAYOUT_MIN_RING 1024u          // frames: 21 ms, more than 4 x a 2 ms PTO ahead
#define PLAYOUT_MAX_CHANNELS 64u
// frames ahead of the writer an input may not write. The writer claims a chunk
// before reading it and an input checks again after its copy (PTO401 R4), so
// one frame is enough: a frame that lands before its presentation time is
// played. -J sets more (playout_cfg.guard_frames)
#define PLAYOUT_GUARD 1u
#define PLAYOUT_GUARD_MIN 1u
// rows of commit records: one an input (its path, or for the jack its index),
// and one for playout_write_span and playout_write_routed
#define PLAYOUT_ROWS (MILAN_MEDIA_MAX_AAF + 1u)
#define PLAYOUT_ROW_UNTAGGED MILAN_MEDIA_MAX_AAF

struct playout_cfg {
	unsigned channels;              // the gadget's playback channels
	int64_t in_flight_ns;           // the USB IN requests already filled
	int64_t queue_ns;               // frames kept queued in the gadget beyond them
	unsigned guard_frames;          // PLAYOUT_GUARD when 0
	bool measure_latency;           // the sink's delay counts frames past those written (a
					// codec's path): measured after each placement and skipped
	int64_t post_ns;                // set by playout_start: in_flight_ns + queue_ns, the
					// constant latency from the presentation time to the host
	int64_t ahead_ns;               // how far ahead of its presentation a frame may arrive (milan-mediad -e)
	int rt_priority;
	int cpu;
	struct audio_sink *snk;         // NULL: not placed, writes refused, until playout_attach
	struct gptp_time *clk;
	const struct media_clock *mc;   // the board's media clock; NULL for INTERNAL's
	// milan-mediad -Z: the USB capture ring this thread fills on each tick for the talker loop, whether or not an
	// input plays: capture_fill(capture), audio_ring_fill (audio_ring.h); NULL for none
	struct audio_src *capture;
	void (*capture_fill)(struct audio_src *s);
};

static inline unsigned playout_guard(const struct playout_cfg *c)
{
	return c->guard_frames ? c->guard_frames : PLAYOUT_GUARD;
}

// The playout's lead: the writer takes frame f at its presentation time (PTO401
// R4, option B: the USB IN requests and the queue lie after it, post_ns), and
// no input may write within the guard's frames of it. A frame that reaches the
// listener with less margin than this is not played, whatever the stream's
// PTO: this listener's PTO floor, less the talker's head start and the network.
static inline int64_t playout_lead_ns(const struct playout_cfg *c)
{
	return (int64_t)playout_guard(c) * 1000000000 / 48000;
}

// A PDU's frames are lost only if it came too late for them. The listener
// drains its AF_XDP ring every 125 us, so a PDU may wait up to a tick there
// after it came; the playout takes the frames whose presentation time has
// passed every 125 us. Each loop once kept its own grid, from where its thread
// started: with the playout's wake a little before the listener's, a PDU that
// came just after a drain still waited in the ring when the playout took its
// frames. At a 125 us PTO that lost on-time PDUs whenever the two clocks' beat
// brought the arrivals there, every few minutes, and the inputs whose PDUs come
// last in each slot most. So (playout_drained) the playout takes no frame
// presented after the listener's last drain began, the PDUs that were in the
// ring then all written: only a PDU that comes less than the guard before its
// presentation time loses frames. And both wake on one CLOCK_MONOTONIC grid,
// the listener at phase 0 and the playout half a tick later, so that a frame
// waits a constant half tick, less the listener's wake and drain, beyond its
// presentation time for the take, never more than PLAYOUT_HOLD_MAX_NS.
#define MEDIA_TICK_NS 125000
#define PLAYOUT_TICK_PHASE_NS 62500
// two ticks: the listener's wake may be late by more than one under load
#define PLAYOUT_HOLD_MAX_NS (2 * MEDIA_TICK_NS)

// *t = the wake of the grid at `phase` at or before now: adding MEDIA_TICK_NS
// gives the next one, and after a thread was held off its core, it takes up
// the grid again from there
static inline void media_tick_align(struct timespec *t, int64_t phase)
{
	struct timespec now;
	clock_gettime(CLOCK_MONOTONIC, &now);
	int64_t n = ts_ns(&now) - phase;
	int64_t g = n - n % MEDIA_TICK_NS + phase;
	t->tv_sec = (time_t)(g / 1000000000);
	t->tv_nsec = (long)(g % 1000000000);
}

struct playout_live {
	struct shmblk_hdr hdr;
	struct milan_media_playout p;
};

_Static_assert(ATOMIC_LLONG_LOCK_FREE == 2, "the playout's gate is a lock-free 64-bit atomic");
_Static_assert(PLAYOUT_MAX_CHANNELS <= 64, "a commit's outputs are one 64-bit word");

// One input's write of one frame into one ring slot: the outputs it stored,
// then the frame, after the run's release fence (INT64_MIN: none). Written by
// the input's thread only, and reset by the writer's placement with the gate
// quiet.
struct playout_commit {
	atomic_llong tag;
	uint64_t mask;
};

struct playout {
	struct playout_cfg cfg;
	pthread_t thread;
	atomic_bool stop;
	// the inputs that listen, in the low 32 bits (the writer runs while any
	// does), and in the high 32 the times they all stopped, so that a stop and
	// a start between two of the writer's ticks are seen (playout_want)
	atomic_ullong demand;
	atomic_bool running;            // the writer is placed on the media clock: a hint, the gate admits writes
	atomic_llong next;              // the next frame the writer takes
	_Atomic(struct audio_sink *) attach; // playout_attach's sink, set once
	atomic_llong drained;           // gPTP time the listener's last drain began, 0 for none (playout_drained)
	atomic_int err_ns;              // its presentation error at the last servo update
	atomic_llong latency_ns;        // measure_latency: the sink's latency at the last measurement,
	atomic_uint latency_skipped;    // the frames skipped for it,
	atomic_ullong latency_n;        // and the measurements so far (one a placement)
	int32_t *ring;                  // ring frames x channels
	unsigned ring_frames;           // a power of two: ahead_ns and the queue, and room
	struct playout_commit *commits; // PLAYOUT_ROWS x ring_frames
					// Diagnostic frame tags only: never consulted to decide audio output.
	atomic_llong *diag_tags;
	atomic_llong diag_first[MILAN_MEDIA_MAX_AAF];
	struct playout_live live;
	atomic_uint deferred;           // ticks a due placement waited for a write in progress
	// The reset's gate (playout.c), each word on a line of its own. gate:
	// written by the writer thread only; odd, open, its value the placement's
	// generation; even, closed. busy: written by the input's thread only; 1
	// while a write that found the gate open is in progress.
	_Alignas(64) atomic_ullong gate;
	_Alignas(64) atomic_uint busy;
	// the end of the frames the writer has finished copying (a release, by
	// the writer thread only): frame g's slot is written again, for g + ring,
	// only once done > g
	_Alignas(64) atomic_llong done;
	// the input's thread's own (the contract above): of the generation wl_gen,
	// the last frame committed on each row, the outputs whose last commit was
	// the row's, and the outputs of the row's last commit. These are all a
	// repeated write reads, on two lines
	_Alignas(64) uint64_t wl_gen;
	int64_t wl_row[PLAYOUT_ROWS];
	uint64_t wl_own[PLAYOUT_ROWS];
	uint64_t wl_last[PLAYOUT_ROWS];
	// the last frame committed on each output, but for the outputs in both
	// wl_own and wl_last of a row: theirs is the row's (playout.c, settle)
	int64_t wl_out[PLAYOUT_MAX_CHANNELS];
};
_Static_assert(offsetof(struct playout, wl_out) - offsetof(struct playout, wl_gen) <= 2 * 64,
	       "a repeated write reads two cache lines of horizons");

int playout_start(struct playout *p, const struct playout_cfg *cfg);
void playout_stop(struct playout *p);
// The ring and its records for p->ring_frames frames of p->cfg.channels, and
// the diagnostic tags with media_diagnostics: 0 or ENOMEM (playout_start; a
// test's playout). playout_free releases them.
int playout_alloc(struct playout *p);
void playout_free(struct playout *p);
void playout_report(const struct playout *p, struct milan_media_playout *out);

// Hand `snk` to a playout started with none, from any one thread but its
// writer's: 0, or EBUSY if it has a sink (its own or an attached one). The
// playout owns it from then on as its own; whoever made it closes it after
// playout_stop.
int playout_attach(struct playout *p, struct audio_sink *snk);
// Whether the playout writes into a sink (its own, or an attached one).
bool playout_has_sink(struct playout *p);

// An input listens (+1) or no longer does (-1). From one thread only.
void playout_want(struct playout *p, int delta);
// The inputs that listen
int playout_listening(const struct playout *p);

// The listener has written every PDU that was in its ring at gPTP time t (its
// drain began then): the writer takes no frame presented after t, for at most
// PLAYOUT_HOLD_MAX_NS (a listener held off its core). 0: no drain to wait for,
// as for a receive that is not held a tick (a packet socket's).
void playout_drained(struct playout *p, int64_t t);

// Write `frames` frames from frame f on: of each frame of `stride` samples,
// the first n into channels off..off+n-1. Returns the frames written: those the writer has taken, or
// will take within PLAYOUT_GUARD frames, are not, nor any committed already on
// the row or on one of its outputs, nor any past the ring (ahead_ns and more); -1
// while the writer is not placed, or when it closed or placed again during
// the call (nothing written). At most ring_frames frames a call.
long playout_write(struct playout *p, int64_t f, unsigned off, unsigned n, unsigned stride, const int32_t *samples,
		   unsigned frames);
// The same, and *from the first frame written: the frames written are
// *from .. *from + the count - 1, one run (none: *from is past the last).
long playout_write_span(struct playout *p, int64_t f, unsigned off, unsigned n, unsigned stride,
			const int32_t *samples, unsigned frames, int64_t *from);
// One stream channel played into one of the ring's channels: a row of an
// input's dynamic map. A stream channel may have several (Milan v1.2 5.3.10.1).
struct playout_route {
	uint8_t channel;                // of the stream
	uint8_t out;                    // of the ring, the USB host's capture channel
};
// The same, routed: of each frame of n samples, sample routes[r].channel into
// channel routes[r].out, for each of n_routes routes; channels no route names
// stay silent.
long playout_write_routed(struct playout *p, int64_t f, const struct playout_route *routes, unsigned n_routes,
			  unsigned n, const int32_t *samples, unsigned frames);
// The same, on input `row`'s own row of records (< MILAN_MEDIA_MAX_AAF), with
// no diagnostics: the jack's, each input on its row, as for the USB host
long playout_write_row(struct playout *p, unsigned row, int64_t f, const struct playout_route *routes,
		       unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames);

// An input's routes into one playout, prepared once a map change rather than
// at every write (#179): the routes, the stream's channels n and the playout's
// channels ch they were prepared for, and from those the outputs a write
// stores and whether it is one copy of 8 adjacent outputs a frame. A write
// takes only the map, so its routes and its mask cannot disagree. A write of
// another n, or into a playout of other channels, works both out again as the
// routed writes above do. A zeroed map is the map of no routes.
struct playout_map {
	struct playout_route routes[PLAYOUT_MAX_CHANNELS];
	unsigned n_routes;
	unsigned n, ch;
	uint64_t mask;
	bool adjacent;
};
// Prepare m's routes, its first n_routes (at most PLAYOUT_MAX_CHANNELS), for
// n-channel frames into a playout of ch channels: after every change to them
void playout_map_prepare(struct playout_map *m, unsigned n, unsigned ch);
// playout_write_record and playout_write_row by a prepared map
long playout_write_map(struct playout *p, unsigned path, int64_t f, const struct playout_map *m, unsigned n,
		       const int32_t *samples, unsigned frames, struct media_trace_record *trace);
long playout_write_map_row(struct playout *p, unsigned row, int64_t f, const struct playout_map *m, unsigned n,
			   const int32_t *samples, unsigned frames);

void playout_diag_bind(struct playout *p, unsigned path);
struct pf_set;
// The listener, the prefetch (loop_prefetch.h): the ring's rows of frames [f, f + frames) and input row's
// records of them, which its next writes fill; once a tick for all inputs, the writer's position and done,
// which each write reads. Nothing while the writer is not placed (not running).
void playout_lines(const struct playout *p, unsigned row, int64_t f, unsigned frames, struct pf_set *s);
void playout_position_lines(const struct playout *p, struct pf_set *s);
long playout_write_path(struct playout *p, unsigned path, int64_t f, const struct playout_route *routes,
			unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames);
long playout_write_record(struct playout *p, unsigned path, int64_t f, const struct playout_route *routes,
			unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames, struct media_trace_record *trace);
#endif // MILAN_PLAYOUT_H
