#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Host test of avb-phy.sh on a sysfs of its own: matches and refusals. For each
# the whole output, the exit code and both logs of check, status and id.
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
board() { # as device: a new board, its port open with that PHY, open 7
	rm -rf "$T/sys"
	mkdir -p "$NET" "$DEVICES"
	echo 7 > "$NET/avb_open_id"
	device "$@"
	ln -s "$DEVICES/mdio:0$1" "$NET/phydev"
}
phy() { # <command>: its output in out, what it logged in syslog and kmsg
	: > "$T/syslog"; : > "$T/kmsg"
	# a broken check may wait for ever at the FIFO below
	timeout 20 env PATH="$T/bin:$PATH" AVB_ENV=/dev/null AVB_SYSFS="$T/sys" AVB_KMSG="$T/kmsg" AVB_SYSLOG="$T/messages" \
		AVB_CMDLINE="$T/cmdline" \
		sh "$PHY" "$1" > "$T/out" 2>&1
}
rc=0
bad() { echo "FAIL $*"; rc=1; }
gives() { # <what> <command> <exit code> <the whole output> [the line logged]
	phy "$2"; got=$?
	[ "$got" = "$3" ] || bad "$1, $2: exit $got, want $3"
	[ "$(cat "$T/out")" = "$4" ] || bad "$1, $2: '$(cat "$T/out")', want '$4'"
	[ "$(cat "$T/syslog")" = "${5:+-t avb-phy -p daemon.err $5}" ] || bad "$1, $2: syslog has '$(cat "$T/syslog")'"
	[ "$(cat "$T/kmsg")" = "${5:+<3>avb-phy: $5}" ] || bad "$1, $2: the kernel log has '$(cat "$T/kmsg")'"
}
match() { # <what> <latency file's ID> <line>
	was=$rc rc=0
	for c in check status; do gives "$1" $c 0 "avb-phy: $3"; done
	gives "$1" id 0 "$2"
	[ "$rc" = 1 ] || { echo "PASS $1"; rc=$was; }
}
refused() { # <what> <line>
	was=$rc rc=0
	gives "$1" check 1 "avb-phy: $2: REFUSED" "$2"
	gives "$1" status 1 "avb-phy: $2: REFUSED"
	gives "$1" id 1 ""
	[ "$rc" = 1 ] || { echo "PASS $1"; rc=$was; }
}

C22=ethernet-phy-ieee802.3-c22
DP="ethernet-phy-id2000.a231 $C22"
RTL="ethernet-phy-id001c.c916 $C22"
VD="ethernet-phy-id001c.c878 $C22"
KNOWN="by the device tree, no other chip reported"
READ="read from the chip, the device tree names none"
SUPPORTED="this image knows 2000a231 (DP83867) and 001cc916 (RTL8211F, untested)"
SET="Set U-Boot's pb2_dtb or sk_dtb to this board's device tree"

board 0 0x2000a231 "$DP"
match "a DP83867" 2000a231 "DP83867 (2000a231) $KNOWN"
board 0 0x2000a230 "$DP"
match "another revision of the DP83867" 2000a231 "DP83867 (2000a230) $KNOWN"
board 1 0x001cc916 "ethernet-phy-id001C.C916"
match "an RTL8211F, its ID in upper case in the tree" 001cc916 "RTL8211F (001cc916) $KNOWN"

# the SK's TDM8 trees and its stock one name no ID; eth0's PHY is not the bus's first
board 1 0x2000a230 "$C22"
device 0 0x001cc916 "$RTL"
match "two PHYs, eth0's the second, without an ID in the tree" 2000a231 "DP83867 (2000a230) $READ"

board 0 0x001cc916 "$DP"
refused "an RTL8211F with the DP83867's tree" \
	"wrong setting: the device tree is for the DP83867 (2000a231), the board has the RTL8211F (001cc916). $SET"
board 0 0x2000a231 "$RTL"
refused "a DP83867 with the RTL8211F's tree" \
	"wrong setting: the device tree is for the RTL8211F (001cc916), the board has the DP83867 (2000a231). $SET"
for tree in "$DP" "$C22"; do
	board 0 0x001cc878 "$tree"
	refused "an unknown PHY on the board, the tree with '$tree'" "unknown PHY: the board has 001cc878, $SUPPORTED"
done
board 0 0x2000a231 "$VD"
refused "an unknown PHY in the tree" "unknown PHY: the device tree names 001cc878, $SUPPORTED"
board 0 0x2000a231 "$DP"
rm "$NET/phydev"
NONE="no PHY attached: the port is closed, or could not open (dmesg says why)"
refused "a closed port, its PHY still on the bus" "$NONE"
rm -r "$DEVICES"
refused "a closed port, no PHY on the bus" "$NONE"
board 0 0x2000a231 "$C22"
rm "$NET/phydev"
refused "a closed port, its PHY on the bus without an ID in the tree" "$NONE"

