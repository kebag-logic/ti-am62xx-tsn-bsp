#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The guest side of the QEMU smoke test (docs/developer/qemu-smoke.md). It
# runs inside the booted release card, from the read-only check disk, and
# prints one line a check, which smoke.py on the host reads:
#   QS PASS <id> <what>      the check holds
#   QS FAIL <id> <what>      it is violated, as seen
#   QS ERROR <id> <what>     the probe could not look
#   QS STEP <name> ok|fail <what>   a bite's plant and restore
#   QS RCS <rcS failure line>
# and QS END last. It changes nothing on the card but what a mode says.
#
# A check passes only on what it saw, and fails only on what it saw. A probe
# that cannot look (a tool that fails, a file it cannot read) reports ERROR:
# it never reports an absence, and never stands in for a fault a bite planted.
#
# bash, the image's /bin/sh: its read -d '' reads /proc without a fork, which
# matters on an emulated CPU 0.
#
# usage: check.sh MODE
#   off          DIAG off: a0-a5
#   bite-off     a1 before, with an exporter started by hand, and after
#   bite-listen  a2 before, with a listener on the port, and after
#   diag-on      avb-diag on: the next boot has DIAG on
#   on           DIAG on: the usb0 stand-in, then b1-b7
#   bite-on      b2 before, with the table deleted, and after
#   bite-rule    b2 before, with an accept rule ahead of the drop, and after
#   bite-owner   b1 before, with a supervisor that is not root's, and after
#   bite-group   b5 before, with the supervisor in the exporter's group, and after
#   bite-closed  b7 before, with the exporter's group closed to it, and after
#   rcs          the lines of /run/rcS.failures
# Env (the host tests): QS_ROOT, the root the paths are under (""); QS_DIR,
# where telemetry-expected.nft is (this script's folder); the commands are
# taken from PATH.

R=${QS_ROOT:-}
AVB_ENV=$R/etc/avb/avb.env
[ ! -r "$AVB_ENV" ] || . "$AVB_ENV"
[ ! -r "$R/data/etc/avb/local.env" ] || . "$R/data/etc/avb/local.env"
PORT=${AVB_TELEMETRY_PORT:-9101}
PROC=$R/proc
EXPORTER=/usr/sbin/milan-telemetryd
INIT=$R/etc/init.d/S98telemetry
RULES=$R/etc/avb/telemetry.nft
QS_DIR=${QS_DIR:-$(cd "$(dirname "$0")" && pwd)}
EXPECTED_NFT=$QS_DIR/telemetry-expected.nft
DIAG_FILE=$R/data/etc/avb/diag.env
CG=$R/sys/fs/cgroup/telemetry
# The usb0 stand-in (smoke.py): eth1 becomes usb0, its hub peer eth2 is the
# USB host in namespace host; eth0's hub peer eth3 is the LAN in namespace lan.
HOST_NS=host
LAN_NS=lan
REF_NS=qsref
TMP=$R/run/qs-tmp
mkdir -p "$TMP"

pass() { echo "QS PASS $*"; }
fail() { echo "QS FAIL $*"; }
error() { echo "QS ERROR $*"; }
step() { echo "QS STEP $*"; }
# check ID PROBE: the probe's verdict on ID, with its MSG
check() {
	local id=$1 rc
	shift
	MSG=
	"$@"
	rc=$?
	case "$rc" in
	0) pass "$id" "$MSG" ;;
	1) fail "$id" "$MSG" ;;
	*) error "$id" "$MSG" ;;
	esac
}

# ---- what the probes read; each returns 0 = holds, 1 = violated, as seen,
# 2 = it could not look, with MSG saying which

