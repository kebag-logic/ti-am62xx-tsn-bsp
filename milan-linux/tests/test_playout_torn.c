// SPDX-License-Identifier: Apache-2.0
// A frame is played whole or silent (#151): the real writers and the real
// take() on one thread, the take run at an exact point inside a write, or a
// write at an exact point inside the take, as a preemption would place them.
//   - A write held between two of a frame's stores: a scattered route by a
//     fault on its source between the left and the right sample (A1, B1,
//     B2a); a copy split in two by the test's memcpy (A2 adjacent, A3 span).
//   - A repeat of committed frames: on the same outputs (B1), on others of the
//     same row (B1b), from another row (B2a); a span's, its copy split (A3b).
//   - Map changes: to free outputs, and a route the copy skips (B2b); onto an
//     output another row wrote ahead (B2c).
//   - A write a ring ahead while the take reads the slot (B3); after a skip
//     (K); two inputs on the jack (J); a stray write ahead (W).
//   - A placement: no commit, and no horizon, of the generation before it (P).
// Every frame the sink is given is checked against what its writes committed.
#define _GNU_SOURCE
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

static void *h_memcpy(void *d, const void *s, size_t n);
#define memcpy(d, s, n) h_memcpy((d), (s), (n))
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

#define CH 12
#define RING 1024u
#define N0 480000                       // the writer's position at each case's start

static struct playout P;
static unsigned fails, cases, failed_cases;
static char name[120];

#define expect(c, ...)                                                                                                 \
	do {                                                                                                           \
		if (!(c)) {                                                                                            \
			fails++;                                                                                       \
			fprintf(stderr, "FAIL %s:%d %s: ", __FILE__, __LINE__, name);                                  \
			fprintf(stderr, __VA_ARGS__);                                                                  \
			fputc('\n', stderr);                                                                           \
		}                                                                                                      \
	} while (0)

// --- the sink: each frame it is given, by frame ---

static int32_t heard[RING][CH];
static int64_t heard_f[RING];

static long k_write(struct audio_sink *s, const int32_t *b, unsigned n)
{
	(void)s;
	int64_t f0 = atomic_load(&P.next) - n;
	for (unsigned i = 0; i < n; ++i) {
		heard_f[(uint64_t)(f0 + i) & (RING - 1)] = f0 + i;
		__builtin_memcpy(heard[(uint64_t)(f0 + i) & (RING - 1)], &b[i * CH], sizeof(int32_t) * CH);
	}
	return n;
}
static long k_delay(struct audio_sink *s)
{
	(void)s;
	return 0;
}
static struct audio_sink sink = {.write = k_write, .delay = k_delay, .channels = CH};

static const int32_t *frame_heard(int64_t f)
{
	static const int32_t none[CH] = {0};
	return heard_f[(uint64_t)f & (RING - 1)] == f ? heard[(uint64_t)f & (RING - 1)] : none;
}

// --- the pauses ---

enum pause { NO_PAUSE, SPLIT_STORE, TAKE_READ };
static enum pause pause_at;             // armed: the next copy into the ring, or out of it
static void (*at_pause)(void);
static unsigned paused;                 // pauses run

static bool in_ring(const void *x)
{
	const char *c = x, *r = (const char *)P.ring;
	return P.ring && c >= r && c < r + sizeof(int32_t) * (size_t)P.ring_frames * CH;
}

// A copy into the ring stored in two halves, the pause between them; a copy
// out of it after the pause
static void *h_memcpy(void *d, const void *s, size_t n)
{
	if (pause_at == SPLIT_STORE && in_ring(d) && n > sizeof(int32_t)) {
		pause_at = NO_PAUSE;
		size_t k = n / 2 / sizeof(int32_t) * sizeof(int32_t);
		__builtin_memcpy(d, s, k);
		paused++;
		at_pause();
		__builtin_memcpy((char *)d + k, (const char *)s + k, n - k);
		return d;
	}
	if (pause_at == TAKE_READ && in_ring(s)) {
		pause_at = NO_PAUSE;
		paused++;
		at_pause();
	}
	return __builtin_memcpy(d, s, n);
}

// Samples whose frame 0 has its first sample at the end of one page and the
// rest on the next, which faults once: the pause, then the write goes on
static char *locked_page;
static long page;

