#!/bin/sh
# Name the AVB port's Ethernet PHY, and refuse one this image cannot use.
# Usage: avb-phy.sh [check|status|id|reason] (default: status).
# Inputs: AVB_ENV, sysfs, syslog, /proc/cmdline. No PHY register is read or written.
# Outputs: one line; exit 1 = refused. check also logs a refusal, and a device
# tree the slot could not load.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Two IDs matter (docs/network/phy-at-boot.md):
#
#   the setting  the ID in the device tree U-Boot loaded. The kernel picks the
#                driver by it and does not ask the chip.
#   the chip     phy_id in sysfs. It repeats the setting's, unless the driver
#                read another valid ID from the chip. For a tree without an ID
#                (the SK's TDM8 trees and its stock one) the kernel read it.
#
# An open port always has its PHY: the CPSW driver connects it inside the open
# and fails the open without one (am65_cpsw_nuss_ndo_slave_open). So a PHY its
# driver refused is not the port's. It stays on the MDIO bus, with the chip's
# ID in phy_id.
#
# id      prints the matching PHY's latency file name, for avb-gptp.sh
# reason  prints this boot's last refusal, for S04watchdog, unless the open
#         port's PHY matches by now. The refused port is closed, so the line
#         comes from syslog. Not from dmesg, which could hang

ENV_FILE=${AVB_ENV:-/etc/avb/avb.env}
if [ -r "$ENV_FILE" ]; then . "$ENV_FILE"; fi

NET=${AVB_SYSFS:-/sys}/class/net/${AVB_INTERFACE:-eth0}
BUS=${AVB_SYSFS:-/sys}/bus/mdio_bus/devices
KMSG=${AVB_KMSG:-/dev/kmsg}
SYSLOG=${AVB_SYSLOG:-/var/log/messages}
CMDLINE=${AVB_CMDLINE:-/proc/cmdline}

# Sets name and file, its latency file's name, for a PHY this image knows.
# As the DP83867's driver, any revision of it (the last digit).
name_of() {
	name= file=
	case "$1" in
	2000a23?) name=DP83867 file=2000a231 ;;
	001cc916) name=RTL8211F file=001cc916 ;;
	esac
}

# Sets value to a file's first line. The shell's read, as this runs at each
# boot and needs no process. It drops the zero bytes of device tree strings.
read_value() {
	value=
	IFS= read -r value 2>/dev/null < "$1"
}

# Sets setting, empty for none, from the first compatible string of the PHY in
# $1, as the kernel takes it: "ethernet-phy-id2000.a231" gives 2000a231.
read_setting() {
	setting=
	read_value "$1/of_node/compatible"
	case "$value" in
	ethernet-phy-id????.????*)
		value=${value#ethernet-phy-id}
		value=${value%"${value#?????????}"}
		setting=${value%.*}${value#*.} ;;
	esac
	case "$setting" in *[A-F]*) setting=$(echo "$setting" | tr A-F a-f) ;; esac
}

# Sets chip, setting and their names, name and wanted, for the PHY in $1.
read_phy() {
	read_value "$1/phy_id"
	chip=${value#0x}
	read_setting "$1"
	name_of "$setting"; wanted=$name
	name_of "$chip"
}

# The same for a PHY on the bus whose driver found another chip than the
# device tree names. Without one, chip is empty.
read_refused_phy() {
	for phy in "$BUS"/*; do
		read_phy "$phy"
		[ -z "$chip" ] || [ -z "$wanted" ] || [ "$name" = "$wanted" ] || return 0
	done
	chip=
}

# Sets line and refused, empty for a match.
examine() {
	read_value "$NET/avb_open_id"
	open=$value
	read_phy "$NET/phydev"
	[ -n "$chip" ] || read_refused_phy
	supported="this image knows 2000a231 (DP83867) and 001cc916 (RTL8211F, untested)"
	refused=": REFUSED"
	read_value "$NET/avb_open_id"
	if [ "$value" != "$open" ]; then
		line="the port was opened again during the check"
	elif [ -z "$chip" ]; then
		line="no PHY attached: the port is closed, or could not open (dmesg says why)"
	elif [ -n "$setting" ] && [ -z "$wanted" ]; then
		line="unknown PHY: the device tree names $setting, $supported"
	elif [ -z "$name" ]; then
		line="unknown PHY: the board has $chip, $supported"
	elif [ -n "$setting" ] && [ "$name" != "$wanted" ]; then
		line="wrong setting: the device tree is for the $wanted ($setting), the board has the $name ($chip). Set U-Boot's pb2_dtb or sk_dtb to this board's device tree"
	else
		refused=
		line="$name ($chip) by the device tree, no other chip reported"
		[ -n "$setting" ] || line="$name ($chip) read from the chip, the device tree names none"
	fi
}

# Sets chosen: how the boot script chose the device tree, and cap: the PHY ID it
# read from the Ethernet Cap, both from the kernel command line
# (res/ab/pb2-boot.cmd.in). Empty with a script from before 4.1.0. A word
# without a value, or no cap_id: the script had no room to store it.
read_choice() {
	read_value "$CMDLINE"
	unknown="not known (U-Boot's environment is nearly full)"
	case " $value " in
	*.dtb_by=\ *) chosen="; device tree: choice $unknown" ;;
	*.dtb_by=setting\ *) chosen="; device tree: named in U-Boot" ;;
	*.dtb_by=cap\ *) chosen="; device tree: the fitted cap's" ;;
	*.dtb_by=default\ *) chosen="; device tree: the default" ;;
	*.dtb_by=fallback\ *) chosen="; device tree: the default, as this slot could not load the one asked for" ;;
	*) chosen= ;;
	esac
	cap=
	case " $value " in
	*' pb2.cap_id=none '*) cap="; no PHY ID read from the cap at boot" ;;
	*' pb2.cap_id=unread '*) cap="; cap not asked at boot" ;;
	*' pb2.cap_id='[0-9a-f]*) cap=${value#*pb2.cap_id=} cap="; PHY ID read from the cap at boot: ${cap%% *}" ;;
	*' pb2.dtb_by='*) cap="; PHY ID of the cap $unknown" ;;
	esac
}

# A setting that was not followed, or a choice the script could not tell:
# without this nobody would know. Under a tag of its own, as reason takes
# avb-phy's last line for a refusal.
warn_choice() {
	case "$chosen$cap" in
	*'could not load'* | *'not known'*) logger -t avb-dtb -p daemon.warning "${chosen#; }$cap" 2>/dev/null ;;
	esac
}

log_refusal() {
	logger -t avb-phy -p daemon.err "$line" 2>/dev/null
	{ echo "<3>avb-phy: $line" >> "$KMSG"; } 2>/dev/null
}

case "${1:-status}" in
check|status)
	examine
	read_choice
	echo "avb-phy: $line$chosen$cap$refused"
	if [ "${1:-status}" = check ]; then
		warn_choice
		[ -z "$refused" ] || log_refusal
	fi ;;
id)
	examine
	[ -n "$refused" ] || echo "$file" ;;
reason)
	examine
	[ -z "$refused" ] || sed -n 's/.*avb-phy: //p' "$SYSLOG.0" "$SYSLOG" 2>/dev/null | tail -n 1
	refused= ;;
*) echo "usage: $0 [check|status|id|reason]" >&2; exit 2 ;;
esac
[ -z "$refused" ]
