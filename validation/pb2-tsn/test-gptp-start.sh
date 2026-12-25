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
#   - the commands flexptpd reads: for the DP83867 the ones of releases 4.0.x,
#     byte for byte; for the RTL8211F its own latency and a warning; for a PHY
#     without a latency file no start; an owner's configuration as it is.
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
	-e "s|/usr/sbin/avb-phy.sh|$T/bin/avb-phy.sh|" "$GPTP" > "$T/avb-gptp.sh"
printf '#!/bin/sh\nexit 0\n' > "$T/bin/avb-cgroup.sh"
: > "$T/flexptpd.conf"
# the PHY the device tree names: FAKE_PHY, or none
printf '#!/bin/sh\n[ "$1" = id ] && [ -n "$FAKE_PHY" ] && echo "$FAKE_PHY"\n' > "$T/bin/avb-phy.sh"
# the optional logs on (FAKE_DIAG=on) or silenced
printf '#!/bin/sh\n[ "$FAKE_DIAG" = on ]\n' > "$T/bin/avb-diag"
printf '#!/bin/sh\necho "$*" >> "%s/syslog"\n' "$T" > "$T/bin/logger"
CONF=$T/flexptpd.conf PHY_ID=2000a231 DIAG=off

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
sleep 0.2
: > "$FAKE_SHM"
exec sleep 30
FAKE
chmod +x "$T/bin/"*

rc=0
ok()  { echo "PASS $*"; }
bad() { echo "FAIL $*"; sed 's/^/    /' "$T/out"; rc=1; }
gptp() { # <start|stop> <flexptpd mode>
	env PATH="$T/bin:$PATH" FAKE_PTP="$2" FAKE_SHM="$T/shm" AVB_ENV=/dev/null AVB_INTERFACE=lo \
		AVB_GPTP_CONF="$CONF" AVB_GPTP_LOG="$T/log" AVB_RUN_DIR="$T/run" AVB_GPTP_SHM="$T/shm" \
		AVB_GPTP_PHY_DIR="$ETC/phy" AVB_DIAG_BIN="$T/bin/avb-diag" FAKE_PHY="$PHY_ID" FAKE_DIAG="$DIAG" \
		sh "$T/avb-gptp.sh" "$1" > "$T/out" 2>&1
}
ms() { awk '{ printf "%d", $1 * 1000 }' /proc/uptime; }   # busybox date has no %N

rm -f "$T/shm"
t0=$(ms); gptp start ok; r=$?; t=$(($(ms) - t0))
if [ "$r" -eq 0 ] && [ -e "$T/shm" ] && [ "$t" -lt 700 ] && grep -q 'flexptpd pid' "$T/out"; then
	ok "start at boot: back $t ms after, once flexptpd made its status block"
else bad "start at boot: exit $r after $t ms"; fi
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

# The commands: what flexptpd reads, without comments and empty lines.
commands() { grep -vE '^[[:space:]]*(#|$)' "$T/run/flexptpd.conf"; }
start_with() { # <configuration> <PHY ID> <diagnostics: on|off>
	CONF=$1 PHY_ID=$2 DIAG=$3
	rm -f "$T/shm" "$T/run/flexptpd.conf"; : > "$T/syslog"
	gptp start ok; started=$?
	gptp_said=$(cat "$T/out")
	commands > "$T/commands" 2> /dev/null
	gptp stop ok
	echo "$gptp_said" > "$T/out"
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
	[ "$DIAG" = on ] || printf 'ptp log %s off\n' def corr ts info locked bmca logid
}
same_commands() { # <what> <latency> <latency at 100 Mbit/s>
	expected "$2" "$3" > "$T/expected"
	if [ "$started" -eq 0 ] && cmp -s "$T/expected" "$T/commands"; then ok "$1"
	else bad "$1: exit $started"; diff "$T/expected" "$T/commands" | sed 's/^/    /'; fi
}
for diag in on off; do
	start_with "$ETC/flexptpd.conf" 2000a231 "$diag"
	same_commands "DP83867, diagnostics $diag: the commands of releases 4.0.x" 209 426
	[ ! -s "$T/syslog" ] || bad "DP83867: a latency warning"
	start_with "$ETC/flexptpd.conf" 001cc916 "$diag"
	same_commands "RTL8211F, diagnostics $diag: the same but its latency" 0 0
	grep -q 'latency of PHY 001cc916 is not measured' "$T/syslog" || bad "RTL8211F: no warning of a latency not measured"
done

start_with "$ETC/flexptpd.conf" 001cc878 on
if [ "$started" -ne 0 ] && grep -q 'without the latency of PHY 001cc878' "$T/out"; then ok "no latency file for the PHY: no start"
else bad "no latency file: exit $started"; fi
start_with "$ETC/flexptpd.conf" "" on
if [ "$started" -ne 0 ] && grep -q 'names no PHY' "$T/out"; then ok "a device tree without a PHY ID: no start"
else bad "no PHY ID: exit $started"; fi

# an owner's file from before: its own latency lines, no "#@phy-latency"
printf 'ptp priority 246 248\nptp latency 300 310' > "$T/owner.conf"
start_with "$T/owner.conf" "" on
if [ "$started" -eq 0 ] && [ "$(cat "$T/commands")" = "$(cat "$T/owner.conf")" ]; then ok "an owner's configuration without the PHY line: as it is"
else bad "an owner's configuration: exit $started, '$(cat "$T/commands")'"; fi
exit "$rc"
