#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Dynamic maps and the presentation time offset on a running 4x4 + CRF media
# path, between two bridges on a veth pair (tests/maps.py says what is graded).
# Bridge A (veth0) sends the 32-channel counting ramp of a simulated USB host
# as four AAF streams of 8, 8, 8 and 8 channels; bridge B (veth1), each
# STREAM_INPUT k bound to A's STREAM_OUTPUT k, records them to a WAV file.
# Once B's inputs are locked, maps.py edits A's output maps and B's input
# maps with every stream running, grades the recording, then sets one of A's
# outputs to another presentation time offset and reads it on the wire.
#
# Runs in a private user and network namespace (in-netns.sh); no SCHED_FIFO.
#
# usage: run-netns-maps.sh <build dir>

set -eu
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
HERE=$(cd "$(dirname "$0")" && pwd)
KIT=$(cd "$HERE/../../validation/pb2-tsn" && pwd)

if [ "${1:-}" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-maps.sh <build dir>}")
	# a host that wakes threads late fails the stream checks late: refused here,
	# with its measurement, before any daemon starts (tests/host_ready.py)
	python3 -I "$HERE/host_ready.py" maps || exit $?
	exec sh "$HERE/in-netns.sh" sh "$0" --inside "$B"
fi
B=$2
TMP=$(mktemp -d)
DPA=/milan-dp-ma-$$; MDA=/milan-media-ma-$$
DPB=/milan-dp-mb-$$; MDB=/milan-media-mb-$$
PIDS=""
cleanup() {
	status=$?
	stop_watch
	kill $PIDS 2>/dev/null || true
	wait 2>/dev/null || true
	report_early "$status"
	rm -f "/dev/shm$DPA" "/dev/shm$MDA" "/dev/shm$DPB" "/dev/shm$MDB"
	rm -rf "$TMP"
}
. "$HERE/recording.sh"
. "$HERE/host_watch.sh"
trap cleanup EXIT
# the host through the run, reported beside a failure (tests/host_watch.sh)
start_watch maps

ip link set lo up
ip link add veth0 address 02:00:00:00:00:01 type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
sleep 0.2

E="$HERE/../config/entity.conf"
grep -q '^talker_stream_sources=0x5$' "$E" || { echo "maps: the config is not the 4x4 + CRF model"; exit 1; }
# -n: a direct link, no MSRP bridge, so a settled sink does not wait for SRP
"$B/milan-ctrld" -i veth0 -e "$E" -g none -n -d "$DPA" -m "$MDA" -N "$TMP/a.bin" > "$TMP/ctrld-a.log" 2>&1 &
PIDS="$!"
"$B/milan-ctrld" -i veth1 -e "$E" -g none -n -d "$DPB" -m "$MDB" -N "$TMP/b.bin" > "$TMP/ctrld-b.log" 2>&1 &
PIDS="$PIDS $!"
# map edits through milan-mediad's start, as milan-bridge.sh starts milan-ctrld first: a controller edits B's
# input port and A's output port without a pause from before each milan-mediad starts until 3 s after
# (tests/edit_startup.py); every edit must be SUCCESS (Milan v1.2 5.3.9.1, 5.3.10.1)
python3 -I "$HERE/edit_startup.py" veth0 02:00:00:00:00:02 input "$TMP/ready-b" 3 > "$TMP/edits-b.log" 2>&1 &
EDITS_B=$!
python3 -I "$HERE/edit_startup.py" veth1 02:00:00:00:00:01 output "$TMP/ready-a" 3 > "$TMP/edits-a.log" 2>&1 &
EDITS_A=$!
i=0
while [ "$i" -lt 100 ] && ! { [ -e "$TMP/ready-a" ] && [ -e "$TMP/ready-b" ]; }; do
	sleep 0.1; i=$((i + 1))
done
# as run-netns-4x4.sh: a 50 ms PTO and loose bounds absorb the host's stalls
# -B 1000: paced as on the board's 1 Gb/s link; at a veth's 10 Gb/s a talker the host stalled stays late for
# seconds, and any short wait then costs PDUs (run-netns-talker.sh)
"$B/milan-mediad" -i veth0 -r talker,crfout -c 32 -t 8,8,8,8 -S 80 -P 0 -M 2400 -B 1000 -o 50000000 \
	-d "$DPA" -m "$MDA" > "$TMP/mediad-a.log" 2>&1 &
PIDS="$PIDS $!"
# -e 4 x PTO: the test's 50 ms PTO is far above Milan's 2 ms maximum, beyond the default window (2.126 ms)
"$B/milan-mediad" -i veth1 -r listener,crf -c 32 -l 8,8,8,8 -S -50 -W "$TMP/b.wav" -P 0 -o 50000000 -e 200000000 -Q 20000000 \
	-T 100000000 -d "$DPB" -m "$MDB" > "$TMP/mediad-b.log" 2>&1 &
MEDIAD_B=$!
PIDS="$PIDS $MEDIAD_B"

# a key of a bridge's milan-dp view, empty while its blocks are not there yet
field() { "$B/milan-dp" "$1" "$2" 2>/dev/null | sed -n "s/^$3=//p"; }
edits=0
wait "$EDITS_B" || edits=1
wait "$EDITS_A" || edits=1
cat "$TMP/edits-b.log" "$TMP/edits-a.log"
# and the media planes did start inside the edits: both report routing by the maps
if [ "$edits" -ne 0 ] || [ "$(field "$DPB" "$MDB" maps_supported)" != 1 ] ||
	[ "$(field "$DPA" "$MDA" talker_maps_supported)" != 1 ]; then
	echo "[FAIL] map edits through milan-mediad's start: B maps_supported=$(field "$DPB" "$MDB" maps_supported)," \
		"A talker_maps_supported=$(field "$DPA" "$MDA" talker_maps_supported)"
	for f in "$TMP"/*.log; do echo "--- $f"; tail -20 "$f"; done
	report_watch maps
	exit 1
fi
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

fail=0
python3 -I "$HERE/maps.py" --a-mac 02:00:00:00:00:01 --b-mac 02:00:00:00:00:02 --milan-dp "$B/milan-dp" \
	--dp-a "$DPA" --media-a "$MDA" --dp-b "$DPB" --media-b "$MDB" --wav "$TMP/b.wav" --mediad-b "$MEDIAD_B" \
	--ramp-dir "$KIT" || fail=1
# what the disk did to the simulated card's recording: a refused write is a FAIL (tests/recording.sh)
report_recording || fail=1
if [ "$fail" != 0 ]; then
	for f in "$TMP"/*.log; do echo "--- $f"; tail -40 "$f"; done
	report_watch maps
	exit 1
fi
