#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# tests/record_bracket.sh with the real capture.py (--handshake) on a veth pair
# in a network namespace, against a stand-in for milan-mediad's counters that
# publishes them 100 ms late, as its housekeeping does (#150). An overrun
# inside the 1 s record, just after its start or just before its end, must be
# counted; one well before or after it must not. A capture stalled through the
# record keeps the frames the kernel received inside it, and none from before
# or after; one whose go is published late keeps the record's first frames or
# fails. Counts that are missing, doubled or not numbers, a failed read, a
# capture that fails to write its file and one that exits failing break the
# bracket.
# usage: tests/test_record_bracket.sh
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "${1:-}" != --inside ]; then
	# an overrun is placed 50 ms from the record's start or end, by the clock: a host that wakes threads late places
	# it outside, so it is refused here, with its measurement (tests/host_ready.py)
	python3 -I "$HERE/host_ready.py" test_record_bracket || exit $?
	exec sh "$HERE/in-netns.sh" sh "$0" --inside
fi
. "$HERE/record_bracket.sh"
. "$HERE/host_watch.sh"
TMP=$(mktemp -d)
SEND= PUB=
cleanup() { stop_watch; kill $SEND $PUB 2>/dev/null; wait 2>/dev/null; rm -rf "$TMP"; }
trap cleanup EXIT
# the host through the run, reported beside a failure
start_watch test_record_bracket
ip link set lo up
ip link add veth0 type veth peer name veth1
ip link set veth0 up
ip link set veth1 up
# frames of the capture's ethertype, 2 every ms, all the test long
python3 -I -c '
import socket, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind(("veth0", 0))
f = b"\xff" * 6 + b"\x02\x00\x00\x00\x00\x01" + b"\x22\xf0" + bytes(60)
while True:
	s.send(f); s.send(f); time.sleep(0.001)
