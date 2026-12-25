// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// loop_prof.c - milan-mediad -Z: per-pass timing and PMU counters of the loops (loop_prof.h).

#include "loop_prof.h"
#include "loop_prefetch.h"

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/perf_event.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

const char *const prof_ev_name[PROF_EV] = {"cycles", "inst", "L2D-refill", "ld-stall"};

// the events, in prof_ev_name's order: the generic cycles and instructions (CPU_CYCLES 0x11, INST_RETIRED 0x08 on
// arm64), then the Cortex-A53's raw L2D_CACHE_REFILL and LD_DEP_STALL
static const struct {
	uint32_t type;
	uint64_t config;
} EV[PROF_EV] = {
	{PERF_TYPE_HARDWARE, PERF_COUNT_HW_CPU_CYCLES},
	{PERF_TYPE_HARDWARE, PERF_COUNT_HW_INSTRUCTIONS},
	{PERF_TYPE_RAW, 0x17},
	{PERF_TYPE_RAW, 0xe7},
};
#define CALIBRATE_READS 64u
// arm_pmuv3.c's format bits of attr.config1; other PMUs use that field for other things
#define CFG1_LONG 1u            // 64 bits wide: the cycle counter, or two event counters chained
#define CFG1_RDPMC 2u           // read in user space

#if defined(__aarch64__)
static uint64_t counter_hz(void)
{
	uint64_t v;
	__asm__ volatile("mrs %0, cntfrq_el0" : "=r"(v));
	return v;
}

// The group as user space reads it, under the cycles' page's sequence lock (PMUSERENR_EL0.ER, set by the kernel with
// perf_user_access while the group is on the PMU): the cycle counter, and the lower counter of each pair (loop_prof.h).
// False when the kernel offers no user read now: perf_user_access 0, or the group not on the PMU (index 0). 32 is the
// cycle counter's index there (ARMV8_PMU_CYCLE_IDX + 1).
#define PMU_CYCLE_INDEX 32u
_Static_assert(PROF_EV == 4u, "the cycles and three pairs: counters 0, 2 and 4 below");
static bool counters_read(const struct loop_prof *p, uint64_t *out)
{
	const volatile struct perf_event_mmap_page *pc = p->page;
	if (pc == NULL) {
		return false;
	}
	uint32_t seq;
	do {
		seq = pc->lock;
		atomic_signal_fence(memory_order_seq_cst);
		if (!pc->cap_user_rdpmc || pc->index != PMU_CYCLE_INDEX) {
			return false;
		}
		uint64_t v;
		__asm__ volatile("mrs %0, pmccntr_el0" : "=r"(v));
		out[0] = prof_pmc_count(pc->offset, v, pc->pmc_width);
		__asm__ volatile("mrs %0, pmevcntr0_el0" : "=r"(out[1]));
		__asm__ volatile("mrs %0, pmevcntr2_el0" : "=r"(out[2]));
		__asm__ volatile("mrs %0, pmevcntr4_el0" : "=r"(out[3]));
		atomic_signal_fence(memory_order_seq_cst);
	} while (pc->lock != seq);
	return true;
}
#define USER_READ 1
#else
static uint64_t counter_hz(void)
{
	return 1000000000u;     // prof_ticks: CLOCK_MONOTONIC_RAW in ns
}
static bool counters_read(const struct loop_prof *p, uint64_t *out)
{
	(void)p;
	(void)out;
	return false;
}
#define USER_READ 0
#endif

static void events_close(struct loop_prof *p)
{
	long pg = sysconf(_SC_PAGESIZE);
	if (p->page != NULL) {
		munmap(p->page, (size_t)pg);
		p->page = NULL;
	}
	for (unsigned i = 0; i < PROF_EV; ++i) {
		if (p->fd[i] >= 0) {
			close(p->fd[i]);
			p->fd[i] = -1;
		}
	}
	p->n_ev = 0;
}

// The events as one pinned group on this thread, any CPU, user, kernel and EL2 (exclude_hv 0: a non-VHE kernel counts
// EL2 then, arm_pmuv3.c armv8pmu_set_event_filter), each 64 bits wide, the first with its mmap page for the user read
// (loop_prof.h). 0 or a negative errno.
static int events_open(struct loop_prof *p)
{
	for (unsigned i = 0; i < PROF_EV; ++i) {
		struct perf_event_attr a;
		memset(&a, 0, sizeof a);
		a.size = sizeof a;
		a.type = EV[i].type;
		a.config = EV[i].config;
		a.config1 = CFG1_LONG | (i == 0u ? CFG1_RDPMC : 0u);
		a.read_format = PERF_FORMAT_GROUP;
		a.pinned = i == 0u;
		int fd = (int)syscall(__NR_perf_event_open, &a, 0, -1, i == 0u ? -1 : p->fd[0], PERF_FLAG_FD_CLOEXEC);
		if (fd < 0) {
			int rc = -errno;
			events_close(p);
			return rc;
		}
		p->fd[i] = fd;
	}
	void *m = mmap(NULL, (size_t)sysconf(_SC_PAGESIZE), PROT_READ, MAP_SHARED, p->fd[0], 0);
	if (m == MAP_FAILED) {
		int rc = -errno;
		events_close(p);
		return rc;
	}
	p->page = m;
	p->n_ev = PROF_EV;
	return 0;
}

// one read's cost in ns, over CALIBRATE_READS of them; UINT32_MAX when a read fails
static uint32_t calibrate(struct loop_prof *p)
{
	uint64_t c[PROF_EV];
	uint64_t t = prof_ticks();
	for (unsigned i = 0; i < CALIBRATE_READS; ++i) {
		if (!counters_read(p, c)) {
			return UINT32_MAX;
		}
	}
	int64_t ns = prof_ns(p, prof_ticks() - t) / CALIBRATE_READS;
	return ns > (int64_t)UINT32_MAX - 1 ? UINT32_MAX - 1u : (uint32_t)ns;
}

// a user read on each side of the kernel's own (read() of the group)
struct both {
	uint64_t before[PROF_EV], kernel[PROF_EV], after[PROF_EV];
};
static bool read_both(const struct loop_prof *p, struct both *b)
{
	uint64_t g[1u + PROF_EV];
	if (!counters_read(p, b->before) || read(p->fd[0], g, sizeof g) != (ssize_t)sizeof g || g[0] != PROF_EV ||
	    !counters_read(p, b->after)) {
		return false;
	}
	memcpy(b->kernel, &g[1], sizeof b->kernel);
	return true;
}