static void on_fault(int sig, siginfo_t *si, void *ctx)
{
	(void)sig;
	(void)ctx;
	if ((char *)si->si_addr < locked_page || (char *)si->si_addr >= locked_page + page)
		_exit(2);
	mprotect(locked_page, (size_t)page, PROT_READ | PROT_WRITE);
	paused++;
	at_pause();
}

static int32_t *fault_after_first(const int32_t *s, unsigned n)
{
	mprotect(locked_page, (size_t)page, PROT_READ | PROT_WRITE);
	int32_t *d = (int32_t *)(locked_page - sizeof(int32_t));
	__builtin_memcpy(d, s, sizeof(int32_t) * n);
	mprotect(locked_page, (size_t)page, PROT_NONE);
	return d;
}

// --- the playout ---

static void setup(void)
{
	playout_free(&P);
	memset(&P, 0, sizeof P);
	P.cfg = (struct playout_cfg){.channels = CH, .guard_frames = 1, .snk = &sink};
	P.ring_frames = RING;
	if (playout_alloc(&P) != 0)
		abort();
	atomic_store(&P.next, N0);
	atomic_store(&P.done, N0);
	atomic_store(&P.gate, 1);
	atomic_store(&P.running, true);
	memset(heard_f, 0xff, sizeof heard_f);
	pause_at = NO_PAUSE;
	paused = 0;
}

// The take, from the writer's position up to frame `to`
static void take_to(int64_t to)
{
	struct milan_media_playout rep = {0};
	(void)take(&P, &sink, atomic_load(&P.next), to, &rep);
}

// The ring unchanged by the take run at the pause
static bool take_wrote;
static int64_t pause_to;
static void take_at_pause(void)
{
	static int32_t before[RING * CH];
	__builtin_memcpy(before, P.ring, sizeof before);
	take_to(pause_to);
	take_wrote |= __builtin_memcmp(before, P.ring, sizeof before) != 0;
}

// frames of `n` samples, sample c of frame j: base + 100 c + j
static void pdu(int32_t *s, unsigned n, int32_t base)
{
	for (unsigned j = 0; j < 6; ++j)
		for (unsigned c = 0; c < n; ++c)
			s[j * n + c] = base + 100 * (int32_t)c + (int32_t)j;
}

static const struct playout_route stereo[2] = {{0, 0}, {1, 1}};
static const struct playout_route stereo_23[2] = {{0, 2}, {1, 3}};
static const struct playout_route stereo_45[2] = {{0, 4}, {1, 5}};
static const struct playout_route adjacent[8] = {{0, 0}, {1, 1}, {2, 2}, {3, 3}, {4, 4}, {5, 5}, {6, 6}, {7, 7}};

// Frame f as heard: outputs `outs` from the PDU at `base` (its frame j),
// every other output silent
static bool heard_as(int64_t f, uint64_t outs, int32_t base, unsigned j, const struct playout_route *r, unsigned n)
{
	const int32_t *h = frame_heard(f);
	for (unsigned o = 0; o < CH; ++o) {
		int32_t want = 0;
		for (unsigned i = 0; i < n; ++i)
			if (outs >> o & 1u && r[i].out == o)
				want = base + 100 * (int32_t)r[i].channel + (int32_t)j;
		if (!(outs >> o & 1u) && h[o] != 0)
			return false;
		if (outs >> o & 1u && h[o] != want)
			return false;
	}
	return true;
}

static bool silent(int64_t f, uint64_t outs)
{
	const int32_t *h = frame_heard(f);
	for (unsigned o = 0; o < CH; ++o)
		if (outs >> o & 1u && h[o] != 0)
			return false;
	return true;
}

static void show(int64_t f)
{
	const int32_t *h = frame_heard(f);
	fprintf(stderr, "    frame N%+lld heard:", (long long)(f - N0));
	for (unsigned o = 0; o < CH; ++o)
		fprintf(stderr, " %d", h[o]);
	fputc('\n', stderr);
}

static unsigned fails_at;
static void begin(const char *n)
{
	snprintf(name, sizeof name, "%s", n);
	fails_at = fails;
	cases++;
	setup();
}

