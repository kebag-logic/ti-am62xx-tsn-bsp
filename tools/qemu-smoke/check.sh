#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The guest side of the QEMU smoke test (docs/developer/qemu-smoke.md). It
# runs inside the booted release card, from the read-only check disk, and
# prints one line a check, which smoke.py on the host reads:
#   QS PASS <id> <what>   QS FAIL <id> <what>   QS RCS <rcS failure line>
# and QS END last. It changes nothing on the card but what a mode says.
#
# bash, the image's /bin/sh: its read -d '' reads /proc without a fork, which
# matters on an emulated CPU 0.
#
# usage: check.sh MODE
#   off        DIAG off: a1-a4
#   bite-off   starts milan-telemetryd by hand, runs a1-a3, stops it again
#   on         DIAG on: the usb0 stand-in, then b1-b5
#   bite-on    deletes the nft table, runs b2, loads the table again
#   diag-on    avb-diag on: the next boot has DIAG on
#   rcs        the lines of /run/rcS.failures

AVB_ENV=/etc/avb/avb.env
[ ! -r "$AVB_ENV" ] || . "$AVB_ENV"
[ ! -r /data/etc/avb/local.env ] || . /data/etc/avb/local.env
PORT=${AVB_TELEMETRY_PORT:-9101}
PORT_HEX=$(printf '%04X' "$PORT")
EXPORTER=/usr/sbin/milan-telemetryd
SUPERVISE=/usr/sbin/telemetry-supervise
INIT=/etc/init.d/S98telemetry
PIDF=/run/telemetry/supervise.pid
CG=/sys/fs/cgroup/telemetry
# The usb0 stand-in (smoke.py): eth1 becomes usb0, its hub peer eth2 is the
# USB host in namespace host; eth0's hub peer eth3 is the LAN in namespace lan.
HOST_NS=host
LAN_NS=lan

pass() { echo "QS PASS $*"; }
fail() { echo "QS FAIL $*"; }

# PIDs whose program, or the script their shell runs, is named $1
pids_of() {
	local d a0 a1
	for d in /proc/[0-9]*; do
		a0= a1=
		{ read -r -d '' a0 && read -r -d '' a1; } 2> /dev/null < "$d/cmdline"
		[ "${a0##*/}" = "$1" ] || [ "${a1##*/}" = "$1" ] && echo "${d#/proc/}"
	done
}

# a TCP socket in LISTEN (0A) on the port, IPv4 or IPv6
listening() {
	awk -v p=":$PORT_HEX" '$4 == "0A" && substr($2, length($2) - 4) == p { n++ } END { exit !n }' \
		/proc/net/tcp /proc/net/tcp6
}

uid_of() { awk '$1 == "Uid:" { print $2 }' "/proc/$1/status"; }

telemetry_uid() { awk -F: '$1 == "telemetry" { print $3 }' /etc/passwd; }

has_table() { nft list tables 2> /dev/null | grep -qx 'table inet telemetry'; }

counter() { # the drop rule's packets
	nft list table inet telemetry 2> /dev/null |
		sed -n 's/.*iifname != "usb0" counter packets \([0-9]*\) .*/\1/p'
}

# the IPv6 link-local address of $2 in namespace $1 ("" for the root), once
# out of duplicate address detection
link_local() {
	n=0
	while [ "$n" -lt 50 ]; do
		a=$(ip ${1:+-n "$1"} -6 -o addr show dev "$2" scope link -tentative 2> /dev/null |
			awk '{ sub("/.*", "", $4); print $4; exit }')
		[ -z "$a" ] || { echo "$a"; return 0; }
		sleep 0.2
		n=$((n + 1))
	done
	return 1
}

check_a1() {
	p=$(pids_of milan-telemetryd; pids_of telemetry-supervise)
	if [ -z "$p" ]; then
		pass a1 no milan-telemetryd, no telemetry-supervise process
	else
		fail a1 running: $(for i in $p; do echo "$i:$(cat /proc/$i/comm 2> /dev/null)"; done)
	fi
}