# PIDs whose program, or the script their shell runs, is named $1. A scan
# that cannot read PID 1's command line has seen nothing: SCAN_OK stays empty.
SCAN_OK=
pids_of() {
	local d a0 a1
	SCAN_OK=
	PIDS=
	for d in "$PROC"/[0-9]*; do
		a0= a1=
		{ read -r -d '' a0 && read -r -d '' a1; } 2> /dev/null < "$d/cmdline"
		[ "$d" != "$PROC/1" ] || [ -z "$a0" ] || SCAN_OK=1
		[ "${a0##*/}" = "$1" ] || [ "${a1##*/}" = "$1" ] && PIDS="$PIDS ${d##*/}"
	done
	PIDS=${PIDS# }
}

status_of() { # PID FIELD: a field of /proc/PID/status
	awk -v f="$2:" '$1 == f { print $2; exit }' "$PROC/$1/status" 2> /dev/null
}

group_of() { # PID: its cgroup, as /system
	sed -n 's/^0:://p' "$PROC/$1/cgroup" 2> /dev/null
}

uids_of() { # PID: its real, effective, saved and file system UIDs
	awk '$1 == "Uid:" { print $2, $3, $4, $5; exit }' "$PROC/$1/status" 2> /dev/null
}

# the listeners on the port, ss's lines; LISTENERS_OK when ss answered
listeners() {
	LISTENERS=$(ss -Hltnp "sport = :$PORT" 2> "$TMP/ss.err") && LISTENERS_OK=1 || LISTENERS_OK=
}

no_exporter() {
	local e s
	pids_of milan-telemetryd
	e=$PIDS
	[ -n "$SCAN_OK" ] || { MSG="cannot read $PROC/1/cmdline: no process seen"; return 2; }
	pids_of telemetry-supervise
	s=$PIDS
	[ -z "$e$s" ] && { MSG="no milan-telemetryd, no telemetry-supervise process"; return 0; }
	MSG="running: milan-telemetryd '$e', telemetry-supervise '$s'"
	return 1
}

no_listener() {
	listeners
	[ -n "$LISTENERS_OK" ] || { MSG="ss failed: $(head -c 200 "$TMP/ss.err")"; return 2; }
	[ -z "$LISTENERS" ] && { MSG="no TCP listener on port $PORT"; return 0; }
	MSG="listening on port $PORT: $(echo $LISTENERS)"
	return 1
}

# 0 when nft list tables names table inet telemetry, 1 when it names no such
# table, 2 when nft or grep fails: only grep's exit 1 is an absence
has_table() {
	local t rc
	t=$(nft list tables 2>&1) || { MSG="nft list tables failed: $t"; return 2; }
	echo "$t" | grep -qx 'table inet telemetry'
	rc=$?
	[ "$rc" -le 1 ] && return "$rc"
	MSG="grep exited $rc on nft list tables"
	return 2
}

no_table() {
	has_table
	case $? in
	0) MSG="nft table inet telemetry is loaded"; return 1 ;;
	1) MSG="no nft table inet telemetry"; return 0 ;;
	esac
	return 2
}

diag_off_state() {
	local rc
	avb-diag enabled
	rc=$?
	if [ -e "$DIAG_FILE" ]; then
		MSG="$DIAG_FILE exists: $(head -c 40 "$DIAG_FILE")"
		return 1
	fi
	[ "$rc" = 1 ] && { MSG="no $DIAG_FILE, avb-diag enabled exits 1"; return 0; }
	MSG="no $DIAG_FILE, but avb-diag enabled exits $rc"
	[ "$rc" = 0 ] && return 1
	return 2
}

quiet_start() {
	local rc out
	[ -x "$INIT" ] || { MSG="no $INIT in the image"; return 1; }
	"$INIT" start > "$TMP/out" 2> "$TMP/err"
	rc=$?
	out=$(cat "$TMP/out")
	if [ "$rc" = 0 ] && [ "$out" = "telemetry: diagnostics off" ] && [ ! -s "$TMP/err" ]; then
		MSG='S98telemetry start: exit 0, stdout "telemetry: diagnostics off", stderr empty'
		return 0
	fi
	MSG="S98telemetry start: exit $rc, stdout '$out', stderr '$(head -c 200 "$TMP/err")'"
	return 1
}

