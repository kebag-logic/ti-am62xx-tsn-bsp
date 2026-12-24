#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# tests/record_bracket.sh with the real capture.py (--handshake) on a veth pair
# in a network namespace, against a stand-in for milan-mediad's counters that
# publishes them 100 ms late, as its housekeeping does (#150). An overrun
# inside the 1 s record, just after its start or just before its end, must be
# counted; one well before or after it must not.
# usage: tests/test_record_bracket.sh
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "${1:-}" != --inside ]; then
	exec unshare -rn sh "$0" --inside
fi
. "$HERE/record_bracket.sh"
TMP=$(mktemp -d)
cleanup() { kill $SEND $PUB 2>/dev/null; wait 2>/dev/null; rm -rf "$TMP"; }
trap cleanup EXIT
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
[ "$fails" -eq 0 ] && echo "test_record_bracket: PASS" || { echo "test_record_bracket: FAIL ($fails)"; exit 1; }