check_a2() {
	if listening; then
		fail a2 a TCP listener on port "$PORT"
	else
		pass a2 no TCP listener on port "$PORT" "(/proc/net/tcp, tcp6)"
	fi
}

check_a3() {
	if has_table; then
		fail a3 nft table inet telemetry is loaded
	else
		pass a3 no nft table inet telemetry
	fi
}

check_a4() {
	[ -x "$INIT" ] || { fail a4 no "$INIT" in the image; return; }
	"$INIT" start > /tmp/qs.out 2> /tmp/qs.err
	rc=$?
	out=$(cat /tmp/qs.out)
	if [ "$rc" = 0 ] && [ "$out" = "telemetry: diagnostics off" ] && [ ! -s /tmp/qs.err ]; then
		pass a4 S98telemetry start: exit 0, stdout '"telemetry: diagnostics off"', stderr empty
	else
		fail a4 S98telemetry start: exit "$rc", stdout '"'"$out"'"', stderr '"'"$(cat /tmp/qs.err)"'"'
	fi
	rm -f /tmp/qs.out /tmp/qs.err
}

check_b1() {
	sup=$(cat "$PIDF" 2> /dev/null)
	exp=$(pids_of milan-telemetryd)
	want=$(telemetry_uid)
	if [ -z "$sup" ] || ! kill -0 "$sup" 2> /dev/null; then
		fail b1 no supervisor: "$PIDF" "'$sup'"
	elif [ "$(pids_of telemetry-supervise)" != "$sup" ]; then
		fail b1 "$PIDF" names "$sup", not the one telemetry-supervise
	elif [ "$(echo "$exp" | wc -w)" != 1 ]; then
		fail b1 supervisor "$sup", exporters "'$exp'"
	elif [ "$(awk '$1 == "PPid:" { print $2 }' "/proc/$exp/status")" != "$sup" ]; then
		fail b1 exporter "$exp" is not the supervisor\'s child
	elif [ -z "$want" ] || [ "$(uid_of "$sup")" != "$want" ] || [ "$(uid_of "$exp")" != "$want" ]; then
		fail b1 uids: supervisor "$(uid_of "$sup")", exporter "$(uid_of "$exp")", telemetry "'$want'"
	else
		pass b1 supervisor "$sup" and its exporter "$exp" run as telemetry
	fi
}

check_b2() {
	t=$(nft list table inet telemetry 2>&1)
	if ! has_table; then
		fail b2 no nft table inet telemetry: $t
	elif echo "$t" | grep -q "type filter hook input priority filter; policy accept;" &&
		echo "$t" | grep -Eq "^[[:space:]]*tcp dport $PORT iifname != \"usb0\" counter packets [0-9]+ bytes [0-9]+ drop$" &&
		[ "$(echo "$t" | grep -c 'dport')" = 1 ]; then
		pass b2 nft table inet telemetry holds: tcp dport "$PORT" iifname '!= "usb0"' counter drop
	else
		fail b2 nft table inet telemetry is not the shipped rule: $t
	fi
}

# The stand-in for the USB host's link and for the LAN. Only the boot with
# DIAG on needs it; the exporter follows usb0 every 5 s.
net_up() {
	for ns in "$HOST_NS" "$LAN_NS"; do
		ip netns add "$ns" || return 1
		ip -n "$ns" link set lo up
	done
	ip link set eth2 netns "$HOST_NS" && ip -n "$HOST_NS" link set eth2 up &&
		ip link set eth3 netns "$LAN_NS" && ip -n "$LAN_NS" link set eth3 up &&
		ip link set eth1 down && ip link set eth1 name usb0 && ip link set usb0 up &&
		ip link set eth0 up
}

