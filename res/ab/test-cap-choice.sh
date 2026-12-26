#!/bin/bash
# Usage: test-cap-choice.sh [BSP root]
# Inputs: res/ab/pb2-boot.cmd.in and res/ab/sk-boot.sed of the tree.
#   SANDBOX=<build folder> also runs the whole script in U-Boot's own shell
#   there (res/uboot/test-autoboot-sandbox.sh leaves one, <work dir>/pb2).
#   That part needs sfdisk and mkfs.ext4, no root.
# Output: PASS/FAIL lines; exit 0 = pass, 1 = fail.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT

# Which device tree does the boot script take, and what does it hand to Linux?
# Its own text runs here, from the last saveenv to booti, with U-Boot's
# commands as shell functions and a model of the MDIO bus behind GPIO0's
# registers and the two pads:
#
#   - the PHY samples MDIO at MDC's rising edge, wants 32 ones before a frame,
#     answers a read only at its own address, one pulse after the command;
#   - a line nobody drives reads high through the pad's pull-up;
#   - an environment with no room refuses a new name, not a new value.
#
# Every case runs for slot A and for slot B, whose files differ. Graded: the
# kernel and the tree in memory at booti, the whole command line, the PHY
# addresses and registers asked, the pads' words during the reads; and that the
# script wrote nothing to the PHY, never drove MDIO against it, touched no
# other register, put the pads and directions back and left no name behind.
# No board: how long the reads take there, and that the pins are the right
# ones, only a board shows.
# (bash: the model's hexadecimal and its lists of digits)
set -u

BSP=${1:-$(cd "$(dirname "$0")/../.." && pwd)}
CMD=$BSP/res/ab/pb2-boot.cmd.in
T=$(mktemp -d) && [ -d "$T" ] || { echo "no temporary directory" >&2; exit 1; }
trap 'rm -rf "$T"' EXIT INT TERM
REVB=k3-am62-pocketbeagle2-ethcap.dtb
REVD=k3-am62-pocketbeagle2-ethcap-revd.dtb
SKUSB=k3-am625-sk-usb.dtb
fail=0

# from the last saveenv on, with U-Boot's command names as a shell can define them
ending() { # <script>
	sed -n '/^setenv bootargs "\${cargs}/,$p' "$1" | sed 's/setexpr\.l/setexpr_l/g; s/mw\.l/mw_l/g'
}
sed -f "$BSP/res/ab/sk-boot.sed" "$CMD" > "$T/sk.cmd"
ending "$CMD" > "$T/pb2.sh"
ending "$T/sk.cmd" > "$T/sk.sh"
grep -q mdio_get_id "$T/pb2.sh" || { echo "FAIL no choice of the tree in $CMD"; exit 1; }

# ---- U-Boot's commands ----

