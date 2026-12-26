#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-mediad's media telemetry (src/media_tm.h) on the host:
#   - which threads run, and whether there is a block: with the diagnostics off,
#     with AVB_MEDIA_TELEMETRY=0, the plain ones and none, also after a run that
#     left one; with DIAG on, the second builds;
#   - what that one measured, against milan-mediad's own counters and a record
#     of the wire, with milan-mediad stopped a few ms at a time in between
#     (tests/media_tm.py).
# Runs in a private user and network namespace (unshare -rn), no SCHED_FIFO.
#
# usage: run-netns-media-tm.sh <build dir>

set -e
# make check runs it with both set: each daemon here is given its own
unset AVB_DIAGNOSTICS AVB_MEDIA_TELEMETRY
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-media-tm.sh <build dir>}")
	exec timeout --kill-after=5s 180s unshare -rn sh "$0" --inside "$B"
fi
B=$2
TMP=$(mktemp -d)
DP=/milan-dp-tm-$$; MED=/milan-media-tm-$$
BLOCK=/dev/shm$MED-tm
CTRLD= P= CAPTURE= WATCH=
cleanup() {
	kill $CAPTURE $WATCH $P $CTRLD 2>/dev/null || true
	wait 2>/dev/null || true
	rm -f "/dev/shm$DP" "/dev/shm$MED" "$BLOCK"
	rm -rf "$TMP"
}
trap cleanup EXIT

fail=0
check() { if [ "$2" = 0 ]; then echo "[PASS] $1: $3"; else echo "[FAIL] $1: $3"; fail=1; fi; }
keys() { "$B/milan-dp" "$DP" "$MED" 2>/dev/null; }
key() { keys | sed -n "s/^$1=//p"; }

ip link set lo up
ip link add veth0 address 02:00:00:00:00:01 type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
AVB_DIAGNOSTICS=1 "$B/milan-ctrld" -i veth0 -e "$HERE/../config/entity.conf" -g none -n -d "$DP" \
	-N "$TMP/journal.bin" > "$TMP/ctrld.log" 2>&1 &
CTRLD=$!
i=0
while [ "$i" -lt 20 ] && [ "$(key maap_valid)" != 1 ]; do sleep 1; i=$((i + 1)); done
check "milan-ctrld has a MAAP range" "$([ "$(key maap_valid)" = 1 ]; echo $?)" "after $i s"

# <environment> <milan-mediad's options...>
begin() {
	env=$1
	shift
	env $env "$B/milan-mediad" -i veth0 -S 0 -P 0 -M 480 -d "$DP" -m "$MED" "$@" 2> "$TMP/log" &
	P=$!
	i=0
	while ! grep -qs '^media telemetry' "$TMP/log" && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i + 1)); done
	sleep 0.5
}
end() {
	kill "$P"
	rc=0
	wait "$P" || rc=$?
	P=
	check "$1: SIGTERM ends it cleanly" "$([ "$rc" = 0 ]; echo $?)" "exit status $rc"
}
# <case> <the reason>: milan-dp -t says it, prints nothing, and ends with status 1
refuses() {
	rc=0
	"$B/milan-dp" -t "$MED" > "$TMP/dp" 2> "$TMP/dp.err" || rc=$?
	check "$1: milan-dp -t refuses" "$([ "$rc" = 1 ] && [ ! -s "$TMP/dp" ] &&
		[ "$(cat "$TMP/dp.err")" = "milan-dp: $2" ]; echo $?)" "status $rc, $(cat "$TMP/dp.err")"
}
# <case> <the reason said> <environment> <milan-mediad's options...>
none() {
	what=$1 why=$2
	shift 2
	: > "$BLOCK"            # as an earlier run leaves it
	begin "$@"
	check "$what: no block" "$([ ! -e "$BLOCK" ]; echo $?)" "$(ls "$BLOCK" 2>/dev/null || echo none)"
	check "$what: the plain threads, said once" "$([ "$(grep -c '^media telemetry' "$TMP/log")" = 1 ] &&
		grep -qxF "media telemetry off ($why): the plain media threads" "$TMP/log"; echo $?)" \
		"$(grep '^media telemetry' "$TMP/log")"
	refuses "$what" "no timing block of $MED: milan-mediad writes one only with its media telemetry on"
	end "$what"
}
none "diagnostics off" "diagnostics are off" AVB_DIAGNOSTICS=0
none "asked not to" "AVB_MEDIA_TELEMETRY=0" "AVB_DIAGNOSTICS=1 AVB_MEDIA_TELEMETRY=0"

# recorded from before its first PDU to after its last: any of its faults may be one that is kept
python3 -I "$HERE/capture.py" veth1 "$TMP/wire.pcap" 16 > "$TMP/capture.log" 2>&1 &
CAPTURE=$!
sleep 1.5
begin "AVB_DIAGNOSTICS=1 AVB_MEDIA_TELEMETRY=1" -B 1000
check "DIAG on: the thread that measures, said once" "$([ "$(grep -c '^media telemetry' "$TMP/log")" = 1 ] &&
	grep -q '^media telemetry on: ' "$TMP/log"; echo $?)" "$(grep '^media telemetry' "$TMP/log")"
sleep 4
python3 -I "$HERE/media_tm.py" watch "$BLOCK" "$TMP/faults" &
WATCH=$!
# three stops short of a skip, then six past the presentation offset, whose slots are skipped; paced as on the
# board's 1 Gb/s link (-B), so that it catches up in between
for ms in 1.5 1.5 1.5 12 12 12 12 12 12; do
	kill -STOP "$P"
	sleep "$(awk -v m="$ms" 'BEGIN { print m / 1000 }')"
	kill -CONT "$P"
	sleep 0.3
done
sleep 1
cp "$BLOCK" "$TMP/live"
rc=0
"$B/milan-dp" -t "$MED" > "$TMP/dp" 2> "$TMP/dp.err" || rc=$?
# a busy host makes the buckets longer and the slack worse: only the least slack's sign and the magnitudes are certain
check "milan-dp -t prints a 5 s window of the running talker" "$([ "$rc" = 0 ] && [ ! -s "$TMP/dp.err" ] &&
	grep -qx "timing_writer_pid=$P" "$TMP/dp" &&
	grep -qx 'talker_slack_5s=min:-[0-9]* avg:-\{0,1\}[0-9]* max:-\{0,1\}[0-9]* samples:[1-9][0-9]\{3,4\} length_us:[5-9][0-9]\{6\}' "$TMP/dp"
	echo $?)" "status $rc, $(cat "$TMP/dp.err") $(grep '^talker_slack' "$TMP/dp")"
kill "$WATCH"
wait "$WATCH" || true
WATCH=
end "DIAG on"
refuses "after its end" "the timing block of $MED was left by a milan-mediad that has ended"
wait "$CAPTURE" || check "the record of the wire" 1 "$(cat "$TMP/capture.log")"
CAPTURE=
keys > "$TMP/keys"
python3 -I "$HERE/media_tm.py" talker "$BLOCK" "$TMP/live" "$TMP/keys" "$TMP/wire.pcap" "$TMP/log" "$TMP/faults" || fail=1

if [ "$fail" -ne 0 ]; then
	echo "--- milan-mediad ---"; cat "$TMP/log"
	echo "--- milan-ctrld ---"; tail -n 20 "$TMP/ctrld.log"
	exit 1
fi
echo "media telemetry: PASS"
