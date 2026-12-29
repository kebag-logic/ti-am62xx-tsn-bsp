// SPDX-License-Identifier: Apache-2.0
// The horizons' short path (playout.c, repeats): a write that repeats its
// row's last outputs reads and moves the row's horizon alone. What each write
// stores, and each output's horizon, must be what the plain rule gives, which
// keeps every horizon written out (struct plain, the rule before it).
//   - Fixed cases (H1 to H8), each for one way the short path could be wrong.
//   - Random writes (R) on 5 rows and 6 outputs of 64 by every write call, with
//     claims during a write, map changes, writes that store nothing and
//     placements, compared after each one.
// The horizons are read, not brought up to date, between two writes: a check
// that did would hide an output left behind.
#define _GNU_SOURCE
#include <inttypes.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// A claim by the playout's thread between a write's stores and its last look
// at next: run at the write's fence
static void at_fence(void);
#undef atomic_thread_fence
#define atomic_thread_fence(order) (at_fence(), __atomic_thread_fence(order))
#include "../src/playout.c"
#undef atomic_thread_fence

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

#define CH PLAYOUT_MAX_CHANNELS        // every bit of an output mask is an output
#define RING 64u
#define MAX_WRITE 12u
#define N0 480000                       // the writer's position at each case's start
#define X 0x1u                          // the fixed cases' outputs: the first and the last
#define Y (1ull << (CH - 1u))
#define UNTAGGED PLAYOUT_ROW_UNTAGGED

static struct playout P;
static int64_t claim;                   // next at the coming write's fence, 0 for no claim
static unsigned fails, cases, failed_cases, fails_at;
static const char *name;

static void at_fence(void)
{
	if (claim > atomic_load(&P.next)) {
		atomic_store(&P.next, claim);
	}
	claim = 0;
}

#define expect(c, ...)                                                                                                 \
	do {                                                                                                           \
		if (!(c)) {                                                                                            \
			fails++;                                                                                       \
			fprintf(stderr, "FAIL %s:%d %s: ", __FILE__, __LINE__, name);                                  \
			fprintf(stderr, __VA_ARGS__);                                                                  \
			fputc('\n', stderr);                                                                           \
		}                                                                                                      \
	} while (0)

// --- the plain rule: every horizon written out at each write ---

static struct plain {
	uint64_t gen;
	int64_t row[PLAYOUT_ROWS], out[CH];
	struct playout_commit commits[PLAYOUT_ROWS * RING]; // the records its writes leave
} M;

static void plain_restart(uint64_t gen)
{
	M.gen = gen;
	for (unsigned r = 0; r < PLAYOUT_ROWS; ++r) {
		M.row[r] = INT64_MIN;
	}
	for (unsigned c = 0; c < CH; ++c) {
		M.out[c] = INT64_MIN;
	}
}

// The run a write stores, from the positions it loads; the horizons and the
// records after it
static struct run plain_write(uint64_t gen, unsigned row, uint64_t mask, int64_t f, unsigned frames, int64_t next,
			      int64_t done)
{
	if (gen != M.gen) {
		plain_restart(gen);
	}
	int64_t h = M.row[row];
	for (unsigned c = 0; c < CH; ++c) {
		h = (mask >> c & 1u) && M.out[c] > h ? M.out[c] : h;
	}
	struct run e = {f, f};
	for (int64_t g = f; g < f + (int64_t)frames; ++g) {
		if (g <= h || g < next + PLAYOUT_GUARD) {
			e.lo = e.hi = g + 1;
		} else if (g < done + (int64_t)RING) {
			e.hi = g + 1;
			atomic_store(&M.commits[row * RING + (uint64_t)g % RING].tag, g);
			M.commits[row * RING + (uint64_t)g % RING].mask = mask;
		}
	}
	if (e.lo < e.hi) {
		M.row[row] = e.hi - 1;
		for (unsigned c = 0; c < CH; ++c) {
			M.out[c] = mask >> c & 1u ? e.hi - 1 : M.out[c];
		}
	}
	return e;
}

// --- the playout under test, against it ---

// Output c's horizon in P, as its two rules give it, with nothing changed
static int64_t horizon_of(unsigned c)
{
	for (unsigned r = 0; r < PLAYOUT_ROWS; ++r) {
		if ((P.wl_own[r] & P.wl_last[r]) >> c & 1u) {
			return P.wl_row[r];
		}
	}
	return P.wl_out[c];
}

