#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# The sample decode (src/aaf.c, aaf_samples_to_host) in the object that is
# linked into milan-mediad: on arm64 its loop must load, swap and store four
# samples at a time. A compiler that goes back to one at a time gives the same
# sound and takes the listener's margin away unseen, so the build stops here
# instead. Vector code outside a loop is not enough: it would decode one block.
# Other machines are not checked: no board runs them.
# Usage: scripts/check-decode-vector.sh CC OBJECT
set -eu
cc=$1
object=$2
# the object's own machine (ELF e_machine, 183 is AArch64): CC may build for
# another one by an option it does not tell
if [ "$(od -An -tx1 -j18 -N2 "$object" | tr -d ' ')" != b700 ]; then
	echo "check-decode-vector: $object is not arm64, not checked"
	exit 0
fi
# CC may carry options: split it as make does
# shellcheck disable=SC2086
objdump=$($cc -print-prog-name=objdump)
found=$("$objdump" -d --no-show-raw-insn "$object" | awk '
	$2 == "<aaf_samples_to_host>:" { on = 1; next }
	/^$/ { on = 0 }
	!on { next }
	{ at = $1; sub(/:$/, "", at); line[at] = ++n }
	# the last vector load, swap and store so far
	$2 ~ /^ld/ && /[ \t](q[0-9]+|\{?v[0-9]+\.16b)/ { load = n }
	$2 == "rev32" && $3 ~ /^v[0-9]+\.16b/ { swap = n }
	$2 ~ /^st/ && /[ \t](q[0-9]+|\{?v[0-9]+\.16b)/ { store = n }
	# a branch back: the loop from its target to here holds all three
	$2 ~ /^(b|b\..*|cbn?z|tbn?z)$/ {
		for (i = 3; i <= NF; ++i) {
			if ($i ~ /^<aaf_samples_to_host/) { to = line[$(i - 1)] }
		}
		loop = loop || (to && load >= to && swap >= to && store >= to)
		to = 0
	}
	END { print !n ? "nothing" : loop ? "loop" : load && swap && store ? "once" : "scalar" }')
case $found in
loop) echo "check-decode-vector: PASS, $object decodes four samples at a time" ;;
once) echo "check-decode-vector: FAIL, $object decodes four samples at a time outside a loop only" >&2; exit 1 ;;
scalar) echo "check-decode-vector: FAIL, $object decodes one sample at a time" >&2; exit 1 ;;
*) echo "check-decode-vector: FAIL, $objdump shows no aaf_samples_to_host in $object" >&2; exit 1 ;;
esac
