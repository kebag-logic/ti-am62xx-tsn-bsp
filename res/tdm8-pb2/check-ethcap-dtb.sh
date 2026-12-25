#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Check the compiled blob that will ship, not the DTS or a decompilation log.
# The PHY ID the tree names picks the PHY's rules: DP83867 or RTL8211F. Any
# other ID is refused (docs/network/two-phys.md).
set -eu
# PHY-ADDR: the AVB PHY's MDIO address, 0 on the PocketBeagle 2 Ethernet Cap
# (the default), 1 for RGMII2 on the SK-AM62B-P1 (build-tdm8-uac2-sk.sh).
dtb=${1:?usage: check-ethcap-dtb.sh BUILT-DTB [PHY-ADDR]}
addr=${2:-0}
cpsw=/bus@f0000/ethernet@8000000
mdio=$cpsw/mdio@f00
phy=$mdio/ethernet-phy@$addr
pinctrl=/bus@f0000/pinctrl@f4000

fail() { echo "ethcap DTB policy: $dtb: $*" >&2; exit 1; }
# Boolean properties have zero length; successful lookup is the test.
has() { fdtget "$dtb" "$1" "$2" >/dev/null 2>&1; }
# the property as decimal cells, empty when it is missing
cells() { fdtget -t u "$dtb" "$1" "$2" 2>/dev/null || :; }

pad_words() { # pad_words PAD OFFSET VALUE...: each value given for PAD
	pad=$1
	shift
	while [ $# -ge 2 ]; do
		[ "$1" = "$pad" ] && echo "$2"
		shift 2
	done
}

group_pads() { # the pinctrl-single,pins words of a pin group, in hex
	fdtget -t x "$dtb" "$1" pinctrl-single,pins 2>/dev/null
}

# The MDC pad (0x160) at slow drive (docs/link-policy.md, "The MDC pad's drive
# strength"). pinctrl-single writes the entries in order, so a second entry for
# the pad would undo the first: exactly one.
check_mdc_pad() { # check_mdc_pad OFFSET VALUE...
	mdc=$(pad_words 160 "$@")
	[ "$mdc" = 90000 ] ||
		fail "MDC pad 0x160 given as: $(echo ${mdc:-nothing}); expected 0x90000, once (slow drive)"
}

# With an interrupt phylib would stop polling the PHY.
check_polled() {
	for prop in interrupts interrupts-extended; do
		! has "$phy" "$prop" || fail "$phy has $prop: it must stay polled"
	done
}

check_no_eee() {
	for prop in eee-broken-100tx eee-broken-1000t; do
		has "$phy" "$prop" || fail "$phy lacks $prop"
	done
}

# DP83867, INT/PWDN_N: on the SK it shares EXTINTn with the PMIC and must be an
# interrupt output after every reset (ti,int-pwdn-output), not left a
# power-down input. The PHY stays polled there: it keeps every PHY interrupt
# source masked, and the shared line is never read as the PHY's.
check_dp83867_sk() {
	! has "$phy" kebag-logic,int-poll-gpios ||
		fail "$phy has kebag-logic,int-poll-gpios, which is for the cap only"
	has "$phy" ti,int-pwdn-output || fail "$phy lacks ti,int-pwdn-output"
	check_polled
	# SW5's PB edges need their consumer (tps65219-pwrbutton), which acks them
	has /bus@f0000/i2c@20000000/pmic@30 ti,power-button ||
		fail "the PMIC lacks ti,power-button: SW5's interrupts would have no consumer"
}

# The cap's MDIO node uses the pin group with MDC at slow drive.
check_cap_mdio_pins() {
	pins=$pinctrl/main-mdio0-ethcap-default-pins
	used=$(cells "$mdio" pinctrl-0)
	[ -n "$used" ] && [ "$used" = "$(cells "$pins" phandle)" ] || fail "$mdio does not use $pins"
	check_mdc_pad $(group_pads "$pins")
}

# DP83867, INT/PWDN_N: the cap wires it to GPIO1_13 alone, with a pull-up of its
# own. The driver reads that line before each poll (kebag-logic,int-poll-gpios).
check_cap_int_pin() {
	# the INT pin's line: <&main_gpio1 13 GPIO_ACTIVE_LOW>
	gpio1=$(cells /bus@f0000/gpio@601000 phandle)
	int_poll=$(cells "$phy" kebag-logic,int-poll-gpios)
	[ -n "$gpio1" ] && [ "$int_poll" = "$gpio1 13 1" ] ||
		fail "$phy: kebag-logic,int-poll-gpios is '${int_poll:-missing}', expected <&main_gpio1 13 GPIO_ACTIVE_LOW>"
	# an interrupt would stop the polling, and the driver would ignore the line
	check_polled
	# E19 (pad 0x1ac) an input at mux 7, GPIO1_13 (0x54007: RXACTIVE, Schmitt, no pull: the cap's 2k2 pulls
	# it up), in the park group the CPSW selects; main_uart1, its other user, disabled
	park=$pinctrl/main-rgmii2-ethcap-partner-park-pins
	ph=$(cells "$park" phandle)
	case " $(cells "$cpsw" pinctrl-0) " in
	*" ${ph:-none} "*) ;;
	*) fail "$cpsw does not use $park" ;;
	esac
	e19=$(pad_words 1ac $(group_pads "$park"))
	[ "$e19" = 54007 ] ||
		fail "E19 pad 0x1ac given as: $(echo ${e19:-nothing}); expected 0x54007, once (GPIO1_13, an input)"
	[ "$(fdtget -t s "$dtb" /bus@f0000/serial@2810000 status 2>/dev/null)" = disabled ] ||
		fail "/bus@f0000/serial@2810000 (main_uart1, E19's other mux) is not disabled"
}

