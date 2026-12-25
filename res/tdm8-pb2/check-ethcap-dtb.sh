#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Check the compiled blob that will ship, not the DTS or a decompilation log.
# The trees are ours, so one form is accepted and every other is refused: one PHY
# on one port, each property known. The PHY's ID picks the rules it adds, DP83867
# or RTL8211F (docs/network/two-phys.md).
set -eu
# PHY-ADDR: the AVB PHY's MDIO address, 0 on the PocketBeagle 2 Ethernet Cap
# (the default), 1 for RGMII2 on the SK-AM62B-P1 (build-tdm8-uac2-sk.sh).
dtb=${1:?usage: check-ethcap-dtb.sh BUILT-DTB [PHY-ADDR]}
addr=${2:-0}
cpsw=/bus@f0000/ethernet@8000000
mdio=$cpsw/mdio@f00
phy=$mdio/ethernet-phy@$addr
port=$cpsw/ethernet-ports/port@2	# RGMII2, the AVB port of both boards
pinctrl=/bus@f0000/pinctrl@f4000
gpio1=/bus@f0000/gpio@601000

fail() { echo "ethcap DTB policy: $dtb: $*" >&2; exit 1; }
# Boolean properties have zero length; successful lookup is the test.
has() { fdtget "$dtb" "$1" "$2" >/dev/null 2>&1; }
# the property as decimal cells, empty when it is missing
cells() { fdtget -t u "$dtb" "$1" "$2" 2>/dev/null || :; }
# the property's strings, separated by spaces, empty when it is missing
strings() { fdtget -t s "$dtb" "$1" "$2" 2>/dev/null || :; }
# The kernel uses a node without a status property.
enabled() { ! has "$1" status || [ "$(strings "$1" status)" = okay ]; }

pad_words() { # pad_words PAD OFFSET VALUE...: each value given for PAD
	pad=$1
	shift
	while [ $# -ge 2 ]; do
		[ "$1" = "$pad" ] && echo "$2"
		shift 2
	done
}

group_pads() { # the pinctrl-single,pins words of a pin group, in hex
	fdtget -t x "$dtb" "$1" pinctrl-single,pins 2>/dev/null || :
}

# The MDC pad (0x160) at slow drive (docs/link-policy.md, "The MDC pad's drive
# strength"). pinctrl-single writes the entries in order, so a second entry for
# the pad would undo the first: exactly one.
check_mdc_pad() { # check_mdc_pad OFFSET VALUE...
	mdc=$(pad_words 160 "$@")
	[ "$mdc" = 90000 ] ||
		fail "MDC pad 0x160 given as: $(echo ${mdc:-nothing}); expected 0x90000, once (slow drive)"
}

# The nodes the kernel uses must be the ones checked here: a sibling left enabled,
# or a reg that differs from the node's name, gives it another PHY or port.
check_only_child() { # check_only_child NAME@REG: enabled, and every other child of its parent disabled
	parent=${1%/*}
	reg=$(cells "$1" reg)
	[ "$reg" = "${1##*@}" ] || fail "$1: reg is ${reg:-missing}, expected ${1##*@}"
	enabled "$1" || fail "$1 is not enabled"
	for child in $(fdtget -l "$dtb" "$parent"); do
		[ "$parent/$child" = "$1" ] || [ "$(strings "$parent/$child" status)" = disabled ] ||
			fail "$parent/$child is not disabled: only ${1##*/} is used"
	done
}

# The kernel has several spellings for a reset line, a PHY mode or a fixed link. A
# list of what our trees use refuses the others, also those not thought of here.
check_known_props() { # check_known_props NODE PROPERTY...: NODE has no other property
	node=$1
	shift
	for prop in $(fdtget -p "$dtb" "$node"); do
		case " $* " in
		*" $prop "*) ;;
		*) fail "$node has $prop, which is not in the accepted form (docs/network/two-phys.md)" ;;
		esac
	done
}

# The kernel applies the group named "default" when the driver starts.
check_default_pins() { # check_default_pins NODE
	names=$(strings "$1" pinctrl-names)
	[ "$names" = default ] || fail "$1: pinctrl-names is '${names:-missing}', expected 'default' alone"
}

check_cpsw_and_bus() {
	enabled "$cpsw" || fail "$cpsw is not enabled"
	enabled "$mdio" || fail "$mdio is not enabled"
	check_default_pins "$cpsw"
	check_default_pins "$mdio"
	# no reset line here: the kernel would pulse it with the bus's own delays
	check_known_props "$mdio" compatible reg '#address-cells' '#size-cells' clocks clock-names bus_freq \
		status pinctrl-names pinctrl-0 phandle bootph-all
}

