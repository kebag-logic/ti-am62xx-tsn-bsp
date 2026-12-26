#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-mediad -Z's talker follows the check of its fallback NAPI thread
# (rtc_poll.c fallback_check, talker_hold), with the real loops, talker and
# media block and the driver's part of the start left out
# (tests/rtc_poll_fake_start.c: the netdev family's answers come from a file
# this writes). The far end of a veth pair counts the talker's AAF frames:
#   - it starts held: not placed at the start, no frame, media_fault_napi=1,
#     one error naming the repair;
#   - placed: frames again within LIMIT s, the fault cleared, one notice;
#   - time-shared again while the datapath block reads as being written (its
#     sequence odd, so the talker has no snapshot of it): the last frame
#     within LIMIT s, none after, the fault set, one more error;
#   - a NAPI read that fails never releases it, nor does a NAPI not threaded;
#     threaded again on another thread, placed: frames again, one notice.
# Runs in a private user and network namespace (unshare -rn), no SCHED_FIFO.
#
# usage: run-netns-loops-fallback.sh <build dir>

set -e
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-loops-fallback.sh <build dir>}")
	exec timeout --kill-after=5s 120s unshare -rn sh "$0" --inside "$B"
fi
B=$2
LIMIT=2.5       # s: a check each second, a tick of 100 ms, a read of the datapath block each 10 ms; and a loaded host
TMP=$(mktemp -d)
DPB=/milan-dp-fallback-$$; MDB=/milan-media-fallback-$$
CTRLD= P= CAP= T1= T2=
cleanup() {
	kill $P $CAP $CTRLD $T1 $T2 2>/dev/null || true
	wait 2>/dev/null || true
	rm -f "/dev/shm$DPB" "/dev/shm$MDB"
	rm -rf "$TMP"
}
trap cleanup EXIT

fail=0
check() { if [ "$2" = 0 ]; then echo "[PASS] $1: $3"; else echo "[FAIL] $1: $3"; fail=1; fi; }
key() { "$B/milan-dp" "$DPB" "$MDB" 2>/dev/null | sed -n "s/^$1=//p"; }
now() { date +%s%N; }
# the talker's fallback as the fake kernel answers: <thread> <policy> <priority> <NAPI read errno>
napi() { echo "11 $1 $2 $3 $4" > "$TMP/napi.new" && mv "$TMP/napi.new" "$TMP/napi"; }
# frames captured after a time (ns)
frames_after() { awk -v t="$1" '$1 > t { n++ } END { print n + 0 }' "$TMP/cap"; }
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
lines() {
	n=$(grep -F -c "$2" "$TMP/log" || true)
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
    if d[6:12] == bytes.fromhex("020000000001") and d[at - 2:at] == b"\x22\xf0" and d[at] == 2:
        out.write(f"{time.time_ns()}\n")
EOF
CAP=$!
: > "$TMP/cap"
sleep 600 & T1=$!
sleep 600 & T2=$!

napi "$T1" 0 0 0
t=$(now)
AVB_FAKE_NAPI="$TMP/napi" "$B/milan-mediad-fake-start" -i veth0 -S 0 -x 3,2 -Z -a "$1" -b "$2" -A "$3" -P 70 \
	-M 480 -d "$DPB" -m "$MDB" 2> "$TMP/log" &
P=$!
i=0
while [ "$(key media_writer_pid)" != "$P" ] && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i + 1)); done
sleep 3
check "not placed at the start: held from it" "$([ "$(frames_after "$t")" = 0 ]; echo $?)" \
	"$(frames_after "$t") frame(s) since the start"
fault "held from the start" 1
lines "not placed at the start: one error" "S95avb restart; media_fault_napi" 1

napi "$T1" 1 68 0; t=$(now)
starts_within "placed" "$t"
sleep 1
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

kill "$P"
rc=0
wait "$P" || rc=$?
P=
check "SIGTERM ends it cleanly" "$([ "$rc" = 0 ]; echo $?)" "exit status $rc"

if [ "$fail" -ne 0 ]; then
	echo "--- milan-mediad"; cat "$TMP/log"
	echo "--- milan-ctrld"; cat "$TMP/ctrld.log"
	echo "loops-fallback: FAIL"
	exit 1
fi
echo "loops-fallback: PASS"
