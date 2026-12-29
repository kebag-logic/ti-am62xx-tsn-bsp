# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# The looping peer's "loop:" lines in its log (milan-mediad -K), sourced by
# tests/run-netns-roundtrip.sh and tests/test_loop_mark.sh.
#
# SIGUSR1 makes milan-mediad log a report: its MEDIA_DIAG lines, a "gPTP rate"
# line, then its "loop:" line. Every 10 s it also logs a "loop:" line alone.
# Each line's minimum level is since the line before it.
#
#   loop_mark LOG PID [TRIES]  SIGUSR1 to PID, then up to TRIES x 0.1 s (50) for
#                              that report's own "loop:" line. Prints its number
#                              among LOG's "loop:" lines, or 0 if it never came:
#                              no older or periodic line stands in for it
#   loop_lines LOG FROM TO     LOG's "loop:" lines FROM to TO (none unless
#                              1 <= FROM <= TO)
loop_mark() {
	n=$(grep -c "gPTP rate" "$1" || true)
	kill -USR1 "$2" 2>/dev/null || true
	i=0 k=0
	while [ "$i" -lt "${3:-50}" ]; do
		k=$(awk -v n="$n" '/gPTP rate/ { r++ } /loop: / { l++; if (r > n && k == 0) k = l } END { print k + 0 }' "$1")
		[ "$k" -eq 0 ] || break
		sleep 0.1
		i=$((i + 1))
	done
	echo "$k"
}
loop_lines() {
	[ "$2" -ge 1 ] && [ "$3" -ge "$2" ] && grep "loop: " "$1" | sed -n "$2,$3p" || true
}
