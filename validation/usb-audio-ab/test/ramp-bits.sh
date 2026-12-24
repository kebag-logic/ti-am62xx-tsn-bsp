#!/bin/bash
# SPDX-License-Identifier: MIT
# usbiso-ramp on synthetic usbmon captures, no board and no usbmon needed:
# one capture per known defect from synth-usbmon.py, at both ramp layouts
# (--ramp-bits 5, the test ramp, and 3, milan-mediad -S's), each count
# usb-audio-ab.sh grades on checked. Also: the evidence pcap of a defect read
# again gives the same events, and a step-8 capture read as step 32 is off-ramp.
# usage: test/ramp-bits.sh [NEW_WORK_DIRECTORY]      exit 0: all as expected
set -uo pipefail
H=$(cd "$(dirname "$0")/.." && pwd)
W=${1:-$(mktemp -d)}
mkdir -p "$W"
R=$W/usbiso-ramp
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
print(" ".join(f"{k}={n.get(k, 0)}" for k in ("disc", "zlp", "offramp", "silent", "pkterr", "sfgap", "ringlow")))' "$1"
}

# scenario: slips (disc), empty packets (zlp), off-ramp, silent, host packet errors, start-frame gaps, low host ring
while read -r s want; do
	for b in 5 3; do
		D=$W/b$b/$s
		python3 -I "$H/synth-usbmon.py" --scenario "$s" --ramp-bits $b --out "$D" > /dev/null || {
			echo "FAIL $s (ramp-bits $b): synth-usbmon.py"; fail=1; continue; }
		"$R" --pcap "$D/usb.pcap" --dev 14 --ramp-bits $b --out "$D/usb" > /dev/null 2>&1 || {
			echo "FAIL $s (ramp-bits $b): usbiso-ramp rc=$?"; fail=1; continue; }
		got=$(summary "$D/usb/events.jsonl")
		if [ "$got" = "$want" ]; then echo "ok   $s (ramp-bits $b): $got"
		else echo "FAIL $s (ramp-bits $b): $got, want $want"; fail=1; fi
	done
done << 'EOF'
clean          disc=0 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
devlate        disc=1 zlp=2 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
hostskip       disc=1 zlp=2 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
devlate_noloss disc=0 zlp=2 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
internal       disc=1 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
hostmiss       disc=1 zlp=2 offramp=0 silent=0 pkterr=2 sfgap=0 ringlow=0
sfgap          disc=1 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=1 ringlow=0
ringdry        disc=1 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=1
hostsw         disc=0 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
sevenframe     disc=0 zlp=0 offramp=0 silent=0 pkterr=0 sfgap=0 ringlow=0
EOF

# the evidence pcap of one defect, read again: the same empty-packet and slip lines
"$R" --pcap "$W/b5/devlate/usb/evidence.pcap" --dev 14 --out "$W/b5/devlate/again" > /dev/null 2>&1
a=$(grep -cE '"ev":"(zlp|disc)"' "$W/b5/devlate/usb/events.jsonl")
b=$(grep -cE '"ev":"(zlp|disc)"' "$W/b5/devlate/again/events.jsonl")
if [ "$a" = 3 ] && [ "$b" = 3 ]; then echo "ok   evidence read again: $b lines"
else echo "FAIL evidence read again: $a, then $b lines"; fail=1; fi

# the wrong layout must not pass: a step-8 capture read as step 32
"$R" --pcap "$W/b3/clean/usb.pcap" --dev 14 --out "$W/b3/clean/as5" > /dev/null 2>&1
off=$(summary "$W/b3/clean/as5/events.jsonl" | grep -o 'offramp=[0-9]*')
if [ "$off" != offramp=0 ]; then echo "ok   a step-8 capture read as step 32: $off"
else echo "FAIL a step-8 capture passed as step 32"; fail=1; fi

[ $fail = 0 ] && echo "ramp-bits: all as expected ($W)" || echo "ramp-bits: FAILED ($W)"
exit $fail
