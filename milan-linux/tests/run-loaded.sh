#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# A loaded host on demand (#150), to reproduce the shared build host on which
# the network scripts failed. COMMAND runs on CPUS beside HOGS busy loops on
# the same CPUs. The hogs keep the caller's niceness, and COMMAND runs 5 below
# it. COMMAND's locked-memory limit is 8 MiB. Its exit status is COMMAND's.
#
#   tests/run-loaded.sh 88-95 16 sh tests/run-netns-talker.sh build
#
# usage: run-loaded.sh <cpus> <hogs> <command> [argument...]

set -eu
CPUS=${1:?usage: run-loaded.sh <cpus> <hogs> <command> [argument...]}
HOGS=${2:?usage: run-loaded.sh <cpus> <hogs> <command> [argument...]}
shift 2
pids=
trap 'kill $pids 2>/dev/null || true' EXIT
i=0
while [ "$i" -lt "$HOGS" ]; do
	taskset -c "$CPUS" sh -c 'while :; do :; done' &
	pids="$pids $!"
	i=$((i + 1))
done
rc=0
(ulimit -l 8192 && exec taskset -c "$CPUS" nice -n 5 "$@") || rc=$?
exit "$rc"