# a refused open leaves the port without its PHY; the chip's ID is on the bus
board 1 0x001cc916 "$DP"
device 0 0x2000a231 "$DP"
rm "$NET/phydev"
refused "an RTL8211F its driver refused, beside another PHY" \
	"wrong setting: the device tree is for the DP83867 (2000a231), the board has the RTL8211F (001cc916). $SET"
board 0 0x001cc878 "$DP"
rm "$NET/phydev"
refused "an unknown PHY its driver refused" "unknown PHY: the board has 001cc878, $SUPPORTED"

# opened again, as open 8, while the check reads the device tree's ID
board 0 0x2000a231
mkfifo "$NET/phydev/of_node/compatible"
# (a check that does not read it would leave this waiting for ever)
timeout 10 sh -c 'exec > "$1"; echo 8 > "$2"; printf "ethernet-phy-id2000.a231\0"' - \
	"$NET/phydev/of_node/compatible" "$NET/avb_open_id" &
again="the port was opened again during the check"
gives "a reopen during the check" check 1 "avb-phy: $again: REFUSED" "$again"
wait

# how the boot script chose the tree
chosen() { # <the script's word> <the words added to the line>
	echo "console=ttyS2 rauc.slot=A $1 pb2.boot=1" > "$T/cmdline"
	match "a tree by $1" 001cc916 "RTL8211F (001cc916) $KNOWN; device tree: $2"
}
board 1 0x001cc916 "$RTL"
chosen sk.dtb_by=default "the default"
chosen "pb2.dtb_by=cap pb2.cap_id=1c:c916" "the fitted cap's; PHY ID read from the cap at boot: 1c:c916"
chosen "pb2.dtb_by=default pb2.cap_id=none" "the default; no PHY ID read from the cap at boot"
chosen "pb2.dtb_by=setting pb2.cap_id=unread" "named in U-Boot; cap not asked at boot"

# what the owner must hear of: the line says it, and check logs it as a warning
warned() { # <the script's words> <the words added to the line>
	was=$rc rc=0
	echo "rauc.slot=A pb2.boot=1 $1" > "$T/cmdline"
	phy check || bad "a tree by $1: refused"
	[ "$(cat "$T/out")" = "avb-phy: RTL8211F (001cc916) $KNOWN; $2" ] || bad "a tree by $1: '$(cat "$T/out")'"
	[ "$(cat "$T/syslog")" = "-t avb-dtb -p daemon.warning $2" ] || bad "a tree by $1: syslog has '$(cat "$T/syslog")'"
	gives "a tree by $1" status 0 "avb-phy: RTL8211F (001cc916) $KNOWN; $2"
	[ "$rc" = 1 ] || { echo "PASS a tree by $1: said, logged as a warning, no refusal"; rc=$was; }
}
FALLBACK="device tree: the default, as this slot could not load the one asked for"
UNKNOWN="not known (U-Boot's environment is nearly full)"
warned "sk.dtb_by=fallback" "$FALLBACK"
warned "pb2.dtb_by=fallback pb2.cap_id=unread" "$FALLBACK; cap not asked at boot"
warned "pb2.dtb_by=setting pb2.cap_id=" "device tree: named in U-Boot; PHY ID of the cap $UNKNOWN"
warned "pb2.dtb_by=setting" "device tree: named in U-Boot; PHY ID of the cap $UNKNOWN"
warned "pb2.dtb_by= pb2.cap_id=" "device tree: choice $UNKNOWN; PHY ID of the cap $UNKNOWN"
warned "pb2.dtb_by= pb2.cap_id=unread" "device tree: choice $UNKNOWN; cap not asked at boot"
echo "Jan  1 00:00:09 board daemon.warn avb-dtb: $FALLBACK" > "$T/messages"
rm "$NET/phydev"
gives "a closed port after that warning" reason 0 ""
rm "$T/messages" "$T/cmdline"
[ "$rc" = 1 ] || echo "PASS a closed port after that warning: no refusal"

# the last refusal of the boot, for S04watchdog, also from the rotated file: the port closed since
board 0 0x2000a231 "$DP"
rm "$NET/phydev"
gives "no refusal" reason 0 ""
echo "Jan  1 00:00:09 board daemon.err avb-phy: the first" > "$T/messages.0"
gives "a refusal in the rotated syslog" reason 0 "the first"
printf 'Jan  1 00:00:10 board daemon.err avb-phy: the second\nJan  1 00:00:11 board daemon.info other: x\n' > "$T/messages"
gives "two refusals" reason 0 "the second"
board 0 0x2000a231 "$DP"
gives "a refusal, then an open with a match" reason 0 ""
board 1 0x001cc916 "$RTL"
gives "a refusal, then an open with a match, an RTL8211F" reason 0 ""
# the next boot starts with an empty log: a closed port alone is no refusal
: > "$T/messages"
rm "$T/messages.0" "$NET/phydev"
gives "a closed port, the log of a new boot" reason 0 ""
[ "$rc" = 0 ] && echo "PASS a reopen during the check, and the reason for S04watchdog"
exit "$rc"
