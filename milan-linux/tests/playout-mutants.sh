#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# The mutants of src/playout.c that DESIGN-125's tests must kill (#125). Each
# one replaces one fragment of a scratch copy of src/playout.c, and the test
# named with it must then fail; one that still passes, or that does not build,
# fails this script. The tests pass on the unchanged copy first.
# Usage: tests/playout-mutants.sh [mutant ...]   (from milan-linux/; all by default)
set -eu

ids="$*"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/playout-mutants.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
cp -r src tests config Makefile "$scratch"/
killed=0
failed=0

# The tests that kill them, unchanged first
for target in check-playout-gate check-playout-retry check-playout-gate-race; do
	if ! make -C "$scratch" O="$scratch/build" "$target" >"$scratch/base.log" 2>&1; then
		tail -20 "$scratch/base.log"
		echo "playout mutants: $target fails on the unchanged source" >&2
		exit 1
	fi
done

mutant() {
	local id="$1" target="$2"
	if [ -n "$ids" ]; then
		case " $ids " in
		*" $id "*) ;;
		*) cat >/dev/null; return 0 ;;
		esac
	fi
	cp src/playout.c "$scratch/src/playout.c"
	if ! python3 -c '
import sys
from pathlib import Path
path, ident = Path(sys.argv[1]), sys.argv[2]
text = sys.stdin.read()
old, new = text.split("\n----\n")
new = new[:-1] if new.endswith("\n") else new
source = path.read_text()
if source.count(old) != 1:
    sys.exit(f"mutant {ident}: fragment not found exactly once")
path.write_text(source.replace(old, new, 1))
' "$scratch/src/playout.c" "$id"; then
		failed=$((failed + 1))
		return 0
	fi
	if make -C "$scratch" O="$scratch/build-$id" "$target" >"$scratch/$id.log" 2>&1; then
		printf 'mutant %s: SURVIVED %s\n' "$id" "$target"
		failed=$((failed + 1))
	elif grep -qE '\.c:[0-9]+:[0-9]+: error:' "$scratch/$id.log"; then
		printf 'mutant %s: does not build\n' "$id"
		grep -m3 -E 'error:' "$scratch/$id.log"
		failed=$((failed + 1))
	else
		killed=$((killed + 1))
		line=$(grep -m1 -E '^FAIL|\[FAIL\]|ThreadSanitizer: data race|waited 5 s' "$scratch/$id.log" || :)
		printf 'mutant %s: killed by %s: %s\n' "$id" "$target" "${line:-(no matching line)}"
	fi
}

