#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-mediad -Z's talker follows the check of its fallback NAPI thread
# (rtc_poll.c fallback_check, talker_hold), with the real loops, talker and
# media block and the driver's part of the start left out
# (tests/rtc_poll_fake_start.c: the netdev family's answers come from a file
# this writes). The far end of a veth pair counts the talker's AAF and CRF
# frames:
#   - it starts held: its NAPI not read at the start nor in the 5 s after, no
#     frame, media_fault_napi=1, one error naming the read that failed; then
#     read, not placed: one error naming the repair;
#   - placed: frames again within LIMIT s, the fault cleared, one notice;
#   - time-shared again while the datapath block reads as being written (its
#     sequence odd, so the talker has no snapshot of it): the last frame
#     within LIMIT s, none after, the fault set, one more error;
#   - a NAPI read that fails never releases it, nor does a NAPI not threaded;
#     threaded again on another thread, placed: frames again, one notice;
#     while held, no warning that the talker's loop makes no pass;
#   - a new start, placed at the start and every read after it failing: the
#     start's own check releases it, the first frame within FIRST s (before
#     the first check of the second after), no fault.
# Runs in a private user and network namespace (in-netns.sh), no SCHED_FIFO.
#
# usage: run-netns-loops-fallback.sh <build dir>

set -e
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-loops-fallback.sh <build dir>}")
	# a host that wakes threads late fails these checks late: refused here, with its measurement, before any
	# daemon starts (tests/host_ready.py)
	python3 -I "$HERE/host_ready.py" loops-fallback || exit $?
	exec sh "$HERE/in-turn.sh" timeout --kill-after=5s 120s sh "$HERE/in-netns.sh" sh "$0" --inside "$B"
fi
B=$2
LIMIT=2.5       # s: a check each second, a tick of 100 ms, a read of the datapath block each 10 ms; and a loaded host
FIRST=1         # s: a start's first frame, from milan-mediad's start
TMP=$(mktemp -d)
DPB=/milan-dp-fallback-$$; MDB=/milan-media-fallback-$$
CTRLD= P= CAP= T1= T2=
. "$HERE/host_watch.sh"
cleanup() {
	stop_watch
	kill $P $CAP $CTRLD $T1 $T2 2>/dev/null || true
	wait 2>/dev/null || true
	rm -f "/dev/shm$DPB" "/dev/shm$MDB"
	rm -rf "$TMP"
}
trap cleanup EXIT
# the host through the run, reported beside a failure
start_watch loops-fallback