static void verdict(void)
{
	failed_cases += fails != fails_at;
	printf("[%s] %s\n", fails == fails_at ? "PASS" : "FAIL", name);
}

// Each frame of a 6-frame PDU at g, heard whole or silent
static void whole_or_silent(int64_t g, int32_t base, const struct playout_route *r, unsigned n, uint64_t outs,
			    unsigned *whole)
{
	*whole = 0;
	for (unsigned j = 0; j < 6; ++j) {
		bool w = heard_as(g + j, outs, base, j, r, n);
		*whole += w;
		if (!w && !silent(g + j, outs)) {
			expect(false, "frame %u heard in part", j);
			show(g + j);
		}
	}
}

// --- A: a write held between two of a frame's stores ---

static void a1(void)
{
	begin("A1 a scattered write held between a frame's left and right stores while the take takes it");
	int32_t s[12];
	pdu(s, 2, 1000);
	const int64_t g = N0 + 1;
	pause_to = g + 1;
	at_pause = take_at_pause;
	long w = playout_write_path(&P, 0, g, stereo, 2, 2, fault_after_first(s, 12), 6);
	take_to(g + 6);
	unsigned whole;
	whole_or_silent(g, 1000, stereo, 2, 0x3, &whole);
	expect(paused == 1, "%u pauses", paused);
	expect(w == 5 && whole == 5 && silent(g, 0x3), "credit %ld, %u frames whole, the held frame %s", w, whole,
	       silent(g, 0x3) ? "silent" : "not silent");
	verdict();
}

static void a2(bool span)
{
	begin(span ? "A3 a span write's copy split while the take takes its frame"
		   : "A2 an adjacent write's copy split while the take takes its frame");
	int32_t s[6 * CH];
	pdu(s, span ? CH : 8, 1000);
	const int64_t g = N0 + 1;
	pause_to = g + 1;
	at_pause = take_at_pause;
	take_wrote = false;
	pause_at = SPLIT_STORE;
	int64_t from;
	long w = span ? playout_write_span(&P, g, 0, CH, CH, s, 6, &from)
		      : playout_write_path(&P, 0, g, adjacent, 8, 8, s, 6);
	take_to(g + 6);
	static struct playout_route all[CH];
	for (unsigned c = 0; c < CH; ++c)
		all[c] = (struct playout_route){(uint8_t)c, (uint8_t)c};
	unsigned whole;
	whole_or_silent(g, 1000, span ? all : adjacent, span ? CH : 8, span ? 0xfff : 0xff, &whole);
	expect(paused == 1, "%u pauses", paused);
	expect(!take_wrote, "the take wrote the ring");
	expect(w == 5 && whole == 5 && silent(g, 0xfff), "credit %ld, %u frames whole", w, whole);
	verdict();
}

static void a3b(void)
{
	begin("A3b a span repeat of committed frames, its copy split while the take takes its frame");
	int32_t s[6 * CH], r[6 * CH];
	pdu(s, CH, 1000);
	pdu(r, CH, 3000);
	const int64_t g = N0 + 1;
	int64_t from;
	expect(playout_write_span(&P, g, 0, CH, CH, s, 6, &from) == 6, "the first span");
	pause_to = g + 1;
	at_pause = take_at_pause;
	pause_at = SPLIT_STORE;
	long w = playout_write_span(&P, g, 0, CH, CH, r, 6, &from);
	pause_at = NO_PAUSE;
	take_to(g + 6);
	struct playout_route all[CH];
	for (unsigned c = 0; c < CH; ++c)
		all[c] = (struct playout_route){(uint8_t)c, (uint8_t)c};
	unsigned whole;
	whole_or_silent(g, 1000, all, CH, 0xfff, &whole);
	expect(w == 0 && whole == 6, "the repeat credited %ld; %u of the first span's frames heard whole", w, whole);
	verdict();
}

// --- B: a repeat of committed frames ---

static void b1(void)
{
	begin("B1 a repeat of committed frames on the same row and outputs, held after its left store");
	int32_t s[12], r[12];
	pdu(s, 2, 1000);
	pdu(r, 2, 3000);
	const int64_t g = N0 + 1;
	expect(playout_write_path(&P, 0, g, stereo, 2, 2, s, 6) == 6, "the first write");
	pause_to = g + 1;
	at_pause = take_at_pause;
	long w = playout_write_path(&P, 0, g, stereo, 2, 2, fault_after_first(r, 12), 6);
	take_to(g + 6);
	unsigned whole;
	whole_or_silent(g, 1000, stereo, 2, 0x3, &whole);
	expect(w == 0 && whole == 6, "the repeat credited %ld; %u of the first write's frames heard whole", w, whole);
	verdict();
}

