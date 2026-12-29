// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// loop_prof.h - milan-mediad -Z: what each pass of a loop (loop.h) took, phase by phase, and what its core did
// meanwhile. Instrumentation only: it changes nothing the loops do, and nothing at all without -Z.
//
// A pass runs from the end of the loop's spin to the end of its work. For each pass, the loop thread records:
// - the arch counter (cntvct_el0, read in user space; CLOCK_MONOTONIC_RAW on a host) at each phase's end: the
//   talker's counter read, source ring, frame build, pace, send (the sendto's return) and counting; the
//   listener's counter read, RX poll, packet socket, ring (the AF_XDP descriptors), CRF and drain;
// - its own PMU counters (perf_event_open on this thread, any CPU, user, kernel and EL2, the group pinned):
//   CPU_CYCLES, INST_RETIRED, L2D_CACHE_REFILL and the Cortex-A53's LD_DEP_STALL (0xE7, the cycles the Wr stage
//   waits on a load miss; linux tools/perf/pmu-events/arch/arm64/arm/cortex-a53/pipeline.json). They are read at the
//   pass's start and end, so both the pass and the spin before it have counts, and always in user space (mrs), which
//   needs sysctl kernel.perf_user_access=1 (arm64, linux >= 5.17). With 0 there are no counts, the passes are timed
//   only: a read() would be a system call of the loop. What a read costs is measured when the counters open.
//   AVB_LOOP_PROF=0: no PMU at all;
// - the gPTP time of its start, and how late its spin ended (after the time the spin waited for);
// - the prefetch the loop made in that spin, if any (loop_prefetch.h; AVB_LOOP_PREFETCH, which unlike this record
//   changes what the loop does): its ticks, its cycles (user-space reads only) and its lines, or that it was
//   skipped, under AVB_LOOP_PREFETCH_MIN_US left. The 10 s line counts both.
// A pass is slow when it ends more than AVB_LOOP_SLOW_US (default 60 us) after its spin was due, so a spin that
// ends late counts. A slow pass goes into a ring that the main thread empties into PROF_FILE (tmpfs) every 10 s
// (rtc_poll_tick), one line each; syslog gets one short line per loop, the counts of passes over 60, 100 and
// 150 us (busybox syslogd cuts a message at 256 bytes), and a second with AVB_LOOP_STATS=1 (prof_stats below), which
// also bins every pass into PROF_FILE and keeps the slow passes in a ring of its own. The loop side makes no system
// call, takes no lock and wakes nobody: the main thread looks at the counts and the ring on its own timer.
//
// That line also counts the system calls the loop made other than its socket's sendto and recvfrom ("other syscalls",
// prof_syscalls): 0 while it streams. It is the code that counts them, at every place a loop can make one but the PCM
// calls of the SK-AM62B-P1's jack microphone, which the talker loop reads itself (alsa-lib's, a few a slot; not
// counted). That the count is complete without it, the kernel's side says in tests/test_loop_syscalls.c (a seccomp
// filter on the loops' threads).
//
// No counter interrupts a loop's core, and none is ever re-armed. One that did interrupt cost a loop up to 190 us: the
// interrupt feeds the kernel's entropy pool, whose per-CPU timer wakes ktimers, FIFO above the loops.
// The driver (drivers/perf/arm_pmuv3.c) arms each counter to interrupt after half its range, whatever the event is
// opened for, and the Cortex-A53's event counters are 32 bits wide (PMUv3 before v8.5). Re-arming them in time took an
// ioctl each, which perf runs through its cross-call even on the caller's own CPU: 25 to 42 us, 80 at
// most. So every event is opened 64 bits wide instead (config1 bit 0, "long"), where half the range is 200 years:
// - the cycles on the cycle counter, with the user read (config1 bit 1, "rdpmc");
// - each other event on two chained counters, of which only the upper one may interrupt. The driver refuses the user
//   read for such an event, but with the cycles' in the group it opens every counter to user space (PMUSERENR_EL0.ER).
//   The loop reads the lower counter, the event's count modulo 2^32, and takes differences modulo 2^32: right as long
//   as a pass and its spin see fewer than 2^32 events, 1.7 s at two a cycle at 1.25 GHz. The lower count goes on where
//   it was over a switch-out: the driver writes back the whole 64-bit value.
// The A53 has six event counters, so three pairs, and which is which is fixed: the driver gives pairs out in the
// group's order, from counters 0 and 1 on, and the pinned group needs all six or is not on the PMU at all. prof_open
// checks each against the kernel's own count (loop_prof.c check). L1D_CACHE_REFILL and BUS_ACCESS
// found no place.
//
// Reading a slow pass:
// - cycles per us far under the core's clock (the 10 s line gives it): the core did not run this thread in
//   non-secure EL0, EL1 or EL2 for that long. The PMU does not count in the secure world (firmware), and a
//   switch-out or an interrupt would show in the kernel's trace;
// - a low IPC with many L2 refills or load-miss stall cycles: a memory stall;
// - normal counts, with the time in "send": the driver or the hardware.