// The counters count, and each is the event it is taken for: over a 20 us spin the cycles move, and each event's
// count as the kernel gives it lies between the user reads around the kernel's. 0 or a negative errno.
static int check(const struct loop_prof *p)
{
	struct both a, b;
	if (!read_both(p, &a)) {
		return -EACCES;
	}
	uint64_t until = prof_ticks() + p->hz / 50000u;
	while (prof_ticks() < until) {
	}
	if (!read_both(p, &b)) {
		return -EACCES;
	}
	if (b.kernel[0] <= a.kernel[0]) {
		return -ENODATA;
	}
	for (unsigned i = 0; i < PROF_EV; ++i) {
		uint64_t kernel = b.kernel[i] - a.kernel[i];
		if (kernel < prof_since(i, b.before[i], a.after[i]) || kernel > prof_since(i, b.after[i], a.before[i])) {
			return -ENXIO;
		}
	}
	return 0;
}

void prof_open(struct loop_prof *p)
{
	for (unsigned i = 0; i < PROF_EV; ++i) {
		p->fd[i] = -1;
	}
	p->page = NULL;
	p->hz = counter_hz();
	if (p->hz == 0u) {
		p->hz = 1000000000u;
	}
	p->ns_q32 = (1000000000ull << 32) / p->hz;
	const char *e = getenv("AVB_LOOP_SLOW_US");
	char *end = NULL;
	unsigned long us = e != NULL ? strtoul(e, &end, 10) : 0ul;
	p->slow_us = e != NULL && *e != '\0' && end != NULL && *end == '\0' && us >= 1ul && us <= 100000ul
			     ? (unsigned)us : PROF_SLOW_US;
	e = getenv("AVB_LOOP_PREFETCH");
	p->pf_on = e == NULL || *e == '\0' || strcmp(e, "0") != 0;
	e = getenv("AVB_LOOP_PREFETCH_MIN_US");
	end = NULL;
	us = e != NULL ? strtoul(e, &end, 10) : 0ul;
	p->pf_min_us = e != NULL && *e != '\0' && end != NULL && *end == '\0' && us <= 1000ul ? (unsigned)us : PF_MIN_US;
	p->pf = PROF_PF_OFF;
	p->over_ns[0] = (int64_t)p->slow_us * 1000;
	p->over_ns[1] = 100000;
	p->over_ns[2] = 150000;
	p->np = 0;
	p->t_end = 0;
	p->c0_ok = p->c_end_ok = false;
	p->err = 0;
	p->read_ns = 0;
	e = getenv("AVB_LOOP_PROF");
	p->pmu_on = e == NULL || strcmp(e, "0") != 0;

	int rc = 0;
	if (p->pmu_on) {
		// a host's PMU has other raw events and no user read here: none there
		rc = USER_READ ? events_open(p) : -EOPNOTSUPP;
		if (rc == 0) {
			rc = check(p);
		}
		if (rc == 0) {
			p->read_ns = calibrate(p);
			rc = p->read_ns == UINT32_MAX ? -EIO : 0;
		}
		if (rc != 0) {
			p->err = -rc;
			p->read_ns = 0;
			events_close(p);
		}
	}
	atomic_store_explicit(&p->mode, p->n_ev > 0u ? PROF_RDPMC : PROF_NONE, memory_order_relaxed);
	atomic_store_explicit(&p->ready, true, memory_order_release);
}

void prof_close(struct loop_prof *p)
{
	events_close(p);
}

void prof_begin(struct loop_prof *p)
{
	if (p == NULL) {
		return;
	}
	p->t0 = prof_ticks();
	p->c0_ok = counters_read(p, p->c0);
	p->stamp[0] = prof_ticks();
	p->np = 1;
	p->gptp_ns = p->late_ns = 0;
}

// Every count the loop thread publishes is one relaxed store. PROF_PUBLISH: a test's function instead, which sees each
// store as a reader running between two of them would (tests/test_loop_prof.c).
#ifdef PROF_PUBLISH
void PROF_PUBLISH(_Atomic uint64_t *v, uint64_t x);
#else
#define PROF_PUBLISH(v, x) atomic_store_explicit((v), (x), memory_order_relaxed)
#endif

static void bump(_Atomic uint64_t *v, uint64_t by)
{
	PROF_PUBLISH(v, atomic_load_explicit(v, memory_order_relaxed) + by);
}

static uint32_t ticks32(uint64_t t)
{
	return t > UINT32_MAX ? UINT32_MAX : (uint32_t)t;
}

bool prof_pf_due(struct loop_prof *p, int64_t left_ns)
{
	if (p == NULL || !p->pf_on) {
		return false;
	}
	if (left_ns < (int64_t)p->pf_min_us * 1000) {
		p->pf = PROF_PF_SKIPPED;
		bump(&p->pf_skipped, 1u);
		return false;
	}
	return true;
}

void prof_pf_begin(struct loop_prof *p, struct prof_pf *m)
{
	m->t = prof_ticks();
	uint64_t c[PROF_EV];
	m->c_ok = counters_read(p, c);
	m->c = m->c_ok ? c[0] : 0u;
}

void prof_pf_end(struct loop_prof *p, const struct prof_pf *m, unsigned lines)
{
	uint64_t c[PROF_EV];
	p->pf_cycles_ok = m->c_ok && counters_read(p, c);
	p->pf_cycles = p->pf_cycles_ok ? c[0] - m->c : 0u;
	p->pf_ticks = ticks32(prof_ticks() - m->t);
	p->pf_lines = (uint16_t)(lines < UINT16_MAX ? lines : UINT16_MAX);
	p->pf = PROF_PF_DONE;
	bump(&p->pf_done, 1u);
}

void prof_pf_cut(struct prof_stats *st, const struct pf_set *s)
{
	if (s->cut > 0u) {
		bump(&st->pf_cut, ((uint64_t)s->cut << 32) + 1u);
	}
}

void prof_end(struct loop_prof *p)
{
	if (p == NULL) {
		return;
	}
	uint64_t t = prof_ticks();
	uint64_t c[PROF_EV];
	bool ok = counters_read(p, c);
	prof_account(p, t, c, ok);
}

