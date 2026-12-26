#!/bin/bash
# Usage: test-cap-choice.sh [BSP root]
# Inputs: res/ab/pb2-boot.cmd.in and res/ab/sk-boot.sed of the tree.
#   SANDBOX=<build folder> also runs the choice in U-Boot's own shell there
#   (res/uboot/test-autoboot-sandbox.sh leaves one, <work dir>/pb2).
# Output: PASS/FAIL lines; exit 0 = pass, 1 = fail.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT

# Which device tree does the boot script take? Its own text runs here, from the
# choice of the tree to its load, with U-Boot's commands as shell functions and
# a model of the MDIO bus behind GPIO0's registers and the two pads:
#
#   - the PHY samples MDIO at MDC's rising edge, wants 32 ones before a frame,
#     answers a read only at its own address, one pulse after the command;
#   - a line nobody drives reads high through the pad's pull-up.
#
# Graded in each case: the tree, how it was chosen, that each file comes from the
# starting slot and goes to its own address, and that the script wrote nothing to the PHY, never drove MDIO against it, touched no other register,
# and put back the pads and GPIO0's directions. No board: how long the reads
# take there, and that the pins are the right ones, only a board shows.
# (bash: the model's hexadecimal and its lists of digits)
set -u

BSP=${1:-$(cd "$(dirname "$0")/../.." && pwd)}
CMD=$BSP/res/ab/pb2-boot.cmd.in
T=$(mktemp -d) && [ -d "$T" ] || { echo "no temporary directory" >&2; exit 1; }
trap 'rm -rf "$T"' EXIT INT TERM
REVB=k3-am62-pocketbeagle2-ethcap.dtb
REVD=k3-am62-pocketbeagle2-ethcap-revd.dtb
fail=0

# the choice, with U-Boot's command names as a shell can define them
choice() { # <script>
	sed -n '/^setenv bc_dtb_default /,/^setenv bootargs /p' "$1" |
		sed 's/setexpr\.l/setexpr_l/g; s/mw\.l/mw_l/g; s/^setenv bootargs .*//'
}
choice "$CMD" > "$T/pb2.sh"
sed -f "$BSP/res/ab/sk-boot.sed" "$CMD" > "$T/sk.cmd"
choice "$T/sk.cmd" > "$T/sk.sh"
grep -q mdio_get_id "$T/pb2.sh" || { echo "FAIL no choice of the tree in $CMD"; exit 1; }

# ---- U-Boot's commands ----

setenv() { local name=$1; shift; printf -v "$name" '%s' "$*"; }
run() { eval "${!1}"; }
setexpr() { # <name> <hex> <op> <hex>
	printf -v "$1" '%x' "$((0x$2 $3 0x$4))"
}
# from the starting slot's partition; the kernel and the tree each to its own address
ext4load() { # mmc 1:<part> <address> <file>
	local to=$fdt_addr_r
	[ "$4" != /boot/Image.gz ] || to=$kernel_addr_r
	[ "$2 $3" = "1:$rootpart $to" ] || wrong "$4 loaded from $2 to $3"
	case " $files " in *" ${4#/boot/} "*) loaded=${4#/boot/} ;; *) return 1 ;; esac
}

# ---- the registers, the pads and the PHY ----

MDC=$((0x400000)) MDIO=$((0x200000))
wrong() { faults="$faults [$*]"; }
bus_driven() { [ $((mdio_pad & 7)) = 7 ] && [ $((dir & MDIO)) = 0 ]; }

# a command is complete: a read of a present PHY gets its answer
command_done() {
	case "$frame" in
	0110*) ;;
	*) wrong "not a read: $frame"; state=skip; edges=0; return ;;
	esac
	local addr=$((2#${frame:4:5})) reg=$((2#${frame:9:5})) id
	reads=$((reads + 1))
	id=${chips[$addr]:-}
	edges=0
	if [ -z "$id" ] || { [ "$reg" != 2 ] && [ "$reg" != 3 ]; }; then state=skip; return; fi
	state=answer
	if [ "$reg" = 2 ]; then word=$((0x${id:0:4})); else word=$((0x${id:4:4})); fi
	case " $bad_reads " in *" $reads "*) word=$((word ^ 0x0100)) ;; esac
}

rising_edge() {
	local bit=1
	! bus_driven || bit=$(((out & MDIO) != 0))
	case "$state" in
	idle)
		if [ $bit = 1 ]; then ones=$((ones + 1)); return; fi
		if [ "$ones" -ge 32 ]; then state=command; frame=0; fi
		ones=0 ;;
	command)
		frame=$frame$bit
		[ ${#frame} -lt 14 ] || command_done ;;
	answer | skip)
		# edge 1: the turnaround's 0; edges 2 to 17: the word
		edges=$((edges + 1))
		[ "$state" = skip ] || ! bus_driven || wrong "MDIO driven against the PHY"
		if [ "$edges" = 1 ]; then phy_bit=0; else phy_bit=$(((word >> (17 - edges)) & 1)); fi
		if [ "$edges" = 18 ]; then state=idle; ones=$bit; fi ;;
	esac
}

