#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# The mutants of src/playout.c, of the listener's use of it and of the jack's rate converter before
# it, that #125's, #151's, #179's and #400's tests must kill. Each one replaces fragments of a
# scratch copy of one file. It is killed only if its test
# builds, then fails with the evidence named with it: the [FAIL] line of the
# case that must catch it (exit 1), or a ThreadSanitizer data race between the
# two functions named (exit 66). A mutant that does not build, or whose test
# passes, crashes, runs past TIMEOUT seconds or fails without that evidence,
# fails this script. The tests pass on the unchanged copy first.
# Usage: tests/playout-mutants.sh [--self-test] [mutant ...]   (from milan-linux/; all by default)
#   --self-test: the runner's own mutants instead, each of which it must count as failed
set -eu

self_test=false
if [ "${1:-}" = --self-test ]; then
	self_test=true
	shift
fi
ids="$*"
timeout=${TIMEOUT:-300}
scratch=$(mktemp -d "${TMPDIR:-/tmp}/playout-mutants.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
cp -r src tests config Makefile "$scratch"/
killed=0
failed=0
count=0

# The tests that kill them, unchanged first (the race test with its positive control)
for target in check-playout-gate check-playout-retry check-playout-stress check-playout-gate-race check-playout-torn \
	check-playout-publish check-playout-horizon check-playout-map check-listener-rx check-playout-stretch \
	check-playout-latency; do
	if ! make -C "$scratch" O="$scratch/build" "$target" >"$scratch/base.log" 2>&1; then
		tail -20 "$scratch/base.log"
		echo "playout mutants: $target fails on the unchanged source" >&2
		exit 1
	fi
done

# mutant ID TARGET EVIDENCE [FILE] <<'M'
#   old fragment, a line "----", the new one; more pairs after a line "===="
#   EVIDENCE: line:REGEX (a line of the log, exit 1) or race:FUNCTION,FUNCTION
#   FILE: the source changed, src/playout.c by default
mutant() {
	local id="$1" target="$2" evidence="$3" file="${4:-src/playout.c}"
	local self=false
	case "$id" in x-*) self=true ;; esac
	if [ "$self" != "$self_test" ]; then
		cat >/dev/null
		return 0
	fi
	if [ -n "$ids" ]; then
		case " $ids " in
		*" $id "*) ;;
		*) cat >/dev/null; return 0 ;;
		esac
	fi
	count=$((count + 1))
	local bin="test_${target#check-}"
	bin="${bin//-/_}"
	local build="$scratch/build-$id" log="$scratch/$id.log"
	cp src/playout.c src/listener.c src/asrc.c "$scratch/src/"
	if ! python3 -c '
import sys
from pathlib import Path
path, ident = Path(sys.argv[1]), sys.argv[2]
source = path.read_text()
for pair in sys.stdin.read().split("\n====\n"):
    old, new = pair.split("\n----\n")
    new = new.removesuffix("\n")
    if source.count(old) != 1:
        sys.exit(f"mutant {ident}: fragment not found exactly once: {old.splitlines()[0]!r}")
    source = source.replace(old, new, 1)
path.write_text(source)
' "$scratch/$file" "$id"; then
		failed=$((failed + 1))
		return 0
	fi
	if ! make -C "$scratch" O="$build" "$build/$bin" >"$log" 2>&1; then
		printf 'mutant %s: FAILED, does not build: %s\n' "$id" "$(grep -m1 -E ': error:|undefined reference' "$log" || tail -1 "$log")"
		failed=$((failed + 1))
		return 0
	fi
	local rc=0
	{ timeout "$timeout" "$build/$bin" >"$log" 2>&1 || rc=$?; } 2>/dev/null
	local why="" line=""
	case "$rc" in
	0) why="SURVIVED $target" ;;
	124) why="FAILED, $bin ran past ${timeout} s" ;;
	*)
		if [ "$rc" -ge 128 ]; then
			why="FAILED, $bin died of signal $((rc - 128))"
		fi
		;;
	esac
	if [ -z "$why" ]; then
		case "$evidence" in
		line:*)
			line=$(grep -m1 -E "${evidence#line:}" "$log" || :)
			if [ "$rc" -ne 1 ] || [ -z "$line" ]; then
				why="FAILED without its evidence (exit $rc, no line matching ${evidence#line:})"
			fi
			;;
		race:*)
			local a="${evidence#race:}"
			local b="${a#*,}"
			a="${a%,*}"
			line=$(grep -m1 'WARNING: ThreadSanitizer: data race' "$log" || :)
			# the report's two accesses: its stacks up to the second blank line
			local stacks
			stacks=$(awk '/WARNING: ThreadSanitizer: data race/ { on = 1 } on && /^$/ && ++blank == 2 { exit } on' "$log")
			if [ "$rc" -ne 66 ] || [ -z "$line" ] || ! grep -qE "^    #[0-9]+ $a " <<<"$stacks" ||
				! grep -qE "^    #[0-9]+ $b " <<<"$stacks"; then
				why="FAILED without its evidence (exit $rc, no data race between $a and $b)"
			else
				line="$line, $a against $b"
			fi
			;;
		esac
	fi
	if [ -n "$why" ]; then
		printf 'mutant %s: %s\n' "$id" "$why"
		grep -m2 -E '^FAIL|\[FAIL\]|ThreadSanitizer' "$log" | sed 's/^/    /' || :
		failed=$((failed + 1))
	else
		killed=$((killed + 1))
		printf 'mutant %s: killed by %s: %s\n' "$id" "$target" "$line"
	fi
}