still_off() { # a1-a3 again, after S98telemetry start: the worst of the three
	local m= p rc worst=0
	for p in no_exporter no_listener no_table; do
		"$p"
		rc=$?
		[ "$rc" = 0 ] || m="$m; $MSG"
		[ "$rc" -le "$worst" ] || worst=$rc
	done
	[ "$worst" = 0 ] && { MSG="after S98telemetry start: still no exporter, listener or table"; return 0; }
	MSG="after S98telemetry start${m}"
	return "$worst"
}

# the one telemetry-supervise process, in SUP; MSG says why not
supervisor() {
	pids_of telemetry-supervise
	SUP=$PIDS
	[ -n "$SCAN_OK" ] || { MSG="cannot read $PROC/1/cmdline: no process seen"; return 2; }
	[ -n "$SUP" ] && [ "$(echo "$SUP" | wc -w)" = 1 ] || { MSG="telemetry-supervise runs as '$SUP'"; return 1; }
}

# The supervisor is root's, so that it alone can remove the exporter's group
# and make it again. The exporter, which answers the network, is telemetry's.
supervised() {
	local exp want
	supervisor || return
	pids_of milan-telemetryd
	exp=$PIDS
	want=$(awk -F: '$1 == "telemetry" { print $3 }' "$R/etc/passwd")
	if [ "$(uids_of "$SUP")" != "0 0 0 0" ]; then
		MSG="supervisor $SUP has the uids '$(uids_of "$SUP")', not root's"
	elif [ "$(echo "$exp" | wc -w)" != 1 ]; then
		MSG="supervisor $SUP, exporters '$exp'"
	elif [ "$(status_of "$exp" PPid)" != "$SUP" ]; then
		MSG="exporter $exp is not the supervisor's child"
	elif [ -z "$want" ] || [ "$(uids_of "$exp")" != "$want $want $want $want" ]; then
		MSG="exporter $exp has the uids '$(uids_of "$exp")', not telemetry's, '$want'"
	else
		MSG="supervisor $SUP runs as root, its exporter $exp as telemetry, every uid"
		return 0
	fi
	return 1
}

# The whole table, without its counters, against telemetry-expected.nft
# loaded the same way in a namespace of its own, never against the image's own
# file: any rule more, less or other fails. A table is absent only when a
# listing that succeeded does not name it (has_table).
expected_table() {
	local live ref rc
	has_table
	case $? in
	0) ;;
	1) MSG="nft table inet telemetry is absent: nft list tables names no such table"; return 1 ;;
	*) return 2 ;;
	esac
	live=$(nft -s list table inet telemetry 2>&1) || { MSG="nft -s list table inet telemetry failed: $live"; return 2; }
	ip netns add "$REF_NS" 2> /dev/null || { MSG="cannot make namespace $REF_NS"; return 2; }
	ref=$(ip netns exec "$REF_NS" nft -D TELEMETRY_PORT="$PORT" -f "$EXPECTED_NFT" 2>&1 &&
		ip netns exec "$REF_NS" nft -s list table inet telemetry 2>&1)
	rc=$?
	ip netns delete "$REF_NS" 2> /dev/null
	[ "$rc" = 0 ] || { MSG="$EXPECTED_NFT does not load: $ref"; return 2; }
	if [ "$live" = "$ref" ]; then
		MSG="nft table inet telemetry is the expected one: tcp dport $PORT iifname != \"usb0\" counter drop, and nothing else"
		return 0
	fi
	MSG="nft table inet telemetry is not the expected one: $(echo $live)"
	return 1
}