static void b1b(void)
{
	begin("B1b a repeat of committed frames on the same row, on other outputs");
	int32_t s[12], r[12];
	pdu(s, 2, 1000);
	pdu(r, 2, 3000);
	const int64_t g = N0 + 1;
	expect(playout_write_path(&P, 0, g, stereo, 2, 2, s, 6) == 6, "the first write");
	long w = playout_write_path(&P, 0, g, stereo_23, 2, 2, r, 6);
	take_to(g + 6);
	unsigned whole;
	whole_or_silent(g, 1000, stereo, 2, 0xf, &whole);
	expect(w == 0 && whole == 6, "the repeat credited %ld; %u frames heard as the first write alone", w, whole);
	verdict();
}

static void b2a(void)
{
	begin("B2a another row on committed outputs, held after its left store");
	int32_t s[12], r[12];
	pdu(s, 2, 1000);
	pdu(r, 2, 3000);
	const int64_t g = N0 + 1;
	expect(playout_write_path(&P, 0, g, stereo, 2, 2, s, 6) == 6, "the first write");
	pause_to = g + 1;
	at_pause = take_at_pause;
	long w = playout_write_path(&P, 1, g, stereo, 2, 2, fault_after_first(r, 12), 6);
	take_to(g + 6);
	unsigned whole;
	whole_or_silent(g, 1000, stereo, 2, 0x3, &whole);
	expect(w == 0 && whole == 6, "the second row credited %ld; %u of the first write's frames heard whole", w,
	       whole);
	verdict();
}

// Map changes. Row 0 plays {0, 1}, row 1 {4, 5} and row 2 {6}, written ahead
// 12 frames; row 0 moves to {2, 3}, row 2 stops. One ring later row 0 also
// has a route of a channel its PDUs lack, to output 6
static void b2b(void)
{
	begin("B2b a map moved to free outputs: frames written ahead play under their own outputs, no ghost a ring later");
	int32_t s[12], t[12];
	const struct playout_route six[1] = {{0, 6}};
	const struct playout_route moved[3] = {{0, 2}, {1, 3}, {7, 6}};
	const int64_t g = N0 + 1;
	pdu(s, 2, 1000);
	expect(playout_write_path(&P, 0, g, stereo, 2, 2, s, 6) == 6, "row 0 on {0, 1}");
	for (int k = 0; k < 2; ++k) {
		pdu(t, 2, 5000 + 10 * k);
		expect(playout_write_path(&P, 1, g + 6 * k, stereo_45, 2, 2, t, 6) == 6, "row 1");
		expect(playout_write_path(&P, 2, g + 6 * k, six, 1, 2, t, 6) == 6, "row 2");
	}
	pdu(s, 2, 2000);
	expect(playout_write_path(&P, 0, g + 6, moved, 3, 2, s, 6) == 6, "row 0 moved to {2, 3}");
	take_to(g + 12);
	unsigned ok = 0;
	for (unsigned j = 0; j < 6; ++j) {
		const int32_t *h = frame_heard(g + j);
		ok += h[0] == 1000 + (int)j && h[1] == 1100 + (int)j && h[2] == 0 && h[3] == 0 && h[4] == 5000 + (int)j &&
		      h[5] == 5100 + (int)j && h[6] == 5000 + (int)j;
		h = frame_heard(g + 6 + j);
		ok += h[0] == 0 && h[1] == 0 && h[2] == 2000 + (int)j && h[3] == 2100 + (int)j &&
		      h[4] == 5010 + (int)j && h[5] == 5110 + (int)j && h[6] == 5010 + (int)j;
	}
	expect(ok == 12, "%u of 12 frames as written", ok);
	// one ring later: row 0 on {2, 3} (and its route of channel 7), row 1 on {4, 5}
	const int64_t h = g + RING;
	take_to(h - 2);
	for (int k = 0; k < 2; ++k) {
		pdu(s, 2, 3000 + 10 * k);
		pdu(t, 2, 7000 + 10 * k);
		expect(playout_write_path(&P, 0, h + 6 * k, moved, 3, 2, s, 6) == 6, "row 0, a ring later");
		expect(playout_write_path(&P, 1, h + 6 * k, stereo_45, 2, 2, t, 6) == 6, "row 1, a ring later");
	}
	take_to(h + 12);
	ok = 0;
	for (unsigned k = 0; k < 2; ++k)
		for (unsigned j = 0; j < 6; ++j) {
			const int32_t *x = frame_heard(h + 6 * k + j);
			bool good = x[0] == 0 && x[1] == 0 && x[6] == 0 && x[2] == 3000 + 10 * (int)k + (int)j &&
				    x[3] == 3100 + 10 * (int)k + (int)j && x[4] == 7000 + 10 * (int)k + (int)j &&
				    x[5] == 7100 + 10 * (int)k + (int)j;
			ok += good;
			if (!good)
				show(h + 6 * k + j);
		}
	expect(ok == 12, "a ring later, %u of 12 frames as written, nothing on {0, 1} or 6", ok);
	verdict();
}

