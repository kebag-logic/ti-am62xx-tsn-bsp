#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# What the media telemetry adds to a pass of each media thread, in instructions: bench_tm_pass runs the threads' own
# arm64 objects through the same 48 slots, with it and without, under an emulator that names every instruction. This
# says nothing of caches: a board's clock has the last word. It is not part of make check, which has no emulator.
#
# usage: run-tm-cost.sh <bench_tm_pass> <objdump> <qemu-aarch64 and its options...>
# by:    make -C milan-linux tm-cost O=<dir> CC=<arm64 compiler> QEMU="qemu-aarch64 -L <its sysroot>"

set -eu
BENCH=$(realpath "$1")
OBJDUMP=$2
shift 2
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$BENCH.runs                 # the traces, some 100 MB, stay for a closer look
mkdir -p "$OUT"
ulimit -c 0

# <section>: its address and size
section() { "$OBJDUMP" -h "$BENCH" | awk -v s="$1" '$2 == s { print "0x" $4, "0x" $3 }'; }
# <listener|talker> <0|1: with the telemetry> <qemu...>: a line a slot, the instructions between its clock readings
count() {
	loop=$1 tm=$2
	shift 2
	code=$loop
	[ "$tm" = 0 ] || code=${loop}_tm
	run=$OUT/$loop$tm
	for s in slotmark wakemark clockmark "${code}code" "${code}cold"; do section "$s"; done > "$run.at"
	only=$(awk '{ printf "%s%s+%s", (NR > 1 ? "," : ""), $1, $2 }' "$run.at")
	timeout 60 "$@" -one-insn-per-tb -d exec,nochain -dfilter "$only" -D "$run.trace" "$BENCH" bench "$loop" "$tm" > "$run.log"
	python3 -I "$HERE/tm_cost.py" count "$run.trace" "$run.at" > "$run.slots"
}
for l in listener talker; do
	count "$l" 0 "$@"
	count "$l" 1 "$@"
	python3 -I "$HERE/tm_cost.py" compare "$l" "$OUT/${l}0.slots" "$OUT/${l}1.slots"
done
