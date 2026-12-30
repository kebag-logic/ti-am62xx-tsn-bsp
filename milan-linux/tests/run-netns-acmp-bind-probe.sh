#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Run tests/acmp-bind-probe.py (no PROBE_TX_COMMAND of a replaced binding
# follows the BIND_RX that replaced it) against milan-ctrld across a veth pair,
# in a private user and network namespace (in-netns.sh), so it needs no root
# and touches no real interface. veth0 is the DUT (02:00:00:00:00:01), veth1
# the peer.
#
# It asks the host nothing first: on a late host it goes on until it has rounds
# enough (acmp-bind-probe.py), and exits 3, REFUSED, only if it gets too few.
#
# usage: run-netns-acmp-bind-probe.sh <milan-ctrld> [entity.conf]

set -eu
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
HERE=$(cd "$(dirname "$0")" && pwd)

if [ "$1" != --inside ]; then
	CTRLD=$(realpath "${1:?usage: run-netns-acmp-bind-probe.sh <milan-ctrld> [entity.conf]}")
	ENTITY=$(realpath "${2:-$HERE/../config/entity.conf}")
	exec timeout --kill-after=10s 300s sh "$HERE/in-netns.sh" sh "$0" --inside "$CTRLD" "$ENTITY"
fi
CTRLD=$2; ENTITY=$3
TMP=$(mktemp -d)
. "$HERE/host_watch.sh"
trap 'stop_watch; rm -rf "$TMP"' EXIT
# the host through the run, reported beside a failure
start_watch acmp-bind-probe

ip link set lo up
ip link add veth0 address 02:00:00:00:00:01 type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
# veth reports carrier once both ends are up
sleep 0.2
python3 -I "$HERE/acmp-bind-probe.py" --dut veth0 --peer veth1 --ctrld "$CTRLD" --entity "$ENTITY" --tmp "$TMP" \
	|| { r=$?; [ "$r" = 3 ] || report_watch acmp-bind-probe; exit "$r"; }    # 3: the host was too late to judge
