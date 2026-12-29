// SPDX-License-Identifier: Apache-2.0
// A write's stores into the ring (playout.c, store_adjacent and store_routed)
// against the loop that takes one slot at a time, kept below
// (one_by_one): the same stores, in the same order. That order is each
// frame's cells and outputs, one release fence, the frames' tags, then their
// diagnostic tags.
//   S1 8 adjacent outputs, diagnostics off: every start slot of the ring, every
//      length from none to a whole ring, outputs at the frame's start, middle
//      and end.
//   S2 the same with diagnostics on, and S3 scattered, partial, repeated and
//      reversed maps, diagnostics off and on.
// The order is seen at each copy, each atomic store and each fence: what changed
// in the ring and in the records since the last one is logged there, the plain
// store of a frame's outputs too. The ring and the records each end at a page that faults.
#define _GNU_SOURCE
#include <inttypes.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static void *seen_memcpy(void *d, const void *s, size_t n);
static void seen_store(volatile void *at, long long v, memory_order order);
static void seen_fence(memory_order order);
#define memcpy(d, s, n) seen_memcpy((d), (s), (n))
#undef atomic_store_explicit
#define atomic_store_explicit(at, v, order)                                                                            \
	(seen_store((at), (long long)(uintptr_t)(v), (order)), __atomic_store_n((at), (v), __ATOMIC_SEQ_CST))
#undef atomic_thread_fence
#define atomic_thread_fence(order) (seen_fence(order), __atomic_thread_fence(__ATOMIC_SEQ_CST))
#include "../src/playout.c"
#undef memcpy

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

#define CH 32u
#define RING 16u                        // small, so that every start and length is tried
#define N0 480000
#define RECORDS (PLAYOUT_ROWS * RING)

static struct playout P;
static const char *name;
static bool case_failed, any_failed;

// --- the log of a write's stores ---

enum kind { COPY, OUTPUTS, CELL, RELEASE, FENCE };
struct store {
	enum kind kind;
	long where;                     // the cell, the record or the word's place, from its array's start
	long long what;                 // the bytes, the outputs, the sample or the value; with an order
	int order;
};
#define MOST 4096u
static struct store log_new[MOST], log_old[MOST], *logging;
static unsigned logged;
static struct {
	int32_t ring[RING * CH];
	uint64_t mask[RECORDS];
} last;                                 // the arrays at the last look

static void note(enum kind kind, long where, long long what, int order)
{
	if (logged == MOST) {
		abort();
	}
	logging[logged++] = (struct store){kind, where, what, order};
}

// The plain stores since the last look
static void look(void)
{
	for (unsigned i = 0; i < RING * CH; ++i) {
		if (P.ring[i] != last.ring[i]) {
			note(CELL, (long)i, P.ring[i], 0);
			last.ring[i] = P.ring[i];
		}
	}
	for (unsigned i = 0; i < RECORDS; ++i) {
		if (P.commits[i].mask != last.mask[i]) {
			note(OUTPUTS, (long)i, (long long)P.commits[i].mask, 0);
			last.mask[i] = P.commits[i].mask;
		}
	}
}

static void *seen_memcpy(void *d, const void *s, size_t n)
{
	if (logging != NULL) {
		look();
		note(COPY, (long)((int32_t *)d - P.ring), (long long)n, 0);
	}
	return __builtin_memcpy(d, s, n);
}

static void seen_store(volatile void *at, long long v, memory_order order)
{
	const char *a = (const char *)at;
	if (logging == NULL || a == (const char *)&P.busy) {
		return;
	}
	look();
	const char *records = (const char *)P.commits, *tags = (const char *)P.diag_tags;
	long where = a >= records && a < records + sizeof(struct playout_commit) * RECORDS ? a - records
		     : tags != NULL && a >= tags && a < tags + 8 * RING * MILAN_MEDIA_MAX_AAF ? 1000000 + (a - tags)
											     : 2000000 + (a - (char *)&P);
	note(RELEASE, where, v, (int)order);
}

static void seen_fence(memory_order order)
{
	if (logging != NULL) {
		look();
		note(FENCE, 0, 0, (int)order);
	}
}

// --- the loop before the stretches ---

