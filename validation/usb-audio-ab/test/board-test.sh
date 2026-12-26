#!/bin/bash
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# board-test.sh WORK_DIR: board.sh's commands on made-up roots, with no board; exit 0: each case as stated.
# stop only ever sees a made-up /proc, whose PIDs are above any the kernel gives: its kills reach no process.
set -u
B=$(cd "$(dirname "$0")/.." && pwd)/board.sh
mkdir -p "$1/ab" && cd "$1" || exit 2
export D=$PWD/ab DATA=$PWD
bad=0
row() {                                 # NAME WANT GOT
	if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: '$3', want '$2'"; bad=1; fi
}
stop() {                                # CMDLINE STAT: on one process with these files, "-" for none
	rm -rf proc && mkdir -p proc/5000001
	[ "$1" = - ] || printf '%s\0' $1 > proc/5000001/cmdline
	[ "$2" = - ] || echo "$2" > proc/5000001/stat
	PROC=$PWD/proc sh "$B" stop | tail -1; echo "exit ${PIPESTATUS[0]}"
}
S="5000001 (sh) S 1 5000001 5000001 0 -1"
row "stop: a run's process with no session" $'left 1: 5000001\nexit 1' "$(stop "sh /tmp/usb-audio-ab/board.sh" -)"
row "stop: a process with no command line" $'left 1: ?5000001\nexit 1' "$(stop - "$S")"
row "stop: another's process" $'left 0\nexit 0' "$(stop "sshd: other" "$S")"

state() { printf '%b' "$1" > os-release; OSREL=$PWD/os-release PROC=$PWD/proc sh "$B" state 2> /dev/null | head -1; }
row "state: BUILD_ID" "build 4.1.0+0123" "$(state 'VERSION="4.1.0"\nBUILD_ID="4.1.0+0123"\n')"
row "state: VERSION alone" "build 2026.08-g0123" "$(state 'VERSION=2026.08-g0123\n')"

sh "$B" save r > /dev/null 2>&1
row "start-load: not once the run is saved" "refused: r is saved" "$(sh "$B" start-load r 60)"
row "unstage" "$D gone"$'\n'"$PWD/usb-audio-ab.load gone"$'\nexit 0' "$(sh "$B" unstage; echo "exit $?")"
exit $bad
