#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# The sample decode (src/aaf.c, aaf_samples_to_host) in the object that is
# linked into milan-mediad: on arm64 it must load, swap and store four samples
# at a time. A compiler that goes back to one at a time gives the same sound and
# takes the listener's margin away unseen, so the build stops here instead.
# Other machines are not checked: no board runs them.
# Usage: scripts/check-decode-vector.sh CC OBJECT
set -eu
cc=$1
object=$2
# CC may carry options: split it as make does
# shellcheck disable=SC2086
case $($cc -dumpmachine) in
aarch64*) ;;
*) exit 0 ;;
esac
# shellcheck disable=SC2086
objdump=$($cc -print-prog-name=objdump)
code=$("$objdump" -d --no-show-raw-insn "$object" |
	awk '$2 == "<aaf_samples_to_host>:" { on = 1; next } /^$/ { on = 0 } on')
for want in 'ld[rp1u]*[[:space:]].*(q[0-9]+|v[0-9]+\.16b)' 'rev32[[:space:]]+v[0-9]+\.16b' 'st[rp1u]*[[:space:]].*(q[0-9]+|v[0-9]+\.16b)'; do
	if ! printf '%s\n' "$code" | grep -qE "$want"; then
		echo "check-decode-vector: FAIL, $object decodes one sample at a time (no match for $want)" >&2
		exit 1
	fi
done
echo "check-decode-vector: PASS, $object decodes four samples at a time"