static void one_by_one(unsigned row, unsigned path, int64_t f, const struct playout_route *routes, unsigned n_routes,
		       unsigned n, uint64_t mask, struct run e, const int32_t *samples)
{
	bool adjacent = n == 8 && n_routes == 8;
	for (unsigned r = 0; adjacent && r < 8; ++r) {
		adjacent = routes[r].channel == r && routes[r].out == routes[0].out + r;
	}
	for (int64_t g = e.lo; g < e.hi; ++g) {
		const size_t s = (size_t)((uint64_t)g % RING);
		int32_t *cell = &P.ring[s * CH];
		const int32_t *in = &samples[(size_t)(g - f) * n];
		if (adjacent) {
			seen_memcpy(cell + routes[0].out, in, 8 * sizeof *in);
		} else {
			for (unsigned r = 0; r < n_routes; ++r) {
				if (routes[r].channel < n && routes[r].out < CH) {
					cell[routes[r].out] = in[routes[r].channel];
				}
			}
		}
		P.commits[row * RING + s].mask = mask;
	}
	if (e.lo < e.hi) {
		seen_fence(memory_order_release);
	}
	for (int64_t g = e.lo; g < e.hi; ++g) {
		atomic_store_explicit(&P.commits[row * RING + (size_t)((uint64_t)g % RING)].tag, g, memory_order_relaxed);
	}
	for (int64_t g = e.lo; g < e.hi; ++g) {
		const size_t s = (size_t)((uint64_t)g % RING);
		if (P.diag_tags != NULL && path < MILAN_MEDIA_MAX_AAF && n_routes > 0) {
			atomic_store_explicit(&P.diag_tags[path * RING + s], g, memory_order_release);
			if (atomic_load(&P.diag_first[path]) == INT64_MAX) {
				atomic_store_explicit(&P.diag_first[path], g, memory_order_release);
			}
		}
	}
}

// --- one write by each, from the same ring ---

