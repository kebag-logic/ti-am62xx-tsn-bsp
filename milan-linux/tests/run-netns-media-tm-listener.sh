#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-mediad's media telemetry (src/media_tm.h) at the end that listens:
# bridge A only talks, bridge B only listens to it.
#   - B is stopped for a little more than the presentation offset: the PDUs that
#     waited for it are late;
#   - A is stopped as long: it skips slots, and B sees their sequence numbers
#     missing.
# What B recorded is then checked against its own counters and a record of the
# wire (tests/media_tm.py), as run-netns-media-tm.sh does for a talker: a packet
# is known by its sequence number and time stamp.
# Runs in a private user and network namespace (in-netns.sh), no SCHED_FIFO.
#
# usage: run-netns-media-tm-listener.sh <build dir>

set -e
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-media-tm-listener.sh <build dir>}")
	# the block keeps the first few faults and the last few, and on a host that wakes threads late the PDUs it makes
	# late push out the losses graded here: refused, with its measurement, before any daemon starts (tests/host_ready.py)
	python3 -I "$HERE/host_ready.py" media-tm-listener || exit $?
	exec timeout --kill-after=5s 180s sh "$HERE/in-netns.sh" sh "$0" --inside "$B"
fi
B=$2
# with the diagnostics on, as make check sets them, there would be none
export AVB_DIAGNOSTICS=0 AVB_MEDIA_TELEMETRY=1
TMP=$(mktemp -d)
DPA=/milan-dp-tma-$$; MDA=/milan-media-tma-$$
DPB=/milan-dp-tmb-$$; MDB=/milan-media-tmb-$$
CTRLDS= MEDIAD_A= MEDIAD_B= CAPTURE= BLOCK_WATCH=
. "$HERE/host_watch.sh"
cleanup() {
	stop_watch
	kill $CAPTURE $BLOCK_WATCH $MEDIAD_A $MEDIAD_B $CTRLDS 2>/dev/null || true
	wait 2>/dev/null || true
	for name in "$DPA" "$MDA" "$MDA-tm" "$MDA-tm-talker" "$DPB" "$MDB" "$MDB-tm" "$MDB-tm-listener"; do rm -f "/dev/shm$name"; done
	rm -rf "$TMP"
}
trap cleanup EXIT
# the host through the run, reported beside a failure
start_watch media-tm-listener

fail=0
check() { if [ "$2" = 0 ]; then echo "[PASS] $1: $3"; else echo "[FAIL] $1: $3"; fail=1; fi; }
keys_b() { "$B/milan-dp" "$DPB" "$MDB" 2>/dev/null; }
fa() { "$B/milan-dp" "$DPA" "$MDA" 2>/dev/null | sed -n "s/^$1=//p"; }
fb() { keys_b | sed -n "s/^$1=//p"; }

ip link set lo up
ip link add veth0 address 02:00:00:00:00:01 type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
E="$HERE/../config/entity.conf"
"$B/milan-ctrld" -i veth0 -e "$E" -g none -n -d "$DPA" -N "$TMP/a.bin" > "$TMP/ctrld-a.log" 2>&1 &
CTRLDS=$!
"$B/milan-ctrld" -i veth1 -e "$E" -g none -n -d "$DPB" -N "$TMP/b.bin" > "$TMP/ctrld-b.log" 2>&1 &
CTRLDS="$CTRLDS $!"
# An offset of 50 ms keeps a busy host's own delays from being losses and late PDUs. The slots of a stop's time past
# it are skipped: 6 ms, 48 slots. That leaves 10 ms before there are 128, a sequence number that went back.
# No pace (-G 0): a catch-up at a pace sleeps for each slot, and on a busy host its lag never closes.
OFFSET=50000000
STOP=0.056
"$B/milan-mediad" -i veth0 -r talker -S 0 -P 0 -M 2400 -G 0 -o "$OFFSET" -d "$DPA" -m "$MDA" 2> "$TMP/mediad-a.log" &
MEDIAD_A=$!
# with a guard and an early limit other than its own defaults: the block must hold this run's. A pause of 100 ms ends
# the stream (-T), not one of A's stops: the first PDU of a new stream has none missing before it
EARLY=200000000
"$B/milan-mediad" -i veth1 -r listener -S 0 -P 0 -o "$OFFSET" -e "$EARLY" -T 100000000 -J 80000 -d "$DPB" -m "$MDB" 2> "$TMP/mediad-b.log" &
MEDIAD_B=$!

i=0
while [ "$i" -lt 20 ] && [ "$(fa talker_active)" != 1 ]; do sleep 1; i=$((i + 1)); done
check "A talks" "$([ "$(fa talker_active)" = 1 ]; echo $?)" "after $i s"
# recorded from before B's first PDU to after its last: any of its faults may be one that is kept
python3 -I "$HERE/capture.py" veth1 "$TMP/wire.pcap" 14 > "$TMP/capture.log" 2>&1 &
CAPTURE=$!
sleep 1.5
python3 -I "$HERE/bind.py" veth0 020000fffe000002 020000fffe000001 0 0
i=0
while [ "$i" -lt 50 ] && [ "$(fb listener_frames_rx)" -lt 8000 ]; do sleep 0.2; i=$((i + 1)); done
check "B receives the stream" "$([ "$(fb listener_frames_rx)" -ge 8000 ]; echo $?)" "$(fb listener_frames_rx) PDUs"
check "a listener alone turns the telemetry on" "$(grep -q '^media telemetry on: ' "$TMP/mediad-b.log"; echo $?)" \
	"$(grep '^media telemetry' "$TMP/mediad-b.log")"

python3 -I "$HERE/media_tm.py" watch listener "/dev/shm$MDB-tm" "$TMP/faults" &
BLOCK_WATCH=$!
for pid in "$MEDIAD_B" "$MEDIAD_B" "$MEDIAD_A" "$MEDIAD_A" "$MEDIAD_A" "$MEDIAD_A"; do
	kill -STOP "$pid"
	sleep "$STOP"
	kill -CONT "$pid"
	sleep 0.4
done
# <name> <its process>
end() {
	kill "$2"
	rc=0
	wait "$2" || rc=$?
	check "$1: SIGTERM ends it cleanly" "$([ "$rc" = 0 ]; echo $?)" "exit status $rc"
}
end A "$MEDIAD_A"
MEDIAD_A=
sleep 1
end B "$MEDIAD_B"
MEDIAD_B=
sleep 0.2                       # the watch reads the last block too
kill "$BLOCK_WATCH"
wait "$BLOCK_WATCH" || true
BLOCK_WATCH=
keys_b > "$TMP/keys"
wait "$CAPTURE" || check "the record of the wire" 1 "$(cat "$TMP/capture.log")"
CAPTURE=
python3 -I "$HERE/media_tm.py" listener "/dev/shm$MDB-tm" "$TMP/keys" "$TMP/wire.pcap" "$TMP/mediad-b.log" "$EARLY" "$TMP/faults" || fail=1

if [ "$fail" -ne 0 ]; then
	for f in "$TMP"/*.log; do echo "--- $f"; tail -n 30 "$f"; done
	report_watch media-tm-listener
	exit 1
fi
echo "media telemetry, listener: PASS"
