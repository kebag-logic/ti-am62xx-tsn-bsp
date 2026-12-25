#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Host test of avb-phy.sh on a sysfs of its own: a match, a refusal (a wrong
# setting, an unknown PHY in the tree or on the board) and PENDING. For each,
# the whole output, the record in /run/avb/phy and the two logs are compared;
# status gives the same line and keeps and logs nothing.
#
# usage: test-phy-name.sh [path to avb-phy.sh]
# Exit 0 = pass, 1 = fail.

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
PHY=${1:-$HERE/../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-phy.sh}
T=$(mktemp -d) && [ -n "$T" ] && [ -d "$T" ] || { echo "$0: no temporary directory (mktemp): not run" >&2; exit 1; }
trap 'rm -rf "$T"' EXIT INT TERM
NET=$T/sys/class/net/eth0
DEVICES=$T/sys/bus/mdio_bus/devices
mkdir -p "$T/bin"
printf '#!/bin/sh\necho "$*" >> "%s/syslog"\n' "$T" > "$T/bin/logger"
chmod +x "$T/bin/logger"

device() { # <address> <ID the kernel shows> [the tree's compatible strings, space separated]
	mkdir -p "$DEVICES/mdio:0$1/of_node"
	echo "$2" > "$DEVICES/mdio:0$1/phy_id"
	[ -z "${3:-}" ] || echo "$3" | tr ' \n' '\0\0' > "$DEVICES/mdio:0$1/of_node/compatible"
}
attach() { ln -s "$DEVICES/mdio:0$1" "$NET/phydev"; }
board() { # [as device]: a new board, its port at open 7
	rm -rf "$T/sys"
	mkdir -p "$NET" "$DEVICES"
	echo 7 > "$NET/avb_open_id"
	[ $# -eq 0 ] || device "$@"
}
phy() { # <command>: its output in out, what it kept and logged in run, syslog and kmsg
	rm -rf "$T/run"
	: > "$T/syslog"; : > "$T/kmsg"
	env PATH="$T/bin:$PATH" AVB_ENV=/dev/null AVB_SYSFS="$T/sys" AVB_KMSG="$T/kmsg" AVB_RUN_DIR="$T/run" \
		sh "$PHY" "$1" > "$T/out" 2>&1
}
rc=0
bad() { echo "FAIL $*"; rc=1; }
holds() { # <what> <file> <its whole content>
	[ "$(cat "$T/$2" 2>&1)" = "$3" ] || bad "$1: $2 has '$(cat "$T/$2" 2>&1)', want '$3'"
}
expect() { # <what> <match|refused|pending> <the ID kept> <line>
	was=$rc rc=0
	case "$2" in
	match) code=0 end= ;;
	refused) code=1 end=": REFUSED" ;;
	pending) code=3 end=": PENDING" ;;
	esac
	phy status; got=$?
	[ "$got" = "$code" ] || bad "$1: status exits $got, want $code"
	holds "$1, status" out "avb-phy: $4$end"
	[ ! -e "$T/run" ] && [ ! -s "$T/syslog" ] && [ ! -s "$T/kmsg" ] || bad "$1: status kept or logged something"
	phy check; got=$?
	[ "$got" = "$code" ] || bad "$1: check exits $got, want $code"
	holds "$1, check" out "avb-phy: $4$end"
	holds "$1, check" run/phy "$2 $3 7
$4"
	if [ "$2" = refused ]; then
		holds "$1, check" syslog "-t avb-phy -p daemon.err $4"
		holds "$1, check" kmsg "<3>avb-phy: $4"
	else
		holds "$1, check" syslog ""
		holds "$1, check" kmsg ""
	fi
	[ "$rc" = 1 ] || { echo "PASS $1"; rc=$was; }
}

C22=ethernet-phy-ieee802.3-c22
DP="ethernet-phy-id2000.a231 $C22"
RTL="ethernet-phy-id001c.c916 $C22"
VD="ethernet-phy-id001c.c878 $C22"
DP_MATCH="DP83867 (2000a231) by the device tree, no other chip reported"
SUPPORTED="this image supports 2000a231 (DP83867) and 001cc916 (RTL8211F)"
SET="Set U-Boot's pb2_dtb or sk_dtb to this board's device tree"

board 0 0x2000a231 "$DP"
expect "a DP83867, not attached: the only PHY" match 2000a231 "$DP_MATCH"
attach 0
expect "a DP83867, attached" match 2000a231 "$DP_MATCH"
board 1 0x001cc916 "ethernet-phy-id001C.C916"
expect "an RTL8211F, its ID in upper case in the tree" match 001cc916 "RTL8211F (001cc916) by the device tree, no other chip reported"

# the SK's TDM8 trees and its stock one: two PHYs, no ID in the tree
board 0 0x2000a231
device 1 0x001cc916 "$RTL"
attach 0
expect "two PHYs, eth0's without an ID in the tree" match 2000a231 "DP83867 (2000a231) read from the chip, the device tree names none"
rm "$NET/phydev"
expect "two PHYs, none attached" pending - "no PHY ID reported yet"

board 0 0x001cc916 "$DP"
expect "an RTL8211F with the DP83867's tree" refused 001cc916 \
	"wrong setting: the device tree is for the DP83867 (2000a231), the board has the RTL8211F (001cc916). $SET"
board 0 0x2000a231 "$RTL"
expect "a DP83867 with the RTL8211F's tree" refused 2000a231 \
	"wrong setting: the device tree is for the RTL8211F (001cc916), the board has the DP83867 (2000a231). $SET"
for tree in "$DP" "$C22"; do
	board 0 0x001cc878 "$tree"
	expect "an unknown PHY on the board, the tree with '$tree'" refused 001cc878 "unknown PHY: the board has 001cc878, $SUPPORTED"
done
for chip in 001cc878 2000a231; do
	board 0 "0x$chip" "$VD"
	expect "an unknown PHY in the tree, $chip on the board" refused "$chip" "unknown PHY: the device tree names 001cc878, $SUPPORTED"
done

board
expect "no PHY" pending - "no PHY ID reported yet"
for silent in 0xffffffff 0x00000000; do
	board 0 "$silent" "$DP"
	expect "a bus that reads $silent" pending - "no PHY ID reported yet, the device tree is for the DP83867 (2000a231)"
done
exit "$rc"