static bool same_horizons(void)
{
	bool same = P.wl_gen == M.gen;
	for (unsigned r = 0; r < PLAYOUT_ROWS; ++r) {
		same = same && P.wl_row[r] == M.row[r];
	}
	for (unsigned c = 0; c < CH; ++c) {
		same = same && horizon_of(c) == M.out[c];
	}
	return same;
}

static bool same_records(void)
{
	for (unsigned i = 0; i < PLAYOUT_ROWS * RING; ++i) {
		int64_t tag = atomic_load(&M.commits[i].tag);
		if (atomic_load(&P.commits[i].tag) != tag || (tag != INT64_MIN && P.commits[i].mask != M.commits[i].mask)) {
			return false;
		}
	}
	return true;
}

// The write calls: a row's own (record with a path, or without), and the span
enum call { PATH, ROW, SPAN };

static long call_write(enum call call, unsigned row, uint64_t mask, int64_t f, unsigned frames)
{
	static const int32_t samples[MAX_WRITE * CH];
	if (call == SPAN) {
		unsigned off = mask ? (unsigned)__builtin_ctzll(mask) : 0;
		return playout_write(&P, f, off, (unsigned)__builtin_popcountll(mask), CH, samples, frames);
	}
	struct playout_route routes[CH];
	unsigned n = 0;
	for (unsigned c = 0; c < CH; ++c) {
		if (mask >> c & 1u) {
			routes[n++] = (struct playout_route){(uint8_t)c, (uint8_t)c};
		}
	}
	return call == PATH ? playout_write_path(&P, row, f, routes, n, CH, samples, frames)
			    : playout_write_row(&P, row, f, routes, n, CH, samples, frames);
}

// One write on both: the same frames stored and credited, the same horizons
static long write_both(enum call call, unsigned row, uint64_t mask, int64_t f, unsigned frames)
{
	struct run e = plain_write(atomic_load(&P.gate), row, mask, f, frames, atomic_load(&P.next), atomic_load(&P.done));
	long w = call_write(call, row, mask, f, frames);
	int64_t after = atomic_load(&P.next);
	int64_t first = after > e.lo ? after : e.lo;
	long want = first < e.hi ? (long)(e.hi - first) : 0;
	expect(w == want, "row %u, outputs 0x%" PRIx64 ", N%+" PRId64 ": credited %ld, not %ld", row, mask, f - N0, w, want);
	expect(same_records(), "row %u, outputs 0x%" PRIx64 ", N%+" PRId64 ": other frames stored than the plain rule's", row,
	       mask, f - N0);
	expect(same_horizons(), "row %u, outputs 0x%" PRIx64 ", N%+" PRId64 ": other horizons than the plain rule's", row, mask,
	       f - N0);
	return w;
}

// The placement's part with the gate closed and quiet (playout_main)
static void place(int64_t w)
{
	atomic_fetch_add(&P.gate, 1);
	clear(&P);
	atomic_store(&P.next, w);
	atomic_store(&P.done, w);
	atomic_fetch_add(&P.gate, 1);
	for (unsigned i = 0; i < PLAYOUT_ROWS * RING; ++i) {
		atomic_store(&M.commits[i].tag, INT64_MIN);
	}
}

static void setup(void)
{
	playout_free(&P);
	memset(&P, 0, sizeof P);
	P.cfg = (struct playout_cfg){.channels = CH, .guard_frames = PLAYOUT_GUARD};
	P.ring_frames = RING;
	if (playout_alloc(&P) != 0) {
		abort();
	}
	M.gen = 0;
	claim = 0;
	atomic_store(&P.gate, UINT64_MAX); // the first placement's generation is 1
	place(N0);
	atomic_store(&P.running, true);
}

static void begin(const char *n)
{
	name = n;
	fails_at = fails;
	cases++;
	setup();
}

static void verdict(void)
{
	failed_cases += fails != fails_at;
	printf("[%s] %s\n", fails == fails_at ? "PASS" : "FAIL", name);
}

// --- the fixed cases: a frame N+k is written as k ---

#define wr(row, mask, k, frames, credit)                                                                               \
	do {                                                                                                           \
		long got = write_both((row) == UNTAGGED ? SPAN : PATH, (row), (mask), N0 + (k), (frames));             \
		expect(got == (credit), "the write at N+%d credited %ld, not %d", (k), got, (credit));                 \
	} while (0)

