#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Host test of avb-phy.sh on a device tree and a sysfs of its own: each PHY by
# name, attached or not; a chip that is not the tree's; a PHY the image does
# not know; no answer on the bus. A refusal is kept for S99bootgood and
# logged, and goes away with the next good check. status keeps nothing.
#
# usage: test-phy-name.sh [path to avb-phy.sh]
# Exit 0 = pass, 1 = fail.

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
PHY=${1:-$HERE/../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-phy.sh}
T=$(mktemp -d) && [ -n "$T" ] && [ -d "$T" ] || { echo "$0: no temporary directory (mktemp): not run" >&2; exit 1; }
trap 'rm -rf "$T"' EXIT INT TERM
MDIO=$T/dt/bus@f0000/ethernet@8000000/mdio@f00
BUS=$T/sys/bus/mdio_bus/devices
KEPT=$T/run/phy-refused
mkdir -p "$T/bin" "$T/run"
printf '#!/bin/sh\necho "$*" >> "%s/syslog"\n' "$T" > "$T/bin/logger"
chmod +x "$T/bin/logger"

# a board: <address> <compatible strings, space separated> <ID read, or -> <driver>
board() {
	rm -rf "$T/dt" "$T/sys" "$T/syslog" "$T/kmsg" "$KEPT"
	mkdir -p "$BUS" "$T/sys/class/net/eth0" "$MDIO/ethernet-phy@$1"
	echo "$2" | tr ' \n' '\0\0' > "$MDIO/ethernet-phy@$1/compatible"
	: > "$T/syslog"; : > "$T/kmsg"
	[ "$3" != - ] || return 0
	mkdir -p "$BUS/mdio:0$1" "$T/drivers/$4"
	echo "$3" > "$BUS/mdio:0$1/phy_id"
	ln -s "$T/drivers/$4" "$BUS/mdio:0$1/driver"
}
attach() { ln -s "$BUS/mdio:0$1" "$T/sys/class/net/eth0/phydev"; }
phy() {
	env PATH="$T/bin:$PATH" AVB_ENV=/dev/null AVB_SYSFS="$T/sys" AVB_DEVICE_TREE="$T/dt" AVB_KMSG="$T/kmsg" \
		AVB_RUN_DIR="$T/run" sh "$PHY" "$1" > "$T/out" 2>&1
}
rc=0
ok()  { echo "PASS $*"; }
bad() { echo "FAIL $*"; sed 's/^/    /' "$T/out"; rc=1; }
accepted() { # <what> <text>
	if phy check && grep -qF "$2" "$T/out" && [ ! -e "$KEPT" ] && [ ! -s "$T/syslog" ] && [ ! -s "$T/kmsg" ]; then
		ok "$1"; else bad "$1"; fi
}
refused() { # <what> <first line kept> <text>
	phy status; status=$?
	[ ! -e "$KEPT" ] && [ ! -s "$T/syslog" ] || bad "$1: status kept or logged something"
	if ! phy check && [ "$status" = 1 ] && grep -qF "$3" "$T/out" && grep -q 'REFUSED$' "$T/out" &&
		[ "$(head -n 1 "$KEPT")" = "$2" ] && grep -qF "$3" "$T/syslog" && grep -q '^<3>avb-phy: ' "$T/kmsg"; then
		ok "$1"; else bad "$1"; fi
}
id_is() { # <what> <ID>
	if phy id && [ "$(cat "$T/out")" = "$2" ]; then ok "$1"; else bad "$1"; fi
}

C22=ethernet-phy-ieee802.3-c22
DP="ethernet-phy-id2000.a231 $C22"
RTL="ethernet-phy-id001c.c916 $C22"

board 0 "$DP" 0x2000a231 'TI DP83867'
id_is "the DP83867's ID, for its latency file" 2000a231
accepted "a DP83867 not attached yet" 'avb-phy: DP83867 (2000a231), driver TI DP83867'
attach 0
accepted "a DP83867 attached to eth0" 'avb-phy: DP83867 (2000a231), driver TI DP83867'
board 1 "$RTL" 0x001cc916 'RTL8211F Gigabit Ethernet'
id_is "the RTL8211F's ID" 001cc916
accepted "an RTL8211F" 'avb-phy: RTL8211F (001cc916), driver RTL8211F Gigabit Ethernet'

# the SK's tree: its first PHY is disabled
board 1 "$DP" 0x2000a231 'TI DP83867'
mkdir -p "$MDIO/ethernet-phy@0"
printf 'ethernet-phy-id001c.c878\0' > "$MDIO/ethernet-phy@0/compatible"
printf 'disabled\0' > "$MDIO/ethernet-phy@0/status"
accepted "a disabled PHY node is passed over" 'avb-phy: DP83867 (2000a231)'

board 0 "$DP" -
accepted "no PHY device yet: named by the tree, nothing refused" 'no PHY device to compare yet'
for silent in 0xffffffff 0x00000000; do
	board 0 "$DP" "$silent" 'TI DP83867'
	accepted "a bus that reads $silent is no other chip" 'no PHY device to compare yet'
done

board 0 "$DP" 0x001cc916 'TI DP83867'
refused "an RTL8211F with the DP83867's tree" 'wrong 001cc916' \
	'wrong setting: the device tree is for the DP83867 (2000a231), the board has the RTL8211F (001cc916)'
echo 0x2000a231 > "$BUS/mdio:00/phy_id"
: > "$T/syslog"; : > "$T/kmsg"
accepted "the refusal is gone after a good check" 'avb-phy: DP83867'
board 0 "$RTL" 0x2000a231 'RTL8211F Gigabit Ethernet'
refused "a DP83867 with the RTL8211F's tree" 'wrong 2000a231' 'the board has the DP83867 (2000a231)'
board 0 "$RTL" 0x001cc878 'RTL8211F Gigabit Ethernet'
refused "a chip this image does not know" 'wrong 001cc878' 'the board has the unknown chip (001cc878)'
board 0 "ethernet-phy-id001c.c878 $C22" 0x001cc878 'RTL8211F-VD Gigabit Ethernet'
refused "a tree that names a PHY this image does not know" 'unknown 001cc878' 'unknown PHY: the device tree names 001cc878'
board 0 "$C22" 0x2000a231 'Generic PHY'
refused "a tree without a PHY ID" 'unknown 2000a231' 'unknown PHY: the device tree names no PHY ID'
if phy id; then bad "id without a PHY ID in the tree"; else ok "id without a PHY ID in the tree: exit 1"; fi
exit "$rc"
