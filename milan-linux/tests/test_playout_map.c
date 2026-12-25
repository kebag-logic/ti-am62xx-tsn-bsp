// SPDX-License-Identifier: Apache-2.0
// An input's map prepared once a change (#179): a write by it stores, commits
// and returns what the routed write of the same routes does, for every map, n
// and playout; a write of another n, or into a playout of other channels,
// works the map out again; a zeroed map is the map of no routes.
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../src/playout.c"

bool media_diagnostics;
static unsigned diag_notes;             // the calls of media_diag_note
void media_diag_note(unsigned path, enum media_diag_kind k, uint64_t c)
{
	(void)path;
	(void)k;
	(void)c;
	diag_notes++;
}
void media_trace_note(unsigned path, const struct media_trace_record *r)
{
	(void)path;
	(void)r;
}

#define RING 1024u
#define N0 480000

static unsigned fails;

static void check(const char *what, bool ok, const char *detail)
{
	if (ok) {
		printf(detail[0] ? "[PASS] %s: %s\n" : "[PASS] %s\n", what, detail);
	} else {
		printf("[FAIL] %s: %s\n", what, detail);
		fails++;
	}
}

static void pl_init(struct playout *p, unsigned ch)
{
	memset(p, 0, sizeof *p);
	p->cfg = (struct playout_cfg){.channels = ch, .guard_frames = 1};
	p->ring_frames = RING;
	if (playout_alloc(p) != 0)
		abort();
	atomic_store(&p->next, N0);
	atomic_store(&p->done, N0);
	atomic_store(&p->gate, 1);
	atomic_store(&p->running, true);
}

static bool same(const struct playout *a, const struct playout *b)
{
	if (a->cfg.channels != b->cfg.channels)
		return false;
	if (memcmp(a->ring, b->ring, sizeof(int32_t) * RING * a->cfg.channels) != 0)
		return false;
	for (size_t i = 0; i < (size_t)RING * PLAYOUT_ROWS; ++i) {
		if (atomic_load(&a->commits[i].tag) != atomic_load(&b->commits[i].tag))
			return false;
		if (a->commits[i].mask != b->commits[i].mask)
			return false;
	}
	return true;
}

// The outputs and the adjacency as the release's routed write worked them out
// at every write, written out here apart from playout.c's
static uint64_t ref_mask(const struct playout_route *routes, unsigned n_routes, unsigned n, unsigned ch, bool *adjacent)
{
	bool adj = n == 8 && n_routes == 8 && ch >= 8 && routes[0].out <= ch - 8;
	for (unsigned r = 0; adj && r < 8; ++r)
		adj = routes[r].channel == r && routes[r].out == routes[0].out + r;
	*adjacent = adj;
	uint64_t mask = 0;
	for (unsigned r = 0; r < n_routes; ++r) {
		if (routes[r].channel < n && routes[r].out < ch)
			mask |= 1ull << routes[r].out;
	}
	return mask;
}

static uint64_t rnd(void)
{
	static uint64_t state = 0x179f1u;
	state ^= state << 13;
	state ^= state >> 7;
	state ^= state << 17;
	return state;
}

static int32_t samples[64 * 8];