mw_l() { # <address> <value>
	local v=$((0x$2)) was=$out
	commands=$((commands + 1))
	case "$1" in
	600060) dir=$v; [ $(((dir ^ dir_before) & ~(MDC | MDIO))) = 0 ] || wrong "another pin's direction" ;;
	600068) out=$((out | v)) ;;
	60006c) out=$((out & ~v)) ;;
	f4160) mdc_pad=$v ;;
	f415c) mdio_pad=$v ;;
	*) wrong "write to $1" ;;
	esac
	[ $((v & ~(MDC | MDIO))) = 0 ] || case "$1" in 600068 | 60006c) wrong "another pin's level" ;; esac
	if [ $((mdc_pad & 7)) = 7 ] && [ $((dir & MDC)) = 0 ] && [ $((was & MDC)) = 0 ] && [ $((out & MDC)) != 0 ]; then
		rising_edge
	fi
}

setexpr_l() { # <name> *<address>
	local v bit
	commands=$((commands + 1))
	case "$2" in
	'*600060') v=$dir ;;
	'*600070')
		if [ -n "$line" ]; then bit=$line
		elif [ "$state" = answer ] && [ "$edges" -ge 1 ]; then bit=$phy_bit
		else bit=$(((mdio_pad >> 16 & 3) == 2)); fi
		[ $((mdio_pad & 0x40000)) != 0 ] || wrong "MDIO read with its input off"
		# other pins' levels are in the same register
		v=$((0x0c000011 | bit * MDIO)) ;;
	'*f4160') v=$mdc_pad ;;
	'*f415c') v=$mdio_pad ;;
	*) wrong "read of $2"; v=0 ;;
	esac
	printf -v "$1" '%x' "$v"
}

# <id> <what> <script> <tree> <chosen by>, the board in: at0 at1 (the PHYs' IDs),
# bad_reads (which reads come back wrong), line (MDIO stuck at), slot (A or B),
# files (in the slot), pb2_dtb and sk_dtb (the user's setting)
grade() {
	(
		chips=([0]="$at0" [1]="$at1")
		dir_before=$((0xffffffff)) mdc_before=$((0x08214007)) mdio_before=$((0x08214007))
		dir=$dir_before mdc_pad=$mdc_before mdio_pad=$mdio_before out=0
		state=idle ones=0 frame='' edges=0 word=0 phy_bit=0 reads=0 commands=0 faults='' loaded=''
		bootslot=$slot rootpart=2; [ "$slot" = A ] || rootpart=3
		fdt_addr_r=88000000 kernel_addr_r=82000000 mdio_id=''
		files="Image.gz $files"
		. "$T/$3" > "$T/said"
		[ "$dir $mdc_pad $mdio_pad" = "$dir_before $mdc_before $mdio_before" ] || wrong "pads or directions not put back"
		how="$loaded, $bc_dtb_by; $reads reads, $commands register accesses"
		if [ "$loaded $bc_dtb_by$faults" = "$4 $5" ]; then echo "PASS $1 $2: $how"; exit 0; fi
		echo "FAIL $1 $2: $how, wanted $4, $5;$faults"
		sed 's/^/  /' "$T/said"
		exit 1
	) || fail=1
}
board() { slot=A at0='' at1='' bad_reads='' line='' pb2_dtb='' sk_dtb='' files="$REVB $REVD k3-am625-sk-usb.dtb other.dtb"; }

DP83867=2000a231 RTL8211F=001cc916
board; at0=$DP83867; grade C1 "rev B" pb2.sh $REVB default
board; at1=$RTL8211F; grade C2 "rev D" pb2.sh $REVD cap
board; at0=$RTL8211F at1=$RTL8211F; grade C3 "rev D, its PHY at address 0 too" pb2.sh $REVD cap
board; at0=$RTL8211F; grade C4 "an RTL8211F at address 0 only: not where rev D's tree has it" pb2.sh $REVB default
board; grade C5 "no cap" pb2.sh $REVB default
board; line=0; grade C6 "MDIO held low" pb2.sh $REVB default
board; at1=001cc878; grade C7 "an unknown PHY, RTL8211F-VD" pb2.sh $REVB default
board; at1=$DP83867; grade C8 "a DP83867 at address 1" pb2.sh $REVB default
for n in 1 2 3 4; do
	board; at1=$RTL8211F bad_reads=$n; grade C9 "rev D, register read $n wrong" pb2.sh $REVD cap