fail=0
check() { if [ "$2" = 0 ]; then echo "[PASS] $1: $3"; else echo "[FAIL] $1: $3"; fail=1; fi; }
key() { "$B/milan-dp" "$DPB" "$MDB" 2>/dev/null | sed -n "s/^$1=//p"; }
now() { date +%s%N; }
# the talker's fallback as the fake kernel answers: <thread> <policy> <priority> <NAPI read errno>
napi() { echo "11 $1 $2 $3 $4" > "$TMP/napi.new" && mv "$TMP/napi.new" "$TMP/napi"; }
# frames captured after a time (ns), AAF and CRF; CRF's alone
frames_after() { awk -v t="$1" '$1 > t { n++ } END { print n + 0 }' "$TMP/cap"; }
crf_after() { awk -v t="$1" '$1 > t && $2 == 4 { n++ } END { print n + 0 }' "$TMP/cap"; }
last_frame() { tail -n 1 "$TMP/cap" | cut -d' ' -f1; }
# <what> <since (ns)>: frames come again within LIMIT s
starts_within() {
	i=0
	while [ "$(frames_after "$2")" -lt 100 ] && [ "$i" -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
	first=$(awk -v t="$2" '$1 > t { print $1; exit }' "$TMP/cap")
	ms=$(( (${first:-$(now)} - $2) / 1000000 ))
	check "$1: frames again" "$(awk -v ms="$ms" -v l="$LIMIT" 'BEGIN { exit !(ms <= l * 1000) }'; echo $?)" \
		"first frame $ms ms after it"
}
# <what> <since (ns)>: the last frame within LIMIT s, none in the 2 s after
stops_within() {
	sleep "$LIMIT"
	last=$(last_frame)
	sleep 2
	after=$(frames_after "$last")
	ms=$(( (${last:-$2} - $2) / 1000000 ))
	check "$1: stopped" "$(awk -v ms="$ms" -v l="$LIMIT" -v n="$after" 'BEGIN { exit !(ms <= l * 1000 && n == 0) }'
		echo $?)" \
		"last frame $ms ms after it, $after frame(s) after that"
}
fault() {
	got=$(key media_fault_napi)
	check "$1: media_fault_napi" "$([ "$got" = "$2" ]; echo $?)" "$got, want $2"
}
# the datapath block's sequence (struct milan_dp seq), or set it; milan-ctrld writes the block only on a change
dp_seq() {
	python3 - "/dev/shm$DPB" "$@" <<'EOF'
import struct, sys
with open(sys.argv[1], "r+b") as f:
    if len(sys.argv) > 2:
        f.seek(8)
        f.write(struct.pack("<I", int(sys.argv[2])))
    else:
        print(struct.unpack_from("<I", f.read(12), 8)[0])
EOF
}
LOG=$TMP/log
lines() {
	n=$(grep -F -c "$2" "$LOG" || true)
	check "$1" "$([ "$n" = "$3" ]; echo $?)" "$n line(s) '$2', want $3"
}

# three of the CPUs this may run on, for the loops and the playout
set -- $(awk '/^Cpus_allowed_list/ { n = split($2, r, ","); for (i = 1; i <= n; ++i) { m = split(r[i], e, "-");
	for (c = e[1]; c <= e[m]; ++c) print c } }' /proc/self/status | tail -n 3)
[ $# = 3 ] || { echo "loops-fallback: needs three CPUs"; exit 1; }

ip link set lo up
ip link add veth0 address 02:00:00:00:00:01 numtxqueues 4 numrxqueues 4 type veth peer name veth1 \
	address 02:00:00:00:00:02 numtxqueues 4 numrxqueues 4
ip link set veth0 up
ip link set veth1 up
"$B/milan-ctrld" -i veth0 -e "$HERE/../config/entity.conf" -g none -n -d "$DPB" -N "$TMP/journal.bin" \
	> "$TMP/ctrld.log" 2>&1 &
CTRLD=$!
i=0
while [ "$(key maap_valid)" != 1 ] && [ "$i" -lt 200 ]; do sleep 0.1; i=$((i + 1)); done
python3 - veth1 "$TMP/cap" <<'EOF' &
import socket, sys, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
s.bind((sys.argv[1], 0))
out = open(sys.argv[2], "w", buffering=1)
while True:
    d = s.recv(2048)
    at = 18 if d[12:14] == b"\x81\x00" else 14
    if d[6:12] == bytes.fromhex("020000000001") and d[at - 2:at] == b"\x22\xf0" and d[at] in (2, 4):
        out.write(f"{time.time_ns()} {d[at]}\n")
EOF
CAP=$!
: > "$TMP/cap"
sleep 600 & T1=$!
sleep 600 & T2=$!

CPUS="$1 $2 $3"
# <log>: milan-mediad -Z with the fake start, in the background (P), once it writes the media block
start() {
	set -- "$1" $CPUS
	"$B/milan-mediad-fake-start" -i veth0 -S 0 -x 3,2 -Z -a "$2" -b "$3" -A "$4" -P 70 -M 480 -d "$DPB" \
		-m "$MDB" 2> "$1" &
	P=$!
	i=0
	while [ "$(key media_writer_pid)" != "$P" ] && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i + 1)); done
}