static void test_random_maps(void)
{
	static const unsigned channel_choices[] = {2, 8, 12, 32, 64};
	static struct playout a, b;
	unsigned adjacent_count = 0;
	unsigned written_count = 0;
	bool all_valid = true;
	bool have_failure = false;
	char first_detail[512] = {0};
	char detail[600] = {0};

	for (unsigned iteration = 0; iteration < 20000; ++iteration) {
		unsigned ch = channel_choices[rnd() % 5];
		unsigned n = 1 + (unsigned)(rnd() % 8);
		unsigned frames = 1 + (unsigned)(rnd() % 48);
		int64_t f = (int64_t)N0 + 4 + (int64_t)(rnd() % 64);
		struct playout_map m = {0};
		m.n_routes = rnd() % 4 == 0 ? 8 : (unsigned)(rnd() % 66);
		bool adjacent_shape = rnd() % 4 == 0;
		unsigned base = 0;
		if (adjacent_shape) {
			n = 8;
			m.n_routes = 8;
			base = (unsigned)(rnd() % (ch + 2));
		}
		unsigned count = m.n_routes < PLAYOUT_MAX_CHANNELS ? m.n_routes : PLAYOUT_MAX_CHANNELS;
		for (unsigned r = 0; r < count; ++r) {
			if (adjacent_shape) {
				m.routes[r] = (struct playout_route){(uint8_t)r, (uint8_t)(base + r)};
			} else {
				m.routes[r].channel = (uint8_t)(rnd() % 10);
				m.routes[r].out = (uint8_t)(rnd() % (ch + 3));
			}
		}
		struct playout_route saved[PLAYOUT_MAX_CHANNELS];
		memcpy(saved, m.routes, sizeof saved);
		unsigned requested = m.n_routes;
		playout_map_prepare(&m, n, ch);
		bool ref_adjacent;
		uint64_t expected = ref_mask(saved, count, n, ch, &ref_adjacent);
		bool routes_same = memcmp(m.routes, saved, sizeof saved) == 0;
		bool iteration_valid = m.n == n && m.ch == ch && m.n_routes == count && routes_same &&
				       m.mask == expected && m.adjacent == ref_adjacent;

		pl_init(&a, ch);
		pl_init(&b, ch);
		long wa = playout_write_record(&a, 0, f, saved, count, n, samples, frames, NULL);
		long wb = playout_write_map(&b, 0, f, &m, n, samples, frames, NULL);
		bool writes_same = same(&a, &b);
		playout_free(&a);
		playout_free(&b);
		iteration_valid = iteration_valid && wa == wb && writes_same;
		if (ref_adjacent)
			adjacent_count++;
		if (wa > 0 && wb > 0)
			written_count++;
		if (!iteration_valid) {
			all_valid = false;
			if (!have_failure) {
				snprintf(first_detail, sizeof first_detail,
					 "iteration=%u ch=%u n=%u requested=%u routes=%u frames=%u f=%lld "
					 "wa=%ld wb=%ld mask=%llx expected=%llx adjacent=%d/%d same=%d",
					 iteration, ch, n, requested, count, frames, (long long)f, wa, wb,
					 (unsigned long long)m.mask, (unsigned long long)expected, (int)m.adjacent,
					 (int)ref_adjacent, (int)writes_same);
				have_failure = true;
			}
		}
	}
	all_valid = all_valid && adjacent_count > 1000 && written_count > 1000;
	if (all_valid) {
		snprintf(detail, sizeof detail, "adjacent=%u wrote=%u", adjacent_count, written_count);
	} else {
		snprintf(detail, sizeof detail, "%s; adjacent=%u wrote=%u",
			 have_failure ? first_detail : "no iteration failure", adjacent_count, written_count);
	}
	check("M1 20000 random maps, duplicate, reordered, out of range: prepared as the write works them out, each "
	      "write by one the routed write of its routes", all_valid, detail);
}

static void test_another_n(void)
{
	struct playout_map m = {0};
	m.n_routes = 8;
	for (unsigned r = 0; r < 8; ++r)
		m.routes[r] = (struct playout_route){(uint8_t)r, (uint8_t)(8 + r)};
	playout_map_prepare(&m, 8, 32);
	static struct playout a, b;
	bool all_valid = m.adjacent;
	bool have_failure = !m.adjacent;
	char detail[384] = {0};
	if (!m.adjacent)
		snprintf(detail, sizeof detail, "map is not adjacent");

	for (unsigned n = 1; n < 8; ++n) {
		const int64_t f = (int64_t)N0 + 16;
		const unsigned frames = 8;
		pl_init(&a, 32);
		pl_init(&b, 32);
		long wa = playout_write_record(&a, 1, f, m.routes, 8, n, samples, frames, NULL);
		long wb = playout_write_map(&b, 1, f, &m, n, samples, frames, NULL);
		bool writes_same = same(&a, &b);
		playout_free(&a);
		playout_free(&b);
		if (wa != wb || !writes_same) {
			all_valid = false;
			if (!have_failure) {
				snprintf(detail, sizeof detail, "n=%u wa=%ld wb=%ld same=%d",
					 n, wa, wb, (int)writes_same);
				have_failure = true;
			}
		}
	}
	check("M2 a map of 8 adjacent outputs prepared for 8 channels, written with 1 to 7: the routed write", all_valid, detail);
}

