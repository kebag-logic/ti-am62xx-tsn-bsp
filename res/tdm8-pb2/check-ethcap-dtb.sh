#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Check the compiled blob that will ship, not the DTS or a decompilation log.
set -eu
# PHY-ADDR: the AVB PHY's MDIO address, 0 on the PocketBeagle 2 Ethernet Cap
# (the default), 1 for RGMII2 on the SK-AM62B-P1 (build-tdm8-uac2-sk.sh).
dtb=${1:?usage: check-ethcap-dtb.sh BUILT-DTB [PHY-ADDR]}
phy=/bus@f0000/ethernet@8000000/mdio@f00/ethernet-phy@${2:-0}
fail() { echo "ethcap DTB policy: $dtb: $*" >&2; exit 1; }
command -v fdtget >/dev/null || fail 'fdtget required (device-tree-compiler / host-dtc)'
compat=$(fdtget -t s "$dtb" "$phy" compatible) || fail 'DP83867 node missing or unreadable'
case " $compat " in
*' ethernet-phy-id2000.a231 '*) ;;
*) fail 'expected DP83867 PHY ID 2000:a231' ;;
esac
for prop in eee-broken-100tx eee-broken-1000t; do
	# Boolean properties have zero length; successful lookup is the test.
	fdtget "$dtb" "$phy" "$prop" >/dev/null || fail "$phy lacks $prop"
done
# INT/PWDN_N: on the SK it shares EXTINTn with the PMIC and must be an
# interrupt output after every reset (ti,int-pwdn-output), not left a
# power-down input. The PHY stays polled there: it keeps every PHY interrupt
# source masked, and the shared line is never read as the PHY's. The cap
# wires it to GPIO1_13 alone, with a pull-up of its own: the driver reads that
# line before each poll (kebag-logic,int-poll-gpios, GPIO1_13 active low).
if [ "${2:-0}" = 1 ]; then
	! fdtget "$dtb" "$phy" kebag-logic,int-poll-gpios >/dev/null 2>&1 ||
		fail "$phy has kebag-logic,int-poll-gpios, which is for the cap only"
	fdtget "$dtb" "$phy" ti,int-pwdn-output >/dev/null 2>&1 || fail "$phy lacks ti,int-pwdn-output"
	for prop in interrupts interrupts-extended; do
		! fdtget "$dtb" "$phy" "$prop" >/dev/null 2>&1 || fail "$phy has $prop: it must stay polled"
	done
	# SW5's PB edges need their consumer (tps65219-pwrbutton), which acks them
	fdtget "$dtb" /bus@f0000/i2c@20000000/pmic@30 ti,power-button >/dev/null 2>&1 ||
		fail "the PMIC lacks ti,power-button: SW5's interrupts would have no consumer"
elif fdtget "$dtb" "$phy" ti,int-pwdn-output >/dev/null 2>&1; then
	fail "$phy has ti,int-pwdn-output, which is for the SK only"
