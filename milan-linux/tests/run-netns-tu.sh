#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# The talker's tu at its first start, across a grandmaster change, a step of
# the PHC, a grandmaster lost and found again and a link loss (tests/tu.py says
# what is graded), in a private user and network namespace (in-netns.sh) on a
# veth pair: tu<pid> is the bridge, veth1 the observer.
#
# usage: run-netns-tu.sh <build dir>

set -eu
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
HERE=$(cd "$(dirname "$0")" && pwd)

if [ "${1:-}" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-tu.sh <build dir>}")
	# a host that wakes threads late fails these checks late: refused here, with its measurement, before any
	# daemon starts (tests/host_ready.py)
	python3 -I "$HERE/host_ready.py" tu || exit $?
	exec sh "$HERE/in-netns.sh" sh "$0" --inside "$B"
fi
B=$2
TMP=$(mktemp -d)
. "$HERE/host_watch.sh"
trap 'stop_watch; rm -rf "$TMP"' EXIT
# the host through the run, reported beside a failure
start_watch tu

DUT=tu$$
ip link set lo up
ip link add "$DUT" address 02:00:00:00:00:01 type veth peer name veth1 address 02:00:00:00:00:02
ip link set "$DUT" up
ip link set veth1 up
sleep 0.2
python3 -I "$HERE/tu.py" --dut "$DUT" --peer veth1 --build "$B" --entity "$HERE/../config/entity.conf" --tmp "$TMP" \
	|| { report_watch tu; exit 1; }
