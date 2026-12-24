#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# The gate's orders as the instructions an ARMv8.3 core runs (#125). There an
# acquire load becomes LDAPR, which an earlier STLR does not order: the busy = 1
# store then the check of the gate (V), and the close then the quiet load, hold
# only as seq_cst, so V and the quiet load must be LDAR. On the A53 both orders
# give LDAR, which is why this builds for +rcpc. Built without inlining, so that
# each step of the gate is its own function. The writers and the gate have no
# exclusive pair and no read-modify-write, and playout_main no exclusive pair.
# Skipped where there is no aarch64-linux-gnu-gcc.
# Usage: tests/playout-asm.sh <output directory>   (from milan-linux/)
set -eu
cc=${AARCH64_CC:-aarch64-linux-gnu-gcc}
od=${AARCH64_OBJDUMP:-aarch64-linux-gnu-objdump}
if ! command -v "$cc" >/dev/null || ! command -v "$od" >/dev/null; then
	echo "check-playout-asm: SKIP, no $cc"
	exit 0
fi
out=${1:?the output directory}
mkdir -p "$out"
"$cc" -std=gnu11 -O2 -march=armv8.3-a+rcpc -fno-inline -Isrc -Iconfig -c src/playout.c -o "$out/playout-rcpc.o"
"$od" -d --no-show-raw-insn "$out/playout-rcpc.o" >"$out/playout-rcpc.dis"

# A function's ordered and atomic instructions, in program order
ops() {
	awk -v f="<$1>:" '$2 == f { on = 1; next } /^[0-9a-f]+ </ { on = 0 }
		on && $2 ~ /^(ldar|ldapr|stlr|ld[a]?xr|st[l]?xr|cas|swp|ldadd|ldclr|ldset|dmb)/ { printf "%s ", $2 }' \
		"$out/playout-rcpc.dis"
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

want enter '^(ldar|ldapr) stlr ldar stlr $' "L0, busy = 1, V as LDAR, and the refusal's busy = 0"
want leave '^stlr $' "busy = 0, a release"
want gate_quiet '^ldar $' "the quiet load as LDAR"
want gate_close '^stlr $' "the close, a store"
want gate_open '^stlr $' "the open, a store"
for fn in span routed playout_write_span playout_write_record; do
	want "$fn" '^((ldar|ldapr|stlr|dmb)[a-z]* )*$' "no exclusive pair and no read-modify-write"
done
want playout_main '^(((ldar|ldapr|stlr|dmb|cas|swp|ldadd|ldclr|ldset)[a-z]*) )*$' "no exclusive pair"

if [ "$fails" -ne 0 ]; then
	echo "check-playout-asm: FAIL ($fails)"
	exit 1
fi
echo "check-playout-asm: PASS"
