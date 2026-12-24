// SPDX-License-Identifier: Apache-2.0
// The reset's gate (playout.c) at its boundaries. The real writers run on one
// thread and the real playout_main on another, on a virtual clock, and a
// script stops each at any step. Hooks on the atomic loads and stores of
// p->gate, p->busy and p->next, and on the copies into the ring, stop a write
// between its load of the gate and busy = 1 (P1), after busy = 1 (P2),
// after it (P3), after k of its frames (P4), before its load of `after` (P5),
// before busy = 0 (P6), and at the span's first wipe (P7); and the playout at
// each tick, after its load of busy, before its clear, in its sink's start.
// Every frame the sink takes is checked: silent, or the tag of a write the
// gate admitted in the generation it is taken in.
#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static void hook(const volatile void *a, char op, uint64_t v, bool after);
static void *h_memcpy(void *d, const void *s, size_t n);
static void *h_memset(void *d, int c, size_t n);
static inline uint64_t h_u64(const void *p, size_t n)
{
	uint64_t u = 0;
	__builtin_memcpy(&u, p, n < sizeof u ? n : sizeof u);
	return u;
}

// GCC's own definitions (stdatomic.h), with the hook around the access
#undef atomic_load_explicit
#undef atomic_store_explicit
#define atomic_load_explicit(PTR, MO)                                                                                  \
	__extension__({                                                                                                \
		__auto_type h_p_ = (PTR);                                                                              \
		__typeof__((void)0, *h_p_) h_v_;                                                                       \
		hook(h_p_, 'l', 0, false);                                                                             \
		__atomic_load(h_p_, &h_v_, (MO));                                                                      \
		hook(h_p_, 'l', h_u64(&h_v_, sizeof h_v_), true);                                                      \
		h_v_;                                                                                                  \
	})
#define atomic_store_explicit(PTR, VAL, MO)                                                                            \
	__extension__({                                                                                                \
		__auto_type h_p_ = (PTR);                                                                              \
		__typeof__((void)0, *h_p_) h_v_ = (VAL);                                                               \
		hook(h_p_, 's', h_u64(&h_v_, sizeof h_v_), false);                                                     \
		__atomic_store(h_p_, &h_v_, (MO));                                                                     \
		hook(h_p_, 's', h_u64(&h_v_, sizeof h_v_), true);                                                      \
		(void)0;                                                                                               \
	})
#define memcpy(d, s, n) h_memcpy((d), (s), (n))
#define memset(d, c, n) h_memset((d), (c), (n))

static int fake_clock_gettime(clockid_t id, struct timespec *ts);
static int fake_clock_nanosleep(clockid_t id, int flags, const struct timespec *t, struct timespec *rem);
#define clock_gettime fake_clock_gettime
#define clock_nanosleep fake_clock_nanosleep
#include "../src/playout.c"
#undef clock_gettime
#undef clock_nanosleep
#undef memcpy
#undef memset

// the harness's own accesses, outside the hooks
#define RD(x) __atomic_load_n(&(x), __ATOMIC_SEQ_CST)
#define WR(x, v) __atomic_store_n(&(x), (v), __ATOMIC_SEQ_CST)

#define MS 1000000LL
#define TICK_T ((int64_t)TICK_NS)
#define CH 32
#define RING 1024u
#define QUEUE 500000
#define TAG(id, f) ((int32_t)(0x40000000u | (uint32_t)(id) << 20 | ((uint32_t)(uint64_t)(f) & 0xfffffu)))
#define TAG_ID(v) (((uint32_t)(v) >> 20) & 0x3ffu)

static unsigned fails;
static char name[160];
#define expect(c, ...)                                                                                                 \
	do {                                                                                                           \
		if (!(c)) {                                                                                            \
			if (++fails <= 3000) {                                                                           \
				fprintf(stderr, "FAIL %s:%d %s: ", __FILE__, __LINE__, name);                          \
				fprintf(stderr, __VA_ARGS__);                                                          \
				fputc('\n', stderr);                                                                   \
			}                                                                                              \
		}                                                                                                      \
	} while (0)

bool media_diagnostics;
void media_diag_note(unsigned path, enum media_diag_kind k, uint64_t c)
{
	(void)path;
	(void)k;
	(void)c;
}
void media_trace_note(unsigned path, const struct media_trace_record *r)
{
	(void)path;
	(void)r;
}

// --- the virtual clock ---

static int64_t vmono = 1000 * MS;       // CLOCK_MONOTONIC; gPTP is vmono + gptp_off
static int64_t gptp_off = 1700000000LL * 1000 * MS;

static int fake_clock_gettime(clockid_t id, struct timespec *ts)
{
	*ts = ns_ts(id == CLOCK_TAI ? RD(vmono) + RD(gptp_off) : RD(vmono));
	return 0;
}

// --- actors: each runs until the script's next point, and parks there ---

enum point { NONE, ANY, IDLE, TICK, P1, P2, P3, P4, P5, P6, P7, QUIET, CLEAR, START };
static const char *const points[] = {"none", "any", "idle", "tick", "P1", "P2", "P3", "P4", "P5", "P6", "P7",
				     "quiet", "clear", "start"};

enum role { WRITER, PLAYOUT };
struct actor {
	enum role role;
	struct playout *pl;             // the playout the hooks watch (the writer's: U's)
	enum point parked;
	enum point arm;                 // park at this point,
	unsigned skip;                  // after passing it this many times
	bool go, in_hook;
	int64_t want_t;                 // a playout's next tick
	// the writer's call: where it is, and what it loaded
	int ws;
	uint64_t l0;
	unsigned copies;
	bool s1;                        // it stored busy = 1
	unsigned gates, nexts;          // its loads of the gate and of the position
	uint64_t g[2];                  // what the first two gate loads read: L0 and V
	// a playout's inline action at its second load of demand in a tick
	unsigned demand_loads;
	bool straddle, straddled;
};