// `bytes` that end where a page faults, or (front) that start where one ends
static void *guarded(size_t bytes, bool front)
{
	const size_t page = (size_t)sysconf(_SC_PAGESIZE), room = (bytes + page - 1) / page * page;
	char *m = mmap(NULL, room + 2 * page, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (m == MAP_FAILED || mprotect(m, page, PROT_NONE) != 0 || mprotect(m + page + room, page, PROT_NONE) != 0) {
		perror("guarded");
		exit(2);
	}
	return front ? m + page : m + page + room - bytes;
}

static void on_fault(int sig)
{
	(void)sig;
	static const char tail[] = ": stored outside the ring or the records\n";
	(void)!write(STDOUT_FILENO, "[FAIL] ", 7);
	(void)!write(STDOUT_FILENO, name, strlen(name));
	(void)!write(STDOUT_FILENO, tail, sizeof tail - 1);
	_exit(1);
}

// the arrays against a guard page after them, or (front, S4) before them
static bool front;

static void fresh(int64_t next, bool diagnostics)
{
	static struct {
		int32_t *ring;
		struct playout_commit *commits;
		atomic_llong *tags;
	} at[2];
	if (at[front].ring == NULL) {
		P.cfg = (struct playout_cfg){.channels = CH, .guard_frames = PLAYOUT_GUARD};
		P.ring_frames = RING;
		at[front].ring = guarded(sizeof(int32_t) * RING * CH, front);
		at[front].commits = guarded(sizeof(struct playout_commit) * RECORDS, front);
		at[front].tags = guarded(sizeof(atomic_llong) * RING * MILAN_MEDIA_MAX_AAF, front);
	}
	P.ring = at[front].ring;
	P.commits = at[front].commits;
	P.diag_tags = diagnostics ? at[front].tags : NULL;
	for (unsigned i = 0; i < RING * CH; ++i) {
		last.ring[i] = P.ring[i] = -1 - (int32_t)i;
	}
	for (unsigned i = 0; i < RECORDS; ++i) {
		last.mask[i] = P.commits[i].mask = ~0ull;
		atomic_store(&P.commits[i].tag, INT64_MIN);
	}
	for (unsigned i = 0; i < MILAN_MEDIA_MAX_AAF; ++i) {
		atomic_store(&P.diag_first[i], INT64_MAX);
	}
	P.wl_gen = 0;                   // the horizons start again
	atomic_store(&P.gate, 1);
	// done one past next: a whole ring of frames may be stored
	atomic_store(&P.next, next);
	atomic_store(&P.done, next + 1);
}

static bool same_log(unsigned n_new, unsigned n_old)
{
	bool same = n_new == n_old;
	for (unsigned i = 0; same && i < n_new; ++i) {
		const struct store *a = &log_new[i], *b = &log_old[i];
		same = a->kind == b->kind && a->where == b->where && a->what == b->what && a->order == b->order;
	}
	return same;
}

// One write of `frames` from f, of which the first `late` the take has claimed already (next = f + late - 1)
static void compare(unsigned path, int64_t f, unsigned frames, unsigned late, const struct playout_route *routes,
		    unsigned n_routes, unsigned n, bool diagnostics)
{
	static int32_t samples[RING * 8];
	for (unsigned i = 0; i < RING * 8; ++i) {
		samples[i] = 1 + (int32_t)i;
	}
	uint64_t mask = 0;
	for (unsigned r = 0; r < n_routes; ++r) {
		mask |= routes[r].channel < n && routes[r].out < CH ? 1ull << routes[r].out : 0;
	}
	fresh(f + (int64_t)late - 1, diagnostics);
	logged = 0;
	logging = log_new;
	long w = playout_write_path(&P, path, f, routes, n_routes, n, samples, frames);
	look();
	const unsigned n_new = logged;

	logging = NULL;
	fresh(f + (int64_t)late - 1, diagnostics);
	logged = 0;
	logging = log_old;
	one_by_one(path, path, f, routes, n_routes, n, mask, (struct run){f + (int64_t)late, f + (int64_t)frames}, samples);
	seen_fence(memory_order_seq_cst);       // the write's own, before its load of `after`
	look();
	logging = NULL;
	if ((w != (long)(frames - late) || !same_log(n_new, logged)) && !case_failed) {
		fprintf(stderr, "FAIL %s: %u frames from slot %u, %u late, first output %u: credited %ld, %u stores against %u\n",
			name, frames, (unsigned)((uint64_t)f % RING), late, routes[0].out, w, n_new, logged);
		case_failed = true;
	}
}

// every start slot and length; with `late` first frames claimed, the lengths past them
static void every_place(const struct playout_route *routes, unsigned n_routes, unsigned n, bool diagnostics,
			unsigned late)
{
	for (unsigned start = 0; start < RING; ++start) {
		for (unsigned frames = late == 0 ? 0 : late + 1; frames <= RING; ++frames) {
			compare(start % MILAN_MEDIA_MAX_AAF, N0 + (int64_t)start, frames, late, routes, n_routes, n,
				diagnostics);
		}
	}
}

static void begin(const char *n)
{
	name = n;
	case_failed = false;
}

static void verdict(void)
{
	printf("[%s] %s\n", case_failed ? "FAIL" : "PASS", name);
	fflush(stdout);
	any_failed |= case_failed;
}

static void adjacent_maps(bool diagnostics, unsigned late)
{
	static const uint8_t firsts[] = {0, 3, 8, 24};
	for (unsigned k = 0; k < sizeof firsts; ++k) {
		struct playout_route routes[8];
		for (unsigned r = 0; r < 8; ++r) {
			routes[r] = (struct playout_route){(uint8_t)r, (uint8_t)(firsts[k] + r)};
		}
		every_place(routes, 8, 8, diagnostics, late);
	}
}

static void other_maps(void)
{
	static const struct playout_route scattered[3] = {{0, 5}, {1, 30}, {2, 9}}, repeated[3] = {{0, 4}, {1, 4}, {0, 6}},
					  missing[2] = {{0, 1}, {7, 2}}, one[1] = {{0, 31}},
					  reversed[8] = {{7, 0}, {6, 1}, {5, 2}, {4, 3}, {3, 4}, {2, 5}, {1, 6}, {0, 7}};
	for (unsigned d = 0; d < 2; ++d) {
		every_place(scattered, 3, 8, d, 0);
		every_place(repeated, 3, 2, d, 0);
		every_place(missing, 2, 2, d, 0);
		every_place(one, 1, 1, d, 0);
		every_place(reversed, 8, 8, d, 0);
	}
}

int main(void)
{
	signal(SIGSEGV, on_fault);
	signal(SIGBUS, on_fault);
	begin("S1 8 adjacent outputs: every start slot and length, the stores of one slot at a time in their order");
	adjacent_maps(false, 0);
	verdict();
	begin("S2 8 adjacent outputs with diagnostics on: the same, with the diagnostics' tags");
	adjacent_maps(true, 0);
	verdict();
	begin("S3 other maps, diagnostics off and on: the same");
	other_maps();
	verdict();
	begin("S4 8 adjacent outputs whose first 1, 2 or 5 frames are late, diagnostics off and on, the arrays after a guard page");
	front = true;
	for (unsigned d = 0; d < 2; ++d) {
		static const unsigned lates[] = {1, 2, 5};
		for (unsigned k = 0; k < sizeof lates / sizeof lates[0]; ++k) {
			adjacent_maps(d, lates[k]);
		}
	}
	front = false;
	verdict();
	printf("test_playout_stretch: %s\n", any_failed ? "FAIL" : "PASS");
	return any_failed ? 1 : 0;
}