# the IPv6 link-local address of $2 in namespace $1 ("" for the root), once
# out of duplicate address detection
link_local() {
	local n=0 a
	while [ "$n" -lt 50 ]; do
		a=$(ip ${1:+-n "$1"} -6 -o addr show dev "$2" scope link -tentative 2> /dev/null |
			awk '{ sub("/.*", "", $4); print $4; exit }')
		[ -z "$a" ] || { echo "$a"; return 0; }
		sleep 0.2
		n=$((n + 1))
	done
	return 1
}

drop_counter() { # the drop rule's packets, or nothing
	nft list table inet telemetry 2> /dev/null |
		sed -n 's/.*iifname != "usb0" counter packets \([0-9]*\) .*/\1/p'
}

# The stand-in for the USB host's link and for the LAN. Only the boot with
# DIAG on needs it; the exporter follows usb0 every 5 s.
net_up() {
	local ns
	for ns in "$HOST_NS" "$LAN_NS"; do
		ip netns add "$ns" && ip -n "$ns" link set lo up || return 1
	done
	ip link set eth2 netns "$HOST_NS" && ip -n "$HOST_NS" link set eth2 up &&
		ip link set eth3 netns "$LAN_NS" && ip -n "$LAN_NS" link set eth3 up &&
		ip link set eth1 down && ip link set eth1 name usb0 && ip link set usb0 up &&
		ip link set eth0 up
}

# One GET of the page by the USB host's stand-in, into $TMP/page
get_page() { # USB0'S ADDRESS
	ip netns exec "$HOST_NS" wget -S -q -T 20 -O "$TMP/page" "http://[$1%eth2]:$PORT/metrics" 2> "$TMP/err"
}

# The exporter runs at nice 19 on CPU 0, which emulates every other task too:
# on a loaded host one answer can take more than a try's 20 s.
answers_on_usb0() {
	local usb n=0 try rc
	usb=$(link_local "" usb0) || { MSG="usb0 has no link-local address"; return 2; }
	link_local "$HOST_NS" eth2 > /dev/null || { MSG="eth2 in $HOST_NS has no link-local address"; return 2; }
	listeners
	until [ -n "$LISTENERS" ] || [ "$n" -ge 40 ]; do
		sleep 0.5
		listeners
		n=$((n + 1))
	done
	for try in 1 2; do
		get_page "$usb"
		rc=$?
		if [ "$rc" = 0 ] && grep -q 'HTTP/1.[01] 200' "$TMP/err" && grep -q '^milan_exporter_build_info' "$TMP/page"; then
			MSG="GET /metrics over usb0: HTTP 200, milan_exporter_build_info, try $try"
			return 0
		fi
	done
	MSG="GET /metrics over usb0, 2 tries: wget exit $rc: $(head -c 200 "$TMP/err")"
	return 1
}

dropped_on_eth0() {
	local lan before after rc
	lan=$(link_local "" eth0) || { MSG="eth0 has no link-local address"; return 2; }
	before=$(drop_counter)
	ip netns exec "$LAN_NS" wget -q -T 3 -O /dev/null "http://[$lan%eth3]:$PORT/metrics" 2> /dev/null
	rc=$?
	after=$(drop_counter)
	[ -n "$before" ] && [ -n "$after" ] || { MSG="cannot read the drop counter: '$before' -> '$after'"; return 2; }
	if [ "$rc" != 0 ] && [ "$after" -gt "$before" ]; then
		MSG="port $PORT over eth0: no answer in 3 s, the drop counter rose $before -> $after"
		return 0
	fi
	MSG="port $PORT over eth0: wget exit $rc, drop counter '$before' -> '$after'"
	return 1
}