static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static _Thread_local struct actor *me;
static unsigned c1_fails;

static void park(struct actor *a, enum point at)
{
	pthread_mutex_lock(&mu);
	a->parked = at;
	pthread_cond_broadcast(&cv);
	while (!a->go)
		pthread_cond_wait(&cv, &mu);
	a->go = false;
	pthread_mutex_unlock(&mu);
}

static void maybe_park(struct actor *a, enum point at)
{
	if (a->arm != at)
		return;
	if (a->skip) {
		a->skip--;
		return;
	}
	a->arm = NONE;
	park(a, at);
}

// The script's side: wait for `a` to park (at `at`, or ANY point)
static enum point wait_parked(struct actor *a, enum point at)
{
	struct timespec end;
	clock_gettime(CLOCK_REALTIME, &end);
	end.tv_sec += 5;
	pthread_mutex_lock(&mu);
	while (a->parked == NONE || (at != ANY && a->parked != at)) {
		if (pthread_cond_timedwait(&cv, &mu, &end) == ETIMEDOUT) {
			pthread_mutex_unlock(&mu);
			fprintf(stderr, "FAIL %s: waited 5 s for %s at %s (parked at %s)\n", name,
				a->role == WRITER ? "the write" : "the playout", points[at], points[a->parked]);
			exit(1);
		}
	}
	enum point p = a->parked;
	pthread_mutex_unlock(&mu);
	return p;
}

static void release(struct actor *a)
{
	pthread_mutex_lock(&mu);
	a->parked = NONE;
	a->go = true;
	pthread_cond_broadcast(&cv);
	pthread_mutex_unlock(&mu);
}

static void arm(struct actor *a, enum point at, unsigned skip)
{
	pthread_mutex_lock(&mu);
	a->arm = at;
	a->skip = skip;
	pthread_mutex_unlock(&mu);
}

// --- the hooks ---

static struct playout *hp;              // the playout whose words are watched

static bool in_ring(const void *d, const struct playout *p)
{
	const char *c = d, *r = (const char *)p->ring;
	return p->ring && c >= r && c < r + sizeof(int32_t) * (size_t)p->ring_frames * p->cfg.channels;
}

static void writer_hook(struct actor *a, const volatile void *x, char op, uint64_t v, bool after)
{
	struct playout *p = hp;
	if (after && op == 'l' && x == &p->gate && a->gates++ < 2)
		a->g[a->gates - 1] = v;
	if (after && op == 'l' && x == &p->next)
		a->nexts++;
	if (x == &p->gate && op == 'l') {
		if (after && a->ws == 0 && (v & 1u)) {
			a->l0 = v;
			a->ws = 1;
		} else if (after && a->ws == 2 && v == a->l0) {
			a->ws = 3;
		}
	} else if (x == &p->busy && op == 's') {
		if (!after && v == 1) {
			// C1: one input thread, so no other call is in progress
			if (__atomic_load_n(&p->busy, __ATOMIC_RELAXED) == 1)
				c1_fails++;
			maybe_park(a, P1);
		}
		if (!after && v == 0 && a->ws >= 3)
			maybe_park(a, P6);
		if (after) {
			// busy = 0 ends the call; one before its wipe (mutant 4) does not
			a->s1 |= v == 1;
			a->ws = v == 1 ? 2 : a->ws == 5 ? 6 : 0;
			// P2: busy = 1 stored, and nothing else of the call yet
			if (v == 1)
				maybe_park(a, P2);
		}
	} else if (x == &p->next && op == 'l') {
		if (!after && a->ws == 3)
			maybe_park(a, P3);
		else if (!after && a->ws == 4)
			maybe_park(a, P5);
		if (after && (a->ws == 3 || a->ws == 4))
			a->ws++;
	} else if (p->diag_tags && op == 's' && !after && a->ws == 4 && (const char *)x >= (const char *)p->diag_tags &&
		   (const char *)x < (const char *)(p->diag_tags + (size_t)p->ring_frames * MILAN_MEDIA_MAX_AAF)) {
		// a scattered write's frame: its cells are stored, and then its tag
		a->copies++;
		maybe_park(a, P4);
	}
}

static void playout_hook(struct actor *a, const volatile void *x, char op, uint64_t v, bool after)
{
	struct playout *p = a->pl;
	(void)v;
	if (x == &p->busy && op == 'l' && after)
		maybe_park(a, QUIET);
	else if (x == &p->demand && op == 'l' && !after && ++a->demand_loads == 2 && a->straddle) {
		// the demand read twice in one tick: an input stops between
		a->straddle = false;
		a->straddled = true;
		playout_want(p, -1);
	}
}

static void hook(const volatile void *x, char op, uint64_t v, bool after)
{
	struct actor *a = me;
	if (!a || a->in_hook)
		return;
	a->in_hook = true;
	if (a->role == WRITER)
		writer_hook(a, x, op, v, after);
	else
		playout_hook(a, x, op, v, after);
	a->in_hook = false;
}

static void *h_memcpy(void *d, const void *s, size_t n)
{
	struct actor *a = me;
	if (a && !a->in_hook && a->role == WRITER && a->ws == 4 && in_ring(d, hp)) {
		a->in_hook = true;
		maybe_park(a, P4);
		a->copies++;
		a->in_hook = false;
	}
	return __builtin_memcpy(d, s, n);
}

