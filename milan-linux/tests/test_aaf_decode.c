// SPDX-License-Identifier: Apache-2.0
// The sample decode (src/aaf.c, aaf_samples_to_host), four samples at a time
// and the rest one by one, against the plain rule: sample i is bytes 4i to
// 4i + 3, the first the highest.
//   D1 every count from 0 to a PDU's most, so every number of channels and
//      frames, from every start in 16 bytes to every sample start in 16.
//   D2 no byte read outside the samples: they end at a page that faults, then
//      start after one.
//   D3 no sample written outside the output, the same way.
//   D4 random counts beyond a PDU, starts and bytes.
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "../src/aaf.h"

#define PDU_SAMPLES 512u                // more than a frame holds: the listener receives into 2048 bytes
#define LONG_SAMPLES 4096u
#define MARGIN 8u                       // samples either side of the output that must not change
#define UNTOUCHED ((int32_t)0x5AA5C33C)

static const char *name;
static bool case_failed, any_failed;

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

// A guard page touched: the case failed, and the run ends there
static void on_fault(int sig)
{
	(void)sig;
	static const char tail[] = ": touched a guard page\n";
	(void)!write(STDOUT_FILENO, "[FAIL] ", 7);
	(void)!write(STDOUT_FILENO, name, strlen(name));
	(void)!write(STDOUT_FILENO, tail, sizeof tail - 1);
	_exit(1);
}

static uint64_t rng = 0x9e3779b97f4a7c15u;
static uint32_t rnd(void)
{
	rng ^= rng << 13;
	rng ^= rng >> 7;
	rng ^= rng << 17;
	return (uint32_t)(rng >> 32);
}

static void fill(uint8_t *p, size_t bytes)
{
	for (size_t i = 0; i < bytes; ++i) {
		p[i] = (uint8_t)rnd();
	}
}

static int32_t plain(const uint8_t *s)
{
	return (int32_t)((uint32_t)s[0] << 24 | (uint32_t)s[1] << 16 | (uint32_t)s[2] << 8 | s[3]);
}

static bool decoded(const int32_t *dst, const uint8_t *src, size_t count)
{
	for (size_t i = 0; i < count; ++i) {
		if (dst[i] != plain(src + 4 * i)) {
			return false;
		}
	}
	return true;
}

// One decode into the middle of an output whose margins must stay as they are
static void check(const uint8_t *src, size_t start, size_t count)
{
	static _Alignas(16) int32_t out[LONG_SAMPLES + 2 * MARGIN + 4];
	const size_t first = MARGIN + start, end = first + count + MARGIN;
	for (size_t i = 0; i < end; ++i) {
		out[i] = UNTOUCHED;
	}
	aaf_samples_to_host(out + first, src, count);
	bool kept = true;
	for (size_t i = 0; i < first; ++i) {
		kept = kept && out[i] == UNTOUCHED;
	}
	for (size_t i = first + count; i < end; ++i) {
		kept = kept && out[i] == UNTOUCHED;
	}
	if ((!kept || !decoded(out + first, src, count)) && !case_failed) {
		fprintf(stderr, "FAIL %s: %zu samples from byte %zu to sample %zu: %s\n", name, count,
			(size_t)((uintptr_t)src % 16), start, kept ? "a wrong sample" : "wrote outside the output");
		case_failed = true;
	}
}

static void d1_every_count(void)
{
	begin("D1 every count to a PDU's most, every source and output alignment");
	static _Alignas(16) uint8_t src[4 * PDU_SAMPLES + 16];
	fill(src, sizeof src);
	for (size_t count = 0; count <= PDU_SAMPLES; ++count) {
		for (size_t from = 0; from < 16; ++from) {
			for (size_t to = 0; to < 4; ++to) {
				check(src + from, to, count);
			}
		}
	}
	verdict();
}

// Room for `bytes` between two pages that fault
struct guarded {
	uint8_t *start, *end;
};
static struct guarded guard(size_t bytes)
{
	const size_t page = (size_t)sysconf(_SC_PAGESIZE);
	const size_t room = (bytes + page - 1) / page * page;
	uint8_t *m = mmap(NULL, room + 2 * page, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	if (m == MAP_FAILED || mprotect(m + page, room, PROT_READ | PROT_WRITE) != 0) {
		perror("guard");
		exit(2);
	}
	return (struct guarded){m + page, m + page + room};
}

static void d2_reads_inside(void)
{
	begin("D2 no byte read past the samples' end or before their start");
	struct guarded g = guard(4 * PDU_SAMPLES);
	fill(g.start, (size_t)(g.end - g.start));
	for (size_t count = 0; count <= PDU_SAMPLES; ++count) {
		check(g.end - 4 * count, 0, count);
		check(g.start, 0, count);
	}
	verdict();
}

static void d3_writes_inside(void)
{
	begin("D3 no sample written past the output's end or before its start");
	struct guarded g = guard(4 * PDU_SAMPLES);
	static uint8_t src[4 * PDU_SAMPLES];
	fill(src, sizeof src);
	for (size_t count = 0; count <= PDU_SAMPLES; ++count) {
		int32_t *to[2] = {(int32_t *)(void *)g.end - count, (int32_t *)(void *)g.start};
		for (unsigned k = 0; k < 2; ++k) {
			aaf_samples_to_host(to[k], src, count);
			case_failed |= !decoded(to[k], src, count);
		}
	}
	verdict();
}

static void d4_random(void)
{
	begin("D4 random counts, starts and bytes, to 4096 samples");
	static _Alignas(16) uint8_t src[4 * LONG_SAMPLES + 16];
	for (unsigned i = 0; i < 2000; ++i) {
		size_t from = rnd() % 16, count = rnd() % (LONG_SAMPLES + 1);
		fill(src + from, 4 * count);
		check(src + from, rnd() % 4, count);
	}
	verdict();
}

int main(void)
{
	signal(SIGSEGV, on_fault);
	signal(SIGBUS, on_fault);
	d1_every_count();
	d2_reads_inside();
	d3_writes_inside();
	d4_random();
	printf("test_aaf_decode: %s\n", any_failed ? "FAIL" : "PASS");
	return any_failed ? 1 : 0;
}
