#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# The SK-AM62B-P1's headphone jack on a running media path, between two bridges
# of the SK model on a veth pair (tests/jack.py says what is graded):
#   1. milan-ctrld's cluster names (-C, docs/usb-names.md): the SK model's 71,
#      each stream port's 32 then the stream-port loopback's two, with "Jack
#      Out L" and "Jack Out R" before the input port's "Loopback In" and "Jack
#      In" before the output port's "Loopback Out"
#   2. bridge A (veth0) sends the 32-channel counting ramp of a simulated USB
#      host as four AAF streams of 8 channels; bridge B (veth1), each
#      STREAM_INPUT k bound to A's STREAM_OUTPUT k, plays the jack's clusters of
#      its STREAM_PORT_INPUT 0 into a simulated codec whose crystal runs JPPM
#      off gPTP and whose path holds JLAT us past its buffer (milan-mediad
#      -j sim:JPPM+JLAT:WAV); jack.py maps two stream channels to the jack,
#      grades the codec's recording, and unmaps them
#
# Runs in a private user and network namespace (in-netns.sh); no SCHED_FIFO.
#
# usage: run-netns-jack.sh <build dir of the SK model (make CFG=config/sk-am62b)>
#        (KEEP=DIR keeps the logs and the codec's recording there)

set -eu
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
HERE=$(cd "$(dirname "$0")" && pwd)
JPPM=${JPPM:-150}                       # the simulated codec's crystal against gPTP
# the codec path's fixed latency past its PCM buffer: the SK-AM62B-P1's
# reports about 1.1 ms, more than the 1 ms presentation error that places a
# playout again
JLAT=${JLAT:-1100}

if [ "${1:-}" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-jack.sh <build dir>}")
	# a host that wakes threads late fails the stream checks late: refused here,
	# with its measurement, before any daemon starts (tests/host_ready.py)
	python3 -I "$HERE/host_ready.py" jack || exit $?
	exec timeout --kill-after=10s 180s sh "$HERE/in-netns.sh" sh "$0" --inside "$B"
