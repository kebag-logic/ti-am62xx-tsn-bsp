#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-mediad says the mode it runs its streams in (src/media_mode.h), once per
# start, in the log and in its media block (milan-dp's media_mode keys):
#   - -Z that cannot run the loops (here: no -x, no CPUs, no SCHED_FIFO): it
#     starts again without them in the same process, on threads, and says the
#     fallback and its reason, "options";
#   - started again by milan-bridge.sh after an earlier refusal
#     (MILAN_MEDIAD_LOOPS_REFUSED=earlier): the fallback, "earlier";
#   - no -Z: threads as configured, "none";
#   - -Z with one role (-r talker): threads, "one-role", and no start again.
# On threads a presentation time offset under 2 ms (-o), 0 included, and the
# CRF output's alone (-r crfout), is warned of once, and media_pto_short is 1;
# at 2 ms there is no warning.
# Runs in a private user and network namespace (in-netns.sh), no SCHED_FIFO.
#
# usage: run-netns-media-mode.sh <build dir>

set -e
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-media-mode.sh <build dir>}")
	exec sh "$HERE/in-turn.sh" timeout --kill-after=5s 120s sh "$HERE/in-netns.sh" sh "$0" --inside "$B"
fi
B=$2
TMP=$(mktemp -d)
DPB=/milan-dp-mode-$$; MDB=/milan-media-mode-$$
CTRLD= P=
cleanup() {
	kill $P $CTRLD 2>/dev/null || true
	wait 2>/dev/null || true
	rm -f "/dev/shm$DPB" "/dev/shm$MDB"
	rm -rf "$TMP"
}
trap cleanup EXIT

fail=0
check() { if [ "$2" = 0 ]; then echo "[PASS] $1: $3"; else echo "[FAIL] $1: $3"; fail=1; fi; }
# one page of milan-dp, kept in $page: a check compares and prints the same reading
page() { page=$("$B/milan-dp" "$DPB" "$MDB" 2>&1) || page="milan-dp exit $?: $page"; }
key() { printf '%s\n' "$page" | sed -n "s/^$1=//p"; }

ip link set lo up
ip link add veth0 address 02:00:00:00:00:01 type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
"$B/milan-ctrld" -i veth0 -e "$HERE/../config/entity.conf" -g none -n -d "$DPB" -N "$TMP/journal.bin" \
	> "$TMP/ctrld.log" 2>&1 &
CTRLD=$!

# <case> <expected why> <expected pto_short> <environment> <milan-mediad's options...>
run() {
	what=$1 why=$2 short=$3 env=$4
	shift 4
	: > "$TMP/log"
	env $env "$B/milan-mediad" -i veth0 -S 0 -P 0 -d "$DPB" -m "$MDB" "$@" 2> "$TMP/log" &
	P=$!
	i=0
	page
	while [ "$(key media_mode)" != threads ] && [ "$i" -lt 100 ]; do
		sleep 0.1; i=$((i + 1)); page
	done
	sleep 1  # ten reports more: a warning said once stays said once
	page
	got=$(key media_mode)/$(key media_mode_why)/$(key media_pto_short)
	[ "$got" != // ] || got=$page
	check "$what: media block" "$([ "$got" = "threads/$why/$short" ]; echo $?)" "$got"
	n=$(grep -c "media-mode: mode=threads why=$why: " "$TMP/log" || true)
	check "$what: the mode said once" "$([ "$n" = 1 ]; echo $?)" "$n line(s) 'media-mode: mode=threads why=$why'"
	n=$(grep -c "media-mode: mode=threads pto_ns=" "$TMP/log" || true)
	check "$what: the PTO warned of $short time(s)" "$([ "$n" = "$short" ]; echo $?)" "$n warning(s)"
	check "$what: the block names its writer" "$([ "$(key media_writer_pid)" = "$P" ]; echo $?)" \
		"media_writer_pid $(key media_writer_pid), pid $P"
	check "$what: the process milan-bridge.sh knows" "$([ "$(cat "/proc/$P/comm" 2>/dev/null)" = milan-mediad ]; \
		echo $?)" "comm $(cat "/proc/$P/comm" 2>/dev/null)"
	kill "$P"
	rc=0
	wait "$P" || rc=$?
	check "$what: SIGTERM ends it cleanly" "$([ "$rc" = 0 ]; echo $?)" "exit status $rc"
	P=
	[ "$fail" = 0 ] || sed 's/^/    /' "$TMP/log"
}

run "-Z refused at its options" options 1 "" -Z -o 1000000
n=$(grep -c "starting again without the loops" "$TMP/log" || true)
check "-Z refused at its options: started again once" "$([ "$n" = 1 ]; echo $?)" "$n restart(s)"
run "after an earlier refusal" earlier 0 MILAN_MEDIAD_LOOPS_REFUSED=earlier -o 2000000
run "threads as configured" none 1 "" -o 1500000
run "threads as configured, 2 ms" none 0 "" -o 2000000
run "a PTO of 0" none 1 "" -o 0
run "the CRF output alone" none 1 "" -r crfout -o 1000000
run "-Z with one role" one-role 0 "" -Z -r talker -o 2000000
n=$(grep -c "starting again without the loops" "$TMP/log" || true)
check "-Z with one role: not started again" "$([ "$n" = 0 ]; echo $?)" "$n restart(s)"

if [ "$fail" -ne 0 ]; then
	echo "--- milan-ctrld"; cat "$TMP/ctrld.log"
	echo "media-mode: FAIL"
	exit 1
fi
echo "media-mode: PASS"
