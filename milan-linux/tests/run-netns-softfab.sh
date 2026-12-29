#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Run test_softfab_order (the soft fabric reads MRP before ATDECC) on a veth
# pair in a private user and network namespace (in-netns.sh), so it needs no
# root and touches no real interface.
#
# usage: run-netns-softfab.sh <test_softfab_order>

set -e
# as make check runs it (Makefile); no daemon starts here, and the test reads no
# diagnostics
export AVB_DIAGNOSTICS=1

if [ "$1" != --inside ]; then
	T=$(realpath "${1:?usage: run-netns-softfab.sh <test_softfab_order>}")
	exec sh "$(dirname "$0")/in-netns.sh" sh "$0" --inside "$T"
fi
T=$2

ip link set lo up
for c in all default; do echo 1 > "/proc/sys/net/ipv6/conf/$c/disable_ipv6"; done
ip link add veth0 address 02:1a:2b:3c:4d:5e type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
sleep 0.2
"$T" veth0 veth1