#ifndef MILAN_LOOP_PROF_H
#define MILAN_LOOP_PROF_H

#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <time.h>

#define PROF_PHASES 6u          // the counter read, four marks, the last phase to the pass's end
#define PROF_EV 4u              // the PMU events, in prof_ev_name's order (cycles first)
#define PROF_RING 256u          // slow passes the ring holds between two of the main thread's reads (10 s)
#define PROF_SLOW_US 60u        // AVB_LOOP_SLOW_US's default
#define PROF_OVER 3u            // the 10 s counts: over the slow threshold, 100 us, 150 us
#define PROF_LINE 640u          // a slow pass's line in PROF_FILE: its buffer (rtc_poll.c)
#define PROF_SAY 190u           // a syslog line's buffer: under busybox syslogd's 256 bytes with its header
#define PROF_FILE "/run/avb/loop-slow.log"
#define PROF_FILE_MAX (16u << 20) // bytes: then it becomes PROF_FILE ".1" (the one before goes) and starts again

enum prof_mode {
	PROF_OFF = 0,           // not opened (yet)
	PROF_RDPMC,             // every counter, read in user space
	PROF_NONE,              // no counters: AVB_LOOP_PROF=0, or they did not open, or cannot be read here (`err`)
};

// the prefetch in a pass's spin (loop_prefetch.h)
enum { PROF_PF_OFF = 0, PROF_PF_DONE, PROF_PF_SKIPPED };

// a record's `have`: `work` holds counts, `spin` does, `pf_cycles` does; and, with stats, not slow but kept for what
// it did (prof_stats keep_key)
#define PROF_HAVE_WORK 1u
#define PROF_HAVE_SPIN 2u
#define PROF_HAVE_PF 4u
#define PROF_HAVE_KEPT 8u

// one slow pass, as the loop thread recorded it; times in the arch counter's ticks
struct prof_rec {
	uint64_t pass;                  // its number since the counters opened
	int64_t gptp_ns;                // its start, on gPTP time
	int64_t late_ns;                // its spin's end after the time the spin waited for
	uint32_t phase[PROF_PHASES];    // each phase's ticks
	uint32_t spin_ticks;            // from the previous pass's end to this one's start
	uint8_t have;                   // PROF_HAVE_*
	uint8_t pf;                     // the prefetch in the spin before it: PROF_PF_*
	uint16_t pf_lines;              // the lines it issued
	uint32_t pf_ticks;              // what it took
	uint64_t pf_cycles;
	uint64_t work[PROF_EV];         // counter deltas over the pass
	uint64_t spin[PROF_EV];         // and over the spin before it
};

struct loop_prof {
	// set before the loop thread runs (talker.c, listener.c): the phases' names, PROF_PHASES of them
	const char *const *names;

	// the loop thread's when it opens the counters (prof_open), then read-only; the main thread reads them after
	// `ready` (acquire)
	_Atomic bool ready;
	_Atomic int mode;               // enum prof_mode
	int err;                        // errno of a failed open, or of counters that do not count
	bool pmu_on;                    // AVB_LOOP_PROF (default 1): the PMU counters
	unsigned n_ev;                  // counters read: PROF_EV or 0
	uint32_t read_ns;               // one counter read's cost, measured at open
	uint64_t hz;                    // the arch counter's ticks per second
	uint64_t ns_q32;                // ns per tick << 32
	unsigned slow_us;               // AVB_LOOP_SLOW_US
	bool pf_on;                     // AVB_LOOP_PREFETCH (default 1): the prefetch in the spin (loop_prefetch.h)
	unsigned pf_min_us;             // AVB_LOOP_PREFETCH_MIN_US (default 20): only with this much of the spin left
	int64_t over_ns[PROF_OVER];     // slow_us, 100 us, 150 us

