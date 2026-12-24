#!/bin/bash
# SPDX-License-Identifier: MIT
# grade.py on synthetic runs, no board needed: each case a capture from synth-usbmon.py read by
# usbiso-ramp, and the verdict grade.py must give it. Every way a window could pass without being
# clean is a case here: each must grade DEFECT or INCOMPLETE, and the clean controls CLEAN.
# usage: test/grade.sh [NEW_WORK_DIRECTORY]      exit 0: every case as expected
set -uo pipefail
H=$(cd "$(dirname "$0")/.." && pwd)
W=${1:-$(mktemp -d)}
mkdir -p "$W"
R=$W/usbiso-ramp
cc -O2 -Wall -Wextra -o "$R" "$H/usbiso-ramp.c" || exit 2
T0=1797913000
fail=0
at() { python3 -I -c "import sys; print(f'{$T0 + float(sys.argv[1]):.6f}')" "$1"; }

# make NAME SCENARIO [synth-usbmon.py options]: a run directory W/NAME of 7 s
make() {
	local d=$W/$1 s=$2
	shift 2
	python3 -I "$H/synth-usbmon.py" --scenario "$s" --ramp-bits 3 --urbs 7000 --out "$d" "$@" > /dev/null &&
		"$R" --pcap "$d/usb.pcap" --dev 14 --ramp-bits 3 --out "$d/usb" > /dev/null 2>&1
}

# check NAME WANT PATTERN OUTPUT: the output's first word is WANT and it holds PATTERN
check() {
	local first=${4%%:*}
	if [ "$first" = "$2" ] && grep -qF -- "$3" <<< "$4"; then echo "ok   $1: $2"
	else echo "FAIL $1: want $2 with '$3', got: $(head -c 300 <<< "$4")"; fail=1; fi
}

# step NAME WANT PATTERN A B SCENARIO [options]: grade.py step over [T0 + A, T0 + B]
step() {
	local n=$1 want=$2 pat=$3 a=$4 b=$5
	shift 5
	make "$n" "$@" || { echo "FAIL $n: no capture"; fail=1; return; }
	[ -z "${DROP_SEC:-}" ] || sed -i "/^{\"t\":$((T0 + DROP_SEC)),/d" "$W/$n/usb/sec.jsonl"
	check "$n" "$want" "$pat" "$(python3 -I "$H/grade.py" step "$W/$n" "$(at "$a")" "$(at "$b")" 2>&1)"
}

# talt NAME WANT PATTERN N TOGGLES SCENARIO [options]: TOGGLES "open,close,rc ..." in seconds after T0
talt() {
	local n=$1 want=$2 pat=$3 want_n=$4 tg=$5
	shift 5
	make "$n" "$@" || { echo "FAIL $n: no capture"; fail=1; return; }
	: > "$W/$n/toggles.tsv"
	for x in $tg; do IFS=, read -r o c rc <<< "$x"; printf '%s\t%s\t%s\n' "$(at "$o")" "$(at "$c")" "$rc" >> "$W/$n/toggles.tsv"; done
	check "$n" "$want" "$pat" "$(python3 -I "$H/grade.py" talt "$W/$n" "$W/$n/toggles.tsv" "$want_n" 2>&1)"
}

echo "== clean controls"
step clean CLEAN "slips 0" 1.2 5.5 clean
step offramp DEFECT "off-ramp 1" 1.2 5.5 clean --offramp 3000
step slip-mid-silence DEFECT "silent runs 1" 1.2 5.5 clean --silent 3000:3001

echo "== empty and error packets are counted once, each by its own status"
step empty-no-loss DEFECT "empties 2, IN error packets 0" 1.2 5.5 devlate_noloss
step empty-beside-in-error DEFECT "empties 1, IN error packets 1" 1.2 5.5 clean --zlp 3000:4 --errpk 3000:3
step empty-beside-out-error DEFECT "empties 2," 1.2 5.5 clean --zlp 3000:3 --zlp 3000:4 --out-err 3000:2
step empty-out-error-later DEFECT "empties 1," 1.2 5.5 clean --zlp 3000:3 --out-err 4500:1
step out-error-only DEFECT "empties 0, IN error packets 0, URB errors 0, odd packets 0" 1.2 5.5 clean --out-err 3000:1
step out-error-only-counted DEFECT "other iso error packets 1" 1.2 5.5 clean --out-err 3000:1
step host-missed DEFECT "empties 0, IN error packets 2" 1.2 5.5 hostmiss

echo "== a silent run counts while it lasts, to the capture's end"
step silent-to-end DEFECT "silent runs 1" 1.2 5.5 clean --silent-from 3000
step silent-starts-at-end DEFECT "silent runs 1" 1.2 5.5 clean --silent-from 5400

