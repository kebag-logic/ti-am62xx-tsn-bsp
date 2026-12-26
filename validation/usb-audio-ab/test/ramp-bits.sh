#!/bin/bash
# SPDX-License-Identifier: MIT
# usbiso-ramp on synthetic usbmon captures, no board and no usbmon needed:
# one capture per known defect from synth-usbmon.py, at both ramp layouts
# (--ramp-bits 5, the test ramp, and 3, milan-mediad -S's), its diagnostic
# events counted. Also: the evidence pcap of a defect read again gives the same
# events, and a step-8 capture read as step 32 is off-ramp.
# usage: test/ramp-bits.sh [NEW_WORK_DIRECTORY]      exit 0: all as expected
set -uo pipefail
H=$(cd "$(dirname "$0")/.." && pwd)
W=${1:-$(mktemp -d)}
mkdir -p "$W"
R=$W/usbiso-ramp
END=1797913002                          # the synth's URB 2000: its URBs 2000-2999 the tail, 3000-3019 after it
cc -O2 -Wall -Wextra -o "$R" "$H/usbiso-ramp.c" || exit 2
fail=0

# the counts of one run's events.jsonl, in the order of the table below
summary() {
	python3 -I -c '
import json, sys
n = {}
for line in open(sys.argv[1]):
    e = json.loads(line)["ev"]
    n[e] = n.get(e, 0) + 1
print(" ".join(f"{k}={n.get(k, 0)}" for k in ("slip", "zlp", "offramp", "silent", "pkterr", "sfgap", "ringlow")))' "$1"
}

# scenario: slips, empty packets (zlp), off-ramp, silent, host packet errors, start-frame gaps, low host ring
while read -r s want; do
	for b in 5 3; do
		D=$W/b$b/$s
		python3 -I "$H/synth-usbmon.py" --scenario "$s" --ramp-bits $b --pre 1600 --urbs 3020 --out "$D" > /dev/null || {
			echo "FAIL $s (ramp-bits $b): synth-usbmon.py"; fail=1; continue; }
		"$R" --pcap "$D/usb.pcap" --dev 14 --ramp-bits $b --end $END --out "$D/usb" > /dev/null 2>&1 || {
			echo "FAIL $s (ramp-bits $b): usbiso-ramp rc=$?"; fail=1; continue; }
		got=$(summary "$D/usb/events.jsonl")
		if [ "$got" = "$want" ]; then
			echo "ok   $s (ramp-bits $b): $got"
			case $s in clean | devlate) ;; *) rm -f "$D/usb.pcap" "$D/usb/evidence.pcap" ;; esac  # those two are read again
		else echo "FAIL $s (ramp-bits $b): $got, want $want"; fail=1; fi
	done
done << 'EOF'
clean          slip=0 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
devlate        slip=1 zlp=2 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
devlate_noloss slip=0 zlp=2 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
internal       slip=1 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
hostmiss       slip=1 zlp=0 offramp=0 silent=0 pkterr=2 sfgap=0 ringlow=0
sfgap          slip=1 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=1 ringlow=0
ringdry        slip=1 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=1
sevenframe     slip=0 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
EOF

# the evidence pcap of one defect, read again: the same empty-packet and slip lines
"$R" --pcap "$W/b5/devlate/usb/evidence.pcap" --dev 14 --t0 1797913000 --end $END --out "$W/b5/devlate/again" \
	> /dev/null 2>&1
a=$(grep -cE '"ev":"(zlp|slip)"' "$W/b5/devlate/usb/events.jsonl")
b=$(grep -cE '"ev":"(zlp|slip)"' "$W/b5/devlate/again/events.jsonl")
if [ "$a" = 3 ] && [ "$b" = 3 ]; then echo "ok   evidence read again: $b lines"
else echo "FAIL evidence read again: $a, then $b lines"; fail=1; fi

# the wrong layout must not pass: a step-8 capture read as step 32
"$R" --pcap "$W/b3/clean/usb.pcap" --dev 14 --end $END --out "$W/b3/clean/as5" > /dev/null 2>&1
off=$(summary "$W/b3/clean/as5/events.jsonl" | sed -n 's/.*offramp=\([0-9]*\).*/\1/p')
if [ "${off:-0}" -gt 0 ]; then echo "ok   a step-8 capture read as step 32: offramp=$off"
else echo "FAIL a step-8 capture passed as step 32, or was not read"; fail=1; fi

[ $fail = 0 ] && echo "ramp-bits: all as expected ($W)" || echo "ramp-bits: FAILED ($W)"
exit $fail