	// the loop thread's only
	int fd[PROF_EV];
	void *page;                     // the cycles' perf_event_mmap_page
	unsigned np;                    // marks so far in this pass
	uint64_t t0;                    // this pass's start (ticks)
	uint64_t stamp[PROF_PHASES];    // each phase's end
	int64_t gptp_ns, late_ns;
	uint64_t c0[PROF_EV];           // counters at this pass's start
	bool c0_ok;
	uint64_t t_end;                 // the previous pass's end (ticks), 0 before the first
	uint64_t c_end[PROF_EV];        // its counters
	bool c_end_ok;
	uint8_t pf;                     // this pass's prefetch, PROF_PF_*, and its cost (prof_pf_end)
	uint16_t pf_lines;
	uint32_t pf_ticks;
	uint64_t pf_cycles;
	bool pf_cycles_ok;

	// written by the loop thread alone (plain load + store), read by the main thread
	_Atomic uint64_t passes;
	_Atomic uint64_t over[PROF_OVER];
	_Atomic uint64_t cycles;        // over every pass and spin with counts, against
	_Atomic uint64_t cycle_ticks;   // the ticks they took: the core's cycles per us
	_Atomic uint64_t drops;         // slow passes the full ring had no room for
	_Atomic uint64_t pf_done;       // prefetches made,
	_Atomic uint64_t pf_skipped;    // and not made: under pf_min_us of the spin left
	_Atomic uint64_t syscalls;      // the loop's system calls but its socket's sendto and recvfrom (prof_syscalls)
	// the ring: single producer (the loop thread), single consumer (the main thread)
	_Atomic uint32_t head, tail;
	struct prof_rec ring[PROF_RING];
};

#if defined(__aarch64__)
static inline uint64_t prof_ticks(void)
{
	uint64_t v;
	// isb: not read ahead of the code before it
	__asm__ volatile("isb\n\tmrs %0, cntvct_el0" : "=r"(v) : : "memory");
	return v;
}
#else
static inline uint64_t prof_ticks(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC_RAW, &ts);
	return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec;
}
#endif

static inline int64_t prof_ns(const struct loop_prof *p, uint64_t ticks)
{
	return (int64_t)(((unsigned __int128)ticks * p->ns_q32) >> 32);
}

// The loop thread, when it goes into busy mode (loop_follow): the clock, the settings, the counters. Never
// fails: without counters (PROF_NONE, `err`) the passes are still timed. prof_close closes them.
void prof_open(struct loop_prof *p);
void prof_close(struct loop_prof *p);
// The loop thread, each pass: at its start (the spin's end), its gPTP time and lateness once it has them, at each
// phase's end, and at its end. p NULL: nothing (not in busy mode).
void prof_begin(struct loop_prof *p);
static inline void prof_when(struct loop_prof *p, int64_t gptp_ns, int64_t late_ns)
{
	if (p != NULL) {
		p->gptp_ns = gptp_ns;
		p->late_ns = late_ns;
	}
}
static inline void prof_mark(struct loop_prof *p)
{
	if (p != NULL && p->np < PROF_PHASES - 1u) {
		p->stamp[p->np++] = prof_ticks();
	}
}
void prof_end(struct loop_prof *p);

// prof_end's bookkeeping, apart for the tests: the pass that started at t0 with stamp[0..np) ended at t_end with
// counters c (c_ok), after the previous one's t_end and c_end: the counts, and the ring when it is slow.
void prof_account(struct loop_prof *p, uint64_t t_end, const uint64_t *c, bool c_ok);

// Event i's count from `was` to `now`: the cycles 64 bits wide, the others their pair's lower 32.
static inline uint64_t prof_since(unsigned i, uint64_t now, uint64_t was)
{
	return i == 0u ? now - was : (uint32_t)(now - was);
}

