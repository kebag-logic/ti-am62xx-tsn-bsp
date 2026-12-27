#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Host test of milan-bridge.sh start, with start-stop-daemon, chrt and both
# daemons faked (the fake milan-ctrld makes its datapath block, a file here,
# after a delay, as the real one does once its fabric is open):
#   - milan-ctrld is given SCHED_FIFO once its datapath block is there, and
#     milan-mediad started then, not a second after it; start returns 0 with
#     both running a second later;
#   - a milan-ctrld that exits at once fails the start and nothing else is
#     started; one that exits after its block fails it too, and the
#     milan-mediad started takes nothing with it, as none was there before;
#   - a milan-mediad that exits at once fails the start;
#   - both daemons inherit the out-of-memory score, and the script keeps its own
#     (on a copy that sets 1000 for -1000: only root may lower a score);
#   - a milan-ctrld that makes no block still has milan-mediad started, 3 s on;
#   - milan-mediad's -R: with AVB_USB_IN_FLIGHT_NS empty, the gadget profile's
#     IN requests (4 x 125 us: 500000; 8 x 125 us: 1000000; bInterval 2,
#     6 x 250 us: 1500000), 500000 (4 x 125 us, as shipped) without a profile
#     or with numbers out of range; a value that differs from the profile's is passed on and said; a
#     bound gadget's own (configfs req_number and p_hs_bint) before its
#     profile's, an unbound one's not.
#
# usage: test-bridge-start.sh [path to milan-bridge.sh]
# Exit 0 = pass, 1 = fail.

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
BRIDGE=${1:-$HERE/../../milan-linux/scripts/milan-bridge.sh}
command -v python3 > /dev/null || { echo "$0: needs python3 (the fake daemon's block): not run" >&2; exit 1; }
T=$(mktemp -d) && [ -n "$T" ] && [ -d "$T" ] || { echo "$0: no temporary directory (mktemp): not run" >&2; exit 1; }
# the fakes still running, by the pids their files name (an empty one is
# skipped: BusyBox kill takes "" for 0, the whole process group)
cleanup() {
	for f in "$T"/run/*.pid; do
		p=$(cat "$f" 2> /dev/null)
		[ -n "$p" ] && kill "$p" 2> /dev/null
	done
	rm -rf "$T"
}
trap cleanup EXIT INT TERM
mkdir -p "$T/bin" "$T/run"

# start-stop-daemon: -S -b -m -p <pidfile> -x <exe> -- args runs the fake of
# that name in the background and writes its pid; -K -s <sig> -q -p <pidfile>
cat > "$T/bin/start-stop-daemon" << 'FAKE'
#!/bin/sh
act= pf= exe= sig=TERM
while [ $# -gt 0 ]; do
	case "$1" in
	-S) act=start ;;
	-K) act=stop ;;
	-p) pf=$2; shift ;;
	-x) exe=$2; shift ;;
	-s) sig=$2; shift ;;
	--) shift; break ;;
	esac
	shift
done
case "$act" in
start)
	"$FAKE_BIN/$(basename "$exe")" "$@" > /dev/null 2>&1 &
	echo $! > "$pf" ;;
stop) p=$(cat "$pf" 2> /dev/null); [ -n "$p" ] && kill -s "$sig" "$p" ;;
esac
FAKE
# milan-ctrld: FAKE_CTRLD is ok (its block after FAKE_DP_DELAY), die (at
# once), late-die (after its block) or noblock
cat > "$T/bin/milan-ctrld" << 'FAKE'
#!/bin/sh
echo "ctrld-score $(cat /proc/self/oom_score_adj)" >> "$FAKE_LOG"
echo "ctrld $(awk '{ printf "%d", $1 * 1000 }' /proc/uptime)" >> "$FAKE_LOG"
[ "$FAKE_CTRLD" = die ] && exit 1
sleep "$FAKE_DP_DELAY"
if [ "$FAKE_CTRLD" != noblock ]; then
	# the time goes into the log before the block is there: the script may see
	# the block, and call chrt, before this one gets to its next line
	python3 -c 'import struct, sys
now = float(open("/proc/uptime").read().split()[0])
with open(sys.argv[3], "a") as log: log.write("block %d\n" % int(now * 1000))
open(sys.argv[1], "wb").write(struct.pack("<4I", 0x4d445031, 1, 2, int(sys.argv[2])) + bytes(64))' "$AVB_DP_SHM" $$ "$FAKE_LOG"
fi
[ "$FAKE_CTRLD" = late-die ] && { sleep 0.2; exit 1; }
exec sleep 30
FAKE
# milan-mediad: FAKE_MEDIAD is ok or die
cat > "$T/bin/milan-mediad" << 'FAKE'
#!/bin/sh
echo "mediad-score $(cat /proc/self/oom_score_adj)" >> "$FAKE_LOG"
echo "mediad $(awk '{ printf "%d", $1 * 1000 }' /proc/uptime)" >> "$FAKE_LOG"
echo "args $*" >> "$FAKE_LOG"
[ "$FAKE_MEDIAD" = die ] && exit 1
exec sleep 30
FAKE
cat > "$T/bin/chrt" << 'FAKE'
#!/bin/sh
echo "script-score $(cat /proc/self/oom_score_adj)" >> "$FAKE_LOG"
echo "chrt $* $(awk '{ printf "%d", $1 * 1000 }' /proc/uptime)" >> "$FAKE_LOG"
FAKE
chmod +x "$T/bin/"*

rc=0
ok()  { echo "PASS $*"; }
bad() { echo "FAIL $*"; sed 's/^/    /' "$T/out"; sed 's/^/    log: /' "$T/log"; rc=1; }

# <ctrld mode> <mediad mode> [block delay]
run() {
	rm -f "$T/dp" "$T/run/"*.pid; : > "$T/log"
	env PATH="$T/bin:$PATH" FAKE_BIN="$T/bin" FAKE_LOG="$T/log" FAKE_CTRLD="$1" FAKE_MEDIAD="$2" \
		FAKE_DP_DELAY="${3:-0.3}" AVB_DP_SHM="$T/dp" AVB_ENV="${RUN_ENV:-/dev/null}" AVB_RUN_DIR="$T/run" \
		AVB_JOURNAL="$T/journal/j.bin" sh "$BRIDGE" start > "$T/out" 2>&1
}
stop() {
	env PATH="$T/bin:$PATH" AVB_ENV=/dev/null AVB_RUN_DIR="$T/run" sh "$BRIDGE" stop > /dev/null 2>&1
}
# the time in ms of the first log line starting with <word>, empty if none
at() { awk -v w="$1" '$1 == w { print $NF; exit }' "$T/log"; }
alive() { ap=$(cat "$T/run/$1.pid" 2> /dev/null); [ -n "$ap" ] && kill -0 "$ap" 2> /dev/null; }

run ok ok; r=$?
# the fakes log from processes of their own: wait for mediad's line (2 s at
# most), then judge from ctrld's block, not from the fake's first line, so
# that a loaded host's slow fork does not count
i=0
while [ -z "$(at mediad)" ] && [ "$i" -lt 20 ]; do sleep 0.1; i=$((i + 1)); done
b=$(at block) p=$(at chrt) m=$(at mediad)
ctrld_pid=$(cat "$T/run/milan-ctrld.pid" 2> /dev/null)
if [ "$r" -eq 0 ] && [ -n "$b" ] && [ -n "$p" ] && [ -n "$m" ] && [ "$p" -ge "$b" ] && [ "$m" -ge "$p" ] &&
   [ $((m - b)) -lt 500 ] && grep -q "^chrt -f -p 40 $ctrld_pid " "$T/log" && alive milan-ctrld && alive milan-mediad &&
   grep -q 'milan-ctrld pid' "$T/out" && grep -q 'milan-mediad pid' "$T/out"; then
	ok "start: after ctrld's block, SCHED_FIFO 40 at +$((p - b)) ms and mediad at +$((m - b)) ms; both running"
else
	bad "start: exit $r, block $b chrt $p mediad $m"
fi
stop

sets=$(grep -c 'echo -1000 > /proc/self/oom_score_adj' "$BRIDGE")
sed 's/echo -1000 >/echo 1000 >/' "$BRIDGE" > "$T/milan-bridge.sh"
shipped=$BRIDGE BRIDGE=$T/milan-bridge.sh
run ok ok; r=$?
BRIDGE=$shipped
scores="$(at ctrld-score) $(at mediad-score) $(at script-score)"
if [ "$r" -eq 0 ] && [ "$sets" = 1 ] && [ "$scores" = "1000 1000 $(cat /proc/self/oom_score_adj)" ]; then
	ok "out-of-memory score: ctrld and mediad inherit it, the script keeps its own"
else bad "out-of-memory score: exit $r, -1000 set in $sets places, ctrld, mediad and script have '$scores'"; fi
stop

run die ok; r=$?
if [ "$r" -ne 0 ] && [ -z "$(at mediad)" ] && grep -q 'milan-ctrld exited at once' "$T/out"; then
	ok "ctrld exiting at once: start fails, mediad not started"
else bad "ctrld exiting at once: exit $r"; fi
stop

run late-die ok; r=$?
if [ "$r" -ne 0 ] && grep -q 'milan-ctrld exited at once' "$T/out" && ! alive milan-mediad && ! alive milan-ctrld; then
	ok "ctrld exiting after its block: start fails, the mediad it started stopped"
else bad "ctrld exiting after its block: exit $r, mediad left $(alive milan-mediad && echo running)"; fi
stop

run ok die; r=$?
if [ "$r" -ne 0 ] && grep -q 'milan-mediad exited at once' "$T/out"; then
	ok "mediad exiting at once: start fails"
else bad "mediad exiting at once: exit $r"; fi
stop

run noblock ok; r=$?
c=$(at ctrld) m=$(at mediad)
if [ "$r" -eq 0 ] && [ -n "$m" ] && [ $((m - c)) -ge 2900 ] && alive milan-mediad; then
	ok "ctrld without a block: mediad started anyway, at +$((m - c)) ms"
else bad "ctrld without a block: exit $r, mediad at ${m:-never}"; fi
stop

# milan-mediad's -R, once it has been started: <env lines> <want -R> <said: yes|no>
inflight() {
	want=$1 said=$2
	shift 2
	printf '%s\n' "AVB_GADGET_CONFIGFS=$T/none" "$@" > "$T/avb.env"
	RUN_ENV=$T/avb.env run ok ok
	i=0
	while ! grep -q '^args ' "$T/log" && [ "$i" -lt 20 ]; do sleep 0.1; i=$((i + 1)); done
	got=$(sed -n 's/^args .*-R \([0-9]*\) .*/\1/p' "$T/log")
	stop
	if grep -q "is not the gadget's IN time" "$T/out"; then told=yes; else told=no; fi
	if [ "$got" = "$want" ] && [ "$told" = "$said" ]; then
		ok "-R $got ($*)"
	else
		bad "-R: want $want (said: $said), got '$got' ($*)"
	fi
}
printf '%s\n' TDM8_REQ_NUMBER=4 TDM8_HS_BINT=1 > "$T/g4.env"
printf '%s\n' TDM8_REQ_NUMBER=8 TDM8_HS_BINT=1 > "$T/g8.env"
printf '%s\n' TDM8_REQ_NUMBER=6 TDM8_HS_BINT=2 > "$T/g6b2.env"
printf '%s\n' TDM8_REQ_NUMBER=6 TDM8_HS_BINT=65 > "$T/gbad.env"
inflight 500000 no "AVB_GADGET_ENV=$T/g4.env" AVB_USB_IN_FLIGHT_NS=
inflight 1000000 no "AVB_GADGET_ENV=$T/g8.env" AVB_USB_IN_FLIGHT_NS=
inflight 1500000 no "AVB_GADGET_ENV=$T/g6b2.env"
inflight 500000 no AVB_USB_IN_FLIGHT_NS=
inflight 500000 no "AVB_GADGET_ENV=$T/gbad.env"
inflight 750000 yes "AVB_GADGET_ENV=$T/g8.env" AVB_USB_IN_FLIGHT_NS=750000
# configfs: <gadget> <UDC> <req_number> [p_hs_bint]
gadget() {
	mkdir -p "$T/cfs/$1/functions/uac2.usb0"
	echo "$2" > "$T/cfs/$1/UDC"
	echo "$3" > "$T/cfs/$1/functions/uac2.usb0/req_number"
	rm -f "$T/cfs/$1/functions/uac2.usb0/p_hs_bint"
	if [ $# -gt 3 ]; then echo "$4" > "$T/cfs/$1/functions/uac2.usb0/p_hs_bint"; fi
}
printf '%s\n' TDM8_REQ_NUMBER=6 TDM8_HS_BINT=1 > "$T/g6.env"
gadget g1 '' 4 1
inflight 750000 no "AVB_GADGET_CONFIGFS=$T/cfs" "AVB_GADGET_ENV=$T/g6.env"
gadget g2 31000000.usb 8 1
inflight 1000000 no "AVB_GADGET_CONFIGFS=$T/cfs" "AVB_GADGET_ENV=$T/g6.env"
inflight 750000 yes "AVB_GADGET_CONFIGFS=$T/cfs" "AVB_GADGET_ENV=$T/g6.env" AVB_USB_IN_FLIGHT_NS=750000
gadget g2 31000000.usb 6
inflight 750000 no "AVB_GADGET_CONFIGFS=$T/cfs" "AVB_GADGET_ENV=$T/g8.env"
exit "$rc"
