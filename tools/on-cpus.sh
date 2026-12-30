#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# on-cpus.sh LIST COMMAND ARGS: runs COMMAND on the CPUs of LIST, as taskset -c takes it, or anywhere when it is empty.
# For checks that measure time: on CPUs that other work keeps busy they fail for no fault of the code.
set -eu
list=$1; shift
[ -n "$list" ] || exec "$@"
exec taskset -c "$list" "$@"
