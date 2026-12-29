#!/bin/sh
# board-linkpol-check.sh - the link policy's board check (no flow control, no EEE; the owner's 12-03 06:38), run ON
# the bridge after its first boot of an image with the policy (7j on), as the bundle's other board checks are (BusyBox sh,
# root). It reads; the only writes are milan-phyreg's to the PHY's MMD access registers 13 and 14, which phylib sets
# again before each MMD access of its own (docs/link-policy.md). The pad register in 4 is read, never written.
#
#   1. the boot's own check: /run/avb/link-check exists, ends "avb-link: RESULT: PASS"; no "avb-link" error in the
#      kernel log (each FAIL of the boot check is one there)
#   2. now: avb-link.sh status passes (pause settings, register 4, MMD 7.60, MMD 3.1, --show-eee, PAUSE counters)
#   3. the image carries the policy: the PHY of the port in use, found from the port's phy-handle, is a DP83867 or an
#      RTL8211F and has eee-broken-100tx and eee-broken-1000t;
#      milan-phyreg and avb-link.sh are installed, avb-link.sh executable; S95avb runs avb-link.sh check
#   4. the Ethernet Cap's MDC pad: its device tree word for pad 0x160 is 0x00090000 (slow drive), and the pad register
#      0x000f4160 reads the same (devmem, read only). A tree without the cap's MDIO pin group (the SK) is skipped
#   5. the Ethernet Cap's INT pin: a DP83867 in 3 names its line, kebag-logic,int-poll-gpios = <phandle 13 1>,
#      the phandle gpio@601000's (GPIO1_13, active low; docs/link-policy.md, "The INT pin"), and has no interrupts
#      or interrupts-extended (the PHY stays polled). Skipped as 4 is, and for another PHY
#
# usage: sh board-linkpol-check.sh       (the bench: ssh bridge 'sh -s' < board-linkpol-check.sh)
# Exit 0 = every check passed; 1 = one failed (each line says which).
# Desk test only: LINKPOL_RUN (the link-check file), LINKPOL_DT (the device tree root), LINKPOL_ROOT (a root for
# /usr/sbin and /etc/init.d) stand in for the board's; devmem is taken from PATH.
set -u
fail=0
pass() { echo "PASS $*"; }
bad() { echo "FAIL $*"; fail=1; }
LC=${LINKPOL_RUN:-/run/avb/link-check}
DT=${LINKPOL_DT:-/proc/device-tree}
R=${LINKPOL_ROOT:-}

# 1. the boot's check
if [ -r "$LC" ]; then
	res=$(sed -n 's/^avb-link: RESULT: //p' "$LC" | tail -n 1)
	case "$res" in
	PASS) pass "1. the boot's avb-link.sh check: PASS at $(head -n 1 "$LC")" ;;
	*) bad "1. the boot's avb-link.sh check: ${res:-no verdict} at $(head -n 1 "$LC")"
	   grep ': FAIL$' "$LC" | sed 's/^/INFO 1. /' ;;
	esac
else
	bad "1. no $LC: avb-link.sh check did not run at boot (S95avb)"
fi
k=$(dmesg 2>/dev/null | grep -c 'avb-link:')
if [ "$k" -eq 0 ]; then
	pass "1. no avb-link line in the kernel log"
else
	bad "1. $k avb-link line(s) in the kernel log"
	dmesg | grep 'avb-link:' | head -n 10 | sed 's/^/INFO 1. /'
fi

# 2. now
out=$("$R/usr/sbin/avb-link.sh" status 2>&1); rc=$?
echo "$out" | sed 's/^/INFO 2. /'
if [ "$rc" -eq 0 ]; then
	pass "2. avb-link.sh status now: PASS"
else
	bad "2. avb-link.sh status now: exit $rc ($(echo "$out" | grep -c ': FAIL$') item(s) FAIL)"
fi

# 3. the image
# The PHY of the port in use, as the kernel finds it: the port's phy-handle is a PHY node's phandle. Another PHY in the
# tree, disabled or not, says nothing about eth0. DT booleans are empty files: use -e, never -s.
ETH=$DT/bus@f0000/ethernet@8000000
hex() { od -An -v -tx1 "$1" 2>/dev/null | tr -d ' \n'; }
enabled() { [ ! -e "$1/status" ] || [ "$(tr -d '\0' < "$1/status")" = okay ]; }
active_phys() {
	for port in "$ETH"/ethernet-ports/port@*; do
		handle=$(hex "$port/phy-handle")
		[ -n "$handle" ] && enabled "$port" || continue
		for node in "$ETH"/mdio@f00/ethernet-phy@*; do
			[ "$(hex "$node/phandle")" = "$handle" ] && enabled "$node" && echo "$node"
		done
	done
}
# the PHY a node names by its ID, alone or with the Clause 22 string; empty for one this image does not support
phy_chip() {
	case "$(tr '\0' '|' < "$1/compatible" 2>/dev/null)" in
	'ethernet-phy-id001c.c916|' | 'ethernet-phy-id001c.c916|ethernet-phy-ieee802.3-c22|') echo RTL8211F ;;
	'ethernet-phy-id2000.a231|' | 'ethernet-phy-id2000.a231|ethernet-phy-ieee802.3-c22|') echo DP83867 ;;
	esac
}
phy=$(active_phys)	# two of them would be two lines, and no directory
chip=
if [ -d "$phy" ]; then
	chip=$(phy_chip "$phy")
	if [ -n "$chip" ]; then
		pass "3. ${phy#"$DT"}, the PHY of the port in use, is a $chip"
	else
		bad "3. ${phy#"$DT"} is no DP83867 or RTL8211F ($(tr '\0' ' ' < "$phy/compatible" 2>/dev/null))"
	fi
	for prop in eee-broken-100tx eee-broken-1000t; do
		if [ -e "$phy/$prop" ]; then pass "3. ${phy#"$DT"}: $prop"; else bad "3. ${phy#"$DT"} lacks $prop"; fi
	done