static void test_other_channels(void)
{
	struct playout_map m = {0};
	m.n_routes = 8;
	for (unsigned r = 0; r < 8; ++r)
		m.routes[r] = (struct playout_route){(uint8_t)r, (uint8_t)(8 + r)};
	playout_map_prepare(&m, 8, 32);
	static const unsigned channel_choices[] = {8, 12, 16};
	static struct playout a, b;
	bool all_valid = true;
	bool have_failure = false;
	char detail[384] = {0};

	for (unsigned i = 0; i < 3; ++i) {
		unsigned ch = channel_choices[i];
		const int64_t f = (int64_t)N0 + 16;
		const unsigned frames = 8;
		pl_init(&a, ch);
		pl_init(&b, ch);
		long wa = playout_write_record(&a, 1, f, m.routes, 8, 8, samples, frames, NULL);
		long wb = playout_write_map(&b, 1, f, &m, 8, samples, frames, NULL);
		bool writes_same = same(&a, &b);
		playout_free(&a);
		playout_free(&b);
		if (wa != wb || !writes_same) {
			all_valid = false;
			if (!have_failure) {
				snprintf(detail, sizeof detail, "ch=%u wa=%ld wb=%ld same=%d", ch, wa, wb,
					 (int)writes_same);
				have_failure = true;
			}
		}
	}
	check("M3 a map prepared for 32 channels, written into playouts of 8, 12 and 16: the routed write", all_valid, detail);
}

static void test_zeroed_map(void)
{
	static const unsigned channel_choices[] = {8, 32};
	static const unsigned n_choices[] = {1, 8};
	static struct playout a, b, c;
	bool all_valid = true;
	bool have_failure = false;
	char detail[512] = {0};

	for (unsigned i = 0; i < 2; ++i) {
		for (unsigned j = 0; j < 2; ++j) {
			unsigned ch = channel_choices[i];
			unsigned n = n_choices[j];
			const int64_t f = (int64_t)N0 + 16;
			const unsigned frames = 8;
			struct playout_map z = {0};
			struct playout_map empty = {0};
			playout_map_prepare(&empty, n, ch);
			pl_init(&a, ch);
			pl_init(&b, ch);
			pl_init(&c, ch);
			long wa = playout_write_record(&a, 2, f, NULL, 0, n, samples, frames, NULL);
			long wb = playout_write_map(&b, 2, f, &z, n, samples, frames, NULL);
			long wc = playout_write_map(&c, 2, f, &empty, n, samples, frames, NULL);
			bool ab_same = same(&a, &b);
			bool ac_same = same(&a, &c);
			bool ring_zero = true;
			for (size_t k = 0; k < (size_t)RING * ch; ++k) {
				if (b.ring[k] != 0) {
					ring_zero = false;
					break;
				}
			}
			playout_free(&a);
			playout_free(&b);
			playout_free(&c);
			if (wa != wb || wa != wc || !ab_same || !ac_same || !ring_zero) {
				all_valid = false;
				if (!have_failure) {
					snprintf(detail, sizeof detail,
						 "ch=%u n=%u wa=%ld wb=%ld wc=%ld ab=%d ac=%d zero=%d",
						 ch, n, wa, wb, wc, (int)ab_same, (int)ac_same, (int)ring_zero);
					have_failure = true;
				}
			}
		}
	}
	check("M4 a zeroed map: the map of no routes, nothing stored", all_valid, detail);
}

// Diagnostics are on, and no input's hold anything of a write to p
static bool no_diagnostics(const struct playout *p)
{
	bool none = p->diag_tags != NULL && diag_notes == 0;
	for (size_t i = 0; none && i < (size_t)RING * MILAN_MEDIA_MAX_AAF; ++i)
		none = atomic_load(&p->diag_tags[i]) == INT64_MIN;
	return none;
}

