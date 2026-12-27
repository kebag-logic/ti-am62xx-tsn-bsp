#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Host test of avb-gptp.sh start, on a copy whose cgroup helper is faked, with
# start-stop-daemon and flexptpd faked (the port is lo, which start looks for
# in the host's /sys):
#   - at boot, its status block not there yet, start returns as soon as
#     flexptpd has made it, well within the second it waited before;
#   - with a block left by an earlier flexptpd (a restart), it waits the
#     second, as before;
#   - a flexptpd that exits at once fails the start, with or without a block;
#   - flexptpd inherits the out-of-memory score (the copy sets 1000 for -1000:
#     only root may lower a score);
#   - the commands in the file flexptpd is given: for the DP83867 those of
#     releases 4.0.x, for the RTL8211F its own latency and a warning, for an
#     owner's file its own commands and a warning, the file unchanged;
#   - no start without a matching PHY, or with an incomplete latency file.
#
# usage: test-gptp-start.sh [path to avb-gptp.sh [path to /etc/avb]]
# Exit 0 = pass, 1 = fail.

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
GPTP=${1:-$HERE/../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-gptp.sh}
ETC=${2:-$HERE/../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb}
T=$(mktemp -d) && [ -n "$T" ] && [ -d "$T" ] || { echo "$0: no temporary directory (mktemp): not run" >&2; exit 1; }
cleanup() {
	p=$(cat "$T/run/flexptpd.pid" 2> /dev/null)   # never empty: BusyBox kill "" is kill 0
	[ -n "$p" ] && kill "$p" 2> /dev/null
	rm -rf "$T"
}
trap cleanup EXIT INT TERM
mkdir -p "$T/bin" "$T/run"
sed -e "s|/usr/sbin/avb-cgroup.sh|$T/bin/avb-cgroup.sh|" -e "s|/usr/sbin/flexptpd|$T/bin/flexptpd|" \
	-e "s|/usr/sbin/avb-phy.sh|$T/bin/avb-phy.sh|" -e 's/echo -1000 >/echo 1000 >/' "$GPTP" > "$T/avb-gptp.sh"
printf '#!/bin/sh\nexit 0\n' > "$T/bin/avb-cgroup.sh"
: > "$T/flexptpd.conf"
# the optional logs on (FAKE_DIAG=on) or silenced
printf '#!/bin/sh\n[ "$FAKE_DIAG" = on ]\n' > "$T/bin/avb-diag"
printf '#!/bin/sh\necho "$*" >> "%s/syslog"\n' "$T" > "$T/bin/logger"
CONF=$T/flexptpd.conf PHYS=$ETC/phy DIAG=off
# avb-phy.sh id: the matching PHY, FAKE_PHY, or none
printf '#!/bin/sh\n[ "$1" = id ] && [ -n "$FAKE_PHY" ] && echo "$FAKE_PHY"\n' > "$T/bin/avb-phy.sh"
PHY=2000a231

# start-stop-daemon -S -b -m -p <pidfile> -x /bin/sh -- -c <command>: the
# command in the background, its pid written; -K -q -p <pidfile>
cat > "$T/bin/start-stop-daemon" << 'FAKE'
#!/bin/sh
act= pf=
while [ $# -gt 0 ]; do
	case "$1" in
	-S) act=start ;;
	-K) act=stop ;;
	-p) pf=$2; shift ;;
	-x) shift ;;
	--) shift; break ;;
	esac
	shift
done
case "$act" in
start) /bin/sh "$@" < /dev/null > /dev/null 2>&1 & echo $! > "$pf" ;;
stop) p=$(cat "$pf" 2> /dev/null); [ -n "$p" ] && kill "$p" ;;
esac
FAKE
# flexptpd: FAKE_PTP ok (its block after 0.2 s) or die
cat > "$T/bin/flexptpd" << 'FAKE'
#!/bin/sh
[ "$FAKE_PTP" = die ] && exit 1
while [ "$1" != -c ]; do shift; done
cat "$2" > "$FAKE_GIVEN"
cat /proc/self/oom_score_adj > "$FAKE_GIVEN.score"
sleep 0.2
: > "$FAKE_SHM"
exec sleep 30
FAKE
chmod +x "$T/bin/"*

