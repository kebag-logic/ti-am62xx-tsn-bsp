#!/bin/sh
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# board-test.sh: board.sh's own process probes on the host, with no board.
#
#   board-test.sh WORK_DIR      exit 0: each case as stated
#
# stop, on a made-up process tree (PROC): a run's process whose session cannot be read, or whose command line
# cannot be read, is not taken as gone: "left N" and exit 1, never "left 0". A tree with no run process: left 0.
# Their PIDs are above any PID the kernel gives, so a kill of them reaches no process.
# state, with each board's kind of os-release (OSREL): it answers whole, its build the BUILD_ID, or the VERSION
# of an image without one; with neither, no build, which the runner takes as unknown.
# load, for real in its own session, with stand-ins for stress-ng and logger: a TERM to it, a second after its
# workers started, leaves no process of that session alive after 3 s.
set -u
[ $# -eq 1 ] || { sed -n 's/^#   //p' "$0" >&2; exit 2; }
H=$(cd "$(dirname "$0")/.." && pwd)
W=$1
mkdir "$W" || exit 2
W=$(cd "$W" && pwd)
bad=0

say() {     # NAME WHY: WHY empty is a pass
	if [ -z "$2" ]; then echo "ok   $1"; else echo "FAIL $1: $2"; bad=$((bad + 1)); fi
}

# proc DIR PID [cmdline WORDS] [stat]: a made-up /proc/PID with the files named
proc() {
	d=$1/$2
	shift 2
	mkdir -p "$d"
	while [ $# -gt 0 ]; do
		case $1 in
		cmdline) printf '%s\0' $2 > "$d/cmdline"; shift ;;
		stat) echo "${d##*/} (sh) S 1 ${d##*/} ${d##*/} 0 -1" > "$d/stat" ;;
		esac
		shift
	done
}

# stop_case NAME WANT_RC WANT_LAST: board.sh stop on W/NAME's tree
stop_case() {
	out=$(PROC=$W/$1 sh "$H/board.sh" stop /tmp/usb-audio-ab-bt 2>&1)
	rc=$?
	last=$(echo "$out" | tail -1)
	why=
	[ "$rc" = "$2" ] || why="exit $rc, want $2"
	[ "$last" = "$3" ] || why="${why:+$why; }last line '$last', want '$3'"
	say "stop: $1" "$why"
}

R=/tmp/usb-audio-ab-bt
proc "$W/nostat" 5000001 cmdline "sh $R/board.sh load $R 60"
proc "$W/nostat" 5000002 cmdline "sshd: other" stat
stop_case nostat 1 "left 1: 5000001"
proc "$W/nocmdline" 5000003 stat
stop_case nocmdline 1 "left 1: ?5000003"
proc "$W/none" 5000004 cmdline "sshd: other" stat
stop_case none 0 "left 0"

# state_case NAME WANT_BUILD OS_RELEASE_LINES: board.sh state on a tree with no process, to its last line
state_case() {
	printf '%b' "$3" > "$W/os-release"
	out=$(OSREL=$W/os-release PROC=$W/none DATA=$W/none sh "$H/board.sh" state 2> /dev/null)
	rc=$?
	why=
	[ "$rc" = 0 ] || why="exit $rc"
	[ "$(echo "$out" | sed -n 1p)" = "build $2" ] || why="${why:+$why; }first line '$(echo "$out" | sed -n 1p)'"
	case $(echo "$out" | tail -1) in "staged "*none) ;; *) why="${why:+$why; }no last line" ;; esac
	say "state: $1" "$why"
}

state_case "BUILD_ID" 4.1.0+0123456789ab 'ID=buildroot\nVERSION="4.1.0"\nBUILD_ID="4.1.0+0123456789ab"\n'
state_case "no BUILD_ID" 2026.08-19-g0123456789 'ID=buildroot\nVERSION=2026.08-19-g0123456789\n'
state_case "neither" "" 'ID=buildroot\n'

# The load in its own session; stress-ng and logger stand-ins on PATH.
mkdir -p "$W/bin" "$W/data" "$W/cgroup/bulk" "$W/usb-audio-ab-bt"
printf '#!/bin/sh\nwhile :; do sleep 1; done\n' > "$W/bin/stress-ng"
printf '#!/bin/sh\nexit 0\n' > "$W/bin/logger"
chmod +x "$W/bin/stress-ng" "$W/bin/logger"
D=$W/usb-audio-ab-bt
PATH=$W/bin:$PATH DATA=$W/data CGROUP=$W/cgroup setsid sh "$H/board.sh" load "$D" 60 > "$W/load.log" 2>&1 < /dev/null &
i=0
while [ ! -s "$D/load.workers" ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
p=$(cat "$D/load.pid" 2> /dev/null)
s=$(sed 's/.*) //' "/proc/$p/stat" 2> /dev/null | cut -d' ' -f4)
session() {     # "PID ARGS" for each live process of session $s
	ps -e -o sid= -o pid= -o args= | awk -v s="$s" '$1 == s { $1 = ""; print substr($0, 2) }'
}
if [ -z "$p" ] || [ -z "$s" ] || [ ! -s "$D/load.workers" ]; then
	say "load: TERM leaves nothing" "the load did not start: $(cat "$W/load.log")"
else
	sleep 1     # the load in its timer
	kill -TERM "$p"
	i=0
	while [ -n "$(session)" ] && [ $i -lt 30 ]; do sleep 0.1; i=$((i + 1)); done
	left=$(session)
	why=
	if [ -n "$left" ]; then
		why="alive 3 s after TERM: $(echo "$left" | cut -d' ' -f2- | sort | uniq -c | tr -s ' \n' ' ')"
		# shellcheck disable=SC2046 # PIDs
		kill -KILL $(echo "$left" | cut -d' ' -f1) 2> /dev/null
	fi
	say "load: TERM leaves nothing" "$why"
fi

if [ $bad -eq 0 ]; then echo "board-test: all as stated"; else echo "board-test: $bad not as stated"; fi
[ $bad -eq 0 ]