static void *h_memset(void *d, int c, size_t n)
{
	struct actor *a = me;
	if (!a || a->in_hook)
		return __builtin_memset(d, c, n);
	a->in_hook = true;
	if (a->role == WRITER && (a->ws == 5 || a->ws == 6) && in_ring(d, hp))
		maybe_park(a, P7);
	__builtin_memset(d, c, n);
	// CLEAR: the placement's clear of the whole ring is stored
	if (a->role == PLAYOUT && d == a->pl->ring && n == sizeof(int32_t) * a->pl->ring_frames * a->pl->cfg.channels)
		maybe_park(a, CLEAR);
	a->in_hook = false;
	return d;
}

static int fake_clock_nanosleep(clockid_t id, int flags, const struct timespec *t, struct timespec *rem)
{
	(void)id;
	(void)flags;
	(void)rem;
	struct actor *a = me;
	a->want_t = ts_ns(t);
	a->demand_loads = 0;
	park(a, TICK);
	return 0;
}

// --- a playout and its sink ---

static uint64_t admitted[1024];         // the generation each write id was admitted in, 0 for none

struct rig {
	struct playout p;
	struct audio_sink s;
	struct actor a;
	pthread_t t;
	bool epipe;                     // the next write fails
	unsigned starts, stops, writes, pitches, delays, fills;
	unsigned unwanted;              // placements with no input listening
	unsigned violations;            // frames taken that were not silent, nor a write of their generation
	char first_violation[160];
	unsigned heard[1024];           // frames taken whole, of each write id
	unsigned first_out[1024];       // the channel each write id's first sample goes to
	unsigned outs;                  // how many channels it writes
};
static struct rig U, J;                 // the USB playout, and a second (the jack)

static struct rig *rig_of(struct audio_sink *s)
{
	return s == &U.s ? &U : &J;
}

static long k_delay(struct audio_sink *s)
{
	rig_of(s)->delays++;
	return QUEUE * 48 / 1000000;    // the queue, as placed: no error
}

static long k_write(struct audio_sink *s, const int32_t *b, unsigned n)
{
	struct rig *r = rig_of(s);
	r->writes++;
	int64_t f0 = RD(r->p.next) - n;
	uint64_t gen = RD(r->p.gate);
	for (unsigned i = 0; i < n; ++i) {
		unsigned whole = 0, id = 0;
		for (unsigned c = 0; c < CH; ++c) {
			int32_t v = b[i * CH + c];
			if (!v)
				continue;
			id = TAG_ID(v);
			if (v != TAG(id, f0 + i) || admitted[id] != gen) {
				if (!r->violations++)
					snprintf(r->first_violation, sizeof r->first_violation,
						 "frame %lld channel %u: write %u's tag of frame %u, admitted at %llu, taken at %llu",
						 (long long)(f0 + i), c, id, (unsigned)v & 0xfffff,
						 (unsigned long long)admitted[id], (unsigned long long)gen);
			} else
				whole++;
		}
		if (whole && whole == r->outs)
			r->heard[id]++;
	}
	if (r->epipe) {
		r->epipe = false;
		return -EPIPE;
	}
	return n;
}

static int k_start(struct audio_sink *s)
{
	struct rig *r = rig_of(s);
	r->starts++;
	if ((int32_t)(uint32_t)RD(r->p.demand) <= 0)
		r->unwanted++;
	if (r == &U)
		maybe_park(&r->a, START);
	return 0;
}

static void k_stop(struct audio_sink *s)
{
	rig_of(s)->stops++;
}

static int k_pitch(struct audio_sink *s, long pitch)
{
	(void)pitch;
	rig_of(s)->pitches++;
	return 0;
}

static void k_fill(struct audio_src *c)
{
	((struct rig *)(void *)c)->fills++;
}

static void *playout_thread(void *arg)
{
	struct rig *r = arg;
	me = &r->a;
	playout_main(&r->p);
	return NULL;
}

static struct gptp_time clk = {.phc_fd = -1};

static void rig_start(struct rig *r, int64_t in_flight, bool diag)
{
	memset(r, 0, sizeof *r);
	r->s = (struct audio_sink){.delay = k_delay, .write = k_write, .start = k_start, .stop = k_stop,
				   .set_pitch = k_pitch, .channels = CH, .pitch_min = 999000, .pitch_max = 1001000};
	r->p.cfg = (struct playout_cfg){.channels = CH, .in_flight_ns = in_flight, .queue_ns = QUEUE, .clk = &clk,
					.snk = &r->s, .capture = (struct audio_src *)(void *)r, .capture_fill = k_fill};
	r->p.cfg.post_ns = in_flight + QUEUE;
	r->p.cfg.guard_frames = playout_guard(&r->p.cfg);
	r->p.ring_frames = RING;
	r->p.ring = calloc((size_t)RING * CH, sizeof(int32_t));
	media_diagnostics = diag;
	if (diag) {
		r->p.diag_tags = calloc((size_t)RING * MILAN_MEDIA_MAX_AAF, sizeof *r->p.diag_tags);
		for (unsigned i = 0; i < RING * MILAN_MEDIA_MAX_AAF; ++i)
			atomic_init(&r->p.diag_tags[i], INT64_MIN);
		for (unsigned i = 0; i < MILAN_MEDIA_MAX_AAF; ++i)
			WR(r->p.diag_first[i], INT64_MAX);
	}
	r->a = (struct actor){.role = PLAYOUT, .pl = &r->p};
	playout_want(&r->p, 1);
	pthread_create(&r->t, NULL, playout_thread, r);
	wait_parked(&r->a, TICK);
}

// One tick: the clock at the tick's time (or past it), the playout until it parks
static enum point tick(struct rig *r)
{
	if (RD(vmono) < r->a.want_t)
		WR(vmono, r->a.want_t);
	release(&r->a);
	return wait_parked(&r->a, ANY);
}