static void b2c(void)
{
	begin("B2c a map moved onto outputs another row wrote ahead: trimmed until past them");
	int32_t s[12], t[12];
	const int64_t g = N0 + 1;
	pdu(s, 2, 1000);
	expect(playout_write_path(&P, 0, g, stereo, 2, 2, s, 6) == 6, "row 0 on {0, 1}");
	for (int k = 0; k < 2; ++k) {
		pdu(t, 2, 5000 + 10 * k);
		expect(playout_write_path(&P, 1, g + 6 * k, stereo_45, 2, 2, t, 6) == 6, "row 1 on {4, 5}");
	}
	pdu(s, 2, 2000);
	long w = playout_write_path(&P, 0, g + 6, stereo_45, 2, 2, s, 6);
	pdu(s, 2, 3000);
	long w2 = playout_write_path(&P, 0, g + 12, stereo_45, 2, 2, s, 6);
	take_to(g + 18);
	unsigned whole1, whole0;
	whole_or_silent(g + 6, 5010, stereo_45, 2, 0x30, &whole1);
	whole_or_silent(g + 12, 3000, stereo_45, 2, 0x30, &whole0);
	expect(w == 0 && whole1 == 6 && w2 == 6 && whole0 == 6,
	       "row 0 over row 1's frames credited %ld (row 1 heard %u of 6), past them %ld (heard %u)", w, whole1,
	       w2, whole0);
	verdict();
}

// --- a write a ring ahead while the take reads the slot ---

static int64_t b3_g;
static long b3_w;
static void b3_write(void)
{
	int32_t s[12];
	pdu(s, 2, 7000);
	b3_w = playout_write_path(&P, 1, b3_g + RING, stereo, 2, 2, s, 6);
}

static void b3(void)
{
	begin("B3 a write a ring ahead while the take reads the slot it reuses");
	int32_t s[12];
	pdu(s, 2, 1000);
	b3_g = N0 + 1;
	expect(playout_write_path(&P, 0, b3_g, stereo, 2, 2, s, 6) == 6, "the first write");
	at_pause = b3_write;
	pause_at = TAKE_READ;
	take_to(b3_g + 6);
	unsigned whole;
	whole_or_silent(b3_g, 1000, stereo, 2, 0x3, &whole);
	expect(paused == 1 && b3_w == 0 && whole == 6, "the write a ring ahead credited %ld; %u of 6 frames as written",
	       b3_w, whole);
	verdict();
}

// --- a skip, two inputs on one playout's rows, a stray write ahead ---

static void k(void)
{
	begin("K a write a ring past what a skip dropped");
	int32_t s[12];
	pdu(s, 2, 1000);
	skip(&P, N0 + 10);
	long w = playout_write_path(&P, 0, N0 + RING, stereo, 2, 2, s, 6);
	expect(w == 6, "credited %ld, not 6", w);
	verdict();
}