else
	bad "3. the device tree does not give one enabled port with one enabled PHY"
fi
for f in /usr/sbin/milan-phyreg /usr/sbin/avb-link.sh; do
	if [ -x "$R$f" ]; then pass "3. $f installed, executable"; else bad "3. $f missing or not executable"; fi
done
if grep -q 'avb-link.sh check' "$R/etc/init.d/S95avb" 2>/dev/null; then
	pass "3. S95avb runs avb-link.sh check"
else
	bad "3. S95avb does not run avb-link.sh check"
fi

# 4. the MDC pad (docs/link-policy.md, "The MDC pad's drive strength")
MDC_PAD=0x000f4160
MDC_WORD=0x00090000
# the word given for pad 0x160 in a pinctrl-single,pins file: big-endian (offset, value) pairs
dt_mdc_word() {
	set -- $(od -An -v -tx1 "$1")
	while [ $# -ge 8 ]; do
		[ "$1$2$3$4" = 00000160 ] && { echo "0x$5$6$7$8"; return; }
		shift 8
	done
}
# /proc/device-tree is a symlink to /sys/firmware/devicetree/base. A trailing slash follows the root on both BusyBox and
# GNU find, without following arbitrary links below it.
grp=$(find "$DT/" -type d -name main-mdio0-ethcap-default-pins 2>/dev/null | head -n 1)
if [ -z "$grp" ]; then
	echo "SKIP 4. no Ethernet Cap MDIO pin group in the device tree (not a PocketBeagle 2 with the cap)"
else
	w=$(dt_mdc_word "$grp/pinctrl-single,pins")
	if [ -n "$w" ] && [ "$((w))" = "$((MDC_WORD))" ]; then
		pass "4. device tree: pad 0x160 (MDC) = $w, slow drive"
	else
		bad "4. device tree: pad 0x160 (MDC) = ${w:-missing}, expected $MDC_WORD (slow drive)"
	fi
	v=$(devmem "$MDC_PAD" 32 2>/dev/null) || v=
	case "$v" in 0x*) ;; *) v= ;; esac
	if [ -z "$v" ]; then
		bad "4. pad register $MDC_PAD: devmem read failed"
	elif [ "$((v))" = "$((MDC_WORD))" ]; then
		pass "4. pad register $MDC_PAD reads $v"
	else
		bad "4. pad register $MDC_PAD reads $v, expected $MDC_WORD"
	fi
fi

# 5. the INT pin's line
if [ -z "$grp" ]; then
	echo "SKIP 5. no Ethernet Cap MDIO pin group in the device tree (not a PocketBeagle 2 with the cap)"
elif [ "$chip" != DP83867 ]; then
	echo "SKIP 5. no DP83867 on the port in use: only its INT pin is read"
else
	g=$(find "$DT/" -type d -name gpio@601000 2>/dev/null | head -n 1)
	g=$(hex "${g:-/nonexistent}/phandle")
	[ ${#g} = 8 ] || bad "5. no phandle for gpio@601000 (main_gpio1) in the device tree"
	w=$(hex "$phy/kebag-logic,int-poll-gpios")
	if [ ${#g} = 8 ] && [ "$w" = "${g}0000000d00000001" ]; then
		pass "5. ${phy#"$DT"}: kebag-logic,int-poll-gpios = 0x$w, gpio@601000's GPIO 13 active low"
	else
		bad "5. ${phy#"$DT"}: kebag-logic,int-poll-gpios = ${w:+0x}${w:-missing}, expected <0x${g:-?} 13 1>"
	fi
	for prop in interrupts interrupts-extended; do
		[ ! -e "$phy/$prop" ] || bad "5. ${phy#"$DT"} has $prop: the PHY would not be polled, the pin not read"
	done
	[ ! -e "$phy/ti,int-pwdn-output" ] ||
		bad "5. ${phy#"$DT"} has ti,int-pwdn-output: a shared line, the pin not read"
fi

[ "$fail" = 0 ] && echo "board-linkpol-check: all passed" || echo "board-linkpol-check: FAILED"
exit "$fail"
