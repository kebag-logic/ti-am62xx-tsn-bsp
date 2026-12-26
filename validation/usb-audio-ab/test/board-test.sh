#!/bin/bash
# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# board-test.sh WORK_DIR: board.sh's commands on made-up roots, with no board; exit 0: each case as stated.
# stop only ever sees a made-up /proc, whose PIDs are above any the kernel gives: its kills reach no process.
set -u; bad=0; B=$(cd "$(dirname "$0")/.." && pwd)/board.sh
mkdir -p "$1/ab" && cd "$1" || exit 2
export D=$PWD/ab DATA=$PWD OUT=$PWD IPERF3=iperf3 SECS=9 BRIDGE_LL=b PARTNER_LL=p HOST_IF=i NCM_MBPS=1 RELAY_MBPS=1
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
mkdir bin; PATH=$PWD/bin:$PATH; for c in milan-dp tc; do echo "echo x" > bin/$c; done; : > bin/ethtool; chmod +x bin/*
row "save: an empty section" "unavailable: ethtool" "$(LOG=x sh "$B" save r | grep -o "unava.*tool\|saved whole")"
row "start-load: not once the run is saved" "refused: r is saved" "$(sh "$B" start-load r 60)"
row "unstage" "$D gone"$'\n'"$PWD/usb-audio-ab.load gone"$'\nexit 0' "$(sh "$B" unstage; echo "exit $?")"
printf '#!/bin/sh\necho "$*" >> tries; exit 1\n' > bin/iperf3; echo ": > stop.txt" > bin/sleep; chmod +x bin/*
tries() { : > tries; bash "${B%board.sh}host-load.sh"; grep -c "$1" tries; }    # a stop while usb0's client waits
row "host-load: no client starts after a stop" "1 0" "$(tries bidir) $(tries .)"
printf '#!/bin/sh\ncase "$*" in *-u*) exit 1 ;; esac\nexec sleep 60\n' > bin/iperf3; rm bin/sleep stop.txt load-ended
want="the relay's iperf3 ended 1 up"; setsid bash "${B%board.sh}host-load.sh" > /dev/null 2>&1 &
got() { echo "$(cat load-ended) $(pgrep -s $! -cfx "sleep 60") $(kill -0 $! && echo up)"; } 2> /dev/null
for _ in $(seq 50); do [ "$(got)" = "$want" ] && break; sleep 0.2; done; sleep 1
row "host-load: one part ended, the rest goes on" "$want" "$(got)"
pkill -s $!; exit $bad
