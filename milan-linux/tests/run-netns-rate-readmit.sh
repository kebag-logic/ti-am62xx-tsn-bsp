#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Run tests/rate-readmit.py (outputs refused at a low link rate are admitted
# when the rate rises) against milan-ctrld across a veth pair, in a private
# user, network and mount namespace (in-netns.sh), so it needs no root and
# touches no real interface. The queues are run-netns-shaper.sh's. A veth has
# no speed to change, so a tmpfs over /sys/class/net holds a file in its place,
# in this namespace only.
#
# usage: run-netns-rate-readmit.sh <milan-ctrld> [milan-dp] [entity.conf]

set -eu
export AVB_DIAGNOSTICS=1
HERE=$(cd "$(dirname "$0")" && pwd)

if [ "${1:-}" != --inside ]; then
	CTRLD=$(realpath "${1:?usage: run-netns-rate-readmit.sh <milan-ctrld> [milan-dp] [entity.conf]}")
	DP=$(realpath "${2:-$(dirname "$CTRLD")/milan-dp}")
	ENTITY=$(realpath "${3:-$HERE/../config/entity.conf}")
	exec sh "$HERE/in-netns.sh" sh "$0" --inside "$CTRLD" "$DP" "$ENTITY"
fi
CTRLD=$2; DP=$3; ENTITY=$4
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

ip link set lo up
ip link add veth0 numtxqueues 2 address 02:00:00:00:00:01 type veth peer name veth1 address 02:00:00:00:00:02
ip link set veth0 up
ip link set veth1 up
tc qdisc add dev veth0 root handle 100: mqprio num_tc 2 map 0 0 0 1 0 0 0 0 0 0 0 0 0 0 0 0 \
	queues 1@0 1@1 hw 0
tc qdisc replace dev veth0 parent 100:2 cbs idleslope 1000 sendslope -999000 hicredit 2 locredit -1521 offload 0
mount -t tmpfs none /sys/class/net
mkdir /sys/class/net/veth0
echo 10 > /sys/class/net/veth0/speed
# veth reports carrier once both ends are up
sleep 0.2

python3 -I "$HERE/rate-readmit.py" --dut veth0 --peer veth1 --ctrld "$CTRLD" --dp "$DP" --entity "$ENTITY" \
	--tmp "$TMP" --speed /sys/class/net/veth0/speed