// A pass's record into r, numbered pass_, as it ends at end_ticks_: before its accounting moves the loop's state on
// (the spin's start and counts, the prefetch). A macro, not a function, so that prof_account compiles as it did
// before prof_account_stats also kept passes: as a function, even always inlined, it changes the order of its code
#define PROF_FILL(p, r, pass_, end_ticks_, c, c_ok, late, spin_ok)                                                   \
	do {                                                                                                         \
		(r)->pass = (pass_);                                                                                 \
		(r)->gptp_ns = (p)->gptp_ns;                                                                         \
		(r)->late_ns = (late);                                                                               \
		uint64_t prev = (p)->t0;                                                                             \
		unsigned np = (p)->np < PROF_PHASES ? (p)->np : PROF_PHASES - 1u;                                    \
		for (unsigned i = 0; i < PROF_PHASES; ++i) {                                                         \
			uint64_t at = i < np ? (p)->stamp[i] : i == np ? (end_ticks_) : prev;                        \
			(r)->phase[i] = ticks32(at - prev);                                                          \
			prev = at;                                                                                   \
		}                                                                                                    \
		(r)->spin_ticks = (p)->t_end != 0u ? ticks32((p)->t0 - (p)->t_end) : 0u;                             \
		(r)->have = (uint8_t)(((p)->c0_ok && (c_ok) ? PROF_HAVE_WORK : 0u) | ((spin_ok) ? PROF_HAVE_SPIN : 0u) | \
				      ((p)->pf == PROF_PF_DONE && (p)->pf_cycles_ok ? PROF_HAVE_PF : 0u));           \
		(r)->pf = (p)->pf;                                                                                   \
		(r)->pf_lines = (p)->pf == PROF_PF_DONE ? (p)->pf_lines : 0u;                                        \
		(r)->pf_ticks = (p)->pf == PROF_PF_DONE ? (p)->pf_ticks : 0u;                                        \
		(r)->pf_cycles = ((r)->have & PROF_HAVE_PF) ? (p)->pf_cycles : 0u;                                   \
		for (unsigned i = 0; i < PROF_EV; ++i) {                                                             \
			(r)->work[i] = i < (p)->n_ev && ((r)->have & PROF_HAVE_WORK) ? prof_since(i, (c)[i], (p)->c0[i]) : 0u; \
			(r)->spin[i] = i < (p)->n_ev && ((r)->have & PROF_HAVE_SPIN) ? prof_since(i, (p)->c0[i], (p)->c_end[i]) \
										     : 0u;                           \
		}                                                                                                    \
	} while (0)

void prof_account(struct loop_prof *p, uint64_t t_end, const uint64_t *c, bool c_ok)
{
	int64_t late = p->late_ns > 0 ? p->late_ns : 0;
	int64_t total = late + prof_ns(p, t_end - p->t0);
	bump(&p->passes, 1u);
	for (unsigned k = 0; k < PROF_OVER; ++k) {
		if (total > p->over_ns[k]) {
			bump(&p->over[k], 1u);
		}
	}
	bool spin_ok = p->c0_ok && p->c_end_ok && p->t_end != 0u;
	if (p->n_ev > 0u && c_ok && p->c_end_ok && p->t_end != 0u) {
		// the core's clock as this thread saw it: its cycles over its time, spin and pass
		bump(&p->cycles, c[0] - p->c_end[0]);
		bump(&p->cycle_ticks, t_end - p->t_end);
	}
	if (total > p->over_ns[0]) {
		uint32_t h = atomic_load_explicit(&p->head, memory_order_relaxed);
		uint32_t tl = atomic_load_explicit(&p->tail, memory_order_acquire);
		if (h - tl >= PROF_RING) {
			bump(&p->drops, 1u);
		} else {
			struct prof_rec *r = &p->ring[h % PROF_RING];
			PROF_FILL(p, r, atomic_load_explicit(&p->passes, memory_order_relaxed), t_end, c, c_ok, late, spin_ok);
			atomic_store_explicit(&p->head, h + 1u, memory_order_release);
		}
	}
	p->pf = PROF_PF_OFF;
	p->t_end = t_end;
	p->c_end_ok = c_ok;
	if (c_ok) {
		memcpy(p->c_end, c, sizeof p->c_end[0] * p->n_ev);
	}
}

// with stats: one pass more in bin set `set` at ns
static void bin(struct prof_bank *b, unsigned set, int64_t ns)
{
	uint64_t v = ns > 0 ? (uint64_t)ns : 0u;
	uint64_t i = v / PROF_BIN_NS;
	b->bins[set][i < PROF_BINS - 1u ? i : PROF_BINS - 1u]++;
	if (v > b->max_ns[set]) {
		b->max_ns[set] = v;
	}
}

// with stats: the pass that ends at t_end, `total` in all, into the loop's bank
static void bank_pass(const struct loop_prof *p, struct prof_stats *st, uint64_t t_end, int64_t total)
{
	struct prof_bank *b = &st->bank[st->cur];
	b->passes++;
	for (unsigned k = 0; k < PROF_OVER; ++k) {
		b->over[k] += total > p->over_ns[k] ? 1u : 0u;
	}
	bin(b, PROF_BIN_TOTAL, total);
	unsigned np = p->np < PROF_PHASES ? p->np : PROF_PHASES - 1u;
	unsigned i = st->ring_phase;
	if (i > 0u && i < PROF_PHASES) {
		// as prof_account's record takes it
		uint64_t from = p->stamp[i - 1u], to = i < np ? p->stamp[i] : t_end;
		uint64_t t = i <= np ? to - from : 0u;
		int64_t ns = prof_ns(p, t);
		bin(b, PROF_BIN_PHASE, ns);
		if (total > PROF_SUBSET_NS) {
			bin(b, PROF_BIN_SUBSET, ns);
		}
		if (st->pdu_key < PROF_DID) {
			uint32_t n = st->did[st->pdu_key];
			unsigned k = n < PROF_PDUS - 1u ? n : PROF_PDUS - 1u;
			b->n[k]++;
			b->ticks[k] += t;
			b->sq[k] += t * t;
		}
	}
}

// with stats, after the pass is in the bank and its slow record in the ring: the bank handed over if one was requested
// and the spare is back; if it is not, the handoff counted missed and made at the first pass that finds it back
// (struct prof_stats)
static void bank_handoff(const struct loop_prof *p, struct prof_stats *st)
{
	struct prof_bank *b = &st->bank[st->cur];
	uint64_t rq = atomic_load_explicit(&st->req, memory_order_relaxed);
	if (rq != st->served) {
		// the request's release: a spare handed back before it is seen back
		atomic_thread_fence(memory_order_acquire);
		b->requests += rq - st->served;
		st->served = rq;
		st->pending = true;
		if (!atomic_load_explicit(&st->spare_back, memory_order_acquire)) {
			b->missed++;
			return;
		}
	} else if (!st->pending || !atomic_load_explicit(&st->spare_back, memory_order_acquire)) {
		return;
	}
	st->pending = false;
	atomic_store_explicit(&st->spare_back, false, memory_order_relaxed);
	b->seq = rq;
	b->pass_end = atomic_load_explicit(&p->passes, memory_order_relaxed);
	atomic_store_explicit(&st->done, rq << 1 | st->cur, memory_order_release);
	st->cur ^= 1u;
}

