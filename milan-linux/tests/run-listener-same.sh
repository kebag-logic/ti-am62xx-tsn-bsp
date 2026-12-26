#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# The listener's loop with and without the media telemetry, on the same PDUs
# (test_listener_same.c): what the playout gets, and every counter, must be the
# same. On the ring and on the packet socket.
#
# usage: run-listener-same.sh <build dir>
# Exit 0 = the same, 1 = a difference, or a run without the cases it is for.

set -eu
B=${1:?usage: run-listener-same.sh <build dir>}
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

fail=0
for path in ring packet; do
	"$B/test_listener_same" "$path" > "$TMP/plain"
	"$B/test_listener_same_tm" "$path" > "$TMP/measuring"
	# early, late and lost ones, or the two agree on nothing much
	if ! grep -q ' early [1-9].* late [1-9].* mismatch [1-9].* underruns [1-9]' "$TMP/plain"; then
		echo "[FAIL] $path: the run lacks early, late, missing or cut PDUs"
		fail=1
	elif cmp -s "$TMP/plain" "$TMP/measuring"; then
		echo "[PASS] $path: the measuring listener decides as the plain one, $(grep -c write: "$TMP/plain") PDUs played"
	else
		echo "[FAIL] $path: the measuring listener (>) differs from the plain one (<)"
		diff "$TMP/plain" "$TMP/measuring" | head -n 20
		fail=1
	fi
done
exit $fail