static void ticks(struct rig *r, unsigned n)
{
	for (unsigned i = 0; i < n; ++i) {
		enum point at = tick(r);
		expect(at == TICK, "parked at %s", points[at]);
	}
}

static void rig_stop(struct rig *r)
{
	WR(r->p.stop, true);
	release(&r->a);
	pthread_join(r->t, NULL);
	free(r->p.ring);
	free(r->p.diag_tags);
	r->p.ring = NULL;
	r->p.diag_tags = NULL;
}

// --- the writer ---

enum route { SPAN, ADJACENT, SCATTERED };
static const char *const route_names[] = {"span", "adjacent 8 to 9-16", "scattered"};
static const struct playout_route adjacent[8] = {{0, 8}, {1, 9}, {2, 10}, {3, 11}, {4, 12}, {5, 13}, {6, 14}, {7, 15}};
static const struct playout_route scattered[8] = {{0, 3}, {1, 17}, {2, 5}, {3, 30}, {4, 0}, {5, 12}, {6, 21}, {7, 9}};

static struct write {
	struct playout *p;
	enum route route;
	unsigned id;
	int64_t f;
	unsigned frames;
	long ret;
	int64_t from;
	struct media_trace_record trace;
	bool quit;
} cmd;
static struct actor W = {.role = WRITER};
static pthread_t writer;

// Every call against its own loads: refused exactly when L0 read the gate
// closed or V read another value, then with -1 and no load of the position,
// *from = f (span) or the IDLE trace (routed); admitted, with both loads of
// the position (#125: the credit itself is checked by each script)
static void call_checked(void)
{
	bool refuse = !(W.g[0] & 1u) || W.gates < 2 || W.g[1] != W.g[0];
	expect(W.gates == (W.g[0] & 1u ? 2u : 1u), "the call loaded the gate %u times", W.gates);
	if (refuse) {
		expect(cmd.ret == -1 && W.nexts == 0, "refused (L0 %llu, V %llu): returned %ld, %u loads of next",
		       (unsigned long long)W.g[0], (unsigned long long)W.g[1], cmd.ret, W.nexts);
		if (cmd.route == SPAN)
			expect(cmd.from == cmd.f, "refused: from f%+lld", (long long)(cmd.from - cmd.f));
		else
			expect(cmd.trace.word[6] == MEDIA_TRACE_IDLE && cmd.trace.word[8] == (uint64_t)-1,
			       "refused: the trace %llu, %llu", (unsigned long long)cmd.trace.word[6],
			       (unsigned long long)cmd.trace.word[8]);
	} else
		expect(cmd.ret >= 0 && W.nexts == 2, "admitted at %llu: returned %ld, %u loads of next",
		       (unsigned long long)W.g[0], cmd.ret, W.nexts);
}

static void *writer_thread(void *arg)
{
	(void)arg;
	me = &W;
	for (;;) {
		park(&W, IDLE);
		if (cmd.quit)
			return NULL;
		static int32_t samples[64 * 8];
		for (unsigned j = 0; j < cmd.frames * 8; ++j)
			samples[j] = TAG(cmd.id, cmd.f + j / 8);
		W.ws = 0;
		W.copies = 0;
		W.s1 = false;
		W.l0 = 0;
		W.gates = W.nexts = 0;
		memset(&cmd.trace, 0, sizeof cmd.trace);
		if (cmd.route == SPAN)
			cmd.ret = playout_write_span(cmd.p, cmd.f, 8, 8, 8, samples, cmd.frames, &cmd.from);
		else
			cmd.ret = playout_write_record(cmd.p, 0, cmd.f, cmd.route == ADJACENT ? adjacent : scattered, 8, 8,
						       samples, cmd.frames, &cmd.trace);
		if (cmd.p == &U.p) {
			admitted[cmd.id] = cmd.ret < 0 ? 0 : W.l0;
			call_checked();
		}
	}
}

// Start a write; it runs until it parks at its armed point, or is done (IDLE)
static enum point write_start(struct rig *r, enum route route, unsigned id, int64_t f, unsigned frames)
{
	cmd.p = &r->p;
	cmd.route = route;
	cmd.id = id;
	cmd.f = f;
	cmd.frames = frames;
	r->first_out[id] = route == SCATTERED ? scattered[0].out : 8;
	r->outs = 8;
	if (r == &U)
		admitted[id] = 0;
	release(&W);
	return wait_parked(&W, ANY);
}

static long write_now(struct rig *r, enum route route, unsigned id, int64_t f, unsigned frames)
{
	enum point at = write_start(r, route, id, f, frames);
	expect(at == IDLE, "the write parked at %s", points[at]);
	return cmd.ret;
}

static long write_finish(void)
{
	release(&W);
	enum point at = wait_parked(&W, ANY);
	expect(at == IDLE, "the write parked at %s", points[at]);
	return cmd.ret;
}

// --- the steps of a script ---

enum failure { EPIPE_EXIT, JUMP_EXIT, DEMAND_STOP };
static const char *const failure_names[] = {"EPIPE", "a jump", "a demand stop"};

static void steady(struct rig *r)
{
	ticks(r, 40);
	expect(r->starts == 1 && (RD(r->p.gate) & 1), "not placed: %u placements, gate %llu", r->starts,
	       (unsigned long long)RD(r->p.gate));
}

static int64_t failed_at;