# --- the mutants (DESIGN-125 §8) ---
# 1: the placement without the quiet check
mutant 1 check-playout-gate <<'M'
		if (!running && !gate_quiet(p)) {
----
		if (!running && 0 && !gate_quiet(p)) {
M
# 1t: the same, under ThreadSanitizer
mutant 1t check-playout-gate-race <<'M'
		if (!running && !gate_quiet(p)) {
----
		if (!running && 0 && !gate_quiet(p)) {
M
# 2: no V
mutant 2 check-playout-gate <<'M'
	if (atomic_load_explicit(&p->gate, memory_order_seq_cst) != g) {
----
	if (false) {
M
# 3: V checks the open bit only
mutant 3 check-playout-gate <<'M'
	if (atomic_load_explicit(&p->gate, memory_order_seq_cst) != g) {
----
	if ((atomic_load_explicit(&p->gate, memory_order_seq_cst) & 1u) != (g & 1u)) {
M
# 4: busy = 0 moved before the span's wipe
mutant 4 check-playout-gate <<'M'
	int64_t after = atomic_load_explicit(&p->next, memory_order_seq_cst);
	for (int64_t g = f > next + (int64_t)playout_guard(&p->cfg) ? f : next + (int64_t)playout_guard(&p->cfg);
	     g < after && g < end; ++g) {
		memset(&p->ring[(size_t)((uint64_t)g & (p->ring_frames - 1u)) * ch + off], 0, sizeof(int32_t) * n);
		written--;
	}
	*from = written > 0 ? end - written : end;
	return written;
}

long playout_write_span(struct playout *p, int64_t f, unsigned off, unsigned n, unsigned stride,
			const int32_t *samples, unsigned frames, int64_t *from)
{
	*from = f;
	if (!enter(p)) {
		return -1;
	}
	long written = span(p, f, off, n, stride, samples, frames, from);
	leave(p);
----
	int64_t after = atomic_load_explicit(&p->next, memory_order_seq_cst);
	atomic_store_explicit(&p->busy, 0, memory_order_release);
	for (int64_t g = f > next + (int64_t)playout_guard(&p->cfg) ? f : next + (int64_t)playout_guard(&p->cfg);
	     g < after && g < end; ++g) {
		memset(&p->ring[(size_t)((uint64_t)g & (p->ring_frames - 1u)) * ch + off], 0, sizeof(int32_t) * n);
		written--;
	}
	*from = written > 0 ? end - written : end;
	return written;
}

long playout_write_span(struct playout *p, int64_t f, unsigned off, unsigned n, unsigned stride,
			const int32_t *samples, unsigned frames, int64_t *from)
{
	*from = f;
	if (!enter(p)) {
		return -1;
	}
	long written = span(p, f, off, n, stride, samples, frames, from);
M
# 4t: busy = 0 moved before the routed wipe
mutant 4t check-playout-gate-race <<'M'
	int64_t after = atomic_load_explicit(&p->next, memory_order_seq_cst);
	for (int64_t g = f > next + (int64_t)playout_guard(&p->cfg) ? f : next + (int64_t)playout_guard(&p->cfg);
	     g < after && g < f + (int64_t)frames && g < next + (int64_t)p->ring_frames; ++g) {
		int32_t *cell = &p->ring[(size_t)((uint64_t)g & (p->ring_frames - 1u)) * ch];
		for (unsigned r = 0; r < n_routes; ++r)
			if (routes[r].channel < n && routes[r].out < ch)
				cell[routes[r].out] = 0;
		late++;
		written--;
	}
	return (struct routed){written, late, over, next};
}

long playout_write_record(struct playout *p, unsigned path, int64_t f, const struct playout_route *routes,
			unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames, struct media_trace_record *trace)
{
	if (!enter(p)) {
		if (trace) {
			trace->word[6] = MEDIA_TRACE_IDLE;
			trace->word[8] = (uint64_t)-1;
			media_trace_note(path, trace);
		}
		return -1;
	}
	struct routed w = routed(p, path, f, routes, n_routes, n, samples, frames);
	leave(p);
----
	int64_t after = atomic_load_explicit(&p->next, memory_order_seq_cst);
	atomic_store_explicit(&p->busy, 0, memory_order_release);
	for (int64_t g = f > next + (int64_t)playout_guard(&p->cfg) ? f : next + (int64_t)playout_guard(&p->cfg);
	     g < after && g < f + (int64_t)frames && g < next + (int64_t)p->ring_frames; ++g) {
		int32_t *cell = &p->ring[(size_t)((uint64_t)g & (p->ring_frames - 1u)) * ch];
		for (unsigned r = 0; r < n_routes; ++r)
			if (routes[r].channel < n && routes[r].out < ch)
				cell[routes[r].out] = 0;
		late++;
		written--;
	}
	return (struct routed){written, late, over, next};
}

long playout_write_record(struct playout *p, unsigned path, int64_t f, const struct playout_route *routes,
			unsigned n_routes, unsigned n, const int32_t *samples, unsigned frames, struct media_trace_record *trace)
{
	if (!enter(p)) {
		if (trace) {
			trace->word[6] = MEDIA_TRACE_IDLE;
			trace->word[8] = (uint64_t)-1;
			media_trace_note(path, trace);
		}
		return -1;
	}
	struct routed w = routed(p, path, f, routes, n_routes, n, samples, frames);
M
# 5: busy = 0 relaxed
mutant 5 check-playout-gate-race <<'M'
static void leave(struct playout *p)
{
	atomic_store_explicit(&p->busy, 0, memory_order_release);
----
static void leave(struct playout *p)
{
	atomic_store_explicit(&p->busy, 0, memory_order_relaxed);
M
# 6: the quiet load relaxed
mutant 6 check-playout-gate-race <<'M'
	return atomic_load_explicit(&p->busy, memory_order_seq_cst) == 0;
----
	return atomic_load_explicit(&p->busy, memory_order_relaxed) == 0;
M
# 7: the gate opened before the prime
mutant 7 check-playout-gate <<'M'
			atomic_store_explicit(&p->next, w, memory_order_release);
			int64_t end = media_clock_frame_at(&clock, now + c->in_flight_ns + c->queue_ns - c->post_ns);
			(void)take(p, snk, w, end, &rep);
			w = end > w ? end : w;
			snk->start(snk);
			halted = false;
			pitch_owed = true;
			gate_open(p, &gen);
----
			gate_open(p, &gen);
			atomic_store_explicit(&p->next, w, memory_order_release);
			int64_t end = media_clock_frame_at(&clock, now + c->in_flight_ns + c->queue_ns - c->post_ns);
			(void)take(p, snk, w, end, &rep);
			w = end > w ? end : w;
			snk->start(snk);
			halted = false;
			pitch_owed = true;
M
# 8: the stop clears the ring
mutant 8 check-playout-retry <<'M'
				snk->stop(snk);
				halted = true;
			}
			if (pitch_owed) {
----
				snk->stop(snk);
				halted = true;
				memset(p->ring, 0, sizeof(int32_t) * p->ring_frames * c->channels);
			}
			if (pitch_owed) {
M
# 9: no count of the stops in demand
mutant 9 check-playout-retry <<'M'
	uint64_t stops = (d >> 32) + (n <= 0);
----
	uint64_t stops = (d >> 32);
M
# 10: the count and the stops from two loads
mutant 10 check-playout-gate <<'M'
		const bool listening = (int32_t)(uint32_t)demand > 0;

----
		const bool listening = (int32_t)(uint32_t)demand > 0;
		demand = atomic_load_explicit(&p->demand, memory_order_acquire);

M
# 11: the hold kept across a stop
mutant 11 check-playout-retry <<'M'
			hold_until = 0;

----

M
# 12: > for >= at 1 s
mutant 12 check-playout-retry <<'M'
mono - placed_at >= ISOLATED_NS
----
mono - placed_at > ISOLATED_NS
M
# 13: the retry always at the next tick
mutant 13 check-playout-retry <<'M'
? mono : mono + BACKOFF_NS;
----
? mono : mono;
M
# 14: the failure clock on gPTP time
mutant 14 check-playout-retry <<'M'
		const int64_t mono = ts_ns(&m);
----
		const int64_t mono = gptp_now(c->clk);
M
# 15: no close on the jump exit
mutant 15 check-playout-gate <<'M'
	gate_close(p, gen);
	atomic_store_explicit(&p->running, false, memory_order_release);
	if (underrun) {
----
	if (underrun)
		gate_close(p, gen);
	atomic_store_explicit(&p->running, false, memory_order_release);
	if (underrun) {
M
# 16: no close on the underrun exit
mutant 16 check-playout-gate <<'M'
	gate_close(p, gen);
	atomic_store_explicit(&p->running, false, memory_order_release);
	if (underrun) {
----
	if (!underrun)
		gate_close(p, gen);
	atomic_store_explicit(&p->running, false, memory_order_release);
	if (underrun) {
M
# 17: no close on the stop
mutant 17 check-playout-gate <<'M'
			if (running) {
				gate_close(p, &gen);

----
			if (running) {

M
# 18: placed_at not set at a placement after a stop
mutant 18 check-playout-retry <<'M'
			placed_at = mono;
----
			if (hold_until != 0)
				placed_at = mono;
M
# 19: the stops seen not kept
mutant 19 check-playout-retry <<'M'
		stops = (uint32_t)(demand >> 32);

----

M
# 20: the placement stops the sink again
mutant 20 check-playout-retry <<'M'
			if (!halted) {
----
			if (!halted || true) {
M
# 21: the span's wipe not capped at the ring
mutant 21 check-playout-gate <<'M'
	     g < after && g < end; ++g) {
----
	     g < after && g < f + (int64_t)frames; ++g) {
M
# 21r: the routed wipe not capped at the ring
mutant 21r check-playout-gate <<'M'
	     g < after && g < f + (int64_t)frames && g < next + (int64_t)p->ring_frames; ++g) {
----
	     g < after && g < f + (int64_t)frames; ++g) {
M
# 22: diag_tags not reset at the placement
mutant 22 check-playout-retry <<'M'
			if (p->diag_tags) {
				// the frames cleared
----
			if (false) {
				// the frames cleared
M
# 23: no publication on a failure
mutant 23 check-playout-retry <<'M'
	rep->locked = 0;
	live_update(p, rep);
----
	rep->locked = 0;
M
# 24: no demand: continue only on the stop's tick
mutant 24 check-playout-retry <<'M'
			live_update(p, &rep);
		}
		stops = (uint32_t)(demand >> 32);
		idle = !listening;
		if (idle) {
			continue;
		}

----
			live_update(p, &rep);
			if (!listening) {
				stops = (uint32_t)(demand >> 32);
				idle = true;
				continue;
			}
		}
		stops = (uint32_t)(demand >> 32);
		idle = !listening;

M
# 25: the pitch posted on a failure exit
mutant 25 check-playout-retry <<'M'
	snk->stop(snk);
	if (!underrun) {
----
	snk->stop(snk);
	snk->set_pitch(snk, 1000000);
	if (!underrun) {
M

printf 'playout mutants: %s killed, %s failed\n' "$killed" "$failed"
[ "$failed" -eq 0 ]
