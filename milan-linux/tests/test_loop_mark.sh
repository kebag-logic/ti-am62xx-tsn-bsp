#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# tests/loop_mark.sh against a stand-in for the looping peer: a shell that
# answers SIGUSR1 with milan-mediad's report, with a periodic "loop:" line and
# then the report, or with the periodic line alone, beside older lines (#150).
# It writes them itself, in this order, and says when it is ready: on a busy
# machine a program can start a second late, so no step here counts on a time.
# usage: tests/test_loop_mark.sh
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/loop_mark.sh"
TMP=$(mktemp -d)
trap 'kill $PEER 2>/dev/null; rm -rf "$TMP"' EXIT
fails=0
check() { if [ "$2" = "$3" ]; then echo "[PASS] $1"; else echo "[FAIL] $1: got '$2', want '$3'"; fails=$((fails + 1)); fi; }
# a peer that answers SIGUSR1 with $2: report, late (a periodic line, then the report) or none (the periodic line alone)
peer() {
	rm -f "$TMP/ready"
	sh -c 'log=$1 answer=$2 ready=$3
		periodic() { echo "loop: delay 960 frames | level 3, at least 3 since the last report" >> "$log"; }
		report() { printf "MEDIA_DIAG v=1 path=0\ngPTP rate +0.000 ppm\nloop: delay 960 frames | level 900, at least 800 since the last report | 0 frames of silence once begun (ran dry), 0 dropped (full)\n" >> "$log"; }
		case $answer in
		report) trap report USR1 ;;
		late) trap "periodic; sleep 0.3; report" USR1 ;;
		none) trap periodic USR1 ;;
		esac
		: > "$ready"
		while :; do sleep 0.05; done' sh "$1" "$2" "$TMP/ready" &
	PEER=$!
	i=0
	until [ -e "$TMP/ready" ]; do
		[ "$i" -lt 200 ] || { echo "[FAIL] the peer did not start in 10 s"; exit 1; }
		sleep 0.05
		i=$((i + 1))
	done
}
old() { printf 'MEDIA_DIAG v=1 path=0\ngPTP rate +0.000 ppm\nloop: delay 960 frames | level 1, at least 1 since the last report\nloop: delay 960 frames | level 2, at least 2 since the last report\n' > "$1"; }

# its own report, after two older lines
old "$TMP/a.log"; peer "$TMP/a.log" report
check "the mark is its own report's line, after older ones" "$(loop_mark "$TMP/a.log" "$PEER")" 3
kill $PEER

# no report: an older line and a periodic one during the wait stand in for nothing
old "$TMP/b.log"; peer "$TMP/b.log" none
check "no report: 0, whatever else was logged" "$(loop_mark "$TMP/b.log" "$PEER" 10)" 0
kill $PEER

# a late report, a periodic line logged before it
old "$TMP/c.log"; peer "$TMP/c.log" late
check "a late report: its own line, not the periodic one before it" "$(loop_mark "$TMP/c.log" "$PEER")" 4
kill $PEER

# loop_lines never reads a line 0
check "loop_lines from 0 is empty" "$(loop_lines "$TMP/c.log" 0 2)" ""
check "loop_lines 3 to 4" "$(loop_lines "$TMP/c.log" 3 4 | wc -l)" 2

[ "$fails" -eq 0 ] && echo "test_loop_mark: PASS" || { echo "test_loop_mark: FAIL ($fails)"; exit 1; }
