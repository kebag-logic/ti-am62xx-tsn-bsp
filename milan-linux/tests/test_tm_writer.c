// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_tm_writer.c - what a media thread executes for its record of a pass (src/media_tm_thread.h), counted in
// instructions: a child runs each writer, its parent steps it. A writer that grows fails here, long before a board
// would show it, and so does one whose work depends on what it writes: every pass must cost the same.
//
// The limits leave room for another compiler, not for much more work. Caches are not in it: a board has the last word.

#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/ptrace.h>
#include <sys/wait.h>
#include <unistd.h>

#include "../src/media_tm_thread.h"

static struct mtm_passes pass_ring;
static struct mtm_slots slot_ring;
static struct mtm_pass_writer writer;

static __attribute__((noinline)) void slot(uint32_t v)
{
	mtm_slot_end(&slot_ring, (struct mtm_slot){.t = v, .woke = mtm_ns((int64_t)v << 8), .work = mtm_ns(v), .level = (uint16_t)v,
						   .skipped = (uint16_t)v, .pdus = (uint8_t)v, .sent = (uint8_t)(v >> 1),
						   .jumps = (uint8_t)v, .flags = (uint8_t)v});
}

static __attribute__((noinline)) void pass(uint32_t v, unsigned pdus)
{
	mtm_pass_read(&writer, v, (int64_t)v << 8, 0, v);
	for (unsigned k = 0; k < pdus; ++k) {
		mtm_pdu_in(&writer, (struct mtm_pdu){.margin = (int32_t)v, .seq = (uint8_t)v, .gap = (uint8_t)v});
		mtm_pdu_played(&writer, (long)(v & 7u) - 1, (uint8_t)v);
	}
	mtm_pass_end(&writer, (int64_t)v << 8, MTM_PASS_TICK);
}

static __attribute__((noinline)) void nothing(uint32_t v) { __asm__ volatile("" : : "r"(v)); }
static void empty_pass(uint32_t v) { pass(v, 0); }
static void four(uint32_t v) { pass(v, 4); }
static void twelve(uint32_t v) { pass(v, 12); }
static void forty(uint32_t v) { pass(v, 40); }

static const struct {
	const char *what;
	void (*run)(uint32_t v);
	long limit;
} writers[] = {
	{"nothing", nothing, 0},        // what the stops themselves take, off each of the others
	{"the talker's slot", slot, 90},
	{"the listener's pass without a PDU", empty_pass, 110},
	{"the listener's pass of 4 PDUs", four, 225},
	{"the listener's pass of 12 PDUs", twelve, 500},
	{"the listener's pass of 40 PDUs", forty, 1450},
};
#define SPREAD 8L                       // a number cut to its field may take a branch
#define WRITERS (sizeof writers / sizeof writers[0])
// A slot takes half as many PDUs as it made, or all, at 0 and the last two; the lowest three bits are frames
// played of a PDU, from an idle playout's -1 to all 6
static const uint32_t values[] = {0, 1, 2, 4, 100, 127, 255, 0x7FFFFFFF, 0xFFFFFFFF};
#define VALUES (sizeof values / sizeof values[0])

// The child stops itself before and after each run
static void child(void)
{
	mtm_passes_begin(&writer, &pass_ring);
	if (ptrace(PTRACE_TRACEME, 0, NULL, NULL) != 0) {
		perror("ptrace");
		_exit(2);
	}
	for (unsigned w = 0; w < WRITERS; ++w) {
		for (unsigned v = 0; v < VALUES; ++v) {
			raise(SIGUSR1);
			writers[w].run(values[v]);
			raise(SIGUSR2);
		}
	}
	_exit(0);
}

static int next_stop(pid_t pid)
{
	int status;
	if (waitpid(pid, &status, 0) != pid || !WIFSTOPPED(status)) {
		fprintf(stderr, "the stepped child ended\n");
		exit(1);
	}
	return WSTOPSIG(status);
}

// Instructions between the two stops, with those of raise() itself
static long stepped(pid_t pid)
{
	long n = 0;
	while (next_stop(pid) != SIGUSR1) {
		ptrace(PTRACE_CONT, pid, NULL, NULL);
	}
	do {
		if (ptrace(PTRACE_SINGLESTEP, pid, NULL, NULL) != 0) {
			perror("a step");
			exit(1);
		}
		n++;
	} while (next_stop(pid) != SIGUSR2);
	return n;
}

int main(void)
{
	const pid_t pid = fork();
	if (pid == 0) {
		child();
	}
	long stops = 0;
	int failed = 0;
	for (unsigned w = 0; w < WRITERS; ++w) {
		long least = 0, most = 0;
		for (unsigned v = 0; v < VALUES; ++v) {
			const long n = stepped(pid) - stops;
			least = v == 0u || n < least ? n : least;
			most = n > most ? n : most;
			ptrace(PTRACE_CONT, pid, NULL, NULL);
		}
		if (w == 0u) {
			stops = most;
			continue;
		}
		const bool ok = most - least <= SPREAD && most <= writers[w].limit;
		failed += !ok;
		printf("[%s] %s: %ld to %ld instructions, at most %ld\n", ok ? "PASS" : "FAIL", writers[w].what, least, most,
		       writers[w].limit);
	}
	return failed != 0;
}