static void h1_repeat(void)
{
	begin("H1 a repeated write moves its row's horizon alone, and an output's follows it");
	wr(0, X | Y, 1, 6, 6);
	wr(0, X | Y, 7, 6, 6);
	expect(P.wl_out[0] == N0 + 6, "the repeat wrote the output's horizon, N%+" PRId64, P.wl_out[0] - N0);
	wr(1, X, 10, 6, 3);
	verdict();
}

static void h2_taken_over(void)
{
	begin("H2 an output another row has written since is no longer the row's own");
	wr(0, X, 1, 6, 6);
	wr(1, X, 7, 12, 12);
	wr(0, X, 7, 6, 0);
	wr(0, X, 13, 12, 6);
	verdict();
}

static void h3_stored_nothing(void)
{
	begin("H3 a write that stored nothing takes no output");
	wr(0, X, 1, 12, 12);
	wr(1, X, 1, 6, 0);
	wr(1, X, 7, 6, 0);
	verdict();
}

static void h4_stored_nothing_elsewhere(void)
{
	begin("H4 a write that stored nothing on an output its row owns leaves that output's horizon");
	wr(0, Y, 1, 6, 6);
	wr(0, X, 7, 12, 12);
	wr(0, Y, 1, 6, 0);
	wr(1, Y, 7, 6, 6);
	verdict();
}

static void h5_placement(void)
{
	begin("H5 a placement: the next write starts afresh, a repeat too, and owns nothing of before");
	wr(0, X, 1, 12, 12);
	wr(1, Y, 1, 12, 12);
	place(N0);
	wr(0, X, 1, 6, 6);
	expect(P.wl_own[1] == 0 && P.wl_last[1] == 0, "row 1 still owns 0x%" PRIx64 " and last wrote 0x%" PRIx64,
	       P.wl_own[1], P.wl_last[1]);
	wr(1, X | Y, 4, 6, 3);
	verdict();
}

static void h6_other_outputs(void)
{
	begin("H6 a row back on outputs it still owns, not its last: their horizon moves");
	wr(0, X, 1, 6, 6);
	wr(0, Y, 7, 6, 6);
	wr(0, X, 13, 12, 12);
	wr(1, X, 13, 6, 0);
	verdict();
}

static void h7_earlier_outputs(void)
{
	begin("H7 an output the row left keeps its earlier horizon: another row plays on it from there");
	wr(0, X, 1, 6, 6);
	wr(0, Y, 7, 12, 12);
	wr(1, X, 7, 6, 6);
	verdict();
}

static void h8_left_behind(void)
{
	begin("H8 a row leaves an output after repeats: another row is refused the frames of the repeats");
	wr(0, X, 1, 6, 6);
	wr(0, X, 7, 6, 6);
	wr(0, Y, 13, 6, 6);
	wr(1, X, 7, 6, 0);
	verdict();
}

static void h9_claimed(void)
{
	begin("H9 a write claimed whole while it was stored moves its outputs, though none is credited");
	wr(0, X, 1, 6, 6);
	claim = N0 + 20;
	wr(1, X, 7, 6, 0);
	expect(P.wl_own[0] == 0 && P.wl_own[1] == X, "output 0 is not row 1's");
	verdict();
}

// The rows' outputs do not meet: every row keeps to the short path
static void h10_steady(void)
{
	begin("H10 rows on outputs of their own all repeat, the span's included");
	unsigned repeated = 0;
	for (unsigned k = 0; k < 5; ++k) {
		for (unsigned r = 0; r < PLAYOUT_ROWS; ++r) {
			const uint64_t own = 1ull << (r * (CH - 1u) / (PLAYOUT_ROWS - 1u));
			repeated += k > 0 && repeats(&P, r, own);
			wr(r, own, 1 + 6 * (int)k, 6, 6);
		}
	}
	expect(repeated == 4 * PLAYOUT_ROWS, "%u of %u writes repeated", repeated, 4 * PLAYOUT_ROWS);
	verdict();
}

// --- random writes ---

static uint64_t rng = 0x9e3779b97f4a7c15u;
static unsigned rnd(unsigned n)
{
	rng ^= rng << 13;
	rng ^= rng >> 7;
	rng ^= rng << 17;
	return (unsigned)((rng >> 32) % n);
}

// The random writes' outputs: few, so that the rows meet, in both halves of the
// mask and at their ends
static const unsigned OUT[] = {0, 1, 31, 32, 33, 63};
#define OUTS (sizeof OUT / sizeof *OUT)