' &
SEND=$!
# the stand-in: every 100 ms, FRAMES_TX moves and the overruns staged in
# $TMP/staged at the last tick are published, so a count shows 100 to 200 ms late
echo 0 > "$TMP/staged"
echo "0 0" > "$TMP/block"
sh -c 'n=0 prev=0; while :; do sleep 0.1; n=$((n + 800)); echo "$n $prev" > "$1/block.new"; mv "$1/block.new" "$1/block"; prev=$(cat "$1/staged"); done' sh "$TMP" &
PUB=$!
# READ_DELAY: a reader as slow as milan-dp on a loaded host
counts() { [ -z "${READ_DELAY:-}" ] || sleep "$READ_DELAY"; cut -d" " -f2 "$TMP/block"; }
moves() { cut -d" " -f1 "$TMP/block"; }
overrun() { echo $(($(cat "$TMP/staged") + 1)) > "$TMP/staged"; }
fails=0
# one record: INJECT ("" none, start+S, end-S, before, after+S) places an overrun
run() {
	name=$1 inject=$2 want=$3
	hs=$TMP/hs-$name; mkdir "$hs"
	[ "$inject" != before ] || { overrun; sleep 0.5; }
	python3 -I "$HERE/capture.py" veth1 "$TMP/$name.pcap" 1 --handshake "$hs" > "$TMP/$name.log" 2>&1 &
	cap=$! inj=
	case $inject in
	start+*) ( bracket_wait "$hs/go" $cap 3000 && sleep "${inject#start+}" && overrun ) & inj=$! ;;
	end-*) ( bracket_wait "$hs/go" $cap 3000 && sleep "$(awk -v s="${inject#end-}" 'BEGIN { print 1 - s }')" && overrun ) & inj=$! ;;
	after+*) ( bracket_wait "$hs/ended" $cap 3000; sleep "${inject#after+}"; overrun ) & inj=$! ;;
	esac
	c0=$(bracket_start "$hs" $cap counts) || c0=none
	c1=$(bracket_end "$hs" $cap 1 counts moves) || c1=none
	wait $cap
	[ -z "$inj" ] || wait $inj
	if [ "$c0" = none ] || [ "$c1" = none ]; then got=none
	elif [ "$c1" -gt "$c0" ]; then got=counted
	else got=clean; fi
	if [ "$got" = "$want" ]; then echo "[PASS] $name: $got ($c0 -> $c1)"; else
		echo "[FAIL] $name: $got ($c0 -> $c1), want $want"; fails=$((fails + 1)); fi
}
run none "" clean
run inside-start start+0.05 counted
run inside-end end-0.05 counted
READ_DELAY=0.3
run inside-start-slow start+0.05 counted
READ_DELAY=
run before before clean
run after after+0.6 clean
# no go: a capture that cannot open its interface makes no ready
mkdir "$TMP/hs-no"
python3 -I "$HERE/capture.py" nosuch0 "$TMP/no.pcap" 1 --handshake "$TMP/hs-no" > "$TMP/no.log" 2>&1 &
cap=$!
c0=$(bracket_start "$TMP/hs-no" $cap counts) && got=started || got=none
wait $cap
[ "$got" = none ] && echo "[PASS] no ready: the bracket fails" || { echo "[FAIL] no ready: $got"; fails=$((fails + 1)); }
verdict() { # NAME CONDITION-STATUS DETAIL
	if [ "$2" = 0 ]; then echo "[PASS] $1: $3"; else echo "[FAIL] $1: $3"; fails=$((fails + 1)); fi
}
# a capture stalled from its ready through the record's end: 20 frames sent
# before the go, 20 inside the record, 20 after its end, all still queued when
# it resumes. The other sender is paused, so the socket holds them all
tagged() { # TAG: 20 frames of the capture's ethertype carrying TAG
	python3 -I -c '
import socket, sys
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind(("veth0", 0))
for i in range(20):
	s.send(b"\xff" * 6 + b"\x02\x00\x00\x00\x00\x01" + b"\x22\xf0" + sys.argv[1].encode() + bytes(54))
' "$1"
}
kill -STOP $SEND
hs=$TMP/hs-queued; mkdir "$hs"
python3 -I "$HERE/capture.py" veth1 "$TMP/queued.pcap" 1 --handshake "$hs" > "$TMP/queued.log" 2>&1 &
cap=$!
bracket_wait "$hs/ready" $cap 3000
kill -STOP $cap
tagged BEFORE
c0=$(bracket_start "$hs" $cap counts) || c0=none
tagged INSIDE
sleep 1.2
tagged AFTERS
kill -CONT $cap
c1=$(bracket_end "$hs" $cap 1 counts moves) || c1=none
crc=0
wait $cap || crc=$?
kill -CONT $SEND
n() { grep -c "$1" "$TMP/queued.tags"; }
python3 -I -c '
import sys
d = open(sys.argv[1], "rb").read()
for t in (b"BEFORE", b"INSIDE", b"AFTERS"):
	print("\n".join([t.decode()] * d.count(t)))
' "$TMP/queued.pcap" > "$TMP/queued.tags"
verdict "a stalled capture: the frames received inside the record, none before or after" \
	"$(bracket_ok "${c0#none}" "${c1#none}" $crc && [ "$(n BEFORE)" = 0 ] && [ "$(n INSIDE)" = 20 ] && [ "$(n AFTERS)" = 0 ]; echo $?)" \
	"before $(n BEFORE), inside $(n INSIDE), after $(n AFTERS) of 20 each; counts $c0 -> $c1, capture exit $crc"
# the caller stalled between its go's time and the rename that publishes it,
# while the capture reads on: 120 frames sent in that gap, more than the 64 it
# holds back for the go. It must keep them all or fail; never a record without
# its start
kill -STOP $SEND
hs=$TMP/hs-late; mkdir "$hs"
python3 -I "$HERE/capture.py" veth1 "$TMP/late.pcap" 1 --handshake "$hs" > "$TMP/late.log" 2>&1 &
cap=$!
bracket_wait "$hs/ready" $cap 3000
python3 -I -c '
import os, socket, sys, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW)
s.bind(("veth0", 0))
go = os.path.join(sys.argv[1], "go.new")
while not os.path.exists(go) or os.stat(go).st_size == 0:
	time.sleep(0.0001)