# The exporter alone is in its group: the group's end, out of memory or
# removed, must leave the supervisor, which then makes the next one.
pinned_cgroup() {
	local exp procs cpus allowed
	supervisor || return
	pids_of milan-telemetryd
	exp=$PIDS
	procs=$(cat "$CG/cgroup.procs" 2> /dev/null) || { MSG="no cgroup $CG"; return 1; }
	cpus=$(cat "$CG/cpuset.cpus.effective" 2> /dev/null)
	allowed=$(status_of "$exp" Cpus_allowed_list)
	if [ -z "$exp" ] || [ "$procs" != "$exp" ]; then
		MSG="cgroup telemetry holds '$(echo $procs)', not the exporter '$exp' alone; the supervisor is '$SUP'"
	elif [ "$(group_of "$SUP")" != /system ]; then
		MSG="supervisor $SUP is in cgroup '$(group_of "$SUP")', not /system"
	elif [ "$cpus" != 0 ] || [ "$allowed" != 0 ]; then
		MSG="cgroup telemetry on CPUs '$cpus', the exporter allowed on '$allowed'"
	elif ! avb-cgroup.sh check > "$TMP/out" 2>&1; then
		MSG="avb-cgroup.sh check: $(tail -n 3 "$TMP/out")"
	else
		MSG="cgroup telemetry: the exporter alone in it, the supervisor in /system, cpuset.cpus.effective 0, avb-cgroup.sh check exits 0"
		return 0
	fi
	return 1
}

# Every listener on the port is the exporter's, bound to usb0, on usb0's
# link-local address or TDM8_USB0_IP: never a wildcard, never eth0.
usb0_listeners() {
	local usb exp line local_ want=0 bad=
	usb=$(link_local "" usb0) || { MSG="usb0 has no link-local address"; return 2; }
	pids_of milan-telemetryd
	exp=$PIDS
	listeners
	[ -n "$LISTENERS_OK" ] || { MSG="ss failed: $(head -c 200 "$TMP/ss.err")"; return 2; }
	[ -n "$LISTENERS" ] || { MSG="no listener on port $PORT"; return 1; }
	while read -r line; do
		[ -n "$line" ] || continue
		local_=$(echo "$line" | awk '{ print $4 }')
		case "$local_" in
		"[$usb]%usb0:$PORT" | "${TDM8_USB0_IP%%/*}%usb0:$PORT") ;;
		*) bad="$bad $local_" ;;
		esac
		case "$line" in
		*"pid=$exp,"*) want=$((want + 1)) ;;
		*) bad="$bad (not the exporter's: $line)" ;;
		esac
	done <<< "$LISTENERS"
	if [ -z "$bad" ] && [ "$want" -ge 1 ]; then
		MSG="$want listener(s) on port $PORT, all the exporter's, on usb0 only: $(echo "$LISTENERS" | awk '{ printf "%s ", $4 }')"
		return 0
	fi
	[ -n "$bad" ] || bad=" none is the exporter's"
	MSG="listeners on port $PORT beside usb0's:$bad"
	return 1
}

# A page built after the call: one under 1 s old would be served again, and
# until the limiter's wait after the last build is over the answer is 429.
fresh_page() {
	local usb n=0
	usb=$(link_local "" usb0) || { MSG="usb0 has no link-local address"; return 2; }
	sleep 2
	until get_page "$usb"; do
		n=$((n + 1))
		[ "$n" -lt 8 ] && grep -q ' 429' "$TMP/err" ||
			{ MSG="GET /metrics over usb0, try $n: $(head -c 200 "$TMP/err")"; return 2; }
		sleep 3
	done
}

# The page's value of a family for a group and what follows it in the braces
group_value() { # FAMILY GROUP [LABELS]
	awk -v row="$1{group=\"$2\"${3:-}}" '$1 == row { print $2 }' "$TMP/page"
}

# The exporter, as its own user, reads the memory of all four groups, its own
# too, and says so in the row that each group always has.
memory_groups() {
	local g up missing=
	fresh_page || return
	for g in sessions system bulk telemetry; do
		up=$(group_value board_cgroup_memory_up "$g")
		[ "$up" = 1 ] && [ -n "$(group_value board_cgroup_memory_bytes "$g")" ] &&
			[ -n "$(group_value board_cgroup_memory_events_total "$g" ',event="high"')" ] &&
			[ -n "$(group_value board_cgroup_memory_events_total "$g" ',event="oom_kill"')" ] ||
			missing="$missing $g(up '$up')"
	done
	[ -z "$missing" ] || { MSG="the page lacks the memory of:$missing"; return 1; }
	MSG="the page has the memory of sessions, system, bulk and telemetry, the exporter's own"
}