// with stats: the next free record of a ring, NULL when it is full
static struct prof_did_rec *rec_slot(struct prof_stats *st, unsigned ring)
{
	_Atomic uint32_t *head = ring == PROF_RING_SLOW ? &st->head : &st->khead;
	_Atomic uint32_t *tail = ring == PROF_RING_SLOW ? &st->tail : &st->ktail;
	uint32_t size = ring == PROF_RING_SLOW ? PROF_STATS_RING : PROF_KEPT_RING;
	uint32_t h = atomic_load_explicit(head, memory_order_relaxed);
	if (h - atomic_load_explicit(tail, memory_order_acquire) >= size) {
		return NULL;
	}
	return ring == PROF_RING_SLOW ? &st->ring[h % size] : &st->kring[h % size];
}

// with stats: the record in slot r (rec_slot's, NULL: none, the ring full) of kind `kind`, with what was done, keep_key
// and the deliveries by input, and a rebind's number and inputs (0 for the others); into the bank, as a record or a
// record dropped; published
static void rec_done(struct prof_stats *st, unsigned ring, struct prof_did_rec *r, unsigned kind, uint64_t event,
		     uint32_t inputs)
{
	struct prof_bank *b = &st->bank[st->cur];
	if (r == NULL) {
		b->dropped[kind]++;
		for (unsigned i = 0; i < PROF_IN; ++i) {
			b->key_dropped[i] += st->key_in[i];
		}
		return;
	}
	memcpy(r->did, st->did, sizeof r->did);
	memcpy(r->key_in, st->key_in, sizeof r->key_in);
	memcpy(r->to_in, st->to_in, sizeof r->to_in);
	r->event = event;
	r->inputs = inputs;
	r->kind = kind;
	b->recs[kind]++;
	for (unsigned i = 0; i < PROF_IN; ++i) {
		b->key_recorded[i] += st->key_in[i];
	}
	_Atomic uint32_t *head = ring == PROF_RING_SLOW ? &st->head : &st->khead;
	atomic_store_explicit(head, atomic_load_explicit(head, memory_order_relaxed) + 1u, memory_order_release);
}

// with stats: keep_key counted for any input since it was last cleared
static bool key_any(const struct prof_stats *st)
{
	uint32_t any = 0;
	for (unsigned i = 0; i < PROF_IN; ++i) {
		any |= st->key_in[i];
	}
	return any != 0u;
}

void prof_account_stats(struct loop_prof *p, struct prof_stats *st, uint64_t t_end, const uint64_t *c, bool c_ok)
{
	if (st == NULL) {
		prof_account(p, t_end, c, c_ok);
		return;
	}
	int64_t late = p->late_ns > 0 ? p->late_ns : 0;
	int64_t total = late + prof_ns(p, t_end - p->t0);
	bank_pass(p, st, t_end, total);
	// A pass not slow that counted keep_key: into the second ring as prof_account records a slow one, marked kept,
	// before that accounting moves the loop's state on
	if (key_any(st) && !(total > p->over_ns[0])) {
		struct prof_did_rec *r = rec_slot(st, PROF_RING_KEPT);
		if (r != NULL) {
			PROF_FILL(p, &r->r, atomic_load_explicit(&p->passes, memory_order_relaxed) + 1u, t_end, c, c_ok, late,
				  p->c0_ok && p->c_end_ok && p->t_end != 0u);
			r->r.have |= PROF_HAVE_KEPT;
		}
		rec_done(st, PROF_RING_KEPT, r, PROF_REC_KEPT, 0u, 0u);
	}
	// The record's own accounting, its slow pass in its ring. With stats the main thread does not read that ring
	// (rtc_poll.c), so this thread takes the pass back off it at once, into the stats' ring with what it did: the
	// record's ring holds one at most, and the stats' ring counts the drops. Then the handoff, so that a bank the
	// main thread takes has its passes' records in the rings, or their drops counted.
	uint32_t h = atomic_load_explicit(&p->head, memory_order_relaxed);
	prof_account(p, t_end, c, c_ok);
	if (atomic_load_explicit(&p->head, memory_order_relaxed) != h) {
		atomic_store_explicit(&p->tail, h + 1u, memory_order_relaxed);
		struct prof_did_rec *r = rec_slot(st, PROF_RING_SLOW);
		if (r != NULL) {
			r->r = p->ring[h % PROF_RING];
		} else {
			bump(&p->drops, 1u);
		}
		rec_done(st, PROF_RING_SLOW, r, PROF_REC_SLOW, 0u, 0u);
	}
	bank_handoff(p, st);
}

void prof_key_close(const struct loop_prof *p, struct prof_stats *st, unsigned kind, int64_t gptp_ns, uint32_t inputs)
{
	if (st == NULL) {
		return;
	}
	// a rebind is one event, numbered, in one record (or one dropped) whatever it counted; other work only with
	// keep_key
	uint64_t event = kind == PROF_REC_REBIND ? ++st->rebinds : 0u;
	if (event == 0u && !key_any(st)) {
		return;
	}
	struct prof_did_rec *r = rec_slot(st, PROF_RING_KEPT);
	if (r != NULL) {
		memset(&r->r, 0, sizeof r->r);
		r->r.pass = atomic_load_explicit(&p->passes, memory_order_relaxed);
		r->r.gptp_ns = gptp_ns;
	}
	rec_done(st, PROF_RING_KEPT, r, kind, event, event != 0u ? inputs : 0u);
}

void prof_end_stats(struct loop_prof *p, struct prof_stats *st)
{
	if (p == NULL) {
		return;
	}
	uint64_t t = prof_ticks();
	uint64_t c[PROF_EV];
	bool ok = counters_read(p, c);
	prof_account_stats(p, st, t, c, ok);
}

bool prof_take(struct loop_prof *p, struct prof_rec *r)
{
	uint32_t tl = atomic_load_explicit(&p->tail, memory_order_relaxed);
	uint32_t h = atomic_load_explicit(&p->head, memory_order_acquire);
	if (tl == h) {
		return false;
	}
	*r = p->ring[tl % PROF_RING];
	atomic_store_explicit(&p->tail, tl + 1u, memory_order_release);
	return true;
}

bool prof_take_did(struct prof_stats *st, unsigned ring, struct prof_did_rec *r, uint32_t *n)
{
	_Atomic uint32_t *head = ring == PROF_RING_SLOW ? &st->head : &st->khead;
	_Atomic uint32_t *tail = ring == PROF_RING_SLOW ? &st->tail : &st->ktail;
	uint32_t tl = atomic_load_explicit(tail, memory_order_relaxed);
	uint32_t h = atomic_load_explicit(head, memory_order_acquire);
	if (tl == h) {
		return false;
	}
	*r = ring == PROF_RING_SLOW ? st->ring[tl % PROF_STATS_RING] : st->kring[tl % PROF_KEPT_RING];
	*n = tl;
	atomic_store_explicit(tail, tl + 1u, memory_order_release);
	return true;
}