fi
B=$2
TMP=$(mktemp -d)
DPA=/milan-dp-ja-$$; MDA=/milan-media-ja-$$
DPB=/milan-dp-jb-$$; MDB=/milan-media-jb-$$
PIDS=""
cleanup() {
	status=$?
	stop_watch
	kill $PIDS 2>/dev/null || true
	wait 2>/dev/null || true
	report_early "$status"
	[ -z "${KEEP:-}" ] || cp "$TMP"/*.log "$TMP"/*.wav "$KEEP"/ 2>/dev/null || true
	rm -f "/dev/shm$DPA" "/dev/shm$MDA" "/dev/shm$DPB" "/dev/shm$MDB"
	rm -rf "$TMP"
}
. "$HERE/host_watch.sh"
. "$HERE/recording.sh"
trap cleanup EXIT
# the host through the run, reported beside a failure (tests/host_watch.sh)
start_watch jack

ip link set lo up
ip link add veth0 address 02:00:00:00:00:01 type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
sleep 0.2

E="$HERE/../config/sk-am62b/entity.conf"
grep -q '^entity_model_id=0x024B4C534B000105$' "$E" || { echo "jack: $E is not the SK model"; exit 1; }
fail=0
check() { if [ "$2" = 0 ]; then echo "[PASS] $1: $3"; else echo "[FAIL] $1: $3"; fail=1; fi; }

# -n: a direct link, no MSRP bridge, so a settled sink does not wait for SRP
"$B/milan-ctrld" -i veth0 -e "$E" -g none -n -d "$DPA" -m "$MDA" -N "$TMP/a.bin" > "$TMP/ctrld-a.log" 2>&1 &
PIDS="$!"
"$B/milan-ctrld" -i veth1 -e "$E" -g none -n -d "$DPB" -m "$MDB" -N "$TMP/b.bin" -C "$TMP/cluster-names" \
	> "$TMP/ctrld-b.log" 2>&1 &
PIDS="$PIDS $!"

{
	for d in In Out; do
		n=1; while [ $n -le 32 ]; do
			printf 'AVB %s %02u\n' "$d" $n
			n=$((n + 1))
		done
		if [ $d = In ]; then printf 'Jack Out L\nJack Out R\n'; else printf 'Jack In\n'; fi
		printf 'Loopback %s 01\nLoopback %s 02\n' "$d" "$d"
	done
} > "$TMP/want"
i=0
while [ "$i" -lt 50 ] && ! cmp -s "$TMP/cluster-names" "$TMP/want"; do sleep 0.1; i=$((i + 1)); done
check "1 the SK model's 71 cluster names, the jack's after their port's 32 and the loopback's last on each port" "$(cmp -s "$TMP/cluster-names" "$TMP/want"; echo $?)" \
	"$(wc -l < "$TMP/cluster-names" 2>/dev/null) lines; $(sed -n '32p;33p;34p;35p;36p;37p;68p;69p;70p;71p' "$TMP/cluster-names" 2>/dev/null | tr '\n' '|')"

# as run-netns-maps.sh: a 50 ms PTO and loose bounds absorb the host's stalls
# -B 1000: paced as on the board's 1 Gb/s link; at a veth's 10 Gb/s a talker the host stalled stays late for
# seconds, and any short wait then costs PDUs (run-netns-talker.sh)
"$B/milan-mediad" -i veth0 -r talker,crfout -c 32 -t 8,8,8,8 -S 80 -P 0 -M 2400 -B 1000 -o 50000000 \
	-d "$DPA" -m "$MDA" > "$TMP/mediad-a.log" 2>&1 &
PIDS="$PIDS $!"
# -q: 8 ms of queue, 6.6 ms of them in the codec's buffer, for a wake-up the host makes late: host_ready.py
# allows 5 ms. The default 4 ms leave 2.6 there. With the player stopped for 5 ms the buffer ran dry in 4 of
# 4 runs at 4 ms (the rate read -181 to -202 ppm for +150) and in none of 4 at 8 ms (+150.1 to +151.1).
# The price: a program that waits 3 to 6 ms by itself stays green here
"$B/milan-mediad" -i veth1 -r listener,crf -c 32 -l 8,8,8,8 -S -50 -P 0 -o 50000000 -e 200000000 -Q 20000000 \
	-T 100000000 -q 8000000 -j "sim:$JPPM+$JLAT:$TMP/jack.wav" -d "$DPB" -m "$MDB" > "$TMP/mediad-b.log" 2>&1 &
MEDIAD_B=$!
PIDS="$PIDS $MEDIAD_B"

field() { "$B/milan-dp" "$1" "$2" 2>/dev/null | sed -n "s/^$3=//p"; }
b_locked() { for k in "" 1 2 3; do printf %s "$(field "$DPB" "$MDB" "listener${k}_locked")"; done; }
i=0
while [ "$i" -lt 15 ] && [ "$(field "$DPA" "$MDA" talker3_active)" != 1 ]; do
	sleep 1; i=$((i + 1))
done
for k in 0 1 2 3; do
	python3 -I "$HERE/bind.py" veth0 020000fffe000002 020000fffe000001 "$k" "$k" > /dev/null
done
i=0
while [ "$i" -lt 30 ] && [ "$(b_locked)" != 1111 ]; do
	sleep 1; i=$((i + 1))
done
echo "[INFO] B's inputs locked: $(b_locked) after ${i} s"

if python3 -I "$HERE/jack.py" --b-mac 02:00:00:00:00:02 --wav "$TMP/jack.wav" --log "$TMP/mediad-b.log" \
	--mediad-b "$MEDIAD_B" --ppm "$JPPM" --latency-us "$JLAT"; then
	# it has stopped B's milan-mediad; only this shell can ask how that ended
	ended=0; wait "$MEDIAD_B" || ended=$?
	check "B's milan-mediad stopped without an error" "$ended" "exit $ended"
else
	fail=1
fi
# what the disk did to the simulated card's recording: a refused write is a FAIL (tests/recording.sh)
report_recording || fail=1
if [ "$fail" != 0 ]; then
	for f in "$TMP"/*.log; do echo "--- $f"; tail -30 "$f"; done
	report_watch jack
	exit 1
fi
echo "jack: PASS"
