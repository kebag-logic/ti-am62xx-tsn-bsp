#!/bin/sh
# Name the AVB port's Ethernet PHY, and refuse one this image cannot use.
# Usage: avb-phy.sh [check|status] (default: status).
# Inputs: AVB_ENV, sysfs. No PHY register is read or written.
# Outputs: one line; check also keeps it in /run/avb/phy, and logs a refusal.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# One image, two PHYs: the DP83867 and the RTL8211F. Two IDs matter:
#
#   the setting  the ID in the device tree U-Boot loaded (its pb2_dtb or
#                sk_dtb names the tree). The kernel picks the driver by it and
#                does not ask the chip.
#   the chip     phy_id in sysfs. It repeats the setting's, unless the driver
#                read another valid ID from the chip. For a tree without an ID
#                (the SK's TDM8 trees and its stock one) the kernel read it.
#
# The answer, and the exit code:
#   match    0  no other chip reported, and this image has settings for it
#   refused  1  a wrong setting, or a PHY this image has no settings for
#   pending  3  no chip ID to compare yet
#
# check keeps "<answer> <PHY ID> <the port's open ID>" and its line in
# /run/avb/phy. S95avb admits the port on a match for its present open,
# avb-gptp.sh takes the ID from it, S04watchdog the reason of a failed boot.
# status keeps and logs nothing.

ENV_FILE=${AVB_ENV:-/etc/avb/avb.env}
if [ -r "$ENV_FILE" ]; then . "$ENV_FILE"; fi

NET=${AVB_SYSFS:-/sys}/class/net/${AVB_INTERFACE:-eth0}
MDIO_DEVICES=${AVB_SYSFS:-/sys}/bus/mdio_bus/devices
KMSG=${AVB_KMSG:-/dev/kmsg}
RUN=${AVB_RUN_DIR:-/run/avb}

# Sets name for an ID: the PHYs this image supports, empty for any other.
name_of() {
	case "$1" in
	2000a231) name=DP83867 ;;
	001cc916) name=RTL8211F ;;
	*) name= ;;
	esac
}

# Sets value to a file's first line. The shell's read, as this runs at each
# boot and needs no process. It drops the zero bytes of device tree strings.
read_value() {
	value=
	IFS= read -r value 2>/dev/null < "$1" || [ -n "$value" ]
}

# Sets chip and setting, empty for none, of the PHY attached to the port, or,
# when the open failed, of the only one there is.
read_phy() {
	phy=$NET/phydev
	if [ ! -e "$phy/phy_id" ]; then
		set -- "$MDIO_DEVICES"/*/phy_id
		if [ $# -eq 1 ]; then phy=${1%/phy_id}; fi
	fi
	# all zeros and all ones are a bus nobody answers on, not a chip
	read_value "$phy/phy_id"
	chip=${value#0x}
	case "$chip" in 00000000|ffffffff) chip= ;; esac
	# the first compatible string, as the kernel takes it:
	# "ethernet-phy-id2000.a231" gives 2000a231
	setting=
	read_value "$phy/of_node/compatible"
	case "$value" in
	ethernet-phy-id????.????*)
		value=${value#ethernet-phy-id}
		value=${value%"${value#?????????}"}
		setting=${value%.*}${value#*.} ;;
	esac
	case "$setting" in *[A-F]*) setting=$(echo "$setting" | tr A-F a-f) ;; esac
}

# Sets answer and line.
examine() {
	read_phy
	name_of "$chip"; chip_name=$name
	name_of "$setting"
	supported="this image supports 2000a231 (DP83867) and 001cc916 (RTL8211F)"
	answer=refused
	if [ -n "$setting" ] && [ -z "$name" ]; then
		line="unknown PHY: the device tree names $setting, $supported"
	elif [ -z "$chip" ]; then
		answer=pending
		line="no PHY ID reported yet${setting:+, the device tree is for the $name ($setting)}"
	elif [ -z "$chip_name" ]; then
		line="unknown PHY: the board has $chip, $supported"
	elif [ -z "$setting" ]; then
		answer=match
		line="$chip_name ($chip) read from the chip, the device tree names none"
	elif [ "$chip" = "$setting" ]; then
		answer=match
		line="$name ($setting) by the device tree, no other chip reported"
	else
		line="wrong setting: the device tree is for the $name ($setting), the board has the $chip_name ($chip). Set U-Boot's pb2_dtb or sk_dtb to this board's device tree"
	fi
}

keep() {
	read_value "$NET/avb_open_id"
	[ -d "$RUN" ] || mkdir -p "$RUN"
	printf '%s %s %s\n%s\n' "$answer" "${chip:--}" "$value" "$line" > "$RUN/phy"
}

log_refusal() {
	logger -t avb-phy -p daemon.err "$line" 2>/dev/null
	{ echo "<3>avb-phy: $line" >> "$KMSG"; } 2>/dev/null
}

say() {
	case "$answer" in
	match) echo "avb-phy: $line" ;;
	pending) echo "avb-phy: $line: PENDING"; return 3 ;;
	refused) echo "avb-phy: $line: REFUSED"; return 1 ;;
	esac
}

case "${1:-status}" in
check)
	examine
	keep || exit 1
	[ "$answer" != refused ] || log_refusal
	say ;;
status) examine; say ;;
*) echo "usage: $0 [check|status]" >&2; exit 2 ;;
esac