for i in range(120):
	s.send(b"\xff" * 6 + b"\x02\x00\x00\x00\x00\x01" + b"\x22\xf0" + b"LATE" + bytes([i]) + bytes(55))
	time.sleep(0.000125)
open(os.path.join(sys.argv[1], "sent"), "w").close()
' "$hs" &
late=$!
# the rename waits for the last frame, and the capture has 0.3 s to read them
mv() { while [ ! -e "$hs/sent" ]; do sleep 0.01; done; sleep 0.3; command mv "$@"; }
c0=$(bracket_start "$hs" $cap counts) || c0=none
unset -f mv
wait $late
c1=$(bracket_end "$hs" $cap 1 counts moves) || c1=none
crc=0
wait $cap || crc=$?
kill -CONT $SEND
kept=$(python3 -I -c 'import sys; print(open(sys.argv[1], "rb").read().count(b"LATE"))' "$TMP/late.pcap")
verdict "a go published late: the record keeps its first frames or fails" \
	"$(if bracket_ok "${c0#none}" "${c1#none}" $crc; then [ "$kept" = 120 ]; else [ ! -e "$hs/ended" ]; fi; echo $?)" \
	"$kept of 120 kept; counts $c0 -> $c1, capture exit $crc, $(tail -1 "$TMP/late.log")"
# the counts: one snapshot, each field once and unsigned
snap_ok() { printf 'talker_underruns=0\ntalker_overruns=3\ntalker_frames_tx=8\n'; }
snap_missing() { printf 'talker_frames_tx=8\n'; }
snap_twice() { printf 'talker_underruns=0\ntalker_underruns=1\ntalker_overruns=3\n'; }
snap_word() { printf 'talker_underruns=none\ntalker_overruns=3\n'; }
snap_failed() { printf 'talker_underruns=0\ntalker_overruns=3\n'; return 1; }
for k in ok missing twice word failed; do
	got=$(bracket_fields snap_$k talker_underruns talker_overruns) && st=0 || st=1
	want=1
	[ "$k" != ok ] || want=0
	verdict "the counts, $k" "$([ "$st" = "$want" ] && { [ "$k" != ok ] || [ "$got" = "0 3" ]; } && \
		{ [ "$k" = ok ] || [ -z "$got" ]; }; echo $?)" "status $st, '$got'"
done
blank() { echo " "; }
hs=$TMP/hs-blank; mkdir "$hs"; : > "$hs/ready"
got=$(bracket_start "$hs" $$ blank) && st=0 || st=1
verdict "a start whose counts are blank fails, and gives no go" "$([ "$st" = 1 ] && [ ! -e "$hs/go" ]; echo $?)" "status $st"
# a capture that cannot write its record exits 1 and makes no ended
hs=$TMP/hs-full; mkdir "$hs"
python3 -I "$HERE/capture.py" veth1 /dev/full 1 --handshake "$hs" > "$TMP/full.log" 2>&1 &
cap=$!
c0=$(bracket_start "$hs" $cap counts) || c0=
c1=$(bracket_end "$hs" $cap 1 counts moves) || c1=
crc=0
wait $cap || crc=$?
verdict "a capture whose file fails to close: no ended, exit 1, no bracket" \
	"$([ ! -e "$hs/ended" ] && [ "$crc" = 1 ] && ! bracket_ok "$c0" "$c1" $crc; echo $?)" \
	"ended $([ -e "$hs/ended" ] && echo made || echo none), exit $crc, counts '$c0' -> '$c1': $(tr '\n' ' ' < "$TMP/full.log")"
verdict "valid counts and both markers, the capture exiting 1: no bracket" "$(! bracket_ok "0 0" "0 0" 1; echo $?)" \
	"bracket_ok '0 0' '0 0' 1"
[ "$fails" -eq 0 ] || { report_watch test_record_bracket; exit 1; }
echo "test_record_bracket: PASS"
