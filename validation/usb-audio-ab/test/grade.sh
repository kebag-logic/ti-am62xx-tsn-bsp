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
	local d=$W/$1 s=$2 drops=()
	shift 2
	python3 -I "$H/synth-usbmon.py" --scenario "$s" --ramp-bits 3 --urbs 7000 --out "$d" "$@" > /dev/null || return 1
	[ -e "$d/usb.drops" ] && drops=(--pcap-drops "$d/usb.drops")
	"$R" --pcap "$d/usb.pcap" "${drops[@]}" --dev 14 --ramp-bits 3 --evidence-mb 0 --out "$d/usb" > /dev/null 2>&1 || return 1
	: > "$d/usb.pcap"                          # read: the grader needs only what usbiso-ramp wrote (40 MB a case)
}

# edit NAME FILE PYTHON: each JSON line of W/NAME/usb/FILE as x, changed by PYTHON (None drops the line);
# s is the line's second after T0 ("t" - T0, or "t" - 1 - T0 for a second's record)
edit() {
	python3 -I - "$W/$1/usb/$2" "$T0" "$3" << 'EOF'
import json, sys
path, t0, code = sys.argv[1], int(sys.argv[2]), sys.argv[3]
out = []
for line in open(path):
    x = json.loads(line)
    s = x.get("t", 0) - t0 - ("in" in x)
    x = eval(compile(code, "edit", "eval"), {"x": x, "s": s, "dict": dict})
    if x is not None:
        out.append(json.dumps(x) + "\n")
open(path, "w").writelines(out)
EOF
}

# check NAME WANT PATTERN OUTPUT: the output's first word is WANT and it holds PATTERN
check() {
	local first=${4%%:*}
	if [ "$first" = "$2" ] && grep -qF -- "$3" <<< "$4"; then echo "ok   $1: $2"
	else echo "FAIL $1: want $2 with '$3', got: $(head -c 300 <<< "$4")"; fail=1; fi
}

# grade NAME WANT PATTERN A B [PLAY]: grade.py step over [T0 + A, T0 + B] of the capture made before
grade() {
	check "$1" "$2" "$3" "$(python3 -I "$H/grade.py" step "$W/$1" "$(at "$4")" "$(at "$5")" ${6:+"$6"} 2>&1)"
}

# step NAME WANT PATTERN A B SCENARIO [options]: a capture, then grade.py step over [T0 + A, T0 + B] with
# the playback held open (PLAY=none: closed; PLAY=-: not stated)
step() {
	local n=$1 want=$2 pat=$3 a=$4 b=$5 play=${PLAY:-play}
	shift 5
	make "$n" "$@" || { echo "FAIL $n: no capture"; fail=1; return; }
	[ -z "${DROP_SEC:-}" ] || sed -i "/^{\"t\":$((T0 + DROP_SEC)),/d" "$W/$n/usb/sec.jsonl"
	[ -z "${SEC_EDIT:-}" ] || edit "$n" sec.jsonl "$SEC_EDIT"
	[ -z "${EV_EDIT:-}" ] || edit "$n" events.jsonl "$EV_EDIT"
	[ "$play" = - ] && play=
	grade "$n" "$want" "$pat" "$a" "$b" "$play"
}

# toggles NAME TOGGLES: W/NAME/toggles.tsv from "open,close,rc,seconds ..." in seconds after T0
toggles() {
	local x o c rc secs
	: > "$W/$1/toggles.tsv"
	for x in $2; do
		IFS=, read -r o c rc secs <<< "$x"
		printf '%s\t%s\t%s\t%s\n' "$(at "$o")" "$(at "$c")" "$rc" "$secs" >> "$W/$1/toggles.tsv"
	done
}

# talt NAME WANT PATTERN N TOGGLES SCENARIO [options]
talt() {
	local n=$1 want=$2 pat=$3 want_n=$4 tg=$5
	shift 5
	make "$n" "$@" || { echo "FAIL $n: no capture"; fail=1; return; }
	toggles "$n" "$tg"
	check "$n" "$want" "$pat" "$(python3 -I "$H/grade.py" talt "$W/$n" "$W/$n/toggles.tsv" "$want_n" 2>&1)"
}

# run NAME WANT PATTERN PHASES [CAPTURE]: grade.py run on the capture W/CAPTURE (made before; default NAME)
# with phases.tsv from "name,start,playback ..." (start in seconds after T0; the end line "end,START")
run() {
	local d=$W/${5:-$1} x name t play
	: > "$d/phases.tsv"
	for x in $4; do
		IFS=, read -r name t play <<< "$x"
		printf '%s\t%s%s\n' "$name" "$(at "$t")" "${play:+$'\t'$play}" >> "$d/phases.tsv"
	done
	check "$1" "$2" "$3" "$(python3 -I "$H/grade.py" run "$d" 2>&1 | tail -1)"
}