// The loop thread: it makes n system calls here that are not its socket's sendto or recvfrom. p NULL: not in busy
// mode, not counted. Every place a loop can make one while it is in busy mode has this beside it.
static inline void prof_syscalls(struct loop_prof *p, unsigned n)
{
	if (p != NULL) {
		atomic_store_explicit(&p->syscalls, atomic_load_explicit(&p->syscalls, memory_order_relaxed) + n,
				      memory_order_relaxed);
	}
}

// A user-space counter read (perf_event_mmap_page): the event's offset and the counter's raw value, pmc_width bits
// of it (tools/lib/perf/mmap.c).
static inline uint64_t prof_pmc_count(int64_t offset, uint64_t raw, unsigned width)
{
	int64_t v = (int64_t)(raw << (64u - width)) >> (64u - width);
	return (uint64_t)(offset + v);
}

// The loop thread, its spin's prefetch (loop_prefetch.h): when the spin has `left_ns` to go, whether to make it now
// (prefetch on, pf_min_us or more left); a skip is counted.
bool prof_pf_due(struct loop_prof *p, int64_t left_ns);
// Around the prefetch: its start, then its end with the lines it issued; the cost goes to the next pass's record.
// The cycles only with the counters (PROF_RDPMC).
struct prof_pf {
	uint64_t t;
	uint64_t c;
	bool c_ok;
};
void prof_pf_begin(struct loop_prof *p, struct prof_pf *m);
void prof_pf_end(struct loop_prof *p, const struct prof_pf *m, unsigned lines);

// The loop thread, in an idle wait between two runs of slots: the next pass is recorded without the spin before it.
static inline void prof_idle(struct loop_prof *p)
{
	p->t_end = 0;
	p->c_end_ok = false;
}

// The main thread: the oldest slow pass not yet taken, false when none.
bool prof_take(struct loop_prof *p, struct prof_rec *r);
// The main thread: one line for a slow pass ("<loop> slow pass ...", "<loop> kept pass ..." for one kept for what it
// did) into buf; its length.
size_t prof_format(const struct loop_prof *p, const char *loop, const struct prof_rec *r, char *buf, size_t len);
// The main thread: how the counters were opened ("<loop> loop PMU: ..."), and what is recorded and done in the spin
// ("<loop> loop: ..."), each one line of syslog.
size_t prof_describe(const struct loop_prof *p, const char *loop, char *buf, size_t len);
size_t prof_settings(const struct loop_prof *p, const char *loop, char *buf, size_t len);

// The main thread's syslog line every 10 s: what its counts moved by, and the records written and lost.
struct prof_sum {
	uint64_t passes, over[PROF_OVER], cycles, cycle_ticks, pf_done, pf_skipped, syscalls;
	uint64_t written, lost;
	int file_err;                   // errno of the file's last failure, 0: none
};
size_t prof_summary(const struct loop_prof *p, const char *loop, const struct prof_sum *s, char *buf, size_t len);

