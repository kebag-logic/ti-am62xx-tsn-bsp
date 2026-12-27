#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# Usage: run-netns-identify.sh CTRLD SHIM [ENTITY]
# Requires root/network-namespace privileges and CPU 0 in the allowed mask.
# Runs Identify button, LED and AECP regressions; prints test results.

#
# The USER-button Identify on the host (IDENTIFY.md): milan-ctrld in a private
# network namespace, its evdev input a FIFO behind identify_evdev.so, its LED
# a directory of regular files, checked by identify_integration.py on the wire.
# Then the long press, which switches the audio tracing (identify_long_press.py).
# The test's directory and datapath block are removed when it passes and kept,
# named, when it fails. It needs CPU 0 in its allowed cpuset.
#
# usage: run-netns-identify.sh <milan-ctrld> <identify_evdev.so> [entity.conf]
set -eu
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ "${1:-}" = --inside ]; then
	ip link set lo up
	ip link add veth0 address 02:00:00:00:00:11 type veth peer name veth1 address 02:00:00:00:00:22
	ip link set veth0 up
	ip link set veth1 up
	python3 -I "$HERE/identify_integration.py" "$2" "$3" "$4" "$5"
	exec python3 -I "$HERE/identify_long_press.py" "$2" "$3" "$4" "$5/long-press"
fi
CTRLD=$(realpath "${1:?milan-ctrld binary}")
SHIM=$(realpath "${2:?identify_evdev.so}")
ENTITY=$(realpath "${3:-$HERE/../config/entity.conf}")
OUT=$(mktemp -d "${TMPDIR:-/tmp}/milan-identify.XXXXXX")
rc=0
sh "$(dirname "$0")/in-netns.sh" "$0" --inside "$CTRLD" "$SHIM" "$ENTITY" "$OUT" || rc=$?
if [ "$rc" -ne 0 ]; then
	echo "identify: FAIL (rc $rc); its log, LED files and datapath block are kept: $OUT $(cat "$OUT/shm-path" 2>/dev/null)"
	exit "$rc"
fi
rm -f "$(cat "$OUT/shm-path")" "$(cat "$OUT/long-press/shm-path")"
rm -rf "$OUT"
echo "identify: PASS"