export AVB_FAKE_NAPI="$TMP/napi"
napi "$T1" 1 68 -5
t=$(now)
start "$LOG"
unread="talker NAPI thread: not read in the 5 s since the start (NAPI get: Input/output error)"
i=0
while ! grep -qF "$unread" "$LOG" && [ "$i" -lt 150 ]; do sleep 0.1; i=$((i + 1)); done
check "not read at the start: held from it" "$([ "$(frames_after "$t")" = 0 ]; echo $?)" \
	"$(frames_after "$t") frame(s) since the start"
fault "held from the start" 1
lines "not read in 5 s: one error with the read" "$unread" 1
napi "$T1" 0 0 0
sleep 2
check "read, not placed: still held" "$([ "$(frames_after "$t")" = 0 ]; echo $?)" \
	"$(frames_after "$t") frame(s) since the start"
lines "read, not placed: one error" "S95avb restart; media_fault_napi" 1

napi "$T1" 1 68 0; t=$(now)
starts_within "placed" "$t"
sleep 1
check "placed: CRF too" "$([ "$(crf_after "$t")" -gt 0 ]; echo $?)" "$(crf_after "$t") CRF frame(s)"
fault "placed" 0
lines "placed: one notice" "placed again, the talker's streams run" 1

seq=$(dp_seq)
dp_seq $((seq | 1))
napi "$T1" 0 0 0; t=$(now)
stops_within "time-shared, no snapshot of the block" "$t"
check "the block not written meanwhile" "$([ "$(dp_seq)" = $((seq | 1)) ]; echo $?)" "seq $(dp_seq)"
dp_seq "$seq"
fault "time-shared" 1
lines "time-shared: one more error" "S95avb restart; media_fault_napi" 2

napi "$T1" 1 68 -5; t=$(now)
sleep 3
check "placed, its NAPI read failing: still held" "$([ "$(frames_after "$t")" = 0 ]; echo $?)" \
	"$(frames_after "$t") frame(s)"
napi 0 0 0 0; t=$(now)
sleep 2
check "not threaded: still held" "$([ "$(frames_after "$t")" = 0 ]; echo $?)" "$(frames_after "$t") frame(s)"
napi "$T2" 1 68 0; t=$(now)
starts_within "threaded again on another thread, placed" "$t"
sleep 1
fault "threaded again" 0
lines "threaded again: one more notice" "placed again, the talker's streams run" 2
lines "the new thread named" "talker NAPI thread $T2 (sleep)" 1
lines "held: no 'no pass' warning for the talker's loop" "talker loop: no pass" 0

kill "$P"
rc=0
wait "$P" || rc=$?
P=
check "SIGTERM ends it cleanly" "$([ "$rc" = 0 ]; echo $?)" "exit status $rc"

napi "$T2" 1 68 0
mv "$TMP/napi" "$TMP/napi.start"
napi "$T2" 1 68 -5
LOG=$TMP/log2
t=$(now)
export AVB_FAKE_NAPI_START="$TMP/napi.start"
start "$LOG"
starts_within "a new start, placed at the start, every read after failing" "$t"
check "placed at the start: the first frame before the first check after it" \
	"$(awk -v ms="$ms" -v l="$FIRST" 'BEGIN { exit !(ms <= l * 1000) }'; echo $?)" "$ms ms, at most $FIRST s"
fault "placed at the start" 0
lines "placed at the start: its line" "talker NAPI thread $T2 (sleep): policy 1 priority 68" 1
kill "$P"
wait "$P" || true
P=

if [ "$fail" -ne 0 ]; then
	echo "--- milan-mediad"; cat "$TMP/log"
	[ ! -f "$TMP/log2" ] || { echo "--- milan-mediad, the new start"; cat "$TMP/log2"; }
	echo "--- milan-ctrld"; cat "$TMP/ctrld.log"
	report_watch loops-fallback
	exit 1
fi
echo "loops-fallback: PASS"