// AVB_LOOP_STATS=1 (off by default, independent of AVB_DIAGNOSTICS): what a loop counts beyond its record. Kept apart
// from struct loop and its loop_prof, so that no field a loop uses moves. A loop counts them in a second build of its
// thread (listener_stats.c, talker_stats.c), which its start takes for a loop with stats; a loop without them runs
// the thread built as before, which has none of their code. They are:
// - the lines its prefetches leave out (pf_cut);
// - every pass, in a bank: binned by its total (late and work, as `over` counts it) and by the time of one of its
//   phases (ring_phase: the listener's AF_XDP ring), and that phase of the passes over PROF_SUBSET_NS in total; the
//   longest of each; and by the count pdu_key of what it did (the listener's ring PDUs), the passes and the sum and
//   sum of squares of that phase's ticks. Exact over every pass, so that windows pool exactly;
// - its slow passes, in a ring of PROF_STATS_RING of its own instead of the record's, each with what it did (did);
// - by input, what a loop counts as keep_key (the listener's late PDUs, where its report counts them: prof_key), and
//   a record of every pass or context that counted any, in a second ring of PROF_KEPT_RING: a pass not slow (kept),
//   and the loop's work outside a timed pass (prof_key_close: a rebind's backlog, a pass outside busy mode). A slow
//   pass is in the first ring, with its counts, once. The bank counts the records by kind, those a full ring had no
//   room for, and keep_key by input as counted, in records and in records dropped: the first is the sum of the
//   others, exactly, whatever the rings held. A context that no record closes leaves its counts counted only, and
//   the next pass's start clears them (prof_did_clear), so that no later pass has them;
// - by input too, what a loop counts as to_key, its deliveries (the listener's writes to the playout, prof_to): an
//   input's keep_key is counted at one of its own deliveries, at most once each, so a record's keep_key for an input
//   is at most its deliveries to that input;
// - a rebind (the listener's bindings changed): one event, numbered from 1 in the run, with one record whatever it
//   counted, which names the inputs it bound again: its backlog goes to the others only, so it delivers nothing to
//   those.
//
// The banks (#179 R3). The loop thread counts into one of two; the other is the spare, clear and handed to it. On a
// request (prof_bank_request, every 10 s) the loop thread, after accounting its next pass, takes the spare as its
// bank and release-publishes the one it completed, numbered by the request. Housekeeping acquires it, exports it,
// clears it and hands it back (prof_bank_take). So a bank holds whole passes, and every pass is in exactly one bank.
// The loop thread never waits and never clears: if the spare is not back when a request comes, it keeps counting into
// its bank and counts the handoff missed there; it hands that bank over after the first pass that finds the spare
// back. That bank spans more than its window, which is then invalid. Requests the loop thread did not see (no pass
// between them: it was idle) close one bank, numbered by the last, which counts them. Once the loop thread has
// stopped, housekeeping closes its bank itself, the last (prof_bank_final): no pass comes after it. At the stop
// request, before any of the loop's setup is put back, housekeeping takes one more bank from the loop, the run's last
// graded one (rtc_poll.c): the passes after it, while the setup is put back, are the teardown's, in that last bank,
// marked so, in no graded window.
#define PROF_STATS_RING 2048u   // with stats: the slow passes the loop's ring holds, instead of the record's PROF_RING
#define PROF_KEPT_RING 1024u    // with stats: the records of keep_key the second ring holds
#define PROF_IN 8u              // with stats: the inputs keep_key is counted by (the listener's AAF inputs)
#define PROF_BIN_NS 250u        // with stats: the bins' width,
#define PROF_BINS 1024u         // to 255.75 us, the last bin for that and more
#define PROF_SUBSET_NS 30000    // with stats: the passes over this in total are binned by their phase apart too
#define PROF_PDUS 10u           // with stats: the passes by their count of pdu_key, 0 to 8, and 9 or more
#define PROF_DID 9u             // with stats: what a pass did, as its loop counts it (prof_did)
#define PROF_STATS_LINE 65536u  // with stats: a bank's line in PROF_FILE (prof_bank_line), its buffer: every bin fits
#define PROF_DID_LINE (PROF_LINE + 320u) // with stats: a record's line with what it did (prof_rec_format)
enum { PROF_BIN_PHASE, PROF_BIN_TOTAL, PROF_BIN_SUBSET, PROF_BIN_SETS };
// with stats, a record's kind: a slow pass; one not slow, kept; the loop's work outside a timed pass, a rebind's
// backlog and the rest (a pass outside busy mode, the packet socket's); and the ring each is in
enum { PROF_REC_SLOW, PROF_REC_KEPT, PROF_REC_REBIND, PROF_REC_UNTIMED, PROF_RECS };
enum { PROF_RING_SLOW, PROF_RING_KEPT };