uint64_t prof_bank_request(struct prof_stats *st)
{
	uint64_t rq = atomic_load_explicit(&st->req, memory_order_relaxed) + 1u;
	atomic_store_explicit(&st->req, rq, memory_order_release);
	return rq;
}

bool prof_bank_take(struct prof_stats *st, struct prof_bank *out)
{
	uint64_t d = atomic_load_explicit(&st->done, memory_order_acquire);
	if (d == st->taken) {
		return false;
	}
	st->taken = d;
	struct prof_bank *b = &st->bank[d & 1u];
	*out = *b;
	memset(b, 0, sizeof *b);
	atomic_store_explicit(&st->spare_back, true, memory_order_release);
	return true;
}

void prof_bank_final(const struct loop_prof *p, struct prof_stats *st, struct prof_bank *out)
{
	// the request the loop did not see, or one more: the last bank closes it
	uint64_t rq = atomic_load_explicit(&st->req, memory_order_relaxed);
	if (rq == st->served && !st->pending) {
		atomic_store_explicit(&st->req, ++rq, memory_order_relaxed);
	}
	struct prof_bank *b = &st->bank[st->cur];
	b->requests += rq - st->served;
	b->seq = rq;
	b->pass_end = atomic_load_explicit(&p->passes, memory_order_relaxed);
	st->served = rq;
	st->pending = false;
	b->teardown = true;
	*out = *b;
	memset(b, 0, sizeof *b);
}

static double us_of(const struct loop_prof *p, uint64_t ticks)
{
	return (double)prof_ns(p, ticks) / 1000.0;
}

// "cycles N (C/us) inst N (IPC x) L2D-refill N ..." for n counters over us microseconds
static size_t counts(const struct loop_prof *p, const uint64_t *v, double us, char *buf, size_t len)
{
	size_t o = 0;
	o += (size_t)snprintf(buf + o, len - o, "cycles %" PRIu64 " (%.0f/us)", v[0], us > 0.0 ? (double)v[0] / us : 0.0);
	if (p->n_ev > 1u && o < len) {
		o += (size_t)snprintf(buf + o, len - o, " inst %" PRIu64 " (IPC %.2f)", v[1],
				      v[0] > 0u ? (double)v[1] / (double)v[0] : 0.0);
	}
	for (unsigned i = 2; i < p->n_ev && o < len; ++i) {
		o += (size_t)snprintf(buf + o, len - o, " %s %" PRIu64, prof_ev_name[i], v[i]);
	}
	return o < len ? o : len - 1u;
}

size_t prof_format(const struct loop_prof *p, const char *loop, const struct prof_rec *r, char *buf, size_t len)
{
	if (len == 0u) {
		return 0;
	}
	uint64_t work = 0;
	for (unsigned i = 0; i < PROF_PHASES; ++i) {
		work += r->phase[i];
	}
	double late = (double)r->late_ns / 1000.0;
	size_t o = 0;
	int64_t s = r->gptp_ns / 1000000000, ns = r->gptp_ns % 1000000000;
	o += (size_t)snprintf(buf + o, len - o, "%s %s pass %" PRIu64 " at gPTP %" PRId64 ".%09" PRId64 ": %.1f us = late "
			      "%.1f", loop, (r->have & PROF_HAVE_KEPT) ? "kept" : "slow", r->pass, s, ns < 0 ? -ns : ns,
			      late + us_of(p, work), late);
	for (unsigned i = 0; i < PROF_PHASES && o < len; ++i) {
		o += (size_t)snprintf(buf + o, len - o, "%s %s %.1f", i == 0u ? " +" : "",
				      p->names != NULL ? p->names[i] : "phase", us_of(p, r->phase[i]));
	}
	if (o < len) {
		o += (size_t)snprintf(buf + o, len - o, "; work %.1f us: ", us_of(p, work));
	}
	if (o < len) {
		o += (r->have & PROF_HAVE_WORK) ? counts(p, r->work, us_of(p, work), buf + o, len - o)
				    : (size_t)snprintf(buf + o, len - o, "no counts");
	}
	if (o < len) {
		o += (size_t)snprintf(buf + o, len - o, "; spin before %.1f us: ", us_of(p, r->spin_ticks));
	}
	if (o < len) {
		o += (r->have & PROF_HAVE_SPIN) ? counts(p, r->spin, us_of(p, r->spin_ticks), buf + o, len - o)
				    : (size_t)snprintf(buf + o, len - o, "no counts");
	}
	// the prefetch in that spin (loop_prefetch.h)
	if (o < len && r->pf == PROF_PF_DONE) {
		o += (size_t)snprintf(buf + o, len - o, "; prefetch in it %.2f us, %u lines", us_of(p, r->pf_ticks),
				      (unsigned)r->pf_lines);
		if (o < len && (r->have & PROF_HAVE_PF)) {
			o += (size_t)snprintf(buf + o, len - o, ", %" PRIu64 " cycles", r->pf_cycles);
		}
	} else if (o < len && r->pf == PROF_PF_SKIPPED) {
		o += (size_t)snprintf(buf + o, len - o, "; prefetch skipped (under %u us left)", p->pf_min_us);
	}
	return o < len ? o : len - 1u;
}

static size_t cut(int n, size_t len)
{
	return n < 0 ? 0u : (size_t)n < len ? (size_t)n : len - 1u;
}

size_t prof_describe(const struct loop_prof *p, const char *loop, char *buf, size_t len)
{
	if (len == 0u) {
		return 0;
	}
	double us = (double)p->read_ns / 1000.0;
	switch (atomic_load_explicit(&p->mode, memory_order_relaxed)) {
	case PROF_RDPMC:
		return cut(snprintf(buf, len, "%s loop PMU: %s %s %s %s, read in user space (perf_user_access 1), %.2f us a read; "
				    "64 bits wide: no overflow interrupt, no re-arm", loop, prof_ev_name[0], prof_ev_name[1],
				    prof_ev_name[2], prof_ev_name[3], us), len);
	default:
		return cut(snprintf(buf, len, "%s loop PMU: no counters (%s%s): the passes are timed only", loop,
				    !p->pmu_on ? "AVB_LOOP_PROF=0" : p->err != 0 ? strerror(p->err) : "not opened",
				    p->err == EACCES ? "; they need sysctl kernel.perf_user_access=1" : ""), len);
	}
}

