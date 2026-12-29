#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-mediad's media telemetry (src/media_tm.h) on the host:
#   - which threads run, and whether there is a block: without
#     AVB_MEDIA_TELEMETRY=1, or with DIAG on, the plain ones and none, also after a
#     run that left one; with it and DIAG off, the second builds;
#   - what that one measured, against milan-mediad's own counters and a record
#     of the wire, with milan-mediad stopped a few ms at a time in between
#     (tests/media_tm.py);
#   - what the telemetry page makes of each run: the exporter's test build reads
#     these blocks, whatever umask the daemon was started with.
# Runs in a private user and network namespace (in-netns.sh), no SCHED_FIFO.
#
# usage: run-netns-media-tm.sh <build dir>

set -e
# make check sets both: each daemon here is given its own
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-media-tm.sh <build dir>}")
	exec timeout --kill-after=5s 180s sh "$HERE/in-netns.sh" sh "$0" --inside "$B"
fi
B=$2
TMP=$(mktemp -d)
# as the exporter names them, after its option -s
PREFIX=/tm-$$-
DP=${PREFIX}milan-datapath; MED=${PREFIX}milan-media
BLOCK=/dev/shm$MED-tm
RINGS="$BLOCK-talker $BLOCK-listener"
CTRLD= P= CAPTURE= WATCH=
cleanup() {
	kill $CAPTURE $WATCH $P $CTRLD 2>/dev/null || true
	wait 2>/dev/null || true
	rm -f "/dev/shm$DP" "/dev/shm$MED" "$BLOCK" $RINGS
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
"$B/milan-ctrld" -i veth0 -e "$HERE/../config/entity.conf" -g none -n -d "$DP" \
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
# <page>: the least or the greatest of no sample, INT32_MAX or INT32_MIN, as a count or as nanoseconds in s. Of the
# media figures alone: the host's memory may be any number of bytes
unmeasured() { grep -E '^milan_.* -?2\.?14748364[78]$' "$1"; }
# <case> <the sources that are up> <a family there> <one that is not>: the telemetry page while the daemon runs
page() {
	rc=0
	"$B/telemetry/milan-telemetryd-test" -P -r / -s "$PREFIX" > "$TMP/page" 2> "$TMP/page.err" || rc=$?
	up=$(sed -n 's/^milan_exporter_source_up{source="\(media\|timing\)"} /\1=/p' "$TMP/page" | tr '\n' ' ')
	check "$1: the page" "$([ "$rc" = 0 ] && [ "$up" = "$2 " ] && grep -q "^$3{" "$TMP/page" &&
		! grep -q "^$4{" "$TMP/page" && ! unmeasured "$TMP/page"; echo $?)" "status $rc, $up$(cat "$TMP/page.err")"
}
# <case> <the reason said> <a family on its page> <environment> <milan-mediad's options...>
none() {
	what=$1 why=$2 there=$3
	shift 3
	for f in "$BLOCK" $RINGS; do : > "$f"; done     # as an earlier run leaves them
	begin "$@"
	left=$(ls "$BLOCK" $RINGS 2>/dev/null || true)
	check "$what: no block and no ring" "$([ -z "$left" ]; echo $?)" "${left:-none}"
	# another thread's warning may stand right behind it: on stderr its newline is a write of its own
	check "$what: the plain threads, said once" "$([ "$(grep -c '^media telemetry' "$TMP/log")" = 1 ] &&
		grep -q "^media telemetry off ($why): the plain media threads" "$TMP/log"; echo $?)" \
		"$(grep '^media telemetry' "$TMP/log")"
	page "$what" "media=1" "$there" milan_talker_wake_late_seconds
	refuses "$what" "no timing block of $MED: milan-mediad writes one only with its media telemetry on"
	end "$what"
}
none "not asked for" "AVB_MEDIA_TELEMETRY is not 1" milan_talker_underruns_total "AVB_DIAGNOSTICS=0 AVB_MEDIA_TELEMETRY=0"
none "DIAG on" "the diagnostics are on, and their code is not in those threads" milan_talker_late_total \
	"AVB_DIAGNOSTICS=1 AVB_MEDIA_TELEMETRY=1"

# recorded from before its first PDU to after its last: any of its faults may be one that is kept
python3 -I "$HERE/capture.py" veth1 "$TMP/wire.pcap" 16 > "$TMP/capture.log" 2>&1 &
CAPTURE=$!
sleep 1.5
# A presentation offset of 0.3 ms (media_tm.py's PTO_NS): after a skip only two slots are left to be sent late, so the
# skip is still among the last faults the block keeps.
# Started as by a command given to ssh, whose umask lets only root read what it makes
rm -f "/dev/shm$MED"
umask 077
begin "AVB_DIAGNOSTICS=0 AVB_MEDIA_TELEMETRY=1" -B 1000 -o 300000
umask 022
modes=$(stat -c %a "/dev/shm$MED" "$BLOCK" | tr '\n' ' ')
check "asked for: every user may read the blocks" "$([ "$modes" = "644 644 " ]; echo $?)" "$modes"
check "asked for: the thread that measures, said once" "$([ "$(grep -c '^media telemetry' "$TMP/log")" = 1 ] &&
	grep -q '^media telemetry on: ' "$TMP/log"; echo $?)" "$(grep '^media telemetry' "$TMP/log")"
sleep 4
python3 -I "$HERE/media_tm.py" watch talker "$BLOCK" "$TMP/faults" &
WATCH=$!
# stops past the presentation offset, whose slots are skipped; paced as on the board's 1 Gb/s link (-B), so that it
# catches up in between
for _ in 1 2 3 4 5 6 7 8 9; do
	kill -STOP "$P"
	sleep 0.012
	kill -CONT "$P"
	sleep 0.3
done
sleep 1
cp "$BLOCK" "$TMP/live"
rc=0
"$B/milan-dp" -t "$MED" > "$TMP/dp" 2> "$TMP/dp.err" || rc=$?
# a busy host makes the wakes later and leaves time uncovered, at most half of the window: only the magnitudes are certain.
# No sample of the slack: it needs the loops
check "milan-dp -t prints a 5 s window of the running talker" "$([ "$rc" = 0 ] && [ ! -s "$TMP/dp.err" ] &&
	grep -qx "timing_writer_pid=$P" "$TMP/dp" && grep -q '^talker_slack_5s=samples:0 ' "$TMP/dp" &&
	grep -qx 'talker_wake_5s=max:[0-9]* samples:[1-9][0-9]\{3,4\} covered_us:[2-9][0-9]\{6\} reports_left_out:[0-9]*' "$TMP/dp"
	echo $?)" "status $rc, $(cat "$TMP/dp.err") $(grep '^talker_wake' "$TMP/dp")"
page "asked for" "media=1 timing=1" milan_talker_wake_late_seconds milan_talker_late_total
end "asked for"
refuses "after its end" "the timing block of $MED was left by a milan-mediad that has ended"
sleep 0.2                       # the watch reads the last block too
kill "$WATCH"
wait "$WATCH" || true
WATCH=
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