struct prof_bank {
	uint64_t seq;                   // the request that closed it (prof_bank_request's count); 0 while it is open
	bool teardown;                  // the passes after the stop's bank (prof_bank_final; rtc_poll.c): graded in none
	uint64_t requests;              // the requests it closed: more than 1, requests came with no pass between them
	uint64_t pass_end;              // the loop's count of passes (loop_prof passes) after its last pass
	uint64_t passes;                // the passes in it,
	uint64_t over[PROF_OVER];       // and those over each of loop_prof's over_ns
	uint64_t missed;                // the requests that came while it was the loop's and the spare was not back
	uint64_t max_ns[PROF_BIN_SETS]; // the longest of each binning
	uint32_t bins[PROF_BIN_SETS][PROF_BINS]; // the phase, the total, the phase over PROF_SUBSET_NS in total
	// by pdu_key's count: the passes, and the sum and sum of squares of their phase's ticks
	uint64_t n[PROF_PDUS], ticks[PROF_PDUS], sq[PROF_PDUS];
	// its records by kind, and those their ring had no room for
	uint64_t recs[PROF_RECS], dropped[PROF_RECS];
	// keep_key by input: counted (prof_key), in its records, in those dropped
	uint64_t key_said[PROF_IN], key_recorded[PROF_IN], key_dropped[PROF_IN];
};

// a record of the stats' rings: a pass (r), or for the loop's work outside a timed pass, r.pass the passes before it
// and r.gptp_ns its time, the rest 0; what it did, keep_key and its deliveries (to_key) by input; for a rebind, its
// number in the run from 1 and the inputs it bound again, one bit each (0 for the others)
struct prof_did_rec {
	struct prof_rec r;
	uint32_t did[PROF_DID];
	uint32_t key_in[PROF_IN];
	uint32_t to_in[PROF_IN];
	uint64_t event;
	uint32_t inputs;
	unsigned kind;                  // PROF_REC_*
};

struct prof_stats {
	// the lines the prefetches left out at their set's cap of lines or of spans (pf_set.cut), << 32, plus the
	// prefetches that left any out: one word, which the loop thread alone stores, once a prefetch, so a reader sees
	// all of a prefetch's count or none of it. The difference of two readings splits exactly while each part moved
	// by less than 2^32.
	_Atomic uint64_t pf_cut;

	// set by the loop thread before its first pass (listener.c): the phase binned (0, the counter read: none), the
	// names of what a pass did, PROF_DID of them (NULL: none counted; a NULL name ends them), the one that sorts the
	// passes by count, the one counted by input (prof_key), every pass or work outside a pass that counted any of it
	// recorded whatever its time, and the deliveries it is counted at, by input too (prof_to) (PROF_DID: none). The
	// main thread reads them with a bank or a record it acquired
	unsigned ring_phase;
	const char *const *did_names;
	unsigned pdu_key;
	unsigned keep_key;
	unsigned to_key;

	// the loop thread's only
	uint32_t did[PROF_DID];         // this pass's (prof_did), cleared at its start (prof_did_clear)
	uint32_t key_in[PROF_IN];       // and its keep_key by input (prof_key), cleared with it
	uint32_t to_in[PROF_IN];        // and its deliveries by input (prof_to), cleared with it
	uint64_t rebinds;               // the rebinds so far (prof_key_close), the last one's number
	unsigned cur;                   // the bank it counts into
	uint64_t served;                // the last request it saw
	bool pending;                   // a request it saw while the spare was not back, not yet served

	// the handoff
	_Atomic uint64_t req;           // housekeeping: the requests made (release: the spare's return before it)
	_Atomic uint64_t done;          // the loop thread: the last bank it completed, its seq << 1 | its index (release)
	_Atomic bool spare_back;        // housekeeping: the bank not the loop's is clear and the loop's to take (release)
	uint64_t taken;                 // housekeeping's only: `done` as it last took a bank
	struct prof_bank bank[2];