rc=0
ok()  { echo "PASS $*"; }
bad() { echo "FAIL $*"; sed 's/^/    /' "$T/out"; rc=1; }
gptp() { # <start|stop> <flexptpd mode>
	env PATH="$T/bin:$PATH" FAKE_PTP="$2" FAKE_SHM="$T/shm" FAKE_GIVEN="$T/given" FAKE_DIAG="$DIAG" AVB_ENV=/dev/null AVB_INTERFACE=lo \
		FAKE_PHY="$PHY" AVB_GPTP_PHY_DIR="$PHYS" AVB_DIAG_BIN="$T/bin/avb-diag" \
		AVB_GPTP_CONF="$CONF" AVB_GPTP_LOG="$T/log" AVB_RUN_DIR="$T/run" AVB_GPTP_SHM="$T/shm" \
		sh "$T/avb-gptp.sh" "$1" > "$T/out" 2>&1
}
ms() { awk '{ printf "%d", $1 * 1000 }' /proc/uptime; }   # busybox date has no %N

rm -f "$T/shm"
t0=$(ms); gptp start ok; r=$?; t=$(($(ms) - t0))
if [ "$r" -eq 0 ] && [ -e "$T/shm" ] && [ "$t" -lt 700 ] && grep -q 'flexptpd pid' "$T/out"; then
	ok "start at boot: back $t ms after, once flexptpd made its status block"
else bad "start at boot: exit $r after $t ms"; fi
score=$(cat "$T/given.score")
sets=$(grep -c 'echo -1000 > /proc/self/oom_score_adj' "$GPTP")
if [ "$sets" = 1 ] && [ "$score" = 1000 ]; then ok "out-of-memory score: flexptpd inherits it"
else bad "out-of-memory score: -1000 set in $sets places, flexptpd has '$score'"; fi
gptp stop ok

t0=$(ms); gptp start ok; r=$?; t=$(($(ms) - t0))
if [ "$r" -eq 0 ] && [ "$t" -ge 1000 ]; then
	ok "start with an earlier block (a restart): the second waited, $t ms"
else bad "start with an earlier block: exit $r after $t ms"; fi
gptp stop ok

for b in fresh old; do
	if [ "$b" = fresh ]; then rm -f "$T/shm"; else : > "$T/shm"; fi
	gptp start die; r=$?
	if [ "$r" -ne 0 ] && grep -q 'flexptpd exited at once' "$T/out"; then
		ok "flexptpd exiting at once, $b block: start fails"
	else bad "flexptpd exiting at once, $b block: exit $r"; fi
done