declare -A stored memory
setenv() { # <name> [value...]: without a value the name goes
	local name=$1
	shift
	if [ $# = 0 ]; then
		[ -z "${stored[$name]:-}" ] || room=$((room + 1))
		unset "stored[$name]" "$name"
		return
	fi
	if [ -z "${stored[$name]:-}" ]; then
		[ "$room" -gt 0 ] || { echo "no room for $name"; return 1; }
		room=$((room - 1)) stored[$name]=1
	fi
	printf -v "$name" '%s' "$*"
}
run() { [ -n "${!1}" ] && eval "${!1}"; }
setexpr() { # <name> <hex> <op> <hex>
	[ $# = 4 ] && setenv "$1" "$(printf '%x' "$((0x$2 $3 0x$4))")"
}
# what a slot has: its kernel, the trees in $trees, and those with a damaged
# header, bad.dtb and $damaged
content() { # <partition> <file>
	local of
	case "$1" in 1:2) of=A ;; 1:3) of=B ;; *) return 1 ;; esac
	case "$2" in
	/boot/Image.gz) echo "kernel $of" ;;
	/boot/bad.dtb | "/boot/$damaged") echo damaged ;;
	/boot/*) case " $trees " in *" ${2#/boot/} "*) echo "tree $of ${2#/boot/}" ;; *) return 1 ;; esac ;;
	*) return 1 ;;
	esac
}
ext4load() { # mmc 1:<part> <address> <file> [bytes]
	local got
	got=$(content "$2" "$4") || return 1
	[ $# = 4 ] || got="$got, cut to $5 bytes"
	memory[$3]=$got
}
fdt() { case "${memory[$2]:-}" in tree*) ;; *) return 1 ;; esac; } # addr <address>
wdt() { :; }
booti() { handed="${memory[$1]:-}, ${memory[$3]:-}, $bootargs"; }
reset() { finish; exit; }

# ---- the registers, the pads and the PHY ----

MDC=$((0x400000)) MDIO=$((0x200000))
wrong() { case "$faults" in *"[$*]"*) ;; *) faults="$faults [$*]" ;; esac; }
bus_driven() { [ $((mdio_pad & 7)) = 7 ] && [ $((dir & MDIO)) = 0 ]; }

# a command is complete: a read of a present PHY gets its answer
command_done() {
	case "$frame" in
	0110*) ;;
	*) wrong "not a read: $frame"; state=skip; edges=0; return ;;
	esac
	local addr=$((2#${frame:4:5})) reg=$((2#${frame:9:5})) id
	reads=$((reads + 1)) asked="$asked $addr.$reg"
	id=${chips[$addr]:-}
	edges=0
	if [ -z "$id" ] || { [ "$reg" != 2 ] && [ "$reg" != 3 ]; }; then state=skip; return; fi
	state=answer
	if [ "$reg" = 2 ]; then word=$((0x${id:0:4})); else word=$((0x${id:4:4})); fi
	case " $bad_reads " in *" $reads "*) word=$((word ^ 0x0100)) ;; esac
}

rising_edge() {
	local bit=1
	[ "$mdc_pad" = $((0x90007)) ] || wrong "MDC's pad not at slow drive"
	[ "$mdio_pad" = $((0x64007)) ] || wrong "MDIO's pad without input or pull-up"
	! bus_driven || bit=$(((out & MDIO) != 0))
	case "$state" in
	idle)
		if [ $bit = 1 ]; then ones=$((ones + 1)); return; fi
		if [ "$ones" -ge 32 ]; then state=command; frame=0; else wrong "a frame after $ones ones"; fi
		ones=0 ;;
	command)
		frame=$frame$bit
		[ ${#frame} -lt 14 ] || command_done ;;
	answer | skip)
		# edge 1: the turnaround's 0; edges 2 to 17: the word
		edges=$((edges + 1))
		! bus_driven || wrong "MDIO driven against the PHY"
		if [ "$edges" = 1 ]; then phy_bit=0; else phy_bit=$(((word >> (17 - edges)) & 1)); fi
		if [ "$edges" = 18 ]; then state=idle; ones=$bit; fi ;;
	esac
}

mw_l() { # <address> <value>
	[ $# = 2 ] || { wrong "write to $1 without a value"; return 1; }
	local v=$((0x$2)) was=$out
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
	case "$2" in
	'*600060') v=$dir ;;
	'*600070')
		if [ -n "$line" ]; then bit=$line
		elif [ "$state" = answer ] && [ "$edges" -ge 1 ]; then bit=$phy_bit
		else bit=$(((mdio_pad >> 16 & 3) == 2)); fi
		# other pins' levels are in the same register
		v=$((0x0c000011 | bit * MDIO)) ;;
	'*f4160') v=$mdc_pad ;;
	'*f415c') v=$mdio_pad ;;
	*) wrong "read of $2"; v=0 ;;
	esac
	setenv "$1" "$(printf '%x' "$v")"
}

bus_at_start() {
	chips=([0]="$at0" [1]="$at1")
	dir_before=$((0xffffffff)) mdc_before=$((0x08214007)) mdio_before=$((0x08214007))
	dir=$dir_before mdc_pad=$mdc_before mdio_pad=$mdio_before out=0
	state=idle ones=0 frame='' edges=0 word=0 phy_bit=0 reads=0 asked='' faults=''
}
bus_at_end() {
	[ "$dir $mdc_pad $mdio_pad" = "$dir_before $mdc_before $mdio_before" ] || wrong "pads or directions not put back"
	[ "$asked" = "${want_asked:+ $want_asked}" ] || wrong "asked$asked, wanted ${want_asked:-nothing}"
}

# ---- the cases ----

# The board of a case: at0 at1 (the PHYs' IDs), bad_reads (which reads come back
# wrong), line (MDIO stuck at), trees (in both slots), pb2_dtb and sk_dtb (the
# user's setting), free (names the environment still takes)
board() { at0='' at1='' bad_reads='' line='' pb2_dtb='' sk_dtb='' damaged='' free=100 trees="$REVB $REVD $SKUSB other.dtb"; }

# What it must give: the tree ("none": reset before booti), how it was chosen,
# the cap's ID for Linux, and the reads, "address.register" each
want() { want_tree=$1 want_by=$2 want_id=$3; shift 3; want_asked=$*; }
AT0='0.2 0.3' AT1='1.2 1.3'

wanted() { # <board's tag> <slot> <partition>: what booti gets
	local id=" pb2.cap_id=$want_id"
	[ "$1" = pb2 ] || id=
	[ "$want_tree" != none ] || return 0
	echo "kernel $2, tree $2 $want_tree, console=x root=/dev/mmcblk1p$3 ro rauc.slot=$2 $1.dtb_by=$want_by$id"
}

finish() {
	local left=
	bus_at_end
	for name in "${!stored[@]}"; do case "$name" in mdio_* | cap_*) left="$left $name" ;; esac; done
	[ -z "$left" ] || wrong "left behind:$left"
	[ "$handed" = "$expected" ] || wrong "handed over '$handed', wanted '$expected'"
	echo "$faults" > "$T/faults"
}

grade() { # <id> <what> <pb2|sk>
	local slot part found=
	for slot in A B; do
		[ $slot = A ] && part=2 || part=3
		(
			set +u
			bus_at_start
			stored=([cargs]=1 [bootslot]=1 [rootpart]=1) room=$free handed=
			cargs="console=x" bootslot=$slot rootpart=$part kernel_addr_r=82000000 fdt_addr_r=88000000
			# what an earlier start left there must never be taken
			memory=([$fdt_addr_r]="tree of an earlier start")
			expected=$(wanted "$3" $slot $part)
			. "$T/$3.sh"
			finish
		) > "$T/said"
		found=$(cat "$T/faults"); rm "$T/faults"
		[ -z "$found" ] || break
	done
	if [ -z "$found" ]; then
		[ -n "${quiet:-}" ] || echo "PASS $1 $2: $want_tree, $want_by, $want_id"
		return
	fi
	echo "FAIL $1 $2, slot $slot:$found"
	sed 's/^/  /' "$T/said"
	fail=1
}

DP83867=2000a231 RTL8211F=001cc916
board; at0=$DP83867; want $REVB default 2000:a231 $AT1 $AT0; grade C1 "rev B" pb2
board; at1=$RTL8211F; want $REVD cap 1c:c916 $AT1 $AT1; grade C2 "rev D" pb2
board; at0=$RTL8211F at1=$RTL8211F; grade C3 "rev D, its PHY at address 0 too" pb2
board; at0=$RTL8211F; want $REVB default 1c:c916 $AT1 $AT0; grade C4 "an RTL8211F at address 0 only: not where rev D's tree has it" pb2
board; want $REVB default none $AT1 $AT0; grade C5 "no cap" pb2
board; line=0; want $REVB default 0:0 $AT1 $AT1 $AT1 $AT0; grade C6 "MDIO held low" pb2
board; at1=001cc878; want $REVB default 1c:c878 $AT1 $AT1 $AT1 $AT0; grade C7 "an unknown PHY, RTL8211F-VD" pb2
board; at1=$DP83867; want $REVB default 2000:a231 $AT1 $AT1 $AT1 $AT0; grade C8 "a DP83867 at address 1" pb2
want $REVD cap 1c:c916 $AT1 $AT1 $AT1
for n in 1 2 3 4; do
	board; at1=$RTL8211F bad_reads=$n; grade C9 "rev D, register read $n wrong" pb2
done
board; at1=$RTL8211F bad_reads="1 3"; want $REVB default 1c:c916 $AT1 $AT1 $AT1 $AT0; grade C10 "rev D, two of three IDs wrong" pb2

board; at0=$DP83867 pb2_dtb=$REVD; want $REVD setting unread; grade U1 "rev B, the user's setting names rev D's tree" pb2
board; at1=$RTL8211F pb2_dtb=$REVB; want $REVB setting unread; grade U2 "rev D, the user's setting names rev B's tree" pb2

want $REVB fallback unread
board; pb2_dtb=gone.dtb; grade F1 "the setting names no file of the slot" pb2
board; pb2_dtb=Image.gz; grade F2 "the setting names a file that is no tree" pb2
board; pb2_dtb=bad.dtb; grade F3 "the setting names a tree with a damaged header" pb2
board; pb2_dtb="$REVD 60"; grade F4 "the setting has a space: not a length for ext4load" pb2
board; at1=$RTL8211F trees=$REVB; want $REVB fallback 1c:c916 $AT1 $AT1; grade F5 "rev D, a slot from before its tree" pb2
board; at0=$DP83867 trees=; want none - - $AT1 $AT0; grade F6 "no tree in the slot: a reset, never booti" pb2
board; pb2_dtb=$REVD trees=; want none - -; grade F7 "a setting, and no tree in the slot" pb2
board; pb2_dtb=gone.dtb damaged=$REVB; grade F8 "a setting without a file, the default's header damaged" pb2

board; want $SKUSB default -; grade S1 "SK-AM62B-P1" sk
board; sk_dtb=other.dtb; want other.dtb setting -; grade S2 "SK, the user's setting" sk
want $SKUSB fallback -
board; sk_dtb=gone.dtb; grade S3 "SK, the setting names no file of the slot" sk
board; sk_dtb=Image.gz; grade S4 "SK, the setting names a file that is no tree" sk
board; trees=; want none - -; grade S5 "SK, no tree in the slot" sk
if grep -Eq 'mw_l|setexpr_l|mdio|cap_' "$T/sk.sh"; then echo "FAIL S6 the SK's script touches the cap's pins"; fail=1
else echo "PASS S6 the SK's script touches no pin"; fi

# A full environment: 521 names. With 418 and 432 more than a new card's, 22 and
# 8 are free here. The cap may stay unread then; root, slot and tree may not go.
board; at1=$RTL8211F free=22; want $REVD cap 1c:c916 $AT1 $AT1; grade N1 "rev D, 418 names of a user's" pb2
board; at1=$RTL8211F free=8; want $REVB default unread; grade N2 "rev D, 432 names: the cap not read" pb2
board; free=8 pb2_dtb=$REVD; want $REVD setting unread; grade N3 "432 names and a setting" pb2
quiet=1
for free_names in $(seq 3 45); do
	board; at1=$RTL8211F free=$free_names
	if [ "$free_names" -lt 22 ]; then want $REVB default unread; else want $REVD cap 1c:c916 $AT1 $AT1; fi
	grade N4 "rev D, room for $free_names names" pb2
	board; free=$free_names pb2_dtb=$REVD; want $REVD setting unread; grade N4 "a setting, room for $free_names names" pb2
done
quiet=
[ "$fail" = 1 ] || echo "PASS N4 room for 3 to 45 names: root, slot and tree always handed over; the cap read in full, or no pin touched"

# saveenv after the choice would store it as if a user had set it
last_save=$(grep -n '^[[:space:]]*saveenv' "$CMD" | tail -n 1 | cut -d: -f1)
if [ "$last_save" -lt "$(grep -n '^setenv bootargs "\${cargs}' "$CMD" | cut -d: -f1)" ] && ! grep -q 'setenv pb2_dtb' "$CMD"; then
	echo "PASS E1 the choice comes after the last saveenv and sets no pb2_dtb"
else
	echo "FAIL E1 the environment would keep the choice"; fail=1
fi
# hush looks into the environment before its loop variables
shadowed=
for name in $(grep -oE 'for [a-z_]+ in' "$T/pb2.sh" | cut -d' ' -f2 | sort -u); do
	grep -Eq "^[[:space:]]*setenv $name\$" "$T/pb2.sh" || shadowed="$shadowed $name"
done
if [ -z "$shadowed" ]; then echo "PASS E2 no stored variable can stand in for a loop's"
else echo "FAIL E2 a stored variable would stand in for:$shadowed"; fail=1; fi
# hush takes the \ off an escaped & even between single quotes, and run then
# stops with a syntax error, which a shell here would not show
if grep -Eq "^[[:space:]]*setenv [a-z_]+ '.*&" "$CMD"; then echo "FAIL E3 a string for run has an &"; fail=1
else echo "PASS E3 no string for run has an &"; fi

# ---- the whole script in U-Boot's shell ----

# A disk with both slots, whose files differ. "none" is a slot without a tree.
disk() { # <file> <trees>
	local slot at tree
	truncate -s 40M "$1"
	printf 'label: dos\nstart=2048,size=2048,type=c\nstart=4096,size=32768,type=83\nstart=36864,size=32768,type=83\n' |
		sfdisk -q "$1" || return 1
	for slot in A B; do
		[ $slot = A ] && at=2 || at=18
		rm -rf "$T/slot"; mkdir -p "$T/slot/boot"
		printf 'kernel %s' $slot > "$T/slot/boot/Image.gz"
		for tree in $2; do
			echo "/dts-v1/; / { model = \"tree $slot $tree\"; };" |
				"$SANDBOX/scripts/dtc/dtc" -q -O dtb -o "$T/slot/boot/$tree" - || return 1
		done
		{ printf 'bad!'; head -c 200 /dev/zero; } > "$T/slot/boot/bad.dtb"
		mkfs.ext4 -q -F -O ^metadata_csum,^64bit,^orphan_file -E offset=$((at * 1048576)) -d "$T/slot" "$1" 16M || return 1
	done
}

# The script as a board runs it, but: the slots are on that disk; a pin write is
# a line of text, replayed on the model above; a pin read takes the next word of
# a file; saveenv and the LEDs are left out; booti shows what it was given.
for_hush() { # <script>
	sed -e 's/@APPEND@/console=x/; s/ pb2\.boot=@BOOTVER@//; s/ sk\.boot=@BOOTVER@//; s/ panic=5//' \
		-e 's/mmc 1:/host 0:/; s/mw\.l /echo W /g; /^led /d; s/^\([[:space:]]*\)saveenv$/\1echo SAVED/' \
		-e 's/setexpr\.l mdio_in \*600070;/setexpr.l mdio_in *${scriptaddr}; setexpr scriptaddr ${scriptaddr} + 4;/' \
		-e 's/^\([[:space:]]*\)reset$/\1exit/' \
		-e 's/^booti .*/echo HANDED ${bootargs}; md.b ${kernel_addr_r} 8; fdt print \/ model/' "$1"
}