	// the rings, each single producer (the loop thread), single consumer (the main thread): the slow passes, and
	// the records of keep_key
	_Atomic uint32_t head, tail;
	struct prof_did_rec ring[PROF_STATS_RING];
	_Atomic uint32_t khead, ktail;
	struct prof_did_rec kring[PROF_KEPT_RING];
};
#define PROF_STATS_LOOPS 2u     // the loops that can have stats: the talker and the listener
struct pf_set;
// AVB_LOOP_STATS is "1"
bool prof_stats_requested(void);
// The main thread, before the loop's thread starts: zeroed stats for the loop whose record is p, their pages touched
// (milan-mediad locks its memory after), NULL when PROF_STATS_LOOPS loops have them already or there is no memory.
// Any thread after that: the loop's stats, NULL for none. Detach (tests): the loop has none again, and they are freed.
struct prof_stats *prof_stats_attach(const struct loop_prof *p);
struct prof_stats *prof_stats_of(const struct loop_prof *p);
void prof_stats_detach(const struct loop_prof *p);
// The loop thread, its prefetch with stats, after prof_pf_end: the lines the set left out, if any.
void prof_pf_cut(struct prof_stats *st, const struct pf_set *s);
// The loop thread with stats, each pass: what it did cleared after prof_begin, counted (n more of did_names[k]),
// a delivery to input `in` counted (prof_to: one of to_key, and one for that input), keep_key counted for input `in`
// (prof_key, once for each, at a delivery to it; with no keep_key, nothing), and prof_end_stats instead of prof_end:
// the pass into the bank, a slow one into the stats' ring, one not slow with keep_key into the second, and the bank
// handed over if one was requested. st NULL: none of it (prof_end_stats is then prof_end). Its work outside a timed
// pass: what it did cleared before it, and prof_key_close after it, `kind` (PROF_REC_REBIND, PROF_REC_UNTIMED) at gPTP
// time gptp_ns: its keep_key, if any, into a record of the second ring; a rebind, the inputs it bound again in
// `inputs` (one bit each), into a record whatever it counted, numbered. Each pass and each such work starts with
// prof_did_clear, so that a record has its own counts only.
static inline void prof_did_clear(struct prof_stats *st)
{
	if (st != NULL) {
		memset(st->did, 0, sizeof st->did);
		memset(st->key_in, 0, sizeof st->key_in);
		memset(st->to_in, 0, sizeof st->to_in);
	}
}
static inline void prof_did(struct prof_stats *st, unsigned k, uint32_t n)
{
	if (st != NULL) {
		st->did[k] += n;
	}
}
static inline void prof_to(struct prof_stats *st, unsigned in)
{
	if (st != NULL && st->to_key < PROF_DID && in < PROF_IN) {
		st->did[st->to_key]++;
		st->to_in[in]++;
	}
}
static inline void prof_key(struct prof_stats *st, unsigned in)
{
	if (st != NULL && st->keep_key < PROF_DID && in < PROF_IN) {
		st->key_in[in]++;
		st->bank[st->cur].key_said[in]++;
	}
}
void prof_end_stats(struct loop_prof *p, struct prof_stats *st);
void prof_key_close(const struct loop_prof *p, struct prof_stats *st, unsigned kind, int64_t gptp_ns, uint32_t inputs);
// prof_end_stats's bookkeeping, apart for the tests, as prof_account.
void prof_account_stats(struct loop_prof *p, struct prof_stats *st, uint64_t t_end, const uint64_t *c, bool c_ok);
// Housekeeping: a bank requested, its number (the bank that it closes has it as seq, or a later one); and the bank
// completed since the last take, if any: copied into out, cleared and handed back to the loop thread. False when none
// is (yet). Take before requesting: a request while the last bank is still out is a missed handoff.
uint64_t prof_bank_request(struct prof_stats *st);
bool prof_bank_take(struct prof_stats *st, struct prof_bank *out);
// Housekeeping, once the loop thread has stopped (joined) and every bank it handed over is taken: the loop's own
// bank, its passes since the last, numbered as the request it closes (the last one, if the loop never saw it, or one
// more), copied into out and cleared, marked the teardown's. Nothing comes after it: the run's last bank.
void prof_bank_final(const struct loop_prof *p, struct prof_stats *st, struct prof_bank *out);
// The line of a bank in PROF_FILE ("<loop> 10 s #N: ...", the teardown's "<loop> 10 s teardown #N: ..."): its number,
// its passes and those binned (the same), the
// counts over the thresholds, the handoffs missed, the maxima, every bin that holds any and the table by count, the
// sums in the counter's ticks at its rate; its records by kind and those dropped; with keep_key, that by input:
// counted, in records, in records dropped. Its length. Written whole (prof_file_text).
size_t prof_bank_line(const struct loop_prof *p, const struct prof_stats *st, const char *loop,
		      const struct prof_bank *b, char *buf, size_t len);
