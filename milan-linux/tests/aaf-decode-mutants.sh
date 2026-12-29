#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# The mutants of src/aaf.c's sample decode that tests/test_aaf_decode.c must
# kill. Each one replaces one fragment of a scratch copy. It is killed only if
# the test builds, then exits 1 with the line of the case named with it.
# Anything else fails this script. The test passes on the unchanged copy first.
# Usage: tests/aaf-decode-mutants.sh   (from milan-linux/)
set -eu

scratch=$(mktemp -d "${TMPDIR:-/tmp}/aaf-decode-mutants.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
cp -R src tests config "$scratch"/
killed=0
failed=0

build() {
	(cd "$scratch" && "${CC:-cc}" -std=gnu11 -O2 -Isrc -Iconfig -include config/srp_entity_gen.h -o "$1" \
		tests/test_aaf_decode.c src/aaf.c)
}

if ! build "$scratch/unchanged" || ! "$scratch/unchanged"; then
	echo "aaf decode mutants: the test fails on the unchanged source" >&2
	exit 1
fi

# mutant ID EVIDENCE <<'M'
#   the old fragment, a line "----", the new one
#   EVIDENCE: a regular expression, a line of the test's output
mutant() {
	local id="$1" evidence="$2" why="" line="" rc=0
	cp src/aaf.c "$scratch/src/aaf.c"
	if ! python3 -c '
import sys
from pathlib import Path
path = Path(sys.argv[1])
old, new = sys.stdin.read().removesuffix("\n").split("\n----\n")
source = path.read_text()
if source.count(old) != 1:
    sys.exit("fragment not found exactly once")
path.write_text(source.replace(old, new, 1))
' "$scratch/src/aaf.c"; then
		why="fragment not found exactly once"
	elif ! build "$scratch/mutant" >"$scratch/log" 2>&1; then
		why="does not build"
	else
		timeout 60 "$scratch/mutant" >"$scratch/log" 2>&1 || rc=$?
		line=$(grep -m1 -E "$evidence" "$scratch/log" || :)
		if [ "$rc" -ne 1 ] || [ -z "$line" ]; then
			why="exit $rc, evidence: ${line:-none}"
		fi
	fi
	if [ -n "$why" ]; then
		failed=$((failed + 1))
		echo "mutant $id: FAILED, $why"
	else
		killed=$((killed + 1))
		echo "mutant $id: killed: $line"
	fi
}

# 1: the last sample of the rest left out
mutant 1 '^\[FAIL\] D1 ' <<'M'
	for (; i < count; ++i) {
----
	for (; i + 1 < count; ++i) {
M
# 2: the fourth sample of a block not swapped
mutant 2 '^\[FAIL\] D1 ' <<'M'
			wire[k] = ntohl(wire[k]);
----
			wire[k] = k == 3 ? wire[k] : ntohl(wire[k]);
M
# 3: a whole block for the rest too, past both ends
mutant 3 '^\[FAIL\] D1 ' <<'M'
	for (; count - i >= BLOCK; i += BLOCK) {
----
	for (; i < count; i += BLOCK) {
M
# 4: each block stored a sample late
mutant 4 '^\[FAIL\] D1 ' <<'M'
		memcpy(dst + i, wire, sizeof wire);
----
		memcpy(dst + i + 1, wire, sizeof wire);
M
# 5: the rest's samples right, but read with the block's 16 bytes
mutant 5 '^\[FAIL\] D2 .*touched a guard page' <<'M'
		uint32_t wire;
		memcpy(&wire, src + 4u * i, sizeof wire);
----
		uint32_t wire, block[BLOCK];
		memcpy(block, src + 4u * i, sizeof block);
		__asm__ volatile("" : : "m"(block));
		wire = block[0];
M
# 6: the sample after the output read and stored back
mutant 6 '^\[FAIL\] D3 .*touched a guard page' <<'M'
		dst[i] = (int32_t)ntohl(wire);
	}
}
----
		dst[i] = (int32_t)ntohl(wire);
	}
	int32_t past = *(volatile int32_t *)(dst + count);
	*(volatile int32_t *)(dst + count) = past;
}
M

echo "aaf decode mutants: $killed killed, $failed failed"
[ "$failed" -eq 0 ]