# wire NAME RC A B: grade.py wire's exit status over [T0 + A, T0 + B] of the capture made before
wire() {
	local out rc
	out=$(python3 -I "$H/grade.py" wire "$W/$1" "$(at "$3")" "$(at "$4")" 2>&1); rc=$?
	[ $rc = "$2" ] && echo "ok   $1: exit $2" || { echo "FAIL $1: exit $rc, want $2 ($out)"; fail=1; }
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

echo "== usbmon's drops: each second's own count, every one in the window"
SEC_EDIT='dict(x, usbmon_dropped=7) if s == 2 else x' step drop-mid-window INCOMPLETE "usbmon dropped 7" 1.2 5.5 clean
SEC_EDIT='dict(x, usbmon_dropped=7) if s == 5 else x' step drop-last-second INCOMPLETE "usbmon dropped 7" 1.2 5.5 clean
SEC_EDIT='dict(x, usbmon_dropped=7) if s in (1, 5) else x' step drop-before-and-last INCOMPLETE "usbmon dropped 7" 2.2 5.5 clean
SEC_EDIT='dict(x, usbmon_dropped=7) if s == 0 else x' step drop-before-window CLEAN "usbmon drops 0" 2.2 5.5 clean
step drop-from-the-capture INCOMPLETE "usbmon dropped 7" 1.2 5.5 clean --drop 3:7
SEC_EDIT='dict(x, usbmon_stats="failed") if s == 2 else x' step drop-count-read-failed INCOMPLETE "drop count not known for 1 s" 1.2 5.5 clean
step drop-count-not-given INCOMPLETE "drop count not known" 1.2 5.5 clean --no-drops
step drop-count-second-not-given INCOMPLETE "drop count not known for 1 s" 1.2 5.5 clean --drops-gap 3

echo "== the event file against the seconds' counts"
EV_EDIT='None if x["ev"] == "disc" else x' step events-slip-lost DEFECT "missing from events.jsonl" 1.2 5.5 internal
EV_EDIT='None if x["ev"] != "start" else x' step events-cut-short INCOMPLETE "cut short" 1.2 5.5 clean
EV_EDIT='None if x["ev"] in ("silent_start", "silent", "disc") else x' step events-silence-lost DEFECT "no silent run logged" 1.2 5.5 clean --silent 3000:3001
EV_EDIT='None if x["ev"] == "zlp" else x' step events-empty-lost DEFECT "not in events.jsonl, 0 suppressed" 1.2 5.5 devlate_noloss
SEC_EDIT='{k: v for k, v in x.items() if k != "ev_lines"}' step events-lines-not-recorded INCOMPLETE "line count not recorded" 1.2 5.5 clean

echo "== the counters: every sample from before the window to after it, none backwards"
step underrun-then-reset DEFECT "underruns +1" 1.2 5.5 clean --diag-at 3:playout_underruns=1
step underrun-then-reset-noted DEFECT "went backwards" 1.2 5.5 clean --diag-at 3:playout_underruns=1
step counter-reset-mid-window INCOMPLETE "playout_jumps went backwards" 1.2 5.5 clean --diag-from 0:playout_jumps=5 --diag-at 3:playout_jumps=0
step counter-sample-gap INCOMPLETE "not sampled for 4.0 s" 1.2 5.5 clean --diag-gap 1.5:5
step wire-gap-in-window DEFECT "wire seq/interrupted/unlocked +1/+0/+0" 1.2 5.5 clean --diag-from 3:listener1_seq_mismatch=1
step wire-not-sampled INCOMPLETE "listener1_seq_mismatch not sampled" 1.2 5.5 clean --no-wire-keys

echo "== the host's playback: proven in every whole second it is held open"
step playback-stopped INCOMPLETE "playback not proven in 2 of 3 s" 1.2 5.5 clean --no-play 2000:4000
PLAY=none step playback-closed-as-planned CLEAN "playback none" 1.2 5.5 clean --no-play 2000:4000
PLAY=- step playback-not-stated INCOMPLETE "the playback in the window not stated" 1.2 5.5 clean

echo "== a slip's attribution: what the host reported at its position"
step bridge-empty DEFECT "(BRIDGE 1, HOST 0, UNRESOLVED 0)" 1.2 5.5 devlate
step bridge-jump DEFECT "(BRIDGE 1, HOST 0, UNRESOLVED 0)" 1.2 5.5 internal
step bridge-jump-after-host-stall DEFECT "(BRIDGE 1, HOST 0, UNRESOLVED 0)" 1.2 5.5 internal --cgap 1499:6
step bridge-jump-after-host-error DEFECT "(BRIDGE 1, HOST 0, UNRESOLVED 0)" 1.2 5.5 internal --errpk 1499:0
step host-error-short-of-the-slip DEFECT "(BRIDGE 0, HOST 0, UNRESOLVED 1)" 1.2 5.5 internal --errpk 1500:2
step host-error DEFECT "(BRIDGE 0, HOST 1, UNRESOLVED 0)" 1.2 5.5 hostmiss
step host-start-frame DEFECT "(BRIDGE 0, HOST 1, UNRESOLVED 0)" 1.2 5.5 sfgap
step host-ring-dry DEFECT "(BRIDGE 0, HOST 1, UNRESOLVED 0)" 1.2 5.5 ringdry
step both-kinds DEFECT "(BRIDGE 0, HOST 0, UNRESOLVED 1)" 1.2 5.5 hostmiss --zlp 1500:2

echo "== T-ALT: the whole period graded, every open accounted for"
talt talt-clean CLEAN "1 playback opens and closes of 1" 1 "2.0,4.0,0,2" clean
talt talt-offramp DEFECT "off-ramp 1" 1 "2.0,4.0,0,2" clean --offramp 3000
talt talt-underrun DEFECT "underruns +1" 1 "2.0,4.0,0,2" clean --underrun-at 3
talt talt-silent DEFECT "silent runs 1" 1 "2.0,4.0,0,2" clean --silent-from 1500
talt talt-open-failed INCOMPLETE "1 opens failed" 1 "2.0,4.0,1,2" clean
talt talt-opens-missing INCOMPLETE "1 of 2 opens done" 2 "2.0,4.0,0,2" clean
talt talt-none INCOMPLETE "0 of 1 opens done" 1 "" clean
talt talt-nothing-played INCOMPLETE "1 opens without their frames" 1 "2.0,4.0,0,2" clean --no-play 1500:4500

echo "== the wire stop rule"
make wire-clean clean && wire wire-clean 0 1.2 5.5
make wire-unsampled clean --no-wire-keys && wire wire-unsampled 2 1.2 5.5
make wire-gap clean --diag-from 3:listener1_seq_mismatch=1 && wire wire-gap 1 1.2 5.5
make wire-gap-then-reset clean --diag-at 3:listener1_seq_mismatch=1 && wire wire-gap-then-reset 1 1.2 5.5

echo "== the run: every phase a named window, its playback proven"
make run-transition internal
run run-transition "RUN DEFECT" "DEFECT in load-start;" "control,1.2,play load-start,1.4,play B0,1.6,play end,5.5"
run run-transition-whole "RUN DEFECT" "the whole run: DEFECT" "control,1.2,play load-start,1.4,play B0,1.6,play end,5.5" run-transition
make run-unfinished clean
run run-unfinished INCOMPLETE "no end line" "control,1.2,play B0,1.6,play"
make run-clean clean
run run-clean "RUN CLEAN" "INCOMPLETE in none" "control,1.2,play B0,3.0,play end,5.5"
run run-out-of-order INCOMPLETE "not in time order" "control,1.2,play B0,1.0,play end,5.5" run-clean
run run-playback-not-stated "RUN INCOMPLETE" "INCOMPLETE in control, B0" "control,1.2 B0,3.0 end,5.5" run-clean
make run-playback-stopped clean --no-play 3000:6000
run run-playback-stopped "RUN INCOMPLETE" "INCOMPLETE in B0" "control,1.2,play B0,3.0,play end,5.5"
make run-talt clean
toggles run-talt "3.2,4.8,0,1"
echo TALT_N=1 > "$W/run-talt/plan.env"
run run-talt "RUN CLEAN" "INCOMPLETE in none" "control,1.2,play talt,3.0,toggles end,5.5"
make run-talt-open-failed clean
toggles run-talt-open-failed "3.2,4.8,1,1"
echo TALT_N=1 > "$W/run-talt-open-failed/plan.env"
run run-talt-open-failed "RUN INCOMPLETE" "INCOMPLETE in talt" "control,1.2,play talt,3.0,toggles end,5.5"
make run-talt-no-plan clean
toggles run-talt-no-plan "3.2,4.8,0,1"
run run-talt-no-plan "RUN INCOMPLETE" "INCOMPLETE in talt" "control,1.2,play talt,3.0,toggles end,5.5"

[ $fail = 0 ] && echo "grade: all as expected ($W)" || echo "grade: FAILED ($W)"
exit $fail
