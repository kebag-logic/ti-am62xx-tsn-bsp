#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Run tests/clock.py: the board's media clock follows CLOCK_SOURCE. milan-ctrld
# and milan-mediad (talker with the CRF output, AAF listener and CRF input, on a
# simulated USB host) on veth0; a talker whose media clock runs 100 ppm slow,
# and the controller, on veth1. In a private user and network namespace
# (in-netns.sh), so it needs no root and touches no real interface.
#
# usage: run-netns-clock.sh <build dir> [entity.conf]

set -eu
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h); 0 for the runs with the media telemetry, which has the diagnostics off
export AVB_DIAGNOSTICS="${AVB_DIAGNOSTICS:-1}"
HERE=$(cd "$(dirname "$0")" && pwd)

if [ "${1:-}" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-clock.sh <build dir> [entity.conf]}")
	ENTITY=$(realpath "${2:-$HERE/../config/entity.conf}")
	exec sh "$HERE/in-netns.sh" sh "$0" --inside "$B" "$ENTITY"
fi
B=$2; ENTITY=$3
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

ip link set lo up
ip link add veth0 address 02:1a:2b:3c:4d:5e type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
sleep 0.2
python3 -I "$HERE/clock.py" --dut veth0 --peer veth1 --build "$B" --entity "$ENTITY" --tmp "$TMP"