# The CPSW port has a fixed TX delay, so the driver gives the PHY rgmii-rxid for
# rgmii-id: the chip adds the RX delay only. rgmii-rxid gives the same delays, but
# the kernel warns that the tree is wrong.
check_port() {
	check_only_child "$port"
	ph=$(cells "$phy" phandle)
	[ -n "$ph" ] && [ "$(cells "$port" phy-handle)" = "$ph" ] || fail "$port does not name $phy (phy-handle)"
	mode=$(strings "$port" phy-mode)
	[ "$mode" = rgmii-id ] || fail "$port: phy-mode is ${mode:-missing}, expected rgmii-id"
	[ -z "$(fdtget -l "$dtb" "$port")" ] || fail "$port has a child node: with a fixed link the PHY is not used"
	check_known_props "$port" reg ti,mac-only label phys mac-address phy-mode phy-handle ti,syscon-efuse \
		status phandle bootph-all
}

# The reset line by board: the Ethernet Cap has GPIO1_14, active low; the SK's tree
# gives none. The wrong level would hold the PHY in reset for good. A tree without
# the line is accepted: the PHY then keeps the state U-Boot left.
check_cap_reset_line() {
	has "$phy" reset-gpios || return 0
	line=$(cells "$phy" reset-gpios)
	enabled "$gpio1" && [ "$line" = "$(cells "$gpio1" phandle) 14 1" ] ||
		fail "$phy: reset-gpios is '$line', expected <&main_gpio1 14 GPIO_ACTIVE_LOW>, enabled"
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
	! has "$phy" reset-gpios || fail "$phy has reset-gpios, which is for the cap only"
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
	ph=$(cells "$gpio1" phandle)
	int_poll=$(cells "$phy" kebag-logic,int-poll-gpios)
	[ -n "$ph" ] && [ "$int_poll" = "$ph 13 1" ] ||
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
	else
		! has "$phy" ti,int-pwdn-output || fail "$phy has ti,int-pwdn-output, which is for the SK only"
		check_cap_mdio_pins
		check_cap_int_pin
		check_cap_reset_line
	fi
	check_phy_props ti,rx-internal-delay ti,fifo-depth ti,min-output-impedance ti,int-pwdn-output \
		enet-phy-lane-swap kebag-logic,boot-training kebag-logic,int-poll-gpios
}

# RTL8211F, reset: 20 ms low, then 100 ms, as rk3568-roc-pc.dts in mainline. The
# lower limit of 10 ms and the 100 ms are this BSP's choice, to be confirmed with
# the vendor's data sheet. A board without a reset line has no delays to give.
check_rtl8211f_reset() {
	check_cap_reset_line
	has "$phy" reset-gpios || return 0
	assert=$(cells "$phy" reset-assert-us)
	deassert=$(cells "$phy" reset-deassert-us)
	[ "${assert:-0}" -ge 10000 ] ||
		fail "$phy: reset-assert-us is ${assert:-missing}, the RTL8211F needs at least 10000"
	[ "${deassert:-0}" -ge 100000 ] ||
		fail "$phy: reset-deassert-us is ${deassert:-missing}, the RTL8211F needs at least 100000"
}

# The MDIO node's one pin group, whatever the board calls it. It is looked up by
# walking the groups: fdtget cannot find a node by its phandle.
check_rtl8211f_mdc_pad() {
	used=$(cells "$mdio" pinctrl-0)
	for group in $(fdtget -l "$dtb" "$pinctrl"); do
		[ -n "$used" ] && [ "$(cells "$pinctrl/$group" phandle)" = "$used" ] || continue
		check_mdc_pad $(group_pads "$pinctrl/$group")
		return
	done
	fail "$mdio: pinctrl-0 is '${used:-missing}', expected one pin group of $pinctrl"
}

# Spread spectrum, ALDPS and the pair swap are not among the known properties:
# docs/network/two-phys.md says why.
check_rtl8211f() {
	check_polled
	check_rtl8211f_reset
	check_rtl8211f_mdc_pad
	check_phy_props realtek,clkout-disable
}

check_phy_props() { # check_phy_props PROPERTY...: what this chip has beyond the common ones
	check_known_props "$phy" compatible reg reset-gpios reset-assert-us reset-deassert-us \
		eee-broken-100tx eee-broken-1000t status phandle "$@"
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
# The ID alone or with the Clause 22 string: the kernel reads the ID from the first
# string only, and with a Clause 45 string it does not use it.
c22=ethernet-phy-ieee802.3-c22
case "$compat" in
ethernet-phy-id001c.c916 | "ethernet-phy-id001c.c916 $c22") chip=rtl8211f ;;
ethernet-phy-id2000.a231 | "ethernet-phy-id2000.a231 $c22") chip=dp83867 ;;
*) fail "$phy names no known PHY: '$compat'. Known: ethernet-phy-id2000.a231 (DP83867) and ethernet-phy-id001c.c916 (RTL8211F), alone or with $c22" ;;
esac
check_cpsw_and_bus
check_only_child "$phy"
check_port
check_no_eee
"check_$chip"
check_cpsw_dma
echo "ethcap DTB policy: PASS $dtb ($chip)" >&2