check_b3() {
	usb=$(link_local "" usb0) || { fail b3 usb0 has no link-local address; return; }
	n=0
	until listening || [ "$n" -ge 40 ]; do
		sleep 0.5
		n=$((n + 1))
	done
	ip netns exec "$HOST_NS" wget -S -q -T 5 -O /tmp/qs.page "http://[$usb%eth2]:$PORT/metrics" 2> /tmp/qs.err
	rc=$?
	if [ "$rc" = 0 ] && grep -q 'HTTP/1.[01] 200' /tmp/qs.err && grep -q '^milan_exporter_build_info' /tmp/qs.page; then
		pass b3 GET /metrics over usb0: HTTP 200, milan_exporter_build_info
	else
		fail b3 GET /metrics over usb0: wget exit "$rc": $(head -c 300 /tmp/qs.err)
	fi
	rm -f /tmp/qs.page /tmp/qs.err
}

check_b4() {
	lan=$(link_local "" eth0) || { fail b4 eth0 has no link-local address; return; }
	before=$(counter)
	ip netns exec "$LAN_NS" wget -q -T 3 -O /dev/null "http://[$lan%eth3]:$PORT/metrics" 2> /dev/null
	rc=$?
	after=$(counter)
	if [ "$rc" != 0 ] && [ -n "$before" ] && [ "${after:-0}" -gt "$before" ]; then
		pass b4 port "$PORT" over eth0: no answer in 3 s, the table\'s counter rose "$before -> $after"
	else
		fail b4 port "$PORT" over eth0: wget exit "$rc", counter "'$before' -> '$after'"
	fi
}

check_b5() {
	sup=$(cat "$PIDF" 2> /dev/null)
	exp=$(pids_of milan-telemetryd)
	if [ ! -d "$CG" ]; then
		fail b5 no cgroup "$CG"
		return
	fi
	procs=$(cat "$CG/cgroup.procs")
	cpus=$(cat "$CG/cpuset.cpus.effective")
	allowed=$(awk '$1 == "Cpus_allowed_list:" { print $2 }' "/proc/$exp/status" 2> /dev/null)
	if ! echo "$procs" | grep -qx "$sup" || ! echo "$procs" | grep -qx "$exp"; then
		fail b5 cgroup telemetry holds "'$(echo $procs)'", not supervisor "$sup" and exporter "$exp"
	elif [ "$cpus" != 0 ] || [ "$allowed" != 0 ]; then
		fail b5 cgroup telemetry on CPUs "'$cpus'", the exporter allowed on "'$allowed'"
	elif ! /usr/sbin/avb-cgroup.sh check > /tmp/qs.out 2>&1; then
		fail b5 avb-cgroup.sh check: $(tail -n 3 /tmp/qs.out)
	else
		pass b5 cgroup telemetry: both PIDs in it, cpuset.cpus.effective 0, avb-cgroup.sh check exits 0
	fi
	rm -f /tmp/qs.out
}

case "$1" in
off)
	check_a1
	check_a2
	check_a3
	check_a4
	;;
bite-off)
	start-stop-daemon -S -b -c telemetry -x "$EXPORTER" -- -p "$PORT"
	sleep 1
	check_a1
	check_a2
	check_a3
	start-stop-daemon -K -q -x "$EXPORTER"
	;;
on)
	if net_up; then
		check_b1
		check_b2
		check_b3
		check_b4
		check_b5
	else
		fail b0 the usb0 stand-in did not come up: "$(ip -br link | tr '\n' ' ')"
	fi
	;;
bite-on)
	nft delete table inet telemetry
	check_b2
	nft -D TELEMETRY_PORT="$PORT" -f /etc/avb/telemetry.nft
	;;
diag-on)
	if /usr/sbin/avb-diag on && /usr/sbin/avb-diag enabled; then
		pass d1 avb-diag on: "$(cat /data/etc/avb/diag.env)"
	else
		fail d1 avb-diag on did not take
	fi
	sync
	;;
rcs)
	[ ! -e /run/rcS.failures ] || sed 's/^/QS RCS /' /run/rcS.failures
	;;
*)
	fail usage "$0 {off|bite-off|on|bite-on|diag-on|rcs}"
	;;
esac
echo QS END
