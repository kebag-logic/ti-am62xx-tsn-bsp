#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# The banks' handoff (#179 R3) as the instructions an ARMv8.3 core runs, where a relaxed load and plain stores do not
# order. Housekeeping's request is a release store (STLR) after its take returned the spare. The loop, seeing a
# changed request, takes an acquire fence (DMB ISHLD) before it reads spare_back, which it acquires, and publishes
# the bank it completed with a release store of done. The take acquires done and hands the spare back with a release
# store. None of them uses an exclusive pair or a read-modify-write. Built without inlining, so that bank_handoff is
# its own function. Skipped where there is no aarch64-linux-gnu-gcc.
# Usage: tests/loop-prof-asm.sh <output directory>   (from milan-linux/)
set -eu
cc=${AARCH64_CC:-aarch64-linux-gnu-gcc}
od=${AARCH64_OBJDUMP:-aarch64-linux-gnu-objdump}
if ! command -v "$cc" >/dev/null || ! command -v "$od" >/dev/null; then
	echo "check-loop-prof-asm: SKIP, no $cc"
	exit 0
fi
out=${1:?the output directory}
mkdir -p "$out"
"$cc" -std=gnu11 -O2 -march=armv8.3-a+rcpc -fno-inline -Isrc -Iconfig -c src/loop_prof.c -o "$out/loop_prof-rcpc.o"
"$od" -d --no-show-raw-insn "$out/loop_prof-rcpc.o" >"$out/loop_prof-rcpc.dis"

# where in struct prof_stats the loop notes the request it saw: only the branch "the request changed" stores there
printf '#include <stddef.h>\n#include "loop_prof.h"\nchar at[offsetof(struct prof_stats, served)];\n' |
	"$cc" -std=gnu11 -Isrc -Iconfig -xc -c - -o "$out/served-at.o"
served=$((0x$("$od" -t "$out/served-at.o" | awk '$NF == "at" { print $(NF - 1) }')))

fails=0
# want <function> <what it says> <path>...: the function's paths are these and no other.
# A path is its ordered and atomic instructions as they run (asm_paths.py), so where the compiler puts a block does not
# count. A path that stores the request it saw begins with "served:". LDAR orders at least as much as LDAPR and is read
# as one.
want() {
	local fn="$1" what="$2" got
	shift 2
	got=$(python3 -I "$(dirname "$0")/asm_paths.py" "$out/loop_prof-rcpc.dis" "$fn" served "$served" | sed 's/ldar/ldapr/g' | sort -u)
	if [ "$got" = "$(printf '%s\n' "$@" | sort -u)" ]; then
		echo "[PASS] $fn: $what (paths: $#)"
	else
		printf '[FAIL] %s: %s; its paths:\n%s\n' "$fn" "$what" "${got:-not read}"
		fails=$((fails + 1))
	fi
}

want prof_bank_request "the request, a release store" "stlr"
want bank_handoff "a changed request: an acquire fence, then spare_back acquired; done, a release store" \
	"none" "ldaprb" "ldaprb stlr" "served: dmb.ishld ldaprb" "served: dmb.ishld ldaprb stlr"
want prof_bank_take "done acquired, spare_back a release store" "ldapr" "ldapr stlrb"

if [ "$fails" -ne 0 ]; then
	echo "check-loop-prof-asm: FAIL ($fails)"
	exit 1
fi
echo "check-loop-prof-asm: PASS"