// the environment variable is "1"
static bool env_is_1(const char *name)
{
	const char *e = getenv(name);
	return e != NULL && strcmp(e, "1") == 0;
}

size_t prof_settings(const struct loop_prof *p, const char *loop, char *buf, size_t len)
{
	if (len == 0u) {
		return 0;
	}
	size_t o = cut(snprintf(buf, len, "%s loop: passes over %u us go to " PROF_FILE, loop, p->slow_us), len);
	o += p->pf_on ? cut(snprintf(buf + o, len - o, "; prefetch on (AVB_LOOP_PREFETCH=1), with %u us or more of the spin "
				     "left", p->pf_min_us), len - o)
		      : cut(snprintf(buf + o, len - o, "; prefetch off (AVB_LOOP_PREFETCH=0)"), len - o);
	if (prof_stats_of(p) != NULL) {
		// a measured window says the diagnostics' setting in its own file (#179 R1)
		o += cut(snprintf(buf + o, len - o, "; stats on (AVB_LOOP_STATS=1), diagnostics %s",
				  env_is_1("AVB_DIAGNOSTICS") ? "on (AVB_DIAGNOSTICS=1)" : "off (AVB_DIAGNOSTICS not 1)"), len - o);
	}
	return o;
}

size_t prof_summary(const struct loop_prof *p, const char *loop, const struct prof_sum *s, char *buf, size_t len)
{
	if (len == 0u) {
		return 0;
	}
	size_t o = cut(snprintf(buf, len, "%s prof: %" PRIu64 " passes, over %u us %" PRIu64 ", 100 us %" PRIu64 ", 150 us %" PRIu64,
				loop, s->passes, p->slow_us, s->over[0], s->over[1], s->over[2]), len);
	if (s->cycle_ticks > 0u) {
		o += cut(snprintf(buf + o, len - o, "; %.0f cycles/us", (double)s->cycles / us_of(p, s->cycle_ticks)), len - o);
	}
	if (p->pf_on) {
		o += cut(snprintf(buf + o, len - o, "; prefetch %" PRIu64 " skip %" PRIu64, s->pf_done, s->pf_skipped), len - o);
	}
	o += cut(snprintf(buf + o, len - o, "; other syscalls %" PRIu64, s->syscalls), len - o);
	o += cut(snprintf(buf + o, len - o, "; file +%" PRIu64 " lost %" PRIu64, s->written, s->lost), len - o);
	if (s->file_err != 0) {
		o += cut(snprintf(buf + o, len - o, " (%s)", strerror(s->file_err)), len - o);
	}
	return o;
}

// the loops' stats and the playouts' copy counts, by their owner; allocated only with AVB_LOOP_STATS=1, each page
// written once here, so that none is first touched on a loop's or a playout's thread
static struct {
	const struct loop_prof *of;     // NULL: free
	struct prof_stats *st;
} stats[PROF_STATS_LOOPS];
static struct {
	const void *of;
	struct prof_copy *c;
} copies[PROF_COPY_PLAYOUTS];

bool prof_stats_requested(void)
{
	return env_is_1("AVB_LOOP_STATS");
}

static void *zeroed(size_t n)
{
	void *m = malloc(n);
	if (m != NULL) {
		memset(m, 0, n);
	}
	return m;
}

struct prof_stats *prof_stats_attach(const struct loop_prof *p)
{
	struct prof_stats *st = prof_stats_of(p);
	for (unsigned i = 0; st == NULL && i < PROF_STATS_LOOPS; ++i) {
		if (stats[i].of == NULL) {
			st = zeroed(sizeof *st);
			if (st == NULL) {
				return NULL;
			}
			stats[i].st = st;
			stats[i].of = p;
		}
	}
	if (st != NULL) {
		memset(st, 0, sizeof *st);
		st->pdu_key = PROF_DID;
		st->keep_key = PROF_DID;
		st->to_key = PROF_DID;
		atomic_store_explicit(&st->spare_back, true, memory_order_relaxed);
	}
	return st;
}

struct prof_stats *prof_stats_of(const struct loop_prof *p)
{
	for (unsigned i = 0; p != NULL && i < PROF_STATS_LOOPS; ++i) {
		if (stats[i].of == p) {
			return stats[i].st;
		}
	}
	return NULL;
}

void prof_stats_detach(const struct loop_prof *p)
{
	for (unsigned i = 0; p != NULL && i < PROF_STATS_LOOPS; ++i) {
		if (stats[i].of == p) {
			stats[i].of = NULL;
			free(stats[i].st);
			stats[i].st = NULL;
		}
	}
}

// "; did pdus 3, other 0, ...": what the slow pass did, by did_names
size_t prof_did_format(const struct prof_stats *st, const struct prof_did_rec *r, char *buf, size_t o, size_t len)
{
	for (unsigned k = 0; st->did_names != NULL && k < PROF_DID && st->did_names[k] != NULL && o < len; ++k) {
		o += cut(snprintf(buf + o, len - o, "%s %s %" PRIu32, k == 0u ? "; did" : ",", st->did_names[k], r->did[k]),
			 len - o);
	}
	return o;
}

// " 1,0,0,0,0,0,0,0": PROF_IN counts, one an input
static size_t by_input(const uint64_t *v, char *buf, size_t len)
{
	size_t o = 0;
	for (unsigned i = 0; i < PROF_IN && o < len; ++i) {
		o += cut(snprintf(buf + o, len - o, "%s%" PRIu64, i == 0u ? " " : ",", v[i]), len - o);
	}
	return o;
}

// with keep_key (to_key) named: its name
static const char *key_name(const struct prof_stats *st, unsigned k)
{
	return k < PROF_DID && st->did_names != NULL ? st->did_names[k] : NULL;
}