// The routed calls write any set of them; the span one run, from one of them to
// another, or nothing
static uint64_t random_mask(enum call call)
{
	unsigned from = rnd(OUTS), n = rnd(OUTS - from + 1);
	if (call == SPAN) {
		return n ? ~0ull >> (63u - (OUT[from + n - 1] - OUT[from])) << OUT[from] : 0;
	}
	uint64_t mask = 0;
	for (unsigned set = rnd(1u << OUTS), i = 0; i < OUTS; ++i) {
		mask |= (uint64_t)(set >> i & 1u) << OUT[i];
	}
	return mask;
}

// What the random writes must have met, for the run to mean anything
static struct {
	unsigned repeats, shared, nothing, moved_nothing, claimed, placements;
} seen;

static void count(unsigned row, uint64_t mask, struct plain *was, bool repeated, bool claiming, long w)
{
	bool stored = memcmp(was->row, M.row, sizeof M.row) != 0;
	seen.repeats += repeated && stored;
	seen.nothing += !stored;
	seen.moved_nothing += !stored && mask != P.wl_last[row];
	seen.claimed += claiming && stored && w == 0;
	for (unsigned r = 0; r < PLAYOUT_ROWS; ++r) {
		seen.shared += r != row && stored && (P.wl_last[r] & mask) != 0;
	}
}

static void random_writes(unsigned n)
{
	begin("R random writes store what the plain rule stores, and leave its horizons");
	uint64_t map[PLAYOUT_ROWS];
	int64_t at[PLAYOUT_ROWS];
	for (unsigned r = 0; r < PLAYOUT_ROWS; ++r) {
		map[r] = random_mask(r == UNTAGGED ? SPAN : ROW);
		at[r] = N0 + 1;
	}
	for (unsigned i = 0; i < n && fails == fails_at; ++i) {
		unsigned r = rnd(PLAYOUT_ROWS), frames = rnd(8) ? 6 : rnd(MAX_WRITE + 1);
		enum call call = r == UNTAGGED ? SPAN : rnd(2) ? PATH : ROW;
		int64_t next = atomic_load(&P.next);
		if (rnd(400) == 0) {
			place(next - (int64_t)rnd(100));
			seen.placements++;
		}
		if (rnd(12) == 0) {
			map[r] = random_mask(call);
		}
		// a stream stays between the take and a ring past it, but for a
		// jump, or a while before it is placed again
		bool off = at[r] <= next || at[r] + 6 > next + (int64_t)RING;
		if (rnd(off ? 2 : 40) == 0) {
			at[r] = next - 8 + (int64_t)rnd(off ? 24 : RING + 16);
		}
		bool claiming = rnd(16) == 0;
		claim = claiming ? next + (int64_t)rnd(RING) : 0;
		bool repeated = P.wl_gen == atomic_load(&P.gate) && repeats(&P, r, map[r]);
		struct plain was = M;
		long w = write_both(call, r, map[r], at[r], frames);
		count(r, map[r], &was, repeated, claiming, w);
		at[r] += frames;
		if (rnd(2) == 0) {
			// the take: next claimed, done behind it or level
			next = atomic_load(&P.next) + (int64_t)rnd(7);
			atomic_store(&P.next, next);
			atomic_store(&P.done, next - (int64_t)rnd(2));
		}
	}
	printf("    %u writes: %u stored by a repeat, %u over another row's last outputs, %u stored nothing (%u with "
	       "other outputs than the row's last), %u claimed whole, %u placements\n",
	       n, seen.repeats, seen.shared, seen.nothing, seen.moved_nothing, seen.claimed, seen.placements);
	expect(seen.repeats > n / 20 && seen.shared > n / 20 && seen.nothing > n / 20 && seen.moved_nothing > n / 100 &&
		       seen.claimed > n / 1000 && seen.placements > n / 1000,
	       "too few of some kind of write");
	verdict();
}

int main(int argc, char **argv)
{
	unsigned n = argc > 1 ? (unsigned)strtoul(argv[1], NULL, 0) : 300000;
	h1_repeat();
	h2_taken_over();
	h3_stored_nothing();
	h4_stored_nothing_elsewhere();
	h5_placement();
	h6_other_outputs();
	h7_earlier_outputs();
	h8_left_behind();
	h9_claimed();
	h10_steady();
	random_writes(n);
	playout_free(&P);
	if (failed_cases) {
		printf("test_playout_horizon: FAIL (%u of %u cases)\n", failed_cases, cases);
	} else {
		printf("test_playout_horizon: PASS (%u cases)\n", cases);
	}
	return fails ? 1 : 0;
}