// The next tick fails (or stops): the gate is closed after it
static void fail(struct rig *r, enum failure how)
{
	unsigned stops = r->stops;
	if (how == EPIPE_EXIT)
		r->epipe = true;
	else if (how == JUMP_EXIT)
		WR(gptp_off, RD(gptp_off) + 25 * MS);
	else
		playout_want(&r->p, -1);
	enum point at = tick(r);
	expect(at == TICK, "the failure's tick parked at %s", points[at]);
	expect(r->stops == stops + 1 && !(RD(r->p.gate) & 1), "%s: %u stops, gate %llu", failure_names[how],
	       r->stops - stops, (unsigned long long)RD(r->p.gate));
	failed_at = RD(vmono);
}

// The ticks of the hold, up to and including the tick a placement is due:
// one at its own time, or a catch-up tick already past it
static enum point hold_end(struct rig *r, bool catchup)
{
	WR(vmono, failed_at + BACKOFF_NS - 2 * TICK_T);
	enum point at = tick(r);        // held off: aligned again, still held
	expect(at == TICK, "parked at %s", points[at]);
	if (catchup) {
		WR(vmono, RD(vmono) + 5 * TICK_T);
		return tick(r);
	}
	at = tick(r);
	expect(at == TICK, "parked at %s", points[at]);
	return tick(r);
}

struct counts {
	unsigned sink, fills, deferred, starts;
};
static struct counts counts(struct rig *r)
{
	return (struct counts){r->starts + r->stops + r->writes + r->pitches + r->delays, r->fills, RD(r->p.deferred),
			       r->starts};
}

static int32_t *snapshot(struct rig *r)
{
	size_t n = (size_t)RING * CH * sizeof(int32_t);
	int32_t *s = malloc(n);
	__builtin_memcpy(s, r->p.ring, n);
	return s;
}

static bool unchanged(struct rig *r, int32_t *s)
{
	bool same = __builtin_memcmp(s, r->p.ring, (size_t)RING * CH * sizeof(int32_t)) == 0;
	free(s);
	return same;
}

// The first frame at or past `at` on the ring slot of frame f
static int64_t same_slot(int64_t f, int64_t at)
{
	return f + (at > f ? (at - f + RING - 1) / RING * RING : 0);
}

// A fresh write after the placement, to the slots of frames from f on, lands
// whole and is taken whole. The playout moves on until such a frame is far
// enough ahead and inside the ring.
static void lands(struct rig *r, enum route route, unsigned id, int64_t f)
{
	const int64_t guard = playout_guard(&r->p.cfg);
	int64_t g = same_slot(f, RD(r->p.next) + guard + 6);
	while (g + 6 > RD(r->p.next) + RING) {
		ticks(r, 1);
		g = same_slot(f, RD(r->p.next) + guard + 6);
	}
	long w = write_now(r, route, id, g, 6);
	expect(w == 6, "a fresh write after the placement: %ld frames", w);
	// until the take has claimed them (after a catch-up tick the clock
	// stands still for a few ticks)
	for (unsigned i = 0; i < 400 && RD(r->p.next) < g + 6; ++i)
		ticks(r, 1);
	expect(r->heard[id] == 6, "the fresh write: %u of 6 frames taken whole", r->heard[id]);
}

