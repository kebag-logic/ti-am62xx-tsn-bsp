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

# A function's ordered and atomic instructions, in program order, a fence with its option (dmb.ishld)
ops() {
	awk -v n="$1" '$2 == "<" n ">:" || $2 ~ "^<" n "\\.[a-z]+\\.[0-9]+>:$" { on = 1; next } /^[0-9a-f]+ </ { on = 0 }
		on && $2 ~ /^(ldar|ldapr|stlr|ld[a]?xr|st[l]?xr|cas|swp|ldadd|ldclr|ldset)/ { printf "%s ", $2 }
		on && $2 == "dmb" { printf "dmb.%s ", $3 }' "$out/loop_prof-rcpc.dis"
}

fails=0
want() {
	local fn="$1" re="$2" what="$3" got
	got=$(ops "$fn")
	if [[ "$got" =~ $re ]]; then
		echo "[PASS] $fn: $what ($got)"
	else
		echo "[FAIL] $fn: $what; found: ${got:-nothing}"
		fails=$((fails + 1))
	fi
}

want prof_bank_request '^stlr $' "the request, a release store"
want bank_handoff '^((ldarb|ldaprb) )?dmb\.ishld (ldarb|ldaprb) stlr $' \
	"a changed request: an acquire fence, then spare_back acquired; done, a release store"
want prof_bank_take '^(ldar|ldapr) stlrb $' "done acquired, spare_back a release store"

if [ "$fails" -ne 0 ]; then
	echo "check-loop-prof-asm: FAIL ($fails)"
	exit 1
fi
echo "check-loop-prof-asm: PASS"