else
	# The cap's MDC pad (0x160) at slow drive, the group used by the MDIO
	# node (docs/link-policy.md, "The MDC pad's drive strength").
	pins=/bus@f0000/pinctrl@f4000/main-mdio0-ethcap-default-pins
	mdio=/bus@f0000/ethernet@8000000/mdio@f00
	used=$(fdtget -t u "$dtb" "$mdio" pinctrl-0 2>/dev/null) || used=
	group=$(fdtget -t u "$dtb" "$pins" phandle 2>/dev/null) || group=
	[ -n "$used" ] && [ "$used" = "$group" ] || fail "$mdio does not use $pins"
	pad_words() { # pad_words PAD OFFSET VALUE...: each value given for PAD
		pad=$1
		shift
		while [ $# -ge 2 ]; do
			[ "$1" = "$pad" ] && echo "$2"
			shift 2
		done
	}
	# pinctrl-single writes the entries in order, so a second entry for the
	# pad would undo the first: exactly one.
	mdc=$(pad_words 160 $(fdtget -t x "$dtb" "$pins" pinctrl-single,pins 2>/dev/null))
	[ "$mdc" = 90000 ] ||
		fail "MDC pad 0x160 given as: $(echo ${mdc:-nothing}); expected 0x90000, once (slow drive)"
	# the INT pin's line: <&main_gpio1 13 GPIO_ACTIVE_LOW>
	gpio1=$(fdtget -t u "$dtb" /bus@f0000/gpio@601000 phandle 2>/dev/null) || gpio1=
	int_poll=$(fdtget -t u "$dtb" "$phy" kebag-logic,int-poll-gpios 2>/dev/null) || int_poll=
	[ -n "$gpio1" ] && [ "$int_poll" = "$gpio1 13 1" ] ||
		fail "$phy: kebag-logic,int-poll-gpios is '${int_poll:-missing}', expected <&main_gpio1 13 GPIO_ACTIVE_LOW>"
	# an interrupt would stop the polling, and the driver would ignore the line
	for prop in interrupts interrupts-extended; do
		! fdtget "$dtb" "$phy" "$prop" >/dev/null 2>&1 || fail "$phy has $prop: it must stay polled"
	done
	# E19 (pad 0x1ac) an input at mux 7, GPIO1_13 (0x54007: RXACTIVE, Schmitt, no pull: the cap's 2k2 pulls
	# it up), in the park group the CPSW selects; main_uart1, its other user, disabled
	park=/bus@f0000/pinctrl@f4000/main-rgmii2-ethcap-partner-park-pins
	ph=$(fdtget -t u "$dtb" "$park" phandle 2>/dev/null) || ph=
	case " $(fdtget -t u "$dtb" /bus@f0000/ethernet@8000000 pinctrl-0 2>/dev/null) " in
	*" ${ph:-none} "*) ;;
	*) fail "/bus@f0000/ethernet@8000000 does not use $park" ;;
	esac
	e19=$(pad_words 1ac $(fdtget -t x "$dtb" "$park" pinctrl-single,pins 2>/dev/null))
	[ "$e19" = 54007 ] ||
		fail "E19 pad 0x1ac given as: $(echo ${e19:-nothing}); expected 0x54007, once (GPIO1_13, an input)"
	[ "$(fdtget -t s "$dtb" /bus@f0000/serial@2810000 status 2>/dev/null)" = disabled ] ||
		fail "/bus@f0000/serial@2810000 (main_uart1, E19's other mux) is not disabled"
fi
# Strict TX DMA priority from probe (docs/traffic-priority.md): four channels.
cpsw=/bus@f0000/ethernet@8000000
for prop in ti,tx-dma-strict-priority ti,host-port-fixed-priority; do
	fdtget "$dtb" "$cpsw" "$prop" >/dev/null || fail "$cpsw lacks $prop"
done
[ "$(fdtget -t u "$dtb" "$cpsw" ti,tx-dma-channels 2>/dev/null)" = 4 ] ||
	fail "$cpsw: ti,tx-dma-channels is not 4"
# Every DMA channel on a bus priority level of its own, the RX channel at 1.
fdtget "$dtb" "$cpsw" ti,dma-bus-priority-levels >/dev/null || fail "$cpsw lacks ti,dma-bus-priority-levels"
[ "$(fdtget -t u "$dtb" "$cpsw" ti,rx-dma-bus-priority 2>/dev/null)" = 1 ] ||
	fail "$cpsw: ti,rx-dma-bus-priority is not 1"
# No other packet DMA TX channel in the CPSW's bins: the security accelerator
# disabled, so that no module load can probe it.
[ "$(fdtget -t s "$dtb" /bus@f0000/crypto@40900000 status 2>/dev/null)" = disabled ] ||
	fail "/bus@f0000/crypto@40900000 is not disabled"
echo "ethcap DTB policy: PASS $dtb" >&2
