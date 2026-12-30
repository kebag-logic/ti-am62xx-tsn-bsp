#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# The talker stops at once when its destination is taken (Milan v1.2 4.3.3.1;
# the talker shutdown check): milan-ctrld acquires a MAAP range and milan-mediad
# streams to it; then the far end of a veth pair announces that range from a
# MAC that wins IEEE 1722-2016 B.3.6.4's compare_MAC, ROUNDS times, and
# maap-yield.py checks that no stream frame went to the lost range more than
# LIMIT_MS after the announce. milan-ctrld clears the destinations in the
# datapath block before it withdraws them from SRP, so the bound is the
# talker's: it re-reads the block within a slot of an update.
#
# Runs in a private user and network namespace (in-netns.sh): no root, no real
# interface, no real-time priority (the host's scheduler, not the board's).
#
# usage: run-netns-talker-stop.sh <build dir> [rounds [limit_ms]]

set -e
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h); 0 for the runs with the media telemetry, which has the diagnostics off
export AVB_DIAGNOSTICS="${AVB_DIAGNOSTICS:-1}"
HERE=$(cd "$(dirname "$0")" && pwd)

if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-talker-stop.sh <build dir> [rounds [limit_ms]]}")
	# a host that wakes threads late sends PDUs late, and those checks then fail: refused here, with its
	# measurement, before any daemon starts (tests/host_ready.py)
	python3 -I "$HERE/host_ready.py" talker-stop || exit $?
	exec sh "$HERE/in-netns.sh" sh "$0" --inside "$B" "${2:-8}" "${3:-3}"
fi
B=$2; ROUNDS=$3; LIMIT_MS=$4
TMP=$(mktemp -d)
DP=/milan-dp-talker-stop-$$
MED=/milan-media-talker-stop-$$
. "$HERE/host_watch.sh"
cleanup() {
	stop_watch
	kill "$CTRLD" "$MEDIAD" 2>/dev/null || true
	wait 2>/dev/null || true
	rm -f "/dev/shm$DP" "/dev/shm$MED" "/dev/shm$MED-tm" "/dev/shm$MED-tm-"*
	rm -rf "$TMP"
}
trap cleanup EXIT
# the host through the run, reported beside a failure
start_watch talker-stop

ip link set lo up
ip link add veth0 address 02:00:00:00:00:01 type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
sleep 0.2

# -n: no SRP peer on the pair, so the talker streams without a registered Listener
"$B/milan-ctrld" -i veth0 -e "$HERE/../config/entity.conf" -g none -n -d "$DP" -N "$TMP/journal.bin" > "$TMP/ctrld.log" 2>&1 &
CTRLD=$!
"$B/milan-mediad" -i veth0 -S 0 -P 0 -M 480 -d "$DP" -m "$MED" > "$TMP/mediad.log" 2>&1 &
MEDIAD=$!

field() { "$B/milan-dp" "$DP" "$MED" 2>/dev/null | sed -n "s/^$1=//p"; }
i=0
while [ "$i" -lt 20 ] && [ "$(field maap_valid)" != 1 ]; do sleep 1; i=$((i + 1)); done
if [ "$(field maap_valid)" != 1 ]; then
	echo "[FAIL] talker stop: milan-ctrld acquired no MAAP range in 20 s"
	cat "$TMP/ctrld.log"
	exit 1
fi

if python3 -I "$HERE/maap-yield.py" veth1 "$(field maap_base)" "$(field maap_count)" "$ROUNDS" "$LIMIT_MS"; then
	echo "[PASS] talker stop: no frame to a lost MAAP range more than $LIMIT_MS ms after it was taken, in $ROUNDS rounds"
else
	echo "[FAIL] talker stop: frames to a lost MAAP range more than $LIMIT_MS ms after it was taken"
	tail -n 20 "$TMP/ctrld.log" "$TMP/mediad.log"
	report_watch talker-stop
	exit 1
fi
