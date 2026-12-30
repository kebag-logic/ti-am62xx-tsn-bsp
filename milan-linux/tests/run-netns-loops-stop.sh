#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-mediad -Z gives the interface back (rtc_poll_stop: the interrupts, the
# NAPIs' settings, the flag, the map, the RCU housekeeping's priority) only once
# both loops' threads are joined and their AF_XDP sockets are closed, and asks
# both to stop before it joins either: the talker's close waits for the RCU, which
# a listener that spins on can hold up. Whatever ends the loops:
#   - SIGTERM while both run;
#   - a check of the socket mode that fails, or a socket that takes no busy
#     mode: it starts again without the loops;
#   - the talker's NAPI under another id: it starts again with the loops;
#   - SIGTERM during the start: it ends, and does not say it starts again;
#   - no talker thread: it exits 1.
# Once it ends for good its last thread, which gives the memory back, is on the
# talker's CPU, where it may go there. One that starts again takes that to no new
# start.
# tests/rtc_poll_fake_start.c stands in for the driver, notes each thread's
# create and join, and looks at them and at the sockets at each of these. On a
# veth only the talker has an AF_XDP socket: that the listener's is closed in time
# is not tested. Runs in a private user and network namespace (in-netns.sh), no
# SCHED_FIFO.
#
# usage: run-netns-loops-stop.sh <build dir>

set -e
# the plain threads, whatever make check exports
export AVB_DIAGNOSTICS=0
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-loops-stop.sh <build dir>}")
	exec sh "$HERE/in-turn.sh" timeout --kill-after=5s 180s sh "$HERE/in-netns.sh" sh "$0" --inside "$B"
fi
B=$2
TMP=$(mktemp -d)
DPB=/milan-dp-stop-$$; MDB=/milan-media-stop-$$
CTRLD= P= T=
cleanup() {
	kill $P $CTRLD $T 2>/dev/null || true
	wait 2>/dev/null || true
	rm -f "/dev/shm$DPB" "/dev/shm$MDB"
	rm -rf "$TMP"
}
trap cleanup EXIT

fail=0
check() { if [ "$2" = 0 ]; then echo "[PASS] $1: $3"; else echo "[FAIL] $1: $3"; fail=1; fi; }
count() { grep -c -- "$1" "$TMP/log" || true; }
# <what> <text> <count>
lines() {
	n=$(count "$2")
	check "$1" "$([ "$n" = "$3" ]; echo $?)" "$n line(s) '$2', want $3"
}
# <count> <text>: the log has it that many times, within 20 s
wait_log() {
	i=0
	while [ "$(count "$2")" -lt "$1" ] && [ "$i" -lt 200 ]; do sleep 0.1; i=$((i + 1)); done
	[ "$i" -lt 200 ] || check "$what" 1 "not logged $1 time(s) in 20 s: $2"
}
napi() { echo "$1 $T 1 68 0" > "$TMP/napi.new" && mv "$TMP/napi.new" "$TMP/napi"; }

# three of the CPUs this may run on, for the loops and the playout
set -- $(awk '/^Cpus_allowed_list/ { n = split($2, r, ","); for (i = 1; i <= n; ++i) { m = split(r[i], e, "-");
	for (c = e[1]; c <= e[m]; ++c) print c } }' /proc/self/status | tail -n 3)
[ $# = 3 ] || { echo "loops-stop: needs three CPUs"; exit 1; }
CPUS="-a $1 -b $2 -A $3" TALKER_CPU=$1

ip link set lo up
ip link add veth0 address 02:00:00:00:00:01 numtxqueues 4 numrxqueues 4 type veth peer name veth1 \
	address 02:00:00:00:00:02 numtxqueues 4 numrxqueues 4
ip link set veth0 up
ip link set veth1 up
"$B/milan-ctrld" -i veth0 -e "$HERE/../config/entity.conf" -g none -n -d "$DPB" -N "$TMP/journal.bin" \
	> "$TMP/ctrld.log" 2>&1 &
CTRLD=$!
sleep 600 & T=$!
export AVB_FAKE_NAPI="$TMP/napi"

# <what> <fault>: milan-mediad -Z with it, in the background (P)
start() {
	what=$1
	: > "$TMP/log"
	napi 11
	AVB_FAKE_FAULT=$2 "$B/milan-mediad-fake-start" -i veth0 -S 0 -x 3,2 -Z $CPUS -P 70 -M 480 -d "$DPB" \
		-m "$MDB" 2> "$TMP/log" &
	P=$!
}
# <exit status>: milan-mediad ends with it within 20 s; every rtc_poll_stop of the case came after the loops
ended() {
	i=0
	# gone, or a zombie until the wait below: a shell may reap it before
	while grep -q '^State:[[:space:]]*[^Z]' "/proc/$P/status" 2>/dev/null && [ "$i" -lt 200 ]; do
		sleep 0.1
		i=$((i + 1))
	done
	[ "$i" -lt 200 ] || kill -9 "$P"
	rc=0
	wait "$P" || rc=$?
	P=
	check "$what: it ends" "$([ "$rc" = "$1" ]; echo $?)" "exit status $rc, want $1"
	early=$(count "TOO EARLY: ")
	after=$(count "^given back after the loops")
	check "$what: given back after the loops" "$([ "$early" = 0 ] && [ "$after" -gt 0 ]; echo $?)" \
		"$after time(s) after, $early too early$(sed -n 's/^.* TOO EARLY: /; &/p' "$TMP/log" | tr -d '\n')"
	[ "$fail" = 0 ] || sed 's/^/    /' "$TMP/log"
}
# <count>: so many starts, each free to run where the first was
started_free() {
	first=$(sed -n '/^first thread: /{p;q;}' "$TMP/log")
	lines "$what: every start with the CPUs of the first" "^$first$" "$1"
}
last_on_talkers() {
	lines "$what: the last thread moves after the loops" "^moved after the loops: " 1
	lines "$what: the last thread ends on the talker's CPU" "^last thread: 1 CPU(s), from CPU $TALKER_CPU$" 1
}
on="loops on: the talker on CPU"
again="starting again without the loops"

start "SIGTERM while both loops run" none
wait_log 1 "$on"
sleep 1
kill "$P"
ended 0
lines "$what: both asked, then joined" "^first join with both asked" 1
lines "$what: the RCU housekeeping" "^housekeeping lowered after the loops" 1
last_on_talkers

start "the last thread may not change its CPU" confined
wait_log 1 "$on"
kill "$P"
ended 0
lines "$what: it ends where it is" "$(sed -n 's/^first thread/^last thread/p' "$TMP/log")$" 1

for f in checks:"a check that fails" busy:"no busy mode"; do
	start "${f#*:}" "${f%%:*}"
	wait_log 1 "$again"
	wait_log 2 "talker on veth0"
	lines "$what: started again once" "$again" 1
	kill "$P"
	ended 0
	started_free 2
	last_on_talkers
done

start "another NAPI id" none
wait_log 1 "$on"
napi 13
wait_log 2 "$on"
lines "$what: started again with the loops" "$on" 2
kill "$P"
ended 0
started_free 2
last_on_talkers

start "SIGTERM during the start" sigterm
ended 0
lines "$what: no start again" "$again" 0

start "no talker thread" talker
ended 1

if [ "$fail" -ne 0 ]; then
	echo "loops-stop: FAIL"
	exit 1
fi
echo "loops-stop: PASS"