# ---- the bites: the check before (it must pass), the plant, the check
# (it must fail on the planted fault, which smoke.py reads from its line), the
# restore, the check again (it must pass)
bite() { # ID PROBE PLANT RESTORE
	local id=$1 probe=$2 plant=$3 restore=$4
	check "$id" "$probe"
	if "$plant"; then step plant ok "$MSG"; else step plant fail "$MSG"; fi
	check "$id" "$probe"
	if "$restore"; then step restore ok "$MSG"; else step restore fail "$MSG"; fi
	check "$id" "$probe"
}

plant_exporter() {
	start-stop-daemon -S -b -m -p "$TMP/bite.pid" -c telemetry -x "$EXPORTER" -- -p "$PORT" ||
		{ MSG="start-stop-daemon exited $?"; return 1; }
	sleep 1
	[ -d "$PROC/$(cat "$TMP/bite.pid" 2> /dev/null)" ] || { MSG="the planted exporter is not running"; return 1; }
	MSG="milan-telemetryd started by hand, PID $(cat "$TMP/bite.pid")"
}

stop_exporter() {
	local p
	p=$(cat "$TMP/bite.pid" 2> /dev/null)
	start-stop-daemon -K -q -p "$TMP/bite.pid" || { MSG="start-stop-daemon -K exited $?"; return 1; }
	rm -f "$TMP/bite.pid"
	sleep 1
	[ ! -d "$PROC/$p" ] || { MSG="PID $p is still running"; return 1; }
	MSG="PID $p stopped"
}

plant_listener() {
	echo "$PORT stream tcp nowait root /bin/true true" > "$TMP/inetd.conf"
	inetd -f "$TMP/inetd.conf" &
	echo $! > "$TMP/inetd.pid"
	sleep 1
	[ -d "$PROC/$(cat "$TMP/inetd.pid")" ] || { MSG="inetd is not running"; return 1; }
	MSG="inetd on port $PORT, PID $(cat "$TMP/inetd.pid")"
}

stop_listener() {
	local p
	p=$(cat "$TMP/inetd.pid" 2> /dev/null)
	kill "$p" 2> /dev/null || { MSG="cannot stop inetd '$p'"; return 1; }
	wait "$p" 2> /dev/null
	rm -f "$TMP/inetd.pid" "$TMP/inetd.conf"
	MSG="inetd $p stopped"
}

delete_table() {
	MSG=$(nft delete table inet telemetry 2>&1) && MSG="nft delete table inet telemetry"
}

load_table() {
	MSG=$(nft -D TELEMETRY_PORT="$PORT" -f "$RULES" 2>&1) && MSG="nft -f $RULES"
}

insert_accept() {
	MSG=$(nft insert rule inet telemetry input meta nfproto ipv4 accept 2>&1) &&
		MSG="nft insert rule inet telemetry input meta nfproto ipv4 accept"
}

remove_accept() {
	local h
	h=$(nft -a list chain inet telemetry input 2> /dev/null |
		sed -n 's/^[[:space:]]*meta nfproto ipv4 accept # handle \([0-9]*\)$/\1/p')
	[ -n "$h" ] || { MSG="no inserted rule to delete"; return 1; }
	MSG=$(nft delete rule inet telemetry input handle "$h" 2>&1) && MSG="rule handle $h deleted"
}