// The main thread: the oldest record of a ring (PROF_RING_SLOW: the slow passes; PROF_RING_KEPT: keep_key's), and
// its number in that ring since the stats were attached, from 0; false when none. Its line ("<loop> slow pass ...",
// "<loop> kept pass ...", for the work outside a timed pass "<loop> rebind #K of inputs I,J after pass N at gPTP
// ...", "<loop> untimed after pass N ..."), what it did, keep_key by input and to_key by input after it; and what it
// did alone, appended at o (the line's length).
bool prof_take_did(struct prof_stats *st, unsigned ring, struct prof_did_rec *r, uint32_t *n);
size_t prof_rec_format(const struct loop_prof *p, const struct prof_stats *st, const char *loop,
		       const struct prof_did_rec *r, char *buf, size_t len);
size_t prof_did_format(const struct prof_stats *st, const struct prof_did_rec *r, char *buf, size_t o, size_t len);
// The main thread: the lines left out and the prefetches that left any out since the reading in `was`, which this
// takes; then, with the prefetch on, its line every 10 s and at stop ("<loop> prof: prefetch cut N lines in M
// prefetches"), after prof_summary's.
void prof_cut_take(const struct prof_stats *st, uint64_t *was, uint64_t *lines, uint64_t *prefetches);
size_t prof_cut(const char *loop, uint64_t lines, uint64_t prefetches, char *buf, size_t len);

// AVB_LOOP_STATS=1 with the loops: each playout's copy out of its ring, on the playout's own thread (CPU1), in a
// second build of that thread (playout_stats.c) as the loops' are. A call of playout.c's take is timed from each
// chunk's claim to its `done`, summed over its chunks: the sink's writes between them are not in it.
#define PROF_COPY_PLAYOUTS 2u   // the USB playout and the jack's
#define PROF_COPY_BINS 256u     // the calls by their copy's time,
#define PROF_COPY_BIN_NS 250u   // in these bins, to 63.75 us and more
struct prof_copy_snap {
	uint64_t calls, frames, ticks, max_ticks;
	uint32_t bins[PROF_COPY_BINS];
};
struct prof_copy {
	uint64_t ns_q32;                // set at attach: ns per tick of the counter (prof_ticks) << 32
	// written by the playout's thread alone (plain load + store), read by the main thread
	_Atomic uint64_t calls, frames, ticks, max_ticks;
	_Atomic uint32_t bins[PROF_COPY_BINS];
	struct prof_copy_snap was;      // the main thread's: the counts at its last line
};
// The main thread, before the playout's thread starts: zeroed counts for the playout `owner`, NULL when
// PROF_COPY_PLAYOUTS have them already or there is no memory. Any thread after that: its counts, NULL for none.
struct prof_copy *prof_copy_attach(const void *owner);
struct prof_copy *prof_copy_of(const void *owner);
void prof_copy_detach(const void *owner);
// The playout's thread: one call more, its copy's ticks and the frames it took.
void prof_copy_note(struct prof_copy *c, uint64_t ticks, uint64_t frames);
// The main thread's syslog line every 10 s ("<name> copy 10 s: ..."): the calls since its last line, their frames,
// ns a frame, and the p50, p99 and p99.9 of a call's copy (the upper end of the bin it falls in; the last bin's lower
// end and "+"), and the longest since the start. The counts are read one after another: a call that ends between two
// reads is in the next line for the counts read before it.
size_t prof_copy_say(struct prof_copy *c, const char *name, char *buf, size_t len);

// The main thread's file of slow passes: appended to, a line each; at `max` bytes it becomes "<path>.1".
struct prof_file {
	const char *path;
	uint64_t max;
	int fd;                         // -1: not open
	uint64_t size;
	int err;                        // errno of the last failure, 0 once a line is written
};
// One line, its newline added; opens the file when it is not. False when it could not be written (`err`). A line is
// cut at PROF_LINE; prof_file_text writes its n bytes whole, buf holding one byte more for the newline.
bool prof_file_line(struct prof_file *f, const char *line);
bool prof_file_text(struct prof_file *f, char *buf, size_t n);
void prof_file_close(struct prof_file *f);
extern const char *const prof_ev_name[PROF_EV];

#endif // MILAN_LOOP_PROF_H
