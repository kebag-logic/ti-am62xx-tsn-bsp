#!/bin/sh
# Usage: test-sk-boot-cmd.sh [BSP root]
# Inputs: res/ab/pb2-boot.cmd.in and res/ab/sk-boot.sed of the tree.
# Output: PASS/FAIL lines; exit 0 = pass, 1 = fail.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT

# The SK-AM62B-P1's bootchooser is the PocketBeagle 2's (res/ab/sk-boot.sed):
# check that rendering it changes exactly the board's lines, and nothing of
# the slot choice, the retry, saveenv, the watchdog or booti.
#
#   S0  the block that looks for an Ethernet Cap is gone, all of it: the
#       script without it is what the rest is compared with
#   S1  of the PocketBeagle 2's other commands, only its four LED lines, its
#       device tree's setting and default, and its pb2. tags differ
#   S2  in their place the SK has sk_dtb, k3-am625-sk-usb.dtb and its sk. tags,
#       and no other command
#   S3  the SK script keeps the PocketBeagle 2's @APPEND@ and @BOOTVER@, the
#       environment copies (mmc 1, sectors 0x400/0x600, 0xf8 each), the
#       watchdog (watchdog@e000000, 60 s) and booti
#   S4  its header names the SK and where it comes from
set -u

BSP=${1:-$(cd "$(dirname "$0")/../.." && pwd)}
PB2=$BSP/res/ab/pb2-boot.cmd.in
SED=$BSP/res/ab/sk-boot.sed
T=$(mktemp -d) && [ -d "$T" ] || { echo "no temporary directory" >&2; exit 1; }
trap 'rm -rf "$T"' EXIT INT TERM
fail=0

check() { # <id> <what> <ok: 0 = yes>
	if [ "$3" -eq 0 ]; then
		echo "PASS $1 $2"
	else
		echo "FAIL $1 $2"
		fail=1
	fi
}

sed -f "$SED" "$PB2" > "$T/sk.cmd" || { echo "FAIL render"; exit 1; }
cmds() { sed '/^[[:space:]]*#/d; /^[[:space:]]*$/d' "$1"; }
sed '/^# cap: begin/,/^# cap: end/d' "$PB2" > "$T/pb2.nocap"
cmds "$T/pb2.nocap" > "$T/pb2.cmds"
cmds "$T/sk.cmd" > "$T/sk.cmds"

# what only one side has, in order
diff "$T/pb2.cmds" "$T/sk.cmds" | sed -n 's/^< //p' > "$T/pb2.only"
diff "$T/pb2.cmds" "$T/sk.cmds" | sed -n 's/^> //p' > "$T/sk.only"

cat > "$T/pb2.want" << 'EOF'
led led-1 on
led led-2 on
led led-3 on
led led-4 on
setenv cargs "@APPEND@ panic=5 pb2.boot=@BOOTVER@"
setenv bc_dtb "${pb2_dtb}"
	setenv bc_dtb k3-am62-pocketbeagle2-ethcap.dtb
	if ext4load mmc 1:${rootpart} ${fdt_addr_r} /boot/k3-am62-pocketbeagle2-ethcap.dtb && fdt addr ${fdt_addr_r}; then
		echo "BOOTCHOOSER: device tree k3-am62-pocketbeagle2-ethcap.dtb (fallback)"
setenv bootargs "${bootargs} pb2.dtb_by=${bc_dtb_by} pb2.cap_id=${bc_cap_id}"
EOF
cat > "$T/sk.want" << 'EOF'
setenv cargs "@APPEND@ panic=5 sk.boot=@BOOTVER@"
setenv bc_dtb "${sk_dtb}"
	setenv bc_dtb k3-am625-sk-usb.dtb
	if ext4load mmc 1:${rootpart} ${fdt_addr_r} /boot/k3-am625-sk-usb.dtb && fdt addr ${fdt_addr_r}; then
		echo "BOOTCHOOSER: device tree k3-am625-sk-usb.dtb (fallback)"
setenv bootargs "${bootargs} sk.dtb_by=${bc_dtb_by}"
EOF

grep -q mdio "$PB2" && ! grep -Eq 'mdio|mw\.l|# cap:' "$T/pb2.nocap" && ! grep -Eq 'mdio|cap_|mw\.l|# cap:' "$T/sk.cmd"
check S0 "no command of the Ethernet Cap block left" $?
# saved first: a $(...) in the same line can change $?
cmp -s "$T/pb2.only" "$T/pb2.want"
same=$?
check S1 "PocketBeagle 2 lines the SK changes: $(wc -l < "$T/pb2.only") (want 10: four LEDs, device tree x4, pb2. tags x2)" "$same"
cmp -s "$T/sk.only" "$T/sk.want"
same=$?
check S2 "SK lines in their place: $(wc -l < "$T/sk.only") (want 6: device tree x4, sk. tags x2)" "$same"

ok=0
for want in '@APPEND@' '@BOOTVER@' \
	'if mmc dev 1 && mmc read ${bc_e1} 400 f8 && mmc read ${bc_e2} 600 f8; then' \
	'setenv bootargs "${cargs} root=/dev/mmcblk1p${rootpart} ro rauc.slot=${bootslot}"' \
	'ext4load mmc 1:${rootpart} ${kernel_addr_r} /boot/Image.gz' \
	'if ext4load mmc 1:${rootpart} ${fdt_addr_r} "/boot/${bc_dtb}" && fdt addr ${fdt_addr_r}; then' \
	'if wdt dev watchdog@e000000; then' 'wdt start 60000' \
	'booti ${kernel_addr_r} - ${fdt_addr_r}'; do
	grep -qF -- "$want" "$T/sk.cmds" || { echo "  missing: $want"; ok=1; }
done
check S3 "the SK keeps the placeholders, the environment copies, root and slot, both loads, the watchdog and booti" "$ok"

head -n 1 "$T/sk.cmd" | grep -q '^# RAUC A/B bootchooser for the TI SK-AM62B-P1'
check S4 "the header names the SK-AM62B-P1" $?

exit "$fail"
