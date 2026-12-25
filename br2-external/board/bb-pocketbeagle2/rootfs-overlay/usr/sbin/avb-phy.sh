#!/bin/sh
# Name the AVB port's Ethernet PHY, and refuse one this image cannot use.
# Usage: avb-phy.sh [id|check|status] (default: status).
# Inputs: AVB_ENV, the device tree, sysfs. No PHY register is read or written.
# Outputs: one line; check also keeps a refusal in /run/avb/phy-refused, syslog and the kernel log.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# One image, two PHYs: the DP83867 and the RTL8211F. Two IDs matter:
#
#   the setting  the ID in the device tree U-Boot loaded (its pb2_dtb or
#                sk_dtb names the tree). The kernel picks the driver by it and
#                does not ask the chip.
#   the chip     phy_id in sysfs. It repeats the setting's, unless the driver
#                read another valid ID from the chip: then it is the chip's,
#                and eth0 cannot open.
#
# id      prints the setting's ID, 8 hex digits, for the gPTP latency file.
#         Exit 1 = the tree names no ID.
# check   says which PHY it is, or refuses it. Exit 0 = usable, or no PHY
#         device to compare yet; 1 = refused:
#           wrong setting  the chip is not the one the tree names. Another
#                          slot cannot fix it: S99bootgood reads WRONG.
#           unknown PHY    the tree names a PHY this image has no settings for
# status  the same line and exit code, nothing kept or logged.

ENV_FILE=${AVB_ENV:-/etc/avb/avb.env}
if [ -r "$ENV_FILE" ]; then . "$ENV_FILE"; fi

IF=${AVB_INTERFACE:-eth0}
SYS=${AVB_SYSFS:-/sys}
MDIO_TREE=${AVB_DEVICE_TREE:-/proc/device-tree}/bus@f0000/ethernet@8000000/mdio@f00
KMSG=${AVB_KMSG:-/dev/kmsg}
REFUSED=${AVB_RUN_DIR:-/run/avb}/phy-refused

# the PHYs this image supports; empty for any other ID
name_of() {
	case "$1" in
	2000a231) echo DP83867 ;;
	001cc916) echo RTL8211F ;;
	esac
}

# The setting: the ID of the tree's one enabled PHY, from the first compatible
# string, as the kernel takes it ("ethernet-phy-id2000.a231" gives 2000a231).
setting_id() {
	for node in "$MDIO_TREE"/ethernet-phy@*; do
		[ "$(tr -d '\0' 2>/dev/null < "$node/status")" != disabled ] || continue
		first=$(tr '\0' '\n' 2>/dev/null < "$node/compatible" | head -n 1)
		case "$first" in
		ethernet-phy-id????.????) echo "${first#ethernet-phy-id}" | tr -d . | tr A-F a-f; return ;;
		esac
	done
	return 1
}

# The PHY's sysfs directory: the attached one, else the only one there is.
phy_dir() {
	if [ -e "$SYS/class/net/$IF/phydev/phy_id" ]; then
		echo "$SYS/class/net/$IF/phydev"
		return
	fi
	set -- "$SYS"/bus/mdio_bus/devices/*/phy_id
	[ $# -eq 1 ] && [ -e "$1" ] && echo "${1%/phy_id}"
}

# The chip's ID, empty without a PHY device or a valid ID: all zeros and all
# ones are a bus nobody answers on, not a chip.
chip_id() { # <PHY directory>
	id=$(sed 's/^0x//' "$1/phy_id" 2>/dev/null)
	case "$id" in 00000000|ffffffff) ;; *) echo "$id" ;; esac
}

driver_of() { # <PHY directory>
	driver=$(readlink "$1/driver" 2>/dev/null) && echo "${driver##*/}" || echo none
}

# Sets line and refusal (wrong, unknown or empty) for the port's PHY.
examine() {
	refusal=
	set_id=$(setting_id) || set_id=
	set_name=$(name_of "$set_id")
	dir=$(phy_dir)
	chip=$(chip_id "$dir")
	chip_name=$(name_of "$chip")
	if [ -z "$set_name" ]; then
		refusal=unknown
		line="unknown PHY: the device tree names ${set_id:-no PHY ID}, this image supports 2000a231 (DP83867) and 001cc916 (RTL8211F)"
	elif [ -z "$chip" ]; then
		line="$set_name ($set_id) by the device tree, no PHY device to compare yet"
	elif [ "$chip" != "$set_id" ]; then
		refusal=wrong
		line="wrong setting: the device tree is for the $set_name ($set_id), the board has the ${chip_name:-unknown chip} ($chip). Set U-Boot's pb2_dtb or sk_dtb to this board's device tree"
	else
		line="$set_name ($set_id), driver $(driver_of "$dir")"
	fi
}

say() {
	if [ -n "$refusal" ]; then echo "avb-phy: $line: REFUSED"; else echo "avb-phy: $line"; fi
}

# S99bootgood reads the first line: "<wrong|unknown> <the chip's ID or ->".
keep_refusal() {
	mkdir -p "${REFUSED%/*}" && printf '%s %s\n%s\n' "$refusal" "${chip:--}" "$line" > "$REFUSED"
	logger -t avb-phy -p daemon.err "$line" 2>/dev/null
	{ echo "<3>avb-phy: $line" >> "$KMSG"; } 2>/dev/null
}

case "${1:-status}" in
id) setting_id ;;
check)
	examine
	if [ -z "$refusal" ]; then
		rm -f "$REFUSED"
		say
		exit 0
	fi
	say >&2
	keep_refusal
	exit 1 ;;
status)
	examine
	say
	[ -z "$refusal" ] ;;
*)
	echo "usage: $0 [id|check|status]" >&2
	exit 2 ;;
esac
