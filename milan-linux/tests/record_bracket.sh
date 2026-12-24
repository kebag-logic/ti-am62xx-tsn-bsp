# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# A device's counters read around capture.py's record (--handshake DIR), sourced
# by tests/run-netns-talker.sh and tests/test_record_bracket.sh (#150).
#
# milan-mediad's talker publishes its underruns and overruns every 50 ms, and
# its housekeeping copies them, with FRAMES_TX as it is then, into the block
# milan-dp reads every 100 ms. A count read at time t can be that old, so:
#   bracket_start DIR PID READ          waits for DIR/ready (30 s), prints READ's
#                                       counts, then writes the time after them
#                                       into DIR/go: the record starts there, so
#                                       no overrun in it is missed (one up to
#                                       150 ms before may count)
#   bracket_end DIR PID SECS READ MOVES waits for DIR/ended (SECS + 30 s), then
#                                       for MOVES's value to change twice (5 s)
#                                       from a first one read: a copy taken after
#                                       the record's end. Then prints READ's
#                                       counts
#   bracket_fields SNAP FIELD...        one snapshot of SNAP's "FIELD=value"
#                                       lines: the FIELDs' values, each exactly
#                                       once and unsigned, or nothing and a
#                                       failure
#   bracket_ok START END STATUS         the bracket held: both ends' counts, and
#                                       capture.py's exit STATUS 0
# PID is capture.py's; READ prints the counts, MOVES a value that changes at
# each copy (FRAMES_TX), both unsigned. Each prints nothing and fails if a step
# never comes or a value is not one.
bracket_unsigned() { # VALUE...: each one an unsigned number, and at least one
	[ "$#" -gt 0 ] || return 1
	for v; do
		case $v in '' | *[!0-9]*) return 1 ;; esac
	done
}
bracket_fields() {
	snap=$($1) || return 1
	out=
	shift
	for k; do
		v=$(printf '%s\n' "$snap" | sed -n "s/^$k=//p")
		case $v in '' | *[!0-9]*) return 1 ;; esac
		out="${out:+$out }$v"
	done
	echo "$out"
}
bracket_ok() {
	[ -n "$1" ] && [ -n "$2" ] && [ "$3" = 0 ]
}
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
	c=$($3) && bracket_unsigned $c || return 1
	date +%s%N > "$1/go.new" && mv "$1/go.new" "$1/go" || return 1
	echo "$c"
}
bracket_end() {
	bracket_wait "$1/ended" "$2" "$((($3 + 30) * 100))" || [ -e "$1/ended" ] || return 1
	f= k=0 i=0
	while [ "$k" -lt 2 ]; do
		[ "$i" -lt 500 ] || return 1
		g=$($5) && bracket_unsigned $g || g=
		if [ -n "$g" ] && [ -n "$f" ] && [ "$g" != "$f" ]; then k=$((k + 1)); fi
		[ -z "$g" ] || f=$g
		sleep 0.01
		i=$((i + 1))
	done
	c=$($4) && bracket_unsigned $c || return 1
	echo "$c"
}