size_t prof_rec_format(const struct loop_prof *p, const struct prof_stats *st, const char *loop,
		       const struct prof_did_rec *r, char *buf, size_t len)
{
	if (len == 0u) {
		return 0;
	}
	static const char *const where[PROF_RECS] = {"slow", "kept", "rebind", "untimed"};
	size_t o;
	if (r->kind == PROF_REC_SLOW || r->kind == PROF_REC_KEPT) {
		o = prof_format(p, loop, &r->r, buf, len);
	} else {
		o = cut(snprintf(buf, len, "%s %s", loop, r->kind < PROF_RECS ? where[r->kind] : "?"), len);
		if (r->kind == PROF_REC_REBIND && o < len) {
			// its number, and the inputs it bound again: "#3 of inputs 1,2"
			o += cut(snprintf(buf + o, len - o, " #%" PRIu64 " of inputs", r->event), len - o);
			for (unsigned i = 0, n = 0; i < 32u && o < len; ++i) {
				if (r->inputs & 1u << i) {
					o += cut(snprintf(buf + o, len - o, "%s%u", n++ == 0u ? " " : ",", i), len - o);
				}
			}
		}
		int64_t s = r->r.gptp_ns / 1000000000, ns = r->r.gptp_ns % 1000000000;
		o += cut(snprintf(buf + o, len - o, " after pass %" PRIu64 " at gPTP %" PRId64 ".%09" PRId64, r->r.pass, s,
				  ns < 0 ? -ns : ns), len - o);
	}
	o = prof_did_format(st, r, buf, o, len);
	// keep_key by input, then to_key's
	for (unsigned k = 0; k < 2u; ++k) {
		const char *key = key_name(st, k == 0u ? st->keep_key : st->to_key);
		if (key != NULL && o < len) {
			uint64_t v[PROF_IN];
			for (unsigned i = 0; i < PROF_IN; ++i) {
				v[i] = k == 0u ? r->key_in[i] : r->to_in[i];
			}
			o += cut(snprintf(buf + o, len - o, "; %s by input", key), len - o);
			o += by_input(v, buf + o, len - o);
		}
	}
	return o;
}

// " 14.25:2 14.50:1 255.75+:1": the bins that hold any, each by its lower end
static size_t bins(const uint32_t *h, char *buf, size_t len)
{
	size_t o = 0;
	for (unsigned b = 0; b < PROF_BINS && o < len; ++b) {
		if (h[b] != 0u) {
			unsigned ns = b * PROF_BIN_NS;
			o += cut(snprintf(buf + o, len - o, " %u.%02u%s:%" PRIu32, ns / 1000u, ns % 1000u / 10u,
					  b == PROF_BINS - 1u ? "+" : "", h[b]), len - o);
		}
	}
	return o;
}

size_t prof_bank_line(const struct loop_prof *p, const struct prof_stats *st, const char *loop,
		      const struct prof_bank *b, char *buf, size_t len)
{
	if (len == 0u) {
		return 0;
	}
	uint64_t binned = 0;
	for (unsigned k = 0; k < PROF_BINS; ++k) {
		binned += b->bins[PROF_BIN_TOTAL][k];
	}
	size_t o = cut(snprintf(buf, len, "%s 10 s %s#%" PRIu64 ": %" PRIu64 " passes, %" PRIu64 " binned; over %u us %"
				PRIu64 ", 100 us %" PRIu64 ", 150 us %" PRIu64 "; handoffs missed %" PRIu64 "%s; requests %"
				PRIu64 "%s; to pass %" PRIu64, loop, b->teardown ? "teardown " : "", b->seq, b->passes, binned,
				p->slow_us, b->over[0], b->over[1], b->over[2], b->missed,
				b->missed != 0u ? " (the window is invalid)" : "", b->requests,
				b->requests > 1u ? " (no pass between them: the window is longer)" : "", b->pass_end), len);
	const bool phase = st->ring_phase > 0u && st->ring_phase < PROF_PHASES;
	const char *name = !phase ? "" : p->names != NULL ? p->names[st->ring_phase] : "phase";
	o += cut(snprintf(buf + o, len - o, "; max total %" PRIu64 " ns", b->max_ns[PROF_BIN_TOTAL]), len - o);
	if (phase) {
		o += cut(snprintf(buf + o, len - o, ", %s %" PRIu64 " ns, %s over %u us %" PRIu64 " ns", name,
				  b->max_ns[PROF_BIN_PHASE], name, PROF_SUBSET_NS / 1000u, b->max_ns[PROF_BIN_SUBSET]),
			 len - o);
	}
	o += cut(snprintf(buf + o, len - o, "; total us"), len - o);
	o += bins(b->bins[PROF_BIN_TOTAL], buf + o, len - o);
	if (phase) {
		o += cut(snprintf(buf + o, len - o, "; %s us", name), len - o);
		o += bins(b->bins[PROF_BIN_PHASE], buf + o, len - o);
		o += cut(snprintf(buf + o, len - o, "; %s over %u us, us", name, PROF_SUBSET_NS / 1000u), len - o);
		o += bins(b->bins[PROF_BIN_SUBSET], buf + o, len - o);
	}
	if (phase && st->pdu_key < PROF_DID && st->did_names != NULL) {
		// each count's passes, and the sum and the sum of squares of their phase in ticks
		o += cut(snprintf(buf + o, len - o, "; %s by %s, ticks at %" PRIu64 " Hz:", name, st->did_names[st->pdu_key],
				  p->hz), len - o);
		for (unsigned k = 0; k < PROF_PDUS && o < len; ++k) {
			if (b->n[k] != 0u) {
				o += cut(snprintf(buf + o, len - o, " %u%s n %" PRIu64 " sum %" PRIu64 " sq %" PRIu64, k,
						  k == PROF_PDUS - 1u ? "+" : "", b->n[k], b->ticks[k], b->sq[k]), len - o);
			}
		}
	}
	o += cut(snprintf(buf + o, len - o, "; records slow %" PRIu64 ", kept %" PRIu64 ", rebind %" PRIu64 ", untimed %"
			  PRIu64 "; dropped slow %" PRIu64 ", kept %" PRIu64 ", rebind %" PRIu64 ", untimed %" PRIu64,
			  b->recs[PROF_REC_SLOW], b->recs[PROF_REC_KEPT], b->recs[PROF_REC_REBIND],
			  b->recs[PROF_REC_UNTIMED], b->dropped[PROF_REC_SLOW], b->dropped[PROF_REC_KEPT],
			  b->dropped[PROF_REC_REBIND], b->dropped[PROF_REC_UNTIMED]), len - o);
	const char *key = key_name(st, st->keep_key);
	if (key != NULL) {
		o += cut(snprintf(buf + o, len - o, "; %s by input counted", key), len - o);
		o += by_input(b->key_said, buf + o, len - o);
		o += cut(snprintf(buf + o, len - o, ", recorded"), len - o);
		o += by_input(b->key_recorded, buf + o, len - o);
		o += cut(snprintf(buf + o, len - o, ", dropped"), len - o);
		o += by_input(b->key_dropped, buf + o, len - o);
	}
	return o;
}

struct prof_copy *prof_copy_attach(const void *owner)
{
	struct prof_copy *c = prof_copy_of(owner);
	for (unsigned i = 0; c == NULL && i < PROF_COPY_PLAYOUTS; ++i) {
		if (copies[i].of == NULL) {
			c = zeroed(sizeof *c);
			if (c == NULL) {
				return NULL;
			}
			copies[i].c = c;
			copies[i].of = owner;
		}
	}
	if (c != NULL) {
		memset(c, 0, sizeof *c);
		c->ns_q32 = (1000000000ull << 32) / counter_hz();
	}
	return c;
}