static void j(void)
{
	begin("J two inputs on the jack's rows, the same frames, other outputs");
	int32_t s[6], t[6];
	const struct playout_route r0[1] = {{0, 0}}, r1[1] = {{0, 1}};
	const int64_t g = N0 + 1;
	pdu(s, 1, 1000);
	pdu(t, 1, 3000);
	long w0 = playout_write_row(&P, 0, g, r0, 1, 1, s, 6);
	long w1 = playout_write_row(&P, 1, g, r1, 1, 1, t, 6);
	take_to(g + 6);
	unsigned ok = 0;
	for (unsigned f = 0; f < 6; ++f)
		ok += frame_heard(g + f)[0] == 1000 + (int)f && frame_heard(g + f)[1] == 3000 + (int)f;
	expect(w0 == 6 && w1 == 6 && ok == 6, "credited %ld and %ld; %u of 6 frames with both", w0, w1, ok);
	verdict();
}

static void w(void)
{
	begin("W a stray write ahead silences its row until the stream passes it, and never past the ring");
	int32_t s[12];
	pdu(s, 2, 1000);
	const int64_t g = N0 + 1;
	long stray = playout_write_path(&P, 0, g + 200, stereo, 2, 2, s, 6);
	long on = playout_write_path(&P, 0, g, stereo, 2, 2, s, 6);
	long past = playout_write_path(&P, 0, g + 206, stereo, 2, 2, s, 6);
	long far = playout_write_path(&P, 0, g + RING + 50, stereo, 2, 2, s, 6);
	long after = playout_write_path(&P, 0, g + 212, stereo, 2, 2, s, 6);
	expect(stray == 6 && on == 0 && past == 6 && far == 0 && after == 6,
	       "the stray %ld, on the clock %ld, past it %ld, past the ring %ld, after that %ld", stray, on, past, far,
	       after);
	verdict();
}

// The placement's part with the gate closed and quiet (playout_main)
static void place_again(int64_t w)
{
	atomic_store(&P.gate, atomic_load(&P.gate) + 1);
	clear(&P);
	atomic_store(&P.next, w);
	atomic_store(&P.done, w);
	atomic_store(&P.gate, atomic_load(&P.gate) + 1);
}

static void pl(void)
{
	begin("P a placement: no commit or horizon of the generation before it counts");
	int32_t s[12], r[12];
	pdu(s, 2, 1000);
	pdu(r, 2, 3000);
	const int64_t g = N0 + 1;
	expect(playout_write_path(&P, 0, g, stereo, 2, 2, s, 6) == 6, "row 0 before the placement");
	place_again(N0);
	pause_to = g + 1;
	at_pause = take_at_pause;
	long w1 = playout_write_path(&P, 1, g, stereo, 2, 2, fault_after_first(r, 12), 6);
	expect(paused == 1 && silent(g, 0x3), "row 1's frame held after its left store heard as (%d, %d), not silent",
	       frame_heard(g)[0], frame_heard(g)[1]);
	pdu(s, 2, 5000);
	long w0 = playout_write_path(&P, 0, g + 6, stereo_23, 2, 2, s, 6);
	take_to(g + 12);
	unsigned whole1, whole0;
	whole_or_silent(g, 3000, stereo, 2, 0x3, &whole1);
	whole_or_silent(g + 6, 5000, stereo_23, 2, 0xc, &whole0);
	expect(w1 == 5 && whole1 == 5 && w0 == 6 && whole0 == 6,
	       "row 1 credited %ld (%u whole), row 0 again %ld (%u whole)", w1, whole1, w0, whole0);
	verdict();
}

int main(void)
{
	page = sysconf(_SC_PAGESIZE);
	char *map = mmap(NULL, (size_t)page * 2, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (map == MAP_FAILED)
		return 2;
	locked_page = map + page;
	struct sigaction sa = {.sa_sigaction = on_fault, .sa_flags = SA_SIGINFO};
	sigaction(SIGSEGV, &sa, NULL);
	a1();
	a2(false);
	a2(true);
	a3b();
	b1();
	b1b();
	b2a();
	b2b();
	b2c();
	b3();
	k();
	j();
	w();
	pl();
	playout_free(&P);
	if (failed_cases)
		printf("test_playout_torn: FAIL (%u of %u cases)\n", failed_cases, cases);
	else
		printf("test_playout_torn: PASS (%u cases)\n", cases);
	return fails ? 1 : 0;
}