// The jack's rows are its inputs', but the diagnostics are the USB playout's:
// a jack write, late in part here, must leave none
static void test_rows(void)
{
	const struct playout_route routes[] = {
		{3, 0}, {0, 0}, {1, 5}, {1, 6}, {7, 2}, {0, 9}
	};
	struct playout_map m = {0};
	m.n_routes = 6;
	memcpy(m.routes, routes, sizeof routes);
	playout_map_prepare(&m, 4, 12);
	static const unsigned rows[] = {0, 1, MILAN_MEDIA_MAX_AAF - 1, MILAN_MEDIA_MAX_AAF, 200};
	static struct playout a, b;
	bool all_valid = true;
	bool have_failure = false;
	char detail[384] = {0};

	media_diagnostics = true;
	for (unsigned i = 0; i < sizeof rows / sizeof rows[0]; ++i) {
		unsigned row = rows[i];
		diag_notes = 0;
		const int64_t f = (int64_t)N0 - 3;
		const unsigned frames = 8;
		pl_init(&a, 12);
		pl_init(&b, 12);
		long wa = playout_write_row(&a, row, f, m.routes, 6, 4, samples, frames);
		bool raw_none = no_diagnostics(&a);
		diag_notes = 0;
		long wb = playout_write_map_row(&b, row, f, &m, 4, samples, frames);
		bool map_none = no_diagnostics(&b);
		bool writes_same = same(&a, &b);
		playout_free(&a);
		playout_free(&b);
		if (wa != wb || wa <= 0 || wa >= (long)frames || !writes_same || !raw_none || !map_none) {
			all_valid = false;
			if (!have_failure) {
				snprintf(detail, sizeof detail,
					 "row=%u wa=%ld wb=%ld same=%d, no diagnostics: routed %d, by map %d", row, wa, wb,
					 (int)writes_same, (int)raw_none, (int)map_none);
				have_failure = true;
			}
		}
	}
	media_diagnostics = false;
	check("M5 the jack's write by row, rows 0, 1, the last, untagged and past them: the routed write by row, and no "
	      "diagnostics",
	      all_valid, detail);
}

static void test_duplicate_order(void)
{
	const struct playout_route routes[] = {{0, 3}, {1, 3}};
	struct playout_map m = {0};
	m.n_routes = 2;
	memcpy(m.routes, routes, sizeof routes);
	playout_map_prepare(&m, 2, 8);
	static struct playout a, b;
	const int64_t f = (int64_t)N0 + 8;
	pl_init(&a, 8);
	pl_init(&b, 8);
	long wa = playout_write_record(&a, 0, f, routes, 2, 2, samples, 1, NULL);
	long wb = playout_write_map(&b, 0, f, &m, 2, samples, 1, NULL);
	size_t ring_slot = (size_t)((uint64_t)f & (RING - 1u));
	int32_t got = b.ring[ring_slot * 8 + 3];
	int32_t raw = a.ring[ring_slot * 8 + 3];
	bool writes_same = same(&a, &b);
	bool all_valid = wa == wb && got == samples[1] && got == raw && writes_same;
	playout_free(&a);
	playout_free(&b);
	char detail[384] = {0};
	if (!all_valid) {
		snprintf(detail, sizeof detail, "wa=%ld wb=%ld got=%d raw=%d expected=%d same=%d",
			 wa, wb, got, raw, samples[1], (int)writes_same);
	}
	check("M6 two routes into one output: the later one's sample, as the routed write", all_valid, detail);
}

int main(void)
{
	for (unsigned i = 0; i < 64; ++i) {
		for (unsigned j = 0; j < 8; ++j)
			samples[i * 8 + j] = (int32_t)(0x01000000 + i * 256 + j + 1);
	}
	test_random_maps();
	test_another_n();
	test_other_channels();
	test_zeroed_map();
	test_rows();
	test_duplicate_order();
	if (fails != 0)
		printf("test_playout_map: FAIL (%u failures)\n", fails);
	else
		printf("test_playout_map: PASS\n");
	return fails != 0;
}
