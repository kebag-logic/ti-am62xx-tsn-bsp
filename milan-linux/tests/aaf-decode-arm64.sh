#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# The sample decode as the arm64 code a release runs: aaf.c built with the
# image's optimization and CPU, checked as the image's build checks it
# (scripts/check-decode-vector.sh), and that object run by test_aaf_decode.
# The check must also refuse the same source built one sample at a time.
# Skipped without aarch64-linux-gnu-gcc. The run needs an emulator of arm64
# programs, or an arm64 host: without one it is left out, and says so.
# Usage: tests/aaf-decode-arm64.sh <output directory>   (from milan-linux/)
set -eu
cc=${AARCH64_CC:-aarch64-linux-gnu-gcc}
run=${AARCH64_RUN:-qemu-aarch64}
if ! command -v "$cc" >/dev/null; then
	echo "check-aaf-decode-arm64: SKIP, no $cc"
	exit 0
fi
out=${1:?the output directory}
mkdir -p "$out"
flags=(-std=gnu11 -O2 -mcpu=cortex-a53 -Wall -Wextra -Werror -Isrc -Iconfig -include config/srp_entity_gen.h)

"$cc" "${flags[@]}" -c src/aaf.c -o "$out/aaf.o"
scripts/check-decode-vector.sh "$cc" "$out/aaf.o"
"$cc" "${flags[@]}" -fno-tree-vectorize -c src/aaf.c -o "$out/aaf-scalar.o"
if scripts/check-decode-vector.sh "$cc" "$out/aaf-scalar.o" 2>/dev/null; then
	echo "check-aaf-decode-arm64: FAIL, the check passes an object that is not vectorized" >&2
	exit 1
fi

"$cc" "${flags[@]}" -static -o "$out/test_aaf_decode" tests/test_aaf_decode.c "$out/aaf.o"
if [ "$(uname -m)" = aarch64 ]; then
	"$out/test_aaf_decode"
elif command -v "$run" >/dev/null; then
	"$run" "$out/test_aaf_decode"
else
	echo "check-aaf-decode-arm64: PASS for the object; not run, no $run"
	exit 0
fi
echo "check-aaf-decode-arm64: PASS"
