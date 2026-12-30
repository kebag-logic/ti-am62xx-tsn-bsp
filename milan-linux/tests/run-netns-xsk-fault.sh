#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-mediad asked for AF_XDP on a veth with four queues each way. With -x 7,6
# neither socket can bind: the talker and the listener each log one error
# (LOG_ERR, to syslog: tests/syslogcap.c) naming the queue and the fault, send
# and receive on their packet sockets, and
# the media block says so (milan-dp): media_fault_talker_xsk=1,
# media_fault_listener_xsk=1, talker_transport=0. With -x 3,2 the talker's
# binds, the listener's cannot (no XDP program without root): the listener's
# fault alone. Without -x neither fault is set: the packet sockets as
# configured.
# Runs in a private user and network namespace (in-netns.sh), no SCHED_FIFO.
#
# usage: run-netns-xsk-fault.sh <build dir>

set -e
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-xsk-fault.sh <build dir>}")
	exec sh "$HERE/in-turn.sh" timeout --kill-after=5s 60s sh "$HERE/in-netns.sh" sh "$0" --inside "$B"
fi
B=$2
TMP=$(mktemp -d)
DPB=/milan-dp-xsk-$$; MDB=/milan-media-xsk-$$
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
key() { "$B/milan-dp" "$DPB" "$MDB" 2>/dev/null | sed -n "s/^$1=//p"; }

ip link set lo up
ip link add veth0 address 02:00:00:00:00:01 numtxqueues 4 numrxqueues 4 type veth peer name veth1 \
	address 02:00:00:00:00:02 numtxqueues 4 numrxqueues 4
ip link set veth0 up
ip link set veth1 up
"$B/milan-ctrld" -i veth0 -e "$HERE/../config/entity.conf" -g none -n -d "$DPB" -N "$TMP/journal.bin" \
	> "$TMP/ctrld.log" 2>&1 &
CTRLD=$!

# <case> <expected talker fault> <expected listener fault> <talker_transport> <milan-mediad's options...>
run_case() {
	what=$1 talker=$2 listener=$3 transport=$4
	shift 4
	: > "$TMP/log"
	LD_PRELOAD="$B/syslogcap.so" SYSLOGCAP="$TMP/log" "$B/milan-mediad" -s -i veth0 -S 0 -P 0 -d "$DPB" -m "$MDB" \
		-o 2000000 "$@" 2>> "$TMP/log" &
	P=$!
	i=0
	while [ "$(key media_writer_pid)" != "$P" ] && [ "$i" -lt 100 ]; do
		sleep 0.1; i=$((i + 1))
	done
	sleep 2.5
	got=$(key media_fault_talker_xsk)
	check "$what: media_fault_talker_xsk" "$([ "$got" = "$talker" ]; echo $?)" "$got, want $talker"
	got=$(key media_fault_listener_xsk)
	check "$what: media_fault_listener_xsk" "$([ "$got" = "$listener" ]; echo $?)" "$got, want $listener"
	got=$(key talker_transport)
	check "$what: the talker's transport" "$([ "$got" = "$transport" ]; echo $?)" \
		"talker_transport $got, want $transport"
	for side in talker listener; do
		eval want=\$$side
		n=$(grep -c "^3 $side: AF_XDP on veth0 queue .* failed.*(media_fault_${side}_xsk)" "$TMP/log" || true)
		check "$what: the $side's error (LOG_ERR), naming its fault, said $want time(s)" \
			"$([ "$n" = "$want" ]; echo $?)" "$n line(s)"
	done
	n=$(grep -c 'AF_XDP on veth0 queue' "$TMP/log" || true)
	check "$what: no other AF_XDP line" "$([ "$n" = $((talker + listener)) ]; echo $?)" "$n line(s)"
	kill "$P"
	rc=0
	wait "$P" || rc=$?
	check "$what: SIGTERM ends it cleanly" "$([ "$rc" = 0 ]; echo $?)" "exit status $rc"
	P=
	[ "$fail" = 0 ] || sed 's/^/    /' "$TMP/log"
}

run_case "AF_XDP asked for, not opened" 1 1 0 -x 7,6
run_case "the talker's opened, the listener's not" 0 1 1 -x 3,2
run_case "no AF_XDP asked for" 0 0 0

if [ "$fail" -ne 0 ]; then
	echo "--- milan-ctrld"; cat "$TMP/ctrld.log"
	echo "xsk-fault: FAIL"
	exit 1
fi
echo "xsk-fault: PASS"