static void verdict(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static unsigned fails_at_case;
static void begin(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void begin(const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(name, sizeof name, fmt, ap);
	va_end(ap);
	fails_at_case = fails;
	arm(&W, NONE, 0);
	memset(admitted, 0, sizeof admitted);
}

static unsigned cases, case_fails;
static void verdict(const char *fmt, ...)
{
	cases++;
	bool ok = fails == fails_at_case;
	case_fails += !ok;
	if (!ok || fmt) {
		printf(ok ? "[PASS] %s" : "[FAIL] %s", name);
		if (fmt) {
			va_list ap;
			va_start(ap, fmt);
			printf(": ");
			vprintf(fmt, ap);
			va_end(ap);
		}
		putchar('\n');
	}
}

static void no_violations(struct rig *r)
{
	expect(r->violations == 0, "%u frames taken that the gate did not admit in their generation; the first: %s",
	       r->violations, r->first_violation);
	expect(r->unwanted == 0, "%u placements with no input listening", r->unwanted);
}

// B1: a write paused at P2-P6 across a failure defers the placement: every
// deferred tick runs capture_fill, makes no sink call and counts; the
// placement comes at the first tick after the write's busy = 0; nothing of the
// old write is taken after it, and a fresh write lands whole
static void b1(enum point pt, enum route route, enum failure how, int64_t in_flight, bool catchup)
{
	begin("B1 the %s write paused at %s across %s, %lld IN requests, a %s tick", route_names[route], points[pt],
	      failure_names[how], (long long)(in_flight / 125000), catchup ? "catch-up" : "normal");
	rig_start(&U, in_flight, route == SCATTERED);
	steady(&U);
	arm(&W, pt, pt == P4 ? 3 : 0);
	int64_t f = RD(U.p.next) + 300;
	enum point at = write_start(&U, route, 1, f, 6);
	expect(at == pt, "the write parked at %s", points[at]);
	fail(&U, how);
	struct counts c0 = counts(&U);
	at = hold_end(&U, catchup);
	expect(at == TICK, "the due tick parked at %s", points[at]);
	struct counts c = counts(&U);
	expect(c.deferred == c0.deferred + 1 && c.sink == c0.sink && c.fills == c0.fills + (catchup ? 2 : 3),
	       "the hold and the due tick: deferred %u, %u sink calls, capture_fill %u", c.deferred - c0.deferred,
	       c.sink - c0.sink, c.fills - c0.fills);
	for (unsigned i = 0; i < 200; ++i) {
		struct counts b = counts(&U);
		at = tick(&U);
		c = counts(&U);
		if (at != TICK || c.deferred != b.deferred + 1 || c.sink != b.sink || c.fills != b.fills + 1) {
			expect(false, "deferred tick %u: parked at %s, deferred %u, %u sink calls, capture_fill %u", i,
			       points[at], c.deferred - b.deferred, c.sink - b.sink, c.fills - b.fills);
			break;
		}
	}
	long w = write_finish();
	expect(pt == P2 ? w == -1 : w >= 0, "the old write returned %ld", w);
	expect(RD(U.p.busy) == 0, "busy %u after the write", RD(U.p.busy));
	tick(&U);
	expect(U.starts == c0.starts + 1, "not placed at the first tick after the write's end");
	lands(&U, route, 2, f);
	no_violations(&U);
	rig_stop(&U);
	verdict(NULL);
}

// B1b: busy = 0 after the wipe. The span writer, a claim forced at P5 so that
// its wipe has frames to clear, paused at the wipe's first store (P7)
static void b1b(enum failure how)
{
	begin("B1b the span write paused at its wipe (P7), a claim forced at P5, across %s", failure_names[how]);
	rig_start(&U, 750000, false);
	steady(&U);
	arm(&W, P5, 0);
	int64_t f = RD(U.p.next) + 300;
	enum point at = write_start(&U, SPAN, 1, f, 6);
	expect(at == P5, "the write parked at %s", points[at]);
	WR(U.p.next, f + 3);            // the playout claimed three of its frames meanwhile
	arm(&W, P7, 0);
	release(&W);
	at = wait_parked(&W, ANY);
	expect(at == P7, "the write parked at %s", points[at]);
	fail(&U, how);
	struct counts c0 = counts(&U);
	at = hold_end(&U, false);
	ticks(&U, 20);
	struct counts c = counts(&U);
	expect(at == TICK && c.deferred == c0.deferred + 21 && c.starts == c0.starts,
	       "placed while the write wipes: deferred %u, placements %u", c.deferred - c0.deferred,
	       c.starts - c0.starts);
	long w = write_finish();
	expect(w == 3 && cmd.from == f + 3, "the write returned %ld from %lld", w, (long long)(cmd.from - f));
	tick(&U);
	expect(U.starts == c0.starts + 1, "not placed at the first tick after the write's end");
	lands(&U, SPAN, 2, f);
	no_violations(&U);
	rig_stop(&U);
	verdict("deferred 21 ticks, credit 3 of 6");
}

// B2: the old request. (a) paused at P1 through a whole reset; (b) at P2
// across the close, V resumed while closed; (c) L0 before the close, busy = 1
// after a quiet that passed, V after the open. Each is refused and touches
// nothing; a fresh write to the same slots lands
static void b2(char which, enum route route, enum failure how, int64_t in_flight, bool catchup)
{
	begin("B2(%c) the %s write, %s, %lld IN requests, a %s tick", which, route_names[route], failure_names[how],
	      (long long)(in_flight / 125000), catchup ? "catch-up" : "normal");
	rig_start(&U, in_flight, route == SCATTERED);
	steady(&U);
	arm(&W, which == 'b' ? P2 : P1, 0);
	int64_t f = RD(U.p.next) + 300;
	enum point at = write_start(&U, route, 1, f, 6);
	expect(at == (which == 'b' ? P2 : P1), "the write parked at %s", points[at]);
	fail(&U, how);
	if (which == 'a') {
		at = hold_end(&U, catchup);
		expect(U.starts == 2, "not placed while the write is between L0 and busy = 1");
		ticks(&U, 3);
	} else if (which == 'b') {
		unsigned d = RD(U.p.deferred);
		at = hold_end(&U, catchup);
		expect(U.starts == 1 && RD(U.p.deferred) == d + 1, "placed while the write announced itself");
	} else {
		arm(&U.a, QUIET, 0);
		at = hold_end(&U, catchup);
		expect(at == QUIET, "the due tick parked at %s", points[at]);
		arm(&W, P2, 0);
		release(&W);
		at = wait_parked(&W, ANY);
		expect(at == P2, "the write parked at %s", points[at]);
		release(&U.a);
		at = wait_parked(&U.a, ANY);
		expect(U.starts == 2 && (RD(U.p.gate) & 1), "not placed after the quiet load");
	}
	uint64_t g = RD(U.p.gate);
	int32_t *s = snapshot(&U);
	long w = write_finish();
	expect(w == -1 && RD(U.p.busy) == 0 && RD(U.p.gate) == g, "the old write returned %ld, busy %u, gate %llu (%llu)",
	       w, RD(U.p.busy), (unsigned long long)RD(U.p.gate), (unsigned long long)g);
	expect(unchanged(&U, s), "the refused write touched the ring");
	if (which == 'b') {
		tick(&U);
		expect(U.starts == 2, "not placed at the tick after the refusal");
	}
	lands(&U, route, 2, f);
	no_violations(&U);
	rig_stop(&U);
	verdict(NULL);
}

// B2: an input stops between two reads of the demand in one tick (there must
// be one read): never placed with no input
static void straddle(void)
{
	begin("B2 the demand read once a tick: an input stops in between");
	rig_start(&U, 750000, false);
	steady(&U);
	U.a.straddle = true;
	ticks(&U, 3);
	U.a.straddle = false;
	if (!U.a.straddled)
		playout_want(&U.p, -1);
	ticks(&U, 3);
	expect(U.starts == 1 && !(RD(U.p.gate) & 1), "after the stop: %u placements, gate %llu", U.starts,
	       (unsigned long long)RD(U.p.gate));
	playout_want(&U.p, 1);
	ticks(&U, 2);
	expect(U.starts == 2, "not placed at the start");
	no_violations(&U);
	rig_stop(&U);
	verdict("%s", U.a.straddled ? "read twice" : "one read a tick");
}

// B3: a write while the playout is inside its placement, just after its
// clear of the ring or in the sink's start, is refused, and touches nothing
static void b3(enum route route, enum point pt)
{
	begin("B3 the %s write during the placement, at its %s", route_names[route], points[pt]);
	rig_start(&U, 750000, route == SCATTERED);
	steady(&U);
	fail(&U, EPIPE_EXIT);
	arm(&U.a, pt, 0);
	enum point at = hold_end(&U, false);
	expect(at == pt, "the due tick parked at %s", points[at]);
	int32_t *s = snapshot(&U);
	long w = write_now(&U, route, 1, RD(U.p.next) + 300, 6);
	expect(w == -1 && !W.s1 && RD(U.p.busy) == 0, "returned %ld, busy = 1 %s", w, W.s1 ? "stored" : "not stored");
	expect(unchanged(&U, s), "the refused write touched the ring");
	release(&U.a);
	wait_parked(&U.a, TICK);
	lands(&U, route, 2, RD(U.p.next));
	no_violations(&U);
	rig_stop(&U);
	verdict(NULL);
}

// B4: the credit (#125). N is the writer's position at the write's
// first load, A at its second (a claim forced at P5). Eligible E = [f, f +
// frames) within [N + guard, N + ring); wiped E below A; credit K the rest
static void b4(enum route route)
{
	static const struct {
		int64_t f, a;           // from N
		unsigned frames;
	} credit[] = {{100, 0, 6},   {-2, 0, 6},     {1021, 0, 6}, {100, 103, 6},
		      {1022, 1028, 6}, {100, 300, 6}, {-10, 0, 6},  {0, 10, 64}};
	begin("B4 the %s write's credit", route_names[route]);
	rig_start(&U, 750000, route == SCATTERED);
	steady(&U);
	const int64_t guard = playout_guard(&U.p.cfg);
	const int64_t N = RD(U.p.next);
	static int32_t want[RING * CH];
	unsigned outs[8];
	for (unsigned j = 0; j < 8; ++j)
		outs[j] = route == SCATTERED ? scattered[j].out : 8 + j;
	for (unsigned i = 0; i < sizeof credit / sizeof credit[0]; ++i) {
		int64_t f = N + credit[i].f + (credit[i].f < 0 || credit[i].f == 0 ? guard : 0);
		int64_t A = credit[i].a ? N + credit[i].a + (credit[i].f == 0 ? guard : 0) : N;
		unsigned frames = credit[i].frames;
		for (size_t k = 0; k < (size_t)RING * CH; ++k)
			U.p.ring[k] = want[k] = 0x77777777;
		long w;
		if (A != N) {
			arm(&W, P5, 0);
			enum point at = write_start(&U, route, 10 + i, f, frames);
			expect(at == P5, "case %u: the write parked at %s", i, points[at]);
			WR(U.p.next, A);
			w = write_finish();
		} else {
			w = write_now(&U, route, 10 + i, f, frames);
		}
		WR(U.p.next, N);
		int64_t lo = f > N + guard ? f : N + guard, end = f + frames < N + RING ? f + frames : N + RING;
		int64_t eligible = end > lo ? end - lo : 0;
		int64_t wiped = eligible ? (A < lo ? 0 : A > end ? eligible : A - lo) : 0;
		int64_t K = eligible - wiped;
		int64_t before = (f + frames < N + guard ? f + frames : N + guard) - f;
		int64_t late = (before > 0 ? before : 0) + wiped;
		int64_t over = f + frames > N + RING ? f + frames - (f > N + RING ? f : N + RING) : 0;
		expect(w == K, "case %u (f = N%+lld, A = N%+lld): %ld frames, not %lld", i, (long long)(f - N),
		       (long long)(A - N), w, (long long)K);
		if (route == SPAN)
			expect(cmd.from == (K > 0 ? end - K : end), "case %u: from N%+lld, not N%+lld", i,
			       (long long)(cmd.from - N), (long long)((K > 0 ? end - K : end) - N));
		else
			expect(cmd.trace.word[4] == (uint64_t)f && cmd.trace.word[5] == (uint64_t)N &&
				       cmd.trace.word[6] == (K == frames ? MEDIA_TRACE_WRITE : MEDIA_TRACE_REJECT) &&
				       cmd.trace.word[8] == (uint64_t)K && cmd.trace.word[10] == (uint64_t)late &&
				       cmd.trace.word[11] == (uint64_t)over,
			       "case %u: trace written %llu late %llu over %llu, not %lld %lld %lld", i,
			       (unsigned long long)cmd.trace.word[8], (unsigned long long)cmd.trace.word[10],
			       (unsigned long long)cmd.trace.word[11], (long long)K, (long long)late, (long long)over);
		for (int64_t x = lo; x < end; ++x)
			for (unsigned j = 0; j < 8; ++j)
				want[((uint64_t)x & (RING - 1)) * CH + outs[j]] = x < A ? 0 : TAG(10 + i, x);
		size_t differ = 0;
		for (size_t k = 0; k < (size_t)RING * CH; ++k)
			differ += U.p.ring[k] != want[k];
		expect(differ == 0, "case %u (f = N%+lld, A = N%+lld): %zu cells not as credited", i, (long long)(f - N),
		       (long long)(A - N), differ);
	}
	__builtin_memset(U.p.ring, 0, sizeof(int32_t) * RING * CH);
	rig_stop(&U);
	verdict(NULL);
}

// B7: the jack's playout fails while USB's runs: its gate closes, and USB's
// does not move
static void b7(void)
{
	begin("B7 the jack fails while USB plays");
	rig_start(&U, 750000, false);
	rig_start(&J, 750000, false);
	for (unsigned i = 0; i < 40; ++i) {
		tick(&U);
		tick(&J);
	}
	uint64_t g = RD(U.p.gate);
	unsigned starts = U.starts, stops = U.stops, id = 10;
	J.epipe = true;
	tick(&U);
	tick(&J);
	expect(!(RD(J.p.gate) & 1) && J.stops == 2, "the jack's failure did not close its gate");
	for (unsigned i = 0; i < 1000 && J.starts < 2; ++i) {
		if (i % 40 == 0 && id < 40) {
			expect(write_now(&U, ADJACENT, id++, RD(U.p.next) + 100, 6) == 6, "USB refused a write");
			if (!(RD(J.p.gate) & 1))
				expect(write_now(&J, ADJACENT, 900, RD(J.p.next) + 100, 6) == -1,
				       "the jack took a write during its hold");
		}
		tick(&U);
		tick(&J);
	}
	ticks(&U, 40);
	expect(J.starts == 2, "the jack not placed again");
	expect(U.starts == starts && U.stops == stops && RD(U.p.gate) == g, "USB moved: %u placements, %u stops",
	       U.starts - starts, U.stops - stops);
	unsigned whole = 0;
	for (unsigned i = 10; i < id; ++i)
		whole += U.heard[i] == 6;
	expect(whole == id - 10, "USB took %u of %u writes whole", whole, id - 10);
	no_violations(&U);
	no_violations(&J);
	rig_stop(&U);
	rig_stop(&J);
	verdict("USB took %u writes whole during the jack's failure and hold", whole);
}

// B8: each exit closes the gate: a fresh write during the hold (or the stop)
// is refused and touches nothing
static void b8(enum failure how, enum route route)
{
	begin("B8 the %s write after %s", route_names[route], failure_names[how]);
	rig_start(&U, 750000, route == SCATTERED);
	steady(&U);
	fail(&U, how);
	ticks(&U, 2);
	int32_t *s = snapshot(&U);
	long w = write_now(&U, route, 1, RD(U.p.next) + 300, 6);
	expect(w == -1 && !W.s1 && RD(U.p.busy) == 0, "returned %ld, busy = 1 %s", w, W.s1 ? "stored" : "not stored");
	expect(unchanged(&U, s), "the refused write touched the ring");
	if (route != SPAN)
		expect(cmd.trace.word[6] == MEDIA_TRACE_IDLE && cmd.trace.word[8] == (uint64_t)-1,
		       "the refusal's trace: %llu, %llu", (unsigned long long)cmd.trace.word[6],
		       (unsigned long long)cmd.trace.word[8]);
	no_violations(&U);
	rig_stop(&U);
	verdict(NULL);
}

static unsigned group_cases, group_fails;
static void group(const char *what)
{
	if (what)
		printf("%s %s: %u cases\n", case_fails == group_fails ? "[PASS]" : "[FAIL]", what, cases - group_cases);
	group_cases = cases;
	group_fails = case_fails;
}

int main(void)
{
	hp = &U.p;
	pthread_create(&writer, NULL, writer_thread, NULL);
	wait_parked(&W, IDLE);

	group(NULL);
	static const enum point paused[] = {P2, P3, P4, P5, P6};
	for (unsigned i = 0; i < 5; ++i)
		for (enum route r = SPAN; r <= SCATTERED; ++r)
			for (enum failure x = EPIPE_EXIT; x <= JUMP_EXIT; ++x)
				for (int64_t in = 750000; in <= 1000000; in += 250000)
					for (int catchup = 0; catchup < 2; ++catchup)
						b1(paused[i], r, x, in, catchup);
	group("B1 a write paused at P2-P6 across a failure defers the placement (route x exit x 6/8 IN x "
	      "normal/catch-up tick)");
	b1b(EPIPE_EXIT);
	b1b(JUMP_EXIT);
	group(NULL);
	for (char c = 'a'; c <= 'c'; ++c)
		for (enum route r = SPAN; r <= SCATTERED; ++r)
			for (enum failure x = EPIPE_EXIT; x <= JUMP_EXIT; ++x)
				for (int64_t in = 750000; in <= 1000000; in += 250000)
					for (int catchup = 0; catchup < 2; ++catchup)
						b2(c, r, x, in, catchup);
	group("B2 the old request, (a) paused at P1 through a reset, (b) at P2 across the close, (c) busy = 1 after "
	      "a quiet that passed (route x exit x 6/8 IN x normal/catch-up tick)");
	straddle();
	group(NULL);
	for (enum route r = SPAN; r <= SCATTERED; ++r) {
		b3(r, CLEAR);
		b3(r, START);
	}
	group("B3 a write during the placement, after its clear or in the sink's start, is refused");
	for (enum route r = SPAN; r <= SCATTERED; ++r)
		b4(r);
	group("B4 the credit: return, from, trace words and cells, the wipe capped at the ring (R8)");
	b7();
	group(NULL);
	for (enum failure x = EPIPE_EXIT; x <= DEMAND_STOP; ++x)
		for (enum route r = SPAN; r <= SCATTERED; ++r)
			b8(x, r);
	group("B8 each exit and the stop close the gate");

	begin("C1");
	expect(c1_fails == 0, "%u writes found busy already 1", c1_fails);
	verdict("one write at a time, at every busy = 1");
	cmd.quit = true;
	release(&W);
	pthread_join(writer, NULL);
	if (fails) {
		printf("test_playout_gate: FAIL (%u of %u cases)\n", case_fails, cases);
		return 1;
	}
	printf("test_playout_gate: PASS (%u cases)\n", cases);
	return 0;
}