done
board; at1=$RTL8211F bad_reads="1 3"; grade C10 "rev D, two of three IDs wrong" pb2.sh $REVB default
board; at0=$DP83867 pb2_dtb=$REVD; grade U1 "rev B, the user's setting names rev D's tree" pb2.sh $REVD setting
board; at1=$RTL8211F pb2_dtb=$REVB; grade U2 "rev D, the user's setting names rev B's tree" pb2.sh $REVB setting
board; at1=$RTL8211F pb2_dtb=gone.dtb; grade F1 "the user's setting names no file of the slot" pb2.sh $REVB fallback
board; at1=$RTL8211F files=$REVB; grade F2 "rev D, a slot from before its tree" pb2.sh $REVB fallback
board; slot=B at0=$DP83867 pb2_dtb=gone.dtb; grade F3 "slot B, the user's setting names no file of it" pb2.sh $REVB fallback
board; grade S1 "SK-AM62B-P1" sk.sh k3-am625-sk-usb.dtb default
board; sk_dtb=other.dtb; grade S2 "SK, the user's setting" sk.sh other.dtb setting
board; sk_dtb=gone.dtb; grade S3 "SK, the user's setting names no file of the slot" sk.sh k3-am625-sk-usb.dtb fallback

if grep -Eq 'mw_l|setexpr_l|mdio' "$T/sk.sh"; then echo "FAIL S4 the SK's script touches the cap's pins"; fail=1
else echo "PASS S4 the SK's script touches no pin"; fi
# saveenv after the choice would store it as if a user had set it
last_save=$(grep -n '^[[:space:]]*saveenv' "$CMD" | tail -n 1 | cut -d: -f1)
if [ "$last_save" -lt "$(grep -n '^setenv bc_dtb_default ' "$CMD" | cut -d: -f1)" ] && ! grep -q 'setenv pb2_dtb' "$CMD"; then
	echo "PASS E1 the choice comes after the last saveenv and sets no pb2_dtb"
else
	echo "FAIL E1 the environment would keep the choice"; fail=1
fi

# hush takes the \ off an escaped & even between single quotes, and run then
# stops with a syntax error, which a shell here would not show
if grep -Eq "^[[:space:]]*setenv [a-z_]+ '.*&" "$CMD"; then echo "FAIL H0 a string for run has an &"; fail=1
else echo "PASS H0 no string for run has an &"; fi

# ---- the same text in U-Boot's shell ----

# <id> <what> <tree> <chosen by> <16-bit word the PHY answers>...: each bit the
# script reads comes from the next word of a file, as there is no PHY
hush() {
	local id=$1 what=$2 want="$3 $4" word i bit said
	shift 4
	for word; do
		for i in 15 14 13 12 11 10 9 8 7 6 5 4 3 2 1 0; do
			bit=$(((0x$word >> i) & 1))
			printf '%b' "\\x00\\x00\\x$((bit * 2))0\\x00"
		done
	done > "$T/bits"
	said=$("$SANDBOX/u-boot" -D -c "setenv pb2_dtb; load hostfs - 5000000 $T/bits; setenv next 5000000; \
		mw.l 600060 ffffffff; mw.l f4160 08214007; mw.l f415c 08214007; \
		load hostfs - 4000000 $T/hush.scr; source 4000000; echo TREE \${bc_dtb} \${bc_dtb_by}; \
		md.l 600060 1; md.l f4160 1; md.l f415c 1; poweroff" 2>&1 | sed 's/\x1b\[[0-9;?]*[A-Za-z]//g; s/\r//g')
	if echo "$said" | grep -qx "TREE $want" && ! echo "$said" | grep -q 'syntax error' &&
		echo "$said" | grep -q '^00600060: ffffffff' && [ "$(echo "$said" | grep -c '^000f41[56][0c]: 08214007')" = 2 ]; then
		echo "PASS $id U-Boot's shell: $what: $want, pads put back"
	else
		echo "FAIL $id U-Boot's shell: $what, wanted $want:"; echo "$said" | sed -n '/Executing/,$p' | sed 's/^/  /'
		fail=1
	fi
}
if [ -n "${SANDBOX:-}" ]; then
	sed -n '/^setenv bc_dtb_default /,/^# cap: end/p' "$CMD" |
		sed 's/setexpr\.l mdio_in \*600070;/setexpr.l mdio_in *${next}; setexpr next ${next} + 4;/' > "$T/hush.cmd"
	bash "$BSP/res/ab/pb2-mkscr.sh" "$SANDBOX/tools/mkimage" "$T/hush.cmd" "$T/hush.scr" > "$T/mkscr.log" 2>&1 ||
		{ cat "$T/mkscr.log"; echo "FAIL H1 no boot script image"; exit 1; }
	hush H1 "rev D" $REVD cap 001c c916 001c c916
	hush H2 "rev D, its first ID wrong" $REVD cap 001c c917 001c c916 001c c916
	hush H3 "rev B" $REVB default ffff ffff 2000 a231
	hush H4 "an unknown PHY" $REVB default 001c c878 001c c878 001c c878 ffff ffff
fi

exit "$fail"