# <id> <what> <pb2|sk> <disk> <extra U-Boot commands> <16-bit word the PHY answers>...
hush() {
	local id=$1 what=$2 which=$3 disk=$4 extra=$5 word i bit slot part order said got found
	shift 5
	for word; do
		for i in 15 14 13 12 11 10 9 8 7 6 5 4 3 2 1 0; do
			bit=$(((0x$word >> i) & 1))
			printf '%b' "\\x00\\x00\\x$((bit * 2))0\\x00"
		done
	done > "$T/bits"
	seq -f 'user%g=1' "$users" > "$T/users"
	for slot in A B; do
		if [ $slot = A ]; then part=2 order="A B"; else part=3 order="B A"; fi
		said=$("$SANDBOX/u-boot" -D -c "host bind 0 $disk; setenv kernel_addr_r 1000000; setenv fdt_addr_r 3000000; \
			setenv pb2_dtb; setenv sk_dtb; setenv scriptaddr 5000000; setenv BOOT_ORDER $order; \
			mw.l 600060 ffffffff; mw.l f4160 08214007; mw.l f415c 08214007; \
			load hostfs - 6000000 $T/users; test $users = 0 || env import -t 6000000 \${filesize}; \
			load hostfs - 5000000 $T/bits; load hostfs - 4000000 $T/$which.scr; \
			$extra; echo START; source 4000000; poweroff" 2>&1 |
			sed 's/\x1b\[[0-9;?]*[A-Za-z]//g; s/\r//g' | sed -n '/^START$/,$p')
		got=$(echo "$said" | awk '
			/^HANDED / { args = substr($0, 8) }
			args && /^0*1000000: / { kernel = "kernel " substr($0, length($0)) }
			args && /^model = / { gsub(/^model = "|"$/, ""); print kernel ", " $0 ", " args }')
		found=$(
			bus_at_start
			while read -r _ at value; do mw_l "$at" $value; done < <(echo "$said" | grep '^W ')
			bus_at_end
			! echo "$said" | grep -q 'syntax error' || wrong "syntax error"
			[ "$got" = "$(wanted "$which" $slot $part)" ] || wrong "handed over '$got', wanted '$(wanted "$which" $slot $part)'"
			echo "$faults")
		[ -z "$found" ] || break
	done
	if [ -z "$found" ]; then echo "PASS $id U-Boot's shell: $what: $want_tree, $want_by, $want_id"; return; fi
	echo "FAIL $id U-Boot's shell: $what, slot $slot:$found"
	echo "$said" | grep -v '^W ' | sed 's/^/  /' | head -n 60
	fail=1
}
if [ -n "${SANDBOX:-}" ]; then
	for_hush "$CMD" > "$T/pb2.hush"; for_hush "$T/sk.cmd" > "$T/sk.hush"
	for which in pb2 sk; do
		bash "$BSP/res/ab/pb2-mkscr.sh" "$SANDBOX/tools/mkimage" "$T/$which.hush" "$T/$which.scr" > "$T/mkscr.log" 2>&1 ||
			{ cat "$T/mkscr.log"; echo "FAIL H0 no boot script image"; exit 1; }
	done
	disk "$T/full" "$REVB $REVD $SKUSB" && disk "$T/none" "" || { echo "FAIL H0 no disk with two slots"; exit 1; }
	D="001c c916" B="2000 a231" NO="ffff ffff" users=0
	board; at1=$RTL8211F; want $REVD cap 1c:c916 $AT1 $AT1
	hush H1 "rev D" pb2 "$T/full" true $D $D
	hush H2 "rev D, stored variables named as the loops'" pb2 "$T/full" \
		"setenv b 0; setenv try 0; setenv cap_bit 0; setenv cap_try 0; setenv cap_name 0" $D $D
	want $REVD cap 1c:c916 $AT1 $AT1 $AT1
	hush H3 "rev D, its first ID wrong" pb2 "$T/full" true 001c c917 $D $D
	board; at0=$DP83867; want $REVB default 2000:a231 $AT1 $AT0; hush H4 "rev B" pb2 "$T/full" true $NO $B
	board; want $REVB default none $AT1 $AT0; hush H5 "no cap" pb2 "$T/full" true $NO $NO
	board; at1=001cc878; want $REVB default 1c:c878 $AT1 $AT1 $AT1 $AT0
	hush H6 "an unknown PHY" pb2 "$T/full" true 001c c878 001c c878 001c c878 $NO
	board; want $REVD setting unread; hush H7 "a setting" pb2 "$T/full" "setenv pb2_dtb $REVD"
	want $REVB fallback unread
	hush H8 "a setting without a file" pb2 "$T/full" "setenv pb2_dtb gone.dtb"
	hush H9 "Image.gz as the setting" pb2 "$T/full" "setenv pb2_dtb Image.gz"
	hush H10 "a damaged header" pb2 "$T/full" "setenv pb2_dtb bad.dtb"
	hush H11 "a space in the setting" pb2 "$T/full" "setenv pb2_dtb $REVD 60"
	board; want none - - $AT1 $AT0; hush H12 "no tree in the slot" pb2 "$T/none" true $NO $NO
	users=418
	board; at0=$DP83867; want $REVB default 2000:a231 $AT1 $AT0; hush H13 "rev B, 418 names of a user's" pb2 "$T/full" true $NO $B
	users=432
	board; want $REVB default unread
	hush H14 "432 names" pb2 "$T/full" true $NO $B
	want $REVD setting unread; hush H15 "432 names and a setting" pb2 "$T/full" "setenv pb2_dtb $REVD"
	users=0
	want $SKUSB default -; hush H16 "SK" sk "$T/full" true
	want $SKUSB fallback -; hush H17 "SK, Image.gz as the setting" sk "$T/full" "setenv sk_dtb Image.gz"
	want none - -; hush H18 "SK, no tree in the slot" sk "$T/none" true
fi

exit "$fail"