# --- the runner's own (--self-test): each must count as failed ---
# a link error
mutant x-link check-playout-gate 'line:^\[FAIL\] B1 ' <<'M'
static void leave(struct playout *p)
{
----
void playout_no_such_function(void);
static void leave(struct playout *p)
{
	playout_no_such_function();
M
# a crash, not an assertion
mutant x-crash check-playout-retry 'line:^\[FAIL\] S2 ' <<'M'
	struct playout *p = arg;
	const struct playout_cfg *c = &p->cfg;
----
	struct playout *p = arg;
	const struct playout_cfg *c = &p->cfg;
	abort();
M
# a real mutant (1), failing a case other than the one named
mutant x-wrong check-playout-gate 'line:^\[FAIL\] S99 ' <<'M'
		if (!running && !gate_quiet(p)) {
----
		if (!running && 0 && !gate_quiet(p)) {
M
# a real race (1t), between functions other than those named
mutant x-race check-playout-gate-race 'race:skip,take' <<'M'
		if (!running && !gate_quiet(p)) {
----
		if (!running && 0 && !gate_quiet(p)) {
M
# no change to what runs
mutant x-same check-playout-gate 'line:^\[FAIL\] B1 ' <<'M'
#define CHUNK 64u                       // frames written to the PCM at once
----
#define CHUNK 64u                       // frames written to the PCM at once (unchanged)
M

# --- the mutants (#125), each with the case that must catch it ---
# 1: the placement without the quiet check
mutant 1 check-playout-gate 'line:^\[FAIL\] B1 ' <<'M'
		if (!running && !gate_quiet(p)) {
----
		if (!running && 0 && !gate_quiet(p)) {
M
# 1t: the same, under ThreadSanitizer: a write's cells against the clear
mutant 1t check-playout-gate-race 'race:(span|routed),playout_main' <<'M'
		if (!running && !gate_quiet(p)) {
----
		if (!running && 0 && !gate_quiet(p)) {
M
# 2: no V
mutant 2 check-playout-gate 'line:^\[FAIL\] B1 .* paused at P2 ' <<'M'
	if (atomic_load_explicit(&p->gate, memory_order_seq_cst) != g) {
----
	if (false) {
M
# 3: V checks the open bit only
mutant 3 check-playout-gate 'line:^\[FAIL\] B2\((a|c)\) ' <<'M'
	if (atomic_load_explicit(&p->gate, memory_order_seq_cst) != g) {
----
	if ((atomic_load_explicit(&p->gate, memory_order_seq_cst) & 1u) != (g & 1u)) {
M
# 5: busy = 0 relaxed
mutant 5 check-playout-gate-race 'race:(span|routed),playout_main' <<'M'
static void leave(struct playout *p)
{
	atomic_store_explicit(&p->busy, 0, memory_order_release);
----
static void leave(struct playout *p)
{
	atomic_store_explicit(&p->busy, 0, memory_order_relaxed);
M
# 6: the quiet load relaxed
mutant 6 check-playout-gate-race 'race:(span|routed),playout_main' <<'M'
	return atomic_load_explicit(&p->busy, memory_order_seq_cst) == 0;
----
	return atomic_load_explicit(&p->busy, memory_order_relaxed) == 0;
M
# 7: the gate opened before the prime, just after the position
mutant 7 check-playout-gate 'line:^\[FAIL\] B3 ' <<'M'
			atomic_store_explicit(&p->next, w, memory_order_release);
----
			atomic_store_explicit(&p->next, w, memory_order_release);
			gate_open(p, &gen);
====
			pitch_owed = true;
			gate_open(p, &gen);
----
			pitch_owed = true;
M
# 8: the stop clears the ring
mutant 8 check-playout-retry 'line:^\[FAIL\] B5 ' <<'M'
				running = false;
				halt(snk, &rep, &halted);
			}
----
				running = false;
				halt(snk, &rep, &halted);
				memset(p->ring, 0, sizeof(int32_t) * p->ring_frames * c->channels);
			}
M
# 9: no count of the stops in demand
mutant 9 check-playout-retry 'line:^\[FAIL\] B2 a rebind ' <<'M'
	uint64_t stops = (d >> 32) + (n <= 0);
----
	uint64_t stops = (d >> 32);
M
# 10: the count and the stops from two loads
mutant 10 check-playout-gate 'line:^\[FAIL\] B2 the demand read once a tick' <<'M'
		const bool listening = (int32_t)(uint32_t)demand > 0;

----
		const bool listening = (int32_t)(uint32_t)demand > 0;
		demand = atomic_load_explicit(&p->demand, memory_order_acquire);

M
# 11: the hold kept across a stop
mutant 11 check-playout-retry 'line:^\[FAIL\] S3 ' <<'M'
			hold_until = 0;

----

M
# 12: > for >= at 1 s
mutant 12 check-playout-retry 'line:^\[FAIL\] S2 a failure 1000 ms ' <<'M'
mono - placed_at >= ISOLATED_NS
----
mono - placed_at > ISOLATED_NS
M
# 13: the retry always at the next tick
mutant 13 check-playout-retry 'line:^\[FAIL\] S1b ' <<'M'
? mono : mono + BACKOFF_NS;
----
? mono : mono;
M
# 13d: the isolated retry due a little later: still the next tick, so only
# the direct call sees it
mutant 13d check-playout-retry 'line:^\[FAIL\] S0 ' <<'M'
? mono : mono + BACKOFF_NS;
----
? mono + 100000 : mono + BACKOFF_NS;
M
# 14: the failure clock on gPTP time (the tick grid stays monotonic)
mutant 14 check-playout-retry 'line:^\[FAIL\] S6 ' <<'M'
		if (!running && mono < hold_until) {
----
		if (!running && gptp_now(c->clk) < hold_until) {
====
			failed(p, snk, &gen, &rep, &halted, true, mono, placed_at, &hold_until);
----
			failed(p, snk, &gen, &rep, &halted, true, gptp_now(c->clk), placed_at, &hold_until);
====
				failed(p, snk, &gen, &rep, &halted, false, mono, placed_at, &hold_until);
----
				failed(p, snk, &gen, &rep, &halted, false, gptp_now(c->clk), placed_at, &hold_until);
====
			placed_at = mono;
----
			placed_at = gptp_now(c->clk);
M
# 15: no close on the jump exit
mutant 15 check-playout-gate 'line:^\[FAIL\] B8 .*a jump' <<'M'
	gate_close(p, gen);
	atomic_store_explicit(&p->running, false, memory_order_release);
	if (jump) {
----
	if (!jump)
		gate_close(p, gen);
	atomic_store_explicit(&p->running, false, memory_order_release);
	if (jump) {
M
# 16: no close on the underrun exit
mutant 16 check-playout-gate 'line:^\[FAIL\] B8 .*EPIPE' <<'M'
	gate_close(p, gen);
	atomic_store_explicit(&p->running, false, memory_order_release);
	if (jump) {
----
	if (jump)
		gate_close(p, gen);
	atomic_store_explicit(&p->running, false, memory_order_release);
	if (jump) {
M
# 17: no close on the stop
mutant 17 check-playout-gate 'line:^\[FAIL\] B8 .*a demand stop' <<'M'
			if (running) {
				gate_close(p, &gen);

----
			if (running) {

M
# 18: placed_at not set at a placement after a stop (only the first of a
# session sets it)
mutant 18 check-playout-retry 'line:^\[FAIL\] S4 ' <<'M'
			placed_at = mono;
----
			if (rep.placements == 0 || hold_until != 0)
				placed_at = mono;
M
# 19: the stops seen not kept
mutant 19 check-playout-retry 'line:^\[FAIL\] S3 ' <<'M'
		stops = (uint32_t)(demand >> 32);

----

M
# 20: the placement stops the sink again
mutant 20 check-playout-retry 'line:^\[FAIL\] S1 ' <<'M'
			if (!halted) {
----
			if (!halted || true) {
M
# 22: diag_tags not reset at the placement
mutant 22 check-playout-retry 'line:^\[FAIL\] B6 ' <<'M'
	if (p->diag_tags) {
		// the frames cleared
----
	if (false) {
		// the frames cleared
M
# 23: no publication on a failure
mutant 23 check-playout-retry 'line:^\[FAIL\] S0 ' <<'M'
	rep->locked = 0;
	live_update(p, rep);
----
	rep->locked = 0;
M
# 24: no demand: continue only on the stop's tick
mutant 24 check-playout-retry 'line:^\[FAIL\] S12 ' <<'M'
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
mutant 25 check-playout-retry 'line:^\[FAIL\] S1 ' <<'M'
	halt(snk, rep, halted);
	*hold_until
----
	halt(snk, rep, halted);
	snk->set_pitch(snk, 1000000);
	*hold_until
M
# 26: the sink's count not taken after a stop
mutant 26 check-playout-retry 'line:^\[FAIL\] S13 ' <<'M'
	snk->stop(snk);
	rep->underruns = snk->underruns;
----
	snk->stop(snk);
	(void)rep;
M
# 27: a refused span's position not f
mutant 27 check-playout-gate 'line:^FAIL .*refused: from f' <<'M'
	if (!gen) {
		return -1;
	}
	long written = span(
----
	if (!gen) {
		*from = f + 1;
		return -1;
	}
	long written = span(
M
# 28: a refused routed write returns another negative
mutant 28 check-playout-gate 'line:^FAIL .*refused \(L0' <<'M'
			media_trace_note(path, trace);
		}
		return -1;
	}
----
			media_trace_note(path, trace);
		}
		return -4;
	}
M
# 29: every other admitted span write reports a refusal: the test writes 6 frames at a time
mutant 29 check-playout-stress 'line:^test_playout_stress: FAIL.* [1-9][0-9]* calls off their gate loads' <<'M'
	long written = span(p, gen, f, off, n, stride, samples, frames, from);
	leave(p);
	return written;
----
	long written = span(p, gen, f, off, n, stride, samples, frames, from);
	leave(p);
	return f / 6 & 1 ? -1 : written;
M

# 30: every placement 17 frames (354 us) ahead of the frame it should take:
# the audio right, its time wrong
mutant 30 check-playout-retry 'line:^FAIL .* heard -?[0-9]+ us after its presentation time' <<'M'
			w = media_clock_frame_at(&clock, now + c->in_flight_ns - c->post_ns) + 1;
----
			w = media_clock_frame_at(&clock, now + c->in_flight_ns - c->post_ns) + 17;
M

# --- the mutants (#151): a frame whole or silent ---
# 31: no release fence before a run's tags (#179's A'), so nothing orders
# its cells before them
mutant 31 check-playout-publish 'race:(routed|store_adjacent),(take|take_frame)' <<'M'
	atomic_thread_fence(memory_order_release);
#if defined(__SANITIZE_THREAD__)
----
#if 0
M
# 32: the take's load of a commit relaxed
mutant 32 check-playout-publish 'race:routed,(take|take_frame)' <<'M'
		if (atomic_load_explicit(&c->tag, memory_order_acquire) != frame) {
----
		if (atomic_load_explicit(&c->tag, memory_order_relaxed) != frame) {
M
# 33: the fence before the run's cells and outputs, not after them
mutant 33 check-playout-publish 'race:(routed|store_adjacent),(take|take_frame)' <<'M'
	int64_t g = e.lo;
	while (g < e.hi) {
		const int64_t ring_end = g + (int64_t)(p->ring_frames - slot(p, g));
		const int64_t end = e.hi < ring_end ? e.hi : ring_end;
		int32_t *cell = &p->ring[slot(p, g) * ch + out];
----
	publish_fence(p, row, e);
	int64_t g = e.lo;
	while (g < e.hi) {
		const int64_t ring_end = g + (int64_t)(p->ring_frames - slot(p, g));
		const int64_t end = e.hi < ring_end ? e.hi : ring_end;
		int32_t *cell = &p->ring[slot(p, g) * ch + out];
====
	publish_fence(p, row, e);
	store_tags(p, row, e);
}
----
	store_tags(p, row, e);
}
M
# 34: no row horizon: a repeat on other outputs of the row commits again
mutant 34 check-playout-torn 'line:^\[FAIL\] B1b ' <<'M'
	int64_t h = p->wl_row[row];
----
	(void)row;
	int64_t h = INT64_MIN;
M
# 35: the row's horizon only, none an output
mutant 35 check-playout-torn 'line:^\[FAIL\] B2a ' <<'M'
		h = o > h ? o : h;
----
		(void)o;
M
# 36: the far bound a ring past next, not past done
mutant 36 check-playout-torn 'line:^\[FAIL\] B3 ' <<'M'
	int64_t hi = done + (int64_t)p->ring_frames;
----
	(void)done;
	int64_t hi = next + (int64_t)p->ring_frames;
M
# 37: no far bound
mutant 37 check-playout-torn 'line:^\[FAIL\] B3 ' <<'M'
	int64_t hi = done + (int64_t)p->ring_frames;
----
	(void)done;
	int64_t hi = INT64_MAX;
M
# 38: skip() clears the cells it drops
mutant 38 check-playout-publish 'race:skip,routed' <<'M'
static void skip(struct playout *p, int64_t to)
{
----
static void skip(struct playout *p, int64_t to)
{
	for (int64_t g = atomic_load_explicit(&p->next, memory_order_relaxed); g < to; ++g)
		memset(&p->ring[slot(p, g) * p->cfg.channels], 0, sizeof(int32_t) * p->cfg.channels);
M
# 39: the writer's wipe of the frames claimed during its copy kept
mutant 39 check-playout-publish 'race:routed,(take|take_frame)' <<'M'
	long written = first < e.hi ? (long)(e.hi - first) : 0;
	late += (unsigned)(e.hi - e.lo - written);
----
	long written = first < e.hi ? (long)(e.hi - first) : 0;
	late += (unsigned)(e.hi - e.lo - written);
	for (int64_t g = e.lo; g < first && g < e.hi; ++g)
		for (unsigned r = 0; r < n_routes; ++r)
			if (routes[r].channel < n && routes[r].out < p->cfg.channels)
				p->ring[slot(p, g) * p->cfg.channels + routes[r].out] = 0;
M
# 40: the take still clears the cells it copied
mutant 40 check-playout-torn 'line:^\[FAIL\] A2 ' <<'M'
			take_frame(p, &buf[n * ch], from + (int64_t)n);
----
			take_frame(p, &buf[n * ch], from + (int64_t)n);
			memset(&p->ring[slot(p, from + (int64_t)n) * ch], 0, sizeof(int32_t) * ch);
M
# 41: the jack's inputs on one row, by routes or by map
mutant 41 check-playout-torn 'line:^\[FAIL\] J ' <<'M'
	row = row < MILAN_MEDIA_MAX_AAF ? row : PLAYOUT_ROW_UNTAGGED;
	return record_routes(
----
	row = PLAYOUT_ROW_UNTAGGED;
	return record_routes(
====
	row = row < MILAN_MEDIA_MAX_AAF ? row : PLAYOUT_ROW_UNTAGGED;
	return record_map(
----
	row = PLAYOUT_ROW_UNTAGGED;
	return record_map(
M
# 41b: the jack's inputs by map on one row
mutant 41b check-playout-map 'line:^\[FAIL\] M5 ' <<'M'
	row = row < MILAN_MEDIA_MAX_AAF ? row : PLAYOUT_ROW_UNTAGGED;
	return record_map(
----
	row = PLAYOUT_ROW_UNTAGGED;
	return record_map(
M
# 42: done not advanced by skip()
mutant 42 check-playout-torn 'line:^\[FAIL\] K ' <<'M'
	atomic_store_explicit(&p->next, to, memory_order_seq_cst);
	atomic_store_explicit(&p->done, to, memory_order_release);
----
	atomic_store_explicit(&p->next, to, memory_order_seq_cst);
M
# 43: the outputs from the routes, not those the copy stored
mutant 43 check-playout-torn 'line:^\[FAIL\] B2b ' <<'M'
		if (routes[r].channel < n && routes[r].out < ch) {
			mask |= 1ull << routes[r].out;
----
		if (routes[r].out < ch) {
			mask |= 1ull << routes[r].out;
M
# 43b: the mask of the row's latest frame, not the one stored with this frame
mutant 43b check-playout-torn 'line:^\[FAIL\] B2b ' <<'M'
		uint64_t m = c->mask;
----
		uint64_t m = p->commits[(size_t)row * p->ring_frames + slot(p, p->wl_row[row])].mask;
M
# 44: the commits not reset at the placement
mutant 44 check-playout-torn 'line:^\[FAIL\] P ' <<'M'
		atomic_store_explicit(&p->commits[i].tag, INT64_MIN, memory_order_relaxed);
----
				(void)i;
M
# 45: the horizons kept across a placement
mutant 45 check-playout-torn 'line:^\[FAIL\] P ' <<'M'
	if (gen != p->wl_gen) {
----
	if (p->wl_gen == 0) {
M

# 46: the take's done stored relaxed, so its copy is ordered before no reuse
mutant 46 check-playout-publish 'race:routed,(take|take_frame)' <<'M'
		atomic_store_explicit(&p->done, from + (int64_t)n, memory_order_release);
----
		atomic_store_explicit(&p->done, from + (int64_t)n, memory_order_relaxed);
M
# 47: the routed write's done loaded relaxed
mutant 47 check-playout-publish 'race:routed,(take|take_frame)' <<'M'
	int64_t done = atomic_load_explicit(&p->done, memory_order_acquire);
	struct run e = eligible(p, gen, row, mask, f, frames, next, done);
----
	int64_t done = atomic_load_explicit(&p->done, memory_order_relaxed);
	struct run e = eligible(p, gen, row, mask, f, frames, next, done);
M
# 48: the span's done loaded relaxed
mutant 48 check-playout-publish 'race:span,(take|take_frame)' <<'M'
	int64_t done = atomic_load_explicit(&p->done, memory_order_acquire);
	struct run e = eligible(p, gen, PLAYOUT_ROW_UNTAGGED, mask, f, frames, next, done);
----
	int64_t done = atomic_load_explicit(&p->done, memory_order_relaxed);
	struct run e = eligible(p, gen, PLAYOUT_ROW_UNTAGGED, mask, f, frames, next, done);
M
# 49: the span's horizons not advanced
mutant 49 check-playout-torn 'line:^\[FAIL\] A3b ' <<'M'
	committed(p, PLAYOUT_ROW_UNTAGGED, mask, e);
----
M

# --- the mutants (#179): the horizons' short path ---
# 50: an output another row wrote stays the row's own
mutant 50 check-playout-horizon 'line:^\[FAIL\] H2 ' <<'M'
		p->wl_own[r] &= ~mask;
----
		(void)r;
M
# 51: a write that stored nothing takes its outputs
mutant 51 check-playout-horizon 'line:^\[FAIL\] H3 ' <<'M'
	if (e.lo == e.hi) {
		return;
	}
	p->wl_row[row] = e.hi - 1;
----
	if (e.lo == e.hi) {
		for (unsigned r = 0; r < PLAYOUT_ROWS; ++r) {
			p->wl_own[r] &= ~mask;
		}
		p->wl_own[row] |= mask;
		p->wl_last[row] = mask;
		return;
	}
	p->wl_row[row] = e.hi - 1;
M
# 52: a write that stored nothing counts as the row's last
mutant 52 check-playout-horizon 'line:^\[FAIL\] H4 ' <<'M'
	if (e.lo == e.hi) {
		return;
	}
	p->wl_row[row] = e.hi - 1;
----
	if (e.lo == e.hi) {
		p->wl_last[row] = mask;
		return;
	}
	p->wl_row[row] = e.hi - 1;
M
# 53: the outputs a row owns kept across a placement. No frame shows it (every
# horizon restarts, so an owner's is no different): the test reads the state
mutant 53 check-playout-horizon 'line:^FAIL .* H5 .*: row 1 still owns ' <<'M'
		p->wl_own[r] = 0;
----
M
# 54: a repeat does not look at the generation
mutant 54 check-playout-horizon 'line:^FAIL .* H5 .* credited 0, not 6' <<'M'
	if (gen != p->wl_gen) {
----
	if (gen != p->wl_gen && !repeats(p, row, mask)) {
M
# 55: any outputs the row owns count as a repeat, not its last alone
mutant 55 check-playout-horizon 'line:^\[FAIL\] H6 ' <<'M'
	return mask == p->wl_last[row] && (mask & ~p->wl_own[row]) == 0;
----
	return (mask & ~p->wl_own[row]) == 0;
M
# 56: the row's horizon given to every output it owns, not its last alone
mutant 56 check-playout-horizon 'line:^\[FAIL\] H7 ' <<'M'
		for (uint64_t m = p->wl_last[r] & p->wl_own[r]; m != 0; m &= m - 1u) {
----
		for (uint64_t m = p->wl_own[r]; m != 0; m &= m - 1u) {
M
# 57: the outputs behind never brought up to date
mutant 57 check-playout-horizon 'line:^\[FAIL\] H8 ' <<'M'
	settle(p);
	for (uint64_t m = mask;
----
	(void)settle;
	for (uint64_t m = mask;
M

# --- the mutants (#179): the map prepared once a change ---
# 58: a map's outputs and adjacency taken for any n and any playout (#179)
mutant 58 check-playout-map 'line:^\[FAIL\] M2 ' <<'M'
	if (m->n == n && m->ch == p->cfg.channels) {
----
	if (true) {
M
# 59: a map prepared for other channels taken
mutant 59 check-playout-map 'line:^\[FAIL\] M3 ' <<'M'
	if (m->n == n && m->ch == p->cfg.channels) {
----
	if (m->n == n) {
M
# 60: a map prepared for another n taken
mutant 60 check-playout-map 'line:^\[FAIL\] M2 ' <<'M'
	if (m->n == n && m->ch == p->cfg.channels) {
----
	if (m->ch == p->cfg.channels) {
M
# 61: the listener does not prepare the maps after a change of the routes
mutant 61 check-listener-rx 'line:^\[FAIL\] the maps after a change' src/listener.c <<'M'
	prepare_maps(c, st, n);
	unsigned sel[LOOPBACK_CLUSTERS]
----
	unsigned sel[LOOPBACK_CLUSTERS]
M
# 62: it prepares them before the routes are in
mutant 62 check-listener-rx 'line:^\[FAIL\] the maps after a change' src/listener.c <<'M'
	for (unsigned p = 0; p < dp->n_ports && p < MILAN_DP_MAX_PORTS; ++p) {
		const struct milan_dp_map *m = &dp->input_maps[p];
		// the jack's clusters
----
	prepare_maps(c, st, n);
	for (unsigned p = 0; p < dp->n_ports && p < MILAN_DP_MAX_PORTS; ++p) {
		const struct milan_dp_map *m = &dp->input_maps[p];
		// the jack's clusters
====
	prepare_maps(c, st, n);
	unsigned sel[LOOPBACK_CLUSTERS]
----
	unsigned sel[LOOPBACK_CLUSTERS]
M

# --- the mutants (#179): a write's stretches of slots ---
# 63: a stretch goes on past the ring's end
mutant 63 check-playout-stretch 'line:^\[FAIL\] S1 .*stored outside the ring' <<'M'
		const int64_t end = e.hi < ring_end ? e.hi : ring_end;
		int32_t *cell = &p->ring[slot(p, g) * ch + out];
----
		const int64_t end = e.hi <= ring_end ? e.hi : ring_end + 1;
		int32_t *cell = &p->ring[slot(p, g) * ch + out];
M
# 73: the tags' stretch goes on past the ring's end, into the next row's records
mutant 73 check-playout-stretch 'line:^\[FAIL\] S1 ' <<'M'
		const int64_t end = e.hi < ring_end ? e.hi : ring_end;
		for (struct playout_commit *c = record_of(p, row, g); g < end; ++g, ++c) {
----
		const int64_t end = e.hi <= ring_end ? e.hi : ring_end + 1;
		for (struct playout_commit *c = record_of(p, row, g); g < end; ++g, ++c) {
M
# 74: a write whose first frames are late takes its samples from its first frame
mutant 74 check-playout-stretch 'line:^\[FAIL\] S4 ' <<'M'
			store_adjacent(p, row, routes[0].out, mask, e, &samples[(size_t)(e.lo - f) * 8]);
----
			store_adjacent(p, row, routes[0].out, mask, e, samples);
M
# 64: the next stretch takes up the cells at the ring's start, not the records
mutant 64 check-playout-stretch 'line:^\[FAIL\] S1 ' <<'M'
		struct playout_commit *c = record_of(p, row, g);
		for (; g < end;
----
		struct playout_commit *c = record_of(p, row, e.lo);
		for (; g < end;
M
# 65: each stretch from the write's first samples again
mutant 65 check-playout-stretch 'line:^\[FAIL\] S1 ' <<'M'
		for (; g < end; ++g, ++c, cell += ch, in += 8) {
			memcpy(cell, in, 8 * sizeof(*in));
----
		const int32_t *from = in;
		for (; g < end; ++g, ++c, cell += ch, from += 8) {
			memcpy(cell, from, 8 * sizeof(*in));
M
# 66: a frame's tag stored with its cells, before the fence
mutant 66 check-playout-stretch 'line:^\[FAIL\] S1 ' <<'M'
			memcpy(cell, in, 8 * sizeof(*in));
			c->mask = mask;
----
			memcpy(cell, in, 8 * sizeof(*in));
			c->mask = mask;
			atomic_store_explicit(&c->tag, g, memory_order_relaxed);
M
# 68: the tags before the fence
mutant 68 check-playout-stretch 'line:^\[FAIL\] S1 ' <<'M'
	publish_fence(p, row, e);
	store_tags(p, row, e);
}
----
	store_tags(p, row, e);
	publish_fence(p, row, e);
}
M
# 69: the routed write's fence after its tags (store_routed, the diagnostics' path)
mutant 69 check-playout-stretch 'line:^\[FAIL\] S2 ' <<'M'
	publish_fence(p, row, e);
	store_tags(p, row, e);
	if (p->diag_tags == NULL || path >= MILAN_MEDIA_MAX_AAF || n_routes == 0) {
----
	store_tags(p, row, e);
	publish_fence(p, row, e);
	if (p->diag_tags == NULL || path >= MILAN_MEDIA_MAX_AAF || n_routes == 0) {
M
# 70: a span's fence after its tags (T9)
mutant 70 check-playout-publish 'race:(span|playout_write_span),(take|take_frame)' <<'M'
		publish_fence(p, PLAYOUT_ROW_UNTAGGED, e);
		store_tags(p, PLAYOUT_ROW_UNTAGGED, e);
----
		store_tags(p, PLAYOUT_ROW_UNTAGGED, e);
		publish_fence(p, PLAYOUT_ROW_UNTAGGED, e);
M
# 71: 68 seen by ThreadSanitizer: the take acquires a tag stored before the
# fence, while the write is paused there (T8)
mutant 71 check-playout-publish 'race:(routed|store_adjacent),(take|take_frame)' <<'M'
	publish_fence(p, row, e);
	store_tags(p, row, e);
}
----
	store_tags(p, row, e);
	publish_fence(p, row, e);
}
M
# 72: 69 seen by ThreadSanitizer (T7)
mutant 72 check-playout-publish 'race:(routed|store_routed),(take|take_frame)' <<'M'
	publish_fence(p, row, e);
	store_tags(p, row, e);
	if (p->diag_tags == NULL || path >= MILAN_MEDIA_MAX_AAF || n_routes == 0) {
----
	store_tags(p, row, e);
	publish_fence(p, row, e);
	if (p->diag_tags == NULL || path >= MILAN_MEDIA_MAX_AAF || n_routes == 0) {
M
# 67: the stretches with diagnostics on too, which then lose their tags
mutant 67 check-playout-stretch 'line:^\[FAIL\] S2 ' <<'M'
	if (adjacent && p->diag_tags == NULL) {
----
	if (adjacent) {
M

# --- the mutants (#400): the sink's latency, measured after a placement and skipped ---
# 75: measured one frame too late
mutant 75 check-playout-latency 'line:^FAIL placement 1: measured 1416666 ns, want 1395833$' <<'M'
			measure = false;
			int64_t late =
----
			measure = false;
			err_lo += 1000000000 / FS;
			int64_t late =
M
# 76: the first placement's measurement published as 0, the next one right
mutant 76 check-playout-latency 'line:^FAIL placement 1: measured 0 ns, want 1395833$' <<'M'
			atomic_store_explicit(&p->latency_ns, err_lo, memory_order_relaxed);
----
			atomic_store_explicit(&p->latency_ns, rep.placements > 1 ? err_lo : 0, memory_order_relaxed);
M
# 77: one frame less skipped than published
mutant 77 check-playout-latency 'line:^FAIL placement 1: skipped 65 frames, published 66, want 66$' <<'M'
			if (late > 0) {
				skip(p, w + late);
----
			if (late > 0) {
				late--;
				skip(p, w + late);
M
# 78: half the frames skipped, and published so
mutant 78 check-playout-latency 'line:^FAIL placement 1: skipped 33 frames, published 33, want 66$' <<'M'
			atomic_store_explicit(&p->latency_ns, err_lo, memory_order_relaxed);
----
			late /= 2;
			atomic_store_explicit(&p->latency_ns, err_lo, memory_order_relaxed);
M
# 79: the converter's delay one frame too many
mutant 79 check-playout-latency 'line:^FAIL placement 1: measured 1416666 ns, want 1395833$' src/asrc.c <<'M'
	return lround(converter_held(&a->cv) + queued);
----
	return lround(converter_held(&a->cv) + queued) + 1;
M
# 80: the converter's delay without the frames it holds
mutant 80 check-playout-latency 'line:^FAIL placement 1: measured 1062500 ns, want 1395833$' src/asrc.c <<'M'
	return lround(converter_held(&a->cv) + queued);
----
	return lround(0 * converter_held(&a->cv) + queued);
M
# 81: the converter's frames counted twice
mutant 81 check-playout-latency 'line:^FAIL placement 1: measured 1729166 ns, want 1395833$' src/asrc.c <<'M'
	return lround(converter_held(&a->cv) + queued);
----
	return lround(2 * converter_held(&a->cv) + queued);
M

if $self_test; then
	printf 'playout mutants, self-test: %s of %s counted as failed, %s killed\n' "$failed" "$count" "$killed"
	[ "$failed" -eq "$count" ] && [ "$killed" -eq 0 ]
else
	printf 'playout mutants: %s killed, %s failed\n' "$killed" "$failed"
	[ "$failed" -eq 0 ]
fi
