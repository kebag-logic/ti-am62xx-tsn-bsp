# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# A device's counters read around capture.py's record (--handshake DIR), sourced
# by tests/run-netns-talker.sh and tests/test_record_bracket.sh (#150).
#
# milan-mediad's talker publishes its underruns and overruns every 50 ms, and
# its housekeeping copies them, with FRAMES_TX as it is then, into the block
# milan-dp reads every 100 ms. A count read at time t can be that old, so:
#   bracket_start DIR PID READ          waits for DIR/ready (30 s), prints READ's
#                                       counts, then creates DIR/go: the record
#                                       starts after them, so no overrun in it is
#                                       missed (one up to 150 ms before may count)
#   bracket_end DIR PID SECS READ MOVES waits for DIR/ended (SECS + 30 s), then
#                                       for MOVES's value to change twice (5 s):
#                                       a copy taken after the record's end. Then
#                                       prints READ's counts
# PID is capture.py's; READ prints the counts, MOVES a value that changes at
# each copy (FRAMES_TX). Each prints nothing and fails if a step never comes.
bracket_wait() { # FILE PID TICKS: FILE exists within TICKS x 10 ms
	i=0
	while [ ! -e "$1" ]; do
		kill -0 "$2" 2>/dev/null && [ "$i" -lt "$3" ] || return 1
		sleep 0.01
		i=$((i + 1))
	done
}
bracket_start() {
	bracket_wait "$1/ready" "$2" 3000 || return 1
	c=$($3) && [ -n "$c" ] || return 1
	: > "$1/go"
	echo "$c"
}
bracket_end() {
	bracket_wait "$1/ended" "$2" "$((($3 + 30) * 100))" || [ -e "$1/ended" ] || return 1
	f=$($5) k=0 i=0
	while [ "$k" -lt 2 ]; do
		[ "$i" -lt 500 ] || return 1
		sleep 0.01
		g=$($5)
		[ -z "$g" ] || [ "$g" = "$f" ] || { k=$((k + 1)); f=$g; }
		i=$((i + 1))
	done
	c=$($4) && [ -n "$c" ] || return 1
	echo "$c"
}