start_with() { # <configuration> <the matching PHY, or none> <diagnostics: on|off>
	CONF=$1 PHY=$2 DIAG=$3
	rm -f "$T/shm" "$T/given"; : > "$T/syslog"
	gptp start ok; started=$?
	cp "$T/out" "$T/said"; gptp stop ok; cp "$T/said" "$T/out"
}
# <PHY latency, 1000 Mbit/s and other speeds> <100 Mbit/s>: every command, in order
expected() {
	cat << COMMANDS
ptp priority 248 248
ptp gptp nbthresh 800
ptp gptp lostresp 3
ptp gptp pdelay2011 on
ptp gptp nbfloor -150
ptp gptp minorversion 0
ptp gptp pathretain on
ptp gptp cease 300
ptp latency $1 $1
ptp latency $2 $2 100
ptp log info on
ptp log locked on
COMMANDS
	silenced
}
silenced() { [ "$DIAG" = on ] || printf 'ptp log %s off\n' def corr ts info locked bmca logid; }
given() { # <what> <file with the commands wanted> <the warning wanted, or empty>
	grep -vE '^[[:space:]]*(#|$)' "$T/given" > "$T/commands"
	if [ "$started" -eq 0 ] && cmp -s "$2" "$T/commands" && [ "$(cat "$T/syslog")" = "${3:+-t avb-gptp -p daemon.warning $3}" ]; then ok "$1"
	else bad "$1: exit $started, logged '$(cat "$T/syslog")'"; diff "$2" "$T/commands" | sed 's/^/    /'; fi
}
# an owner's file: the commands of 4.0.x with its own latency, no end of line
{ DIAG=on; expected 300 310; printf '# the last line'; } > "$T/owner.saved"
for diag in on off; do
	start_with "$ETC/flexptpd.conf" 2000a231 "$diag"
	expected 209 426 > "$T/want"
	given "DP83867, diagnostics $diag: the commands of releases 4.0.x" "$T/want" ""
	start_with "$ETC/flexptpd.conf" 001cc916 "$diag"
	expected 0 0 > "$T/want"
	given "RTL8211F, diagnostics $diag: its own latency" "$T/want" "the latency of PHY 001cc916 is not measured: expect a time offset"
	for owner in owner.conf linked.conf; do
		cp "$T/owner.saved" "$T/owner.conf"
		ln -sf "$T/owner.conf" "$T/linked.conf"
		# the generated file's own path leads to the owner's
		ln -sf "$T/owner.conf" "$T/run/flexptpd.conf"
		start_with "$T/$owner" 001cc916 "$diag"
		expected 300 310 > "$T/want"
		given "$owner, diagnostics $diag: its own commands" "$T/want" "$T/$owner sets a latency of its own, not that of PHY 001cc916"
		cmp -s "$T/owner.saved" "$T/owner.conf" || bad "$owner, diagnostics $diag: the owner's file changed"
	done
done
# the marker line with a space or a Windows line end after it: a comment to flexptpd
for wrong in 's/^#@phy-latency$/& /' 's/$/\r/'; do
	sed "$wrong" "$ETC/flexptpd.conf" > "$T/owner.conf"
	start_with "$T/owner.conf" 2000a231 on
	want="-t avb-gptp -p daemon.warning $T/owner.conf sets no PHY latency: expect a time offset"
	if [ "$(cat "$T/syslog")" = "$want" ]; then ok "no latency in the end ($wrong): said"
	else bad "no latency in the end ($wrong): logged '$(cat "$T/syslog")'"; fi
done
# the marker kept, and latencies of the owner's own after it
{ cat "$ETC/flexptpd.conf"; echo 'ptp latency 0 0'; } > "$T/owner.conf"
start_with "$T/owner.conf" 2000a231 on
{ DIAG=on; expected 209 426; echo 'ptp latency 0 0'; } > "$T/want"
given "the PHY's latency, then an owner's" "$T/want" "$T/owner.conf sets a latency of its own, not that of PHY 2000a231"

refused() { # <what> <message>
	if [ "$started" -ne 0 ] && [ ! -e "$T/given" ] && grep -qF "$2" "$T/out"; then ok "$1: no start"; else bad "$1: exit $started"; fi
}
start_with "$ETC/flexptpd.conf" "" on
refused "no matching PHY" "no matching PHY on lo"
start_with "$ETC/flexptpd.conf" 001cc878 on
refused "no latency file for the PHY" "001cc878.conf needs a measured line and a latency for each speed"
PHYS=$T/phy
mkdir "$PHYS"
for rows in 'ptp latency 209 209;ptp latency 426 426 100' '#@measured yes;ptp latency 426 426 100' \
	'#@measured yes;ptp latency 209 209' ''; do
	echo "$rows" | tr ';' '\n' > "$PHYS/2000a231.conf"
	start_with "$ETC/flexptpd.conf" 2000a231 on
	refused "a latency file with only '$rows'" "2000a231.conf needs a measured line"
done
set -- "$T/run"/flexptpd.??????
[ ! -e "$1" ] || bad "an unfinished file left in the run directory: $*"
exit "$rc"
