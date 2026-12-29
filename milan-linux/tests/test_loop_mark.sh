#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# tests/loop_mark.sh against a stand-in for the looping peer: a shell that
# logs milan-mediad's SIGUSR1 report (after DELAY s), or ignores SIGUSR1,
# beside older lines and a periodic "loop:" line (#150).
# usage: tests/test_loop_mark.sh
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/loop_mark.sh"
TMP=$(mktemp -d)
trap 'kill $PEER 2>/dev/null; rm -rf "$TMP"' EXIT
fails=0
check() { if [ "$2" = "$3" ]; then echo "[PASS] $1"; else echo "[FAIL] $1: got '$2', want '$3'"; fails=$((fails + 1)); fi; }
# a peer: answers SIGUSR1 with a report after $2 s, or ignores it ("ignore")
peer() {
	sh -c 'log=$1 delay=$2
		report() { sleep "$delay"; printf "MEDIA_DIAG v=1 path=0\ngPTP rate +0.000 ppm\nloop: delay 960 frames | level 900, at least 800 since the last report | 0 frames of silence once begun (ran dry), 0 dropped (full)\n" >> "$log"; }
		if [ "$delay" = ignore ]; then trap "" USR1; else trap report USR1; fi
		while :; do sleep 0.05; done' sh "$1" "$2" &
	PEER=$!
	sleep 0.2
}
old() { printf 'MEDIA_DIAG v=1 path=0\ngPTP rate +0.000 ppm\nloop: delay 960 frames | level 1, at least 1 since the last report\nloop: delay 960 frames | level 2, at least 2 since the last report\n' > "$1"; }

# its own report, after two older lines
old "$TMP/a.log"; peer "$TMP/a.log" 0
check "the mark is its own report's line, after older ones" "$(loop_mark "$TMP/a.log" "$PEER")" 3
kill $PEER

# no report: an older line and a periodic one during the wait stand in for nothing
old "$TMP/b.log"; peer "$TMP/b.log" ignore
( sleep 0.3; echo "loop: delay 960 frames | level 3, at least 3 since the last report" >> "$TMP/b.log" ) &
check "no report: 0, whatever else was logged" "$(loop_mark "$TMP/b.log" "$PEER" 10)" 0
wait $!; kill $PEER

# a late report, a periodic line logged before it
old "$TMP/c.log"; peer "$TMP/c.log" 1
( sleep 0.3; echo "loop: delay 960 frames | level 3, at least 3 since the last report" >> "$TMP/c.log" ) &
check "a late report: its own line, not the periodic one before it" "$(loop_mark "$TMP/c.log" "$PEER")" 4
wait $!; kill $PEER

# loop_lines never reads a line 0
check "loop_lines from 0 is empty" "$(loop_lines "$TMP/c.log" 0 2)" ""
check "loop_lines 3 to 4" "$(loop_lines "$TMP/c.log" 3 4 | wc -l)" 2

[ "$fails" -eq 0 ] && echo "test_loop_mark: PASS" || { echo "test_loop_mark: FAIL ($fails)"; exit 1; }
