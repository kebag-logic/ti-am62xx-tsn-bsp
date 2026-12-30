#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Run tests/counters.py: milan-ctrld and milan-mediad (AAF listener and CRF
# receive path, on a simulated USB host) on veth0, the talker and controller on
# veth1, in a private user and network namespace (in-netns.sh), so it needs no
# root and touches no real interface.
#
# usage: run-netns-counters.sh <build dir> [entity.conf]
#
# COUNTERS_XSK=<tx>,<rx> passes milan-mediad's -x: the AAF listener on AF_XDP,
# as on the board. Its steering program needs root in the initial user
# namespace, so that run takes a network namespace of its own:
#   sudo COUNTERS_XSK=-1,0 unshare -n sh run-netns-counters.sh --inside <build dir> <entity.conf>

set -e
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
HERE=$(cd "$(dirname "$0")" && pwd)

if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-counters.sh <build dir> [entity.conf]}")
	ENTITY=$(realpath "${2:-$HERE/../config/entity.conf}")
	# a host that wakes threads late sends PDUs late, and those checks then fail: refused here, with its
	# measurement, before any daemon starts (tests/host_ready.py)
	python3 -I "$HERE/host_ready.py" counters || exit $?
	exec sh "$HERE/in-turn.sh" sh "$HERE/in-netns.sh" sh "$0" --inside "$B" "$ENTITY"
fi
B=$2; ENTITY=$3
TMP=$(mktemp -d)
. "$HERE/host_watch.sh"
trap 'stop_watch; rm -rf "$TMP"' EXIT
# the host through the run, reported beside a failure
start_watch counters

ip link set lo up
ip link add veth0 address 02:1a:2b:3c:4d:5e type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
sleep 0.2
python3 -I "$HERE/counters.py" --dut veth0 --peer veth1 --build "$B" --entity "$ENTITY" --tmp "$TMP" \
	${COUNTERS_XSK:+--xsk "$COUNTERS_XSK"} || { report_watch counters; exit 1; }