struct prof_copy *prof_copy_of(const void *owner)
{
	for (unsigned i = 0; owner != NULL && i < PROF_COPY_PLAYOUTS; ++i) {
		if (copies[i].of == owner) {
			return copies[i].c;
		}
	}
	return NULL;
}

void prof_copy_detach(const void *owner)
{
	for (unsigned i = 0; owner != NULL && i < PROF_COPY_PLAYOUTS; ++i) {
		if (copies[i].of == owner) {
			copies[i].of = NULL;
			free(copies[i].c);
			copies[i].c = NULL;
		}
	}
}

static uint64_t copy_ns(const struct prof_copy *c, uint64_t ticks)
{
	return (uint64_t)(((unsigned __int128)ticks * c->ns_q32) >> 32);
}

void prof_copy_note(struct prof_copy *c, uint64_t ticks, uint64_t frames)
{
	bump(&c->calls, 1u);
	bump(&c->frames, frames);
	bump(&c->ticks, ticks);
	if (ticks > atomic_load_explicit(&c->max_ticks, memory_order_relaxed)) {
		atomic_store_explicit(&c->max_ticks, ticks, memory_order_relaxed);
	}
	uint64_t b = copy_ns(c, ticks) / PROF_COPY_BIN_NS;
	_Atomic uint32_t *h = &c->bins[b < PROF_COPY_BINS - 1u ? b : PROF_COPY_BINS - 1u];
	atomic_store_explicit(h, atomic_load_explicit(h, memory_order_relaxed) + 1u, memory_order_relaxed);
}

static void copy_read(const struct prof_copy *c, struct prof_copy_snap *s)
{
	s->calls = atomic_load_explicit(&c->calls, memory_order_relaxed);
	s->frames = atomic_load_explicit(&c->frames, memory_order_relaxed);
	s->ticks = atomic_load_explicit(&c->ticks, memory_order_relaxed);
	s->max_ticks = atomic_load_explicit(&c->max_ticks, memory_order_relaxed);
	for (unsigned b = 0; b < PROF_COPY_BINS; ++b) {
		s->bins[b] = atomic_load_explicit(&c->bins[b], memory_order_relaxed);
	}
}

// the upper end of the bin that holds the call of rank ceil(q * n) of the n in d, "-" for none; the last bin's lower
// end with a "+"
static void copy_rank(const uint32_t *d, uint64_t n, unsigned q_per_mille, char *buf, size_t len)
{
	uint64_t rank = (n * q_per_mille + 999u) / 1000u;
	uint64_t sum = 0;
	for (unsigned b = 0; b < PROF_COPY_BINS && rank > 0u; ++b) {
		sum += d[b];
		if (sum >= rank) {
			snprintf(buf, len, "%u%s", (b + (b == PROF_COPY_BINS - 1u ? 0u : 1u)) * PROF_COPY_BIN_NS,
				 b == PROF_COPY_BINS - 1u ? "+" : "");
			return;
		}
	}
	snprintf(buf, len, "-");
}

size_t prof_copy_say(struct prof_copy *c, const char *name, char *buf, size_t len)
{
	struct prof_copy_snap s;
	copy_read(c, &s);
	const struct prof_copy_snap *now = &s, *was = &c->was;
	uint32_t d[PROF_COPY_BINS];
	uint64_t n = 0;
	for (unsigned b = 0; b < PROF_COPY_BINS; ++b) {
		d[b] = now->bins[b] - was->bins[b];
		n += d[b];
	}
	char q[3][16];
	copy_rank(d, n, 500u, q[0], sizeof q[0]);
	copy_rank(d, n, 990u, q[1], sizeof q[1]);
	copy_rank(d, n, 999u, q[2], sizeof q[2]);
	uint64_t frames = now->frames - was->frames;
	uint64_t ns = copy_ns(c, now->ticks - was->ticks);
	size_t o = len == 0u ? 0u
			     : cut(snprintf(buf, len, "%s copy 10 s: %" PRIu64 " calls, %" PRIu64 " frames, %" PRIu64 " ns a "
					    "frame; a call's copy p50 %s ns, p99 %s, p99.9 %s, max since start %" PRIu64, name,
					    now->calls - was->calls, frames, frames > 0u ? ns / frames : 0u, q[0], q[1], q[2],
					    copy_ns(c, now->max_ticks)), len);
	c->was = s;
	return o;
}

void prof_cut_take(const struct prof_stats *st, uint64_t *was, uint64_t *lines, uint64_t *prefetches)
{
	uint64_t now = atomic_load_explicit(&st->pf_cut, memory_order_relaxed);
	uint64_t d = now - *was;
	*was = now;
	*lines = d >> 32;
	*prefetches = d & UINT32_MAX;
}

size_t prof_cut(const char *loop, uint64_t lines, uint64_t prefetches, char *buf, size_t len)
{
	if (len == 0u) {
		return 0;
	}
	return cut(snprintf(buf, len, "%s prof: prefetch cut %" PRIu64 " lines in %" PRIu64 " prefetches", loop, lines,
			    prefetches), len);
}

void prof_file_close(struct prof_file *f)
{
	if (f->fd >= 0) {
		close(f->fd);
		f->fd = -1;
	}
}

bool prof_file_line(struct prof_file *f, const char *line)
{
	char b[PROF_LINE + 1u];
	size_t n = strnlen(line, PROF_LINE);
	memcpy(b, line, n);
	return prof_file_text(f, b, n);
}

bool prof_file_text(struct prof_file *f, char *b, size_t n)
{
	b[n++] = '\n';
	if (f->fd >= 0 && f->size + n > f->max) {
		char old[256];
		prof_file_close(f);
		if ((size_t)snprintf(old, sizeof old, "%s.1", f->path) >= sizeof old || rename(f->path, old) != 0) {
			f->err = errno != 0 ? errno : ENAMETOOLONG;
			return false;
		}
	}
	if (f->fd < 0) {
		struct stat st;
		f->fd = open(f->path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
		if (f->fd < 0 || fstat(f->fd, &st) != 0) {
			f->err = errno;
			prof_file_close(f);
			return false;
		}
		f->size = (uint64_t)st.st_size;
	}
	ssize_t w = write(f->fd, b, n);
	f->size += w > 0 ? (uint64_t)w : 0u;
	f->err = w == (ssize_t)n ? 0 : w < 0 ? errno : ENOSPC;
	return f->err == 0;
}