# The design before the supervisor was root's: a stand-in for it, which starts
# the real exporter, both as the user telemetry.
plant_owner() {
	"$INIT" stop > "$TMP/out" 2>&1 || { MSG="S98telemetry stop: $(tail -n 1 "$TMP/out")"; return 1; }
	printf '#!/bin/sh\n%s -p %s &\nwait\n' "$EXPORTER" "$PORT" > "$TMP/telemetry-supervise"
	start-stop-daemon -S -b -m -p "$TMP/owner.pid" -c telemetry -x /bin/sh -- "$TMP/telemetry-supervise" ||
		{ MSG="start-stop-daemon exited $?"; return 1; }
	exporter_seen || { MSG="the stand-in supervisor started no exporter"; return 1; }
	MSG="a supervisor started as telemetry, PID $(cat "$TMP/owner.pid")"
}

restore_owner() {
	pids_of milan-telemetryd
	kill $PIDS "$(cat "$TMP/owner.pid")" 2> "$TMP/err" || { MSG="kill: $(cat "$TMP/err")"; return 1; }
	sleep 1
	rm -f "$TMP/owner.pid" "$TMP/telemetry-supervise"
	"$INIT" start > "$TMP/out" 2>&1 || { MSG="S98telemetry start: $(tail -n 1 "$TMP/out")"; return 1; }
	exporter_seen || { MSG="S98telemetry started no exporter"; return 1; }
	MSG="S98telemetry start"
}

# within 10 s: a start returns before the exporter runs
exporter_seen() {
	local n=0
	until pids_of milan-telemetryd && [ -n "$PIDS" ]; do
		[ "$n" -lt 50 ] || return 1
		sleep 0.2
		n=$((n + 1))
	done
}

move_supervisor() { # GROUP
	supervisor || return
	echo "$SUP" > "${CG%/*}/$1/cgroup.procs" || { MSG="cgroup $1 refuses PID $SUP"; return 1; }
	MSG="supervisor moved to cgroup $1, PID $SUP"
}
plant_group() { move_supervisor telemetry; }
restore_group() { move_supervisor system; }

group_mode() { # MODE
	MSG=$(chmod "$1" "$CG" 2>&1) && MSG="chmod $1 $CG"
}
plant_closed() { group_mode 0750; }
restore_closed() { group_mode 0755; }

case "$1" in
off)
	check a0 diag_off_state
	check a1 no_exporter
	check a2 no_listener
	check a3 no_table
	check a4 quiet_start
	check a5 still_off
	;;
bite-off) bite a1 no_exporter plant_exporter stop_exporter ;;
bite-listen) bite a2 no_listener plant_listener stop_listener ;;
diag-on)
	if avb-diag on && avb-diag enabled && [ "$(cat "$DIAG_FILE")" = DIAG=1 ]; then
		pass d1 "avb-diag on: $(cat "$DIAG_FILE")"
	else
		fail d1 "avb-diag on did not take: '$(cat "$DIAG_FILE" 2> /dev/null)'"
	fi
	sync
	;;
on)
	if net_up; then
		check b1 supervised
		check b2 expected_table
		check b3 answers_on_usb0
		check b4 dropped_on_eth0
		check b5 pinned_cgroup
		check b6 usb0_listeners
		check b7 memory_groups
	else
		fail b0 "the usb0 stand-in did not come up: $(ip -br link | tr '\n' ' ')"
	fi
	;;
bite-on) bite b2 expected_table delete_table load_table ;;
bite-rule) bite b2 expected_table insert_accept remove_accept ;;
bite-owner) bite b1 supervised plant_owner restore_owner ;;
bite-group) bite b5 pinned_cgroup plant_group restore_group ;;
bite-closed) bite b7 memory_groups plant_closed restore_closed ;;
rcs)
	[ ! -e "$R/run/rcS.failures" ] || sed 's/^/QS RCS /' "$R/run/rcS.failures"
	;;
*)
	fail usage "$0 {off|bite-off|bite-listen|diag-on|on|bite-on|bite-rule|rcs}"
	;;
esac
rm -rf "$TMP"
echo QS END