echo "== the window's edges and its evidence"
step empty-in-first-second DEFECT "empties 1" 1.5 5.5 clean --zlp 1600:3
step empty-in-last-second DEFECT "empties 2" 1.0 2.8 clean --zlp 2500:3 --zlp 2500:4
step underrun-sampled-after DEFECT "underruns +1" 1.0 2.8 clean --underrun-at 2.6
step counters-stop-before INCOMPLETE "not sampled" 1.2 5.5 clean --diag-until 1.0
step two-anchors INCOMPLETE "2 clock anchor lines" 1.2 5.5 clean --underrun-at 3 --stale-anchor
step no-anchor INCOMPLETE "0 clock anchor lines" 1.2 5.5 clean --no-anchor
step anchor-other-name CLEAN "slips 0" 1.2 5.5 clean --anchor-label board-c
DROP_SEC=3 step capture-second-missing INCOMPLETE "1 s missing from the capture" 1.2 5.5 clean
step no-closing-second INCOMPLETE "1 s missing from the capture" 1.2 6.5 clean

echo "== a slip's attribution: what the host reported at its position"
step bridge-empty DEFECT "(BRIDGE 1, HOST 0, UNRESOLVED 0)" 1.2 5.5 devlate
step bridge-jump DEFECT "(BRIDGE 1, HOST 0, UNRESOLVED 0)" 1.2 5.5 internal
step bridge-jump-after-host-stall DEFECT "(BRIDGE 1, HOST 0, UNRESOLVED 0)" 1.2 5.5 internal --cgap 1499:6
step host-error DEFECT "(BRIDGE 0, HOST 1, UNRESOLVED 0)" 1.2 5.5 hostmiss
step host-start-frame DEFECT "(BRIDGE 0, HOST 1, UNRESOLVED 0)" 1.2 5.5 sfgap
step host-ring-dry DEFECT "(BRIDGE 0, HOST 1, UNRESOLVED 0)" 1.2 5.5 ringdry
step both-kinds DEFECT "(BRIDGE 0, HOST 0, UNRESOLVED 1)" 1.2 5.5 hostmiss --zlp 1500:2

echo "== T-ALT: the whole period graded, every open accounted for"
talt talt-clean CLEAN "1 playback opens and closes of 1" 1 "2.0,4.0,0" clean
talt talt-offramp DEFECT "off-ramp 1" 1 "2.0,4.0,0" clean --offramp 3000
talt talt-underrun DEFECT "underruns +1" 1 "2.0,4.0,0" clean --underrun-at 3
talt talt-silent DEFECT "silent runs 1" 1 "2.0,4.0,0" clean --silent-from 1500
talt talt-open-failed INCOMPLETE "1 opens failed" 1 "2.0,4.0,1" clean
talt talt-opens-missing INCOMPLETE "1 of 2 opens done" 2 "2.0,4.0,0" clean
talt talt-none INCOMPLETE "0 of 1 opens done" 1 "" clean

echo "== the wire stop rule"
make wire-clean clean
out=$(python3 -I "$H/grade.py" wire "$W/wire-clean" "$(at 1.2)" "$(at 5.5)" 2>&1); rc=$?
[ $rc = 0 ] && echo "ok   wire-clean: exit 0" || { echo "FAIL wire-clean: exit $rc ($out)"; fail=1; }
make wire-unsampled clean --no-wire-keys
out=$(python3 -I "$H/grade.py" wire "$W/wire-unsampled" "$(at 1.2)" "$(at 5.5)" 2>&1); rc=$?
[ $rc = 2 ] && echo "ok   wire-unsampled: exit 2" || { echo "FAIL wire-unsampled: exit $rc, want 2 ($out)"; fail=1; }

echo "== the run: every phase a named window"
make run-transition internal
printf 'control\t%s\nload-start\t%s\nB0\t%s\nend\t%s\n' "$(at 1.2)" "$(at 1.4)" "$(at 1.6)" "$(at 5.5)" > "$W/run-transition/phases.tsv"
check run-transition "RUN DEFECT" "DEFECT in load-start;" "$(python3 -I "$H/grade.py" run "$W/run-transition" 2>&1 | tail -1)"
check run-transition-whole "RUN DEFECT" "the whole run: DEFECT" "$(python3 -I "$H/grade.py" run "$W/run-transition" 2>&1 | tail -1)"
make run-unfinished clean
printf 'control\t%s\nB0\t%s\n' "$(at 1.2)" "$(at 1.6)" > "$W/run-unfinished/phases.tsv"
check run-unfinished INCOMPLETE "no end line" "$(python3 -I "$H/grade.py" run "$W/run-unfinished" 2>&1 | tail -1)"

[ $fail = 0 ] && echo "grade: all as expected ($W)" || echo "grade: FAILED ($W)"
exit $fail