check_dp83867() {
	if [ "$addr" = 1 ]; then
		check_dp83867_sk
		return
	fi
	! has "$phy" ti,int-pwdn-output || fail "$phy has ti,int-pwdn-output, which is for the SK only"
	check_cap_mdio_pins
	check_cap_int_pin
}

# RTL8211F, reset: mainline's device trees hold it low for 10 to 20 ms; most then
# wait 100 ms ("Reset time is 20ms, 100ms for rtl8211f", rk3568-roc-pc.dts). A
# board without a reset line has no delays to give.
check_rtl8211f_reset() {
	has "$phy" reset-gpios || return 0
	assert=$(cells "$phy" reset-assert-us)
	deassert=$(cells "$phy" reset-deassert-us)
	[ "${assert:-0}" -ge 10000 ] ||
		fail "$phy: reset-assert-us is ${assert:-missing}, the RTL8211F needs at least 10000"
	[ "${deassert:-0}" -ge 100000 ] ||
		fail "$phy: reset-deassert-us is ${deassert:-missing}, the RTL8211F needs at least 100000"
}

# The CPSW port has a fixed TX delay, so the driver gives the PHY rgmii-rxid for
# rgmii-id: the chip adds the RX delay only. No other mode has both delays.
check_rtl8211f_port_mode() {
	ph=$(cells "$phy" phandle)
	for port in $(fdtget -l "$dtb" "$cpsw/ethernet-ports" 2>/dev/null); do
		port=$cpsw/ethernet-ports/$port
		[ -n "$ph" ] && [ "$(cells "$port" phy-handle)" = "$ph" ] || continue
		mode=$(fdtget -t s "$dtb" "$port" phy-mode 2>/dev/null) || mode=
		[ "$mode" = rgmii-id ] || fail "$port: phy-mode is ${mode:-missing}, the RTL8211F needs rgmii-id"
		return 0
	done
	fail "no port of $cpsw names $phy (phy-handle)"
}

# The MDIO node's own pin groups, whatever the board calls them. phandles are
# looked up by walking the groups: fdtget cannot find a node by its phandle.
check_rtl8211f_mdc_pad() {
	used=" $(cells "$mdio" pinctrl-0) "
	words=
	for group in $(fdtget -l "$dtb" "$pinctrl" 2>/dev/null); do
		ph=$(cells "$pinctrl/$group" phandle)
		case "$used" in
		*" ${ph:-none} "*) words="$words $(group_pads "$pinctrl/$group")" ;;
		esac
	done
	check_mdc_pad $words
}

check_rtl8211f() {
	# Properties that would break the link policy or gPTP: spread spectrum
	# moves the receive clock, and with it the timestamps; ALDPS can turn
	# the chip's PLL and crystal off.
	for prop in realtek,rxc-ssc-enable realtek,sysclk-ssc-enable realtek,clkout-ssc-enable realtek,aldps-enable; do
		! has "$phy" "$prop" || fail "$phy has $prop, which must stay off"
	done
	# A board that needs the swap would never get it.
	! has "$phy" enet-phy-lane-swap ||
		fail "$phy has enet-phy-lane-swap: the RTL8211F driver ignores it, route the pairs straight"
	check_polled
	check_rtl8211f_reset
	check_rtl8211f_port_mode
	check_rtl8211f_mdc_pad
}

# Strict TX DMA priority from probe (docs/traffic-priority.md): four channels.
check_cpsw_dma() {
	for prop in ti,tx-dma-strict-priority ti,host-port-fixed-priority; do
		has "$cpsw" "$prop" || fail "$cpsw lacks $prop"
	done
	[ "$(cells "$cpsw" ti,tx-dma-channels)" = 4 ] || fail "$cpsw: ti,tx-dma-channels is not 4"
	# Every DMA channel on a bus priority level of its own, the RX channel at 1.
	has "$cpsw" ti,dma-bus-priority-levels || fail "$cpsw lacks ti,dma-bus-priority-levels"
	[ "$(cells "$cpsw" ti,rx-dma-bus-priority)" = 1 ] || fail "$cpsw: ti,rx-dma-bus-priority is not 1"
	# No other packet DMA TX channel in the CPSW's bins: the security accelerator
	# disabled, so that no module load can probe it.
	[ "$(fdtget -t s "$dtb" /bus@f0000/crypto@40900000 status 2>/dev/null)" = disabled ] ||
		fail "/bus@f0000/crypto@40900000 is not disabled"
}

command -v fdtget >/dev/null || fail 'fdtget required (device-tree-compiler / host-dtc)'
compat=$(fdtget -t s "$dtb" "$phy" compatible) || fail "PHY node $phy missing or unreadable"
case " $compat " in
# first in the list: the kernel reads the ID from no other string (fwnode_get_phy_id())
' ethernet-phy-id001c.c916 '*) chip=rtl8211f ;;
*' ethernet-phy-id2000.a231 '*) chip=dp83867 ;;
*) fail "$phy names no known PHY: '$compat'. Known: ethernet-phy-id2000.a231 (DP83867), ethernet-phy-id001c.c916 (RTL8211F)" ;;
esac
check_no_eee
"check_$chip"
check_cpsw_dma
echo "ethcap DTB policy: PASS $dtb ($chip)" >&2
