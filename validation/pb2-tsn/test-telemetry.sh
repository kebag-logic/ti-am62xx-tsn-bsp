#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Host test of the telemetry exporter's board side (milan-linux/telemetry/init
# and avb-cgroup.sh telemetry), on a cgroup2 tree of its own and stub tools:
#
#   - avb-cgroup.sh telemetry make sets CPU 0, cpu.weight 10, memory.high
#     6 MiB, memory.max 8 MiB, memory.oom.group 0 and 8 tasks; it refuses
#     with AVB_CGROUPS=no or a controller off; remove kills what is left
#     (cgroup.kill) before it removes the group, and passes with no group;
#   - S98telemetry starts nothing with DIAG off or AVB_TELEMETRY=no; fails
#     closed, in order, without the cgroup, the nft table or a valid port;
#     starts the supervisor in the group, as user telemetry at nice 19, with
#     the port, -I, the token copied mode 0400 and usb0's IPv4 address (never
#     an IPv6 one); stop ends it by PID and removes the table and the group;
#   - telemetry-supervise waits 2, 4, 8 ... s between runs, back to 2 after a
#     run of 10 minutes, numbers the runs with -n, and SIGTERM stops it and
#     the exporter within 2 s.
#
# usage: test-telemetry.sh [BSP root]
# Exit 0 = pass, 1 = fail.

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
BSP=${1:-$(cd "$HERE/../.." && pwd)}
CGS=$BSP/br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-cgroup.sh
INIT=$BSP/milan-linux/telemetry/init/S98telemetry
SUP=$BSP/milan-linux/telemetry/init/telemetry-supervise
RULES=$BSP/milan-linux/telemetry/init/telemetry.nft
T=$(mktemp -d) && [ -n "$T" ] && [ -d "$T" ] || { echo "$0: no temporary directory (mktemp): not run" >&2; exit 1; }
trap 'chmod -R u+w "$T" 2>/dev/null; rm -rf "$T"' EXIT INT TERM
FAILS=0

ok()  { echo "  ok    $*"; }
bad() { echo "  FAIL  $*"; FAILS=$((FAILS + 1)); }

for f in "$CGS" "$INIT" "$SUP" "$RULES"; do
	[ -f "$f" ] || bad "missing $f"
done
[ "$FAILS" -eq 0 ] || exit 1

# --- Part A: avb-cgroup.sh telemetry ---
cat > "$T/rmdir" <<EOF
#!/bin/sh
echo "rmdir \$*" >> "$T/ops.log"
if [ -f "\$1/cgroup.kill" ]; then
	echo "kill \$(cat "\$1/cgroup.kill")" >> "$T/ops.log"
fi
rm -rf "\$1"
EOF
chmod +x "$T/rmdir"

# reset_cg: empty the fake procfs/cgroup tree and operation log
reset_cg() {
	rm -rf "$T/cg" "$T/proc"
	mkdir -p "$T/cg" "$T/proc"
	echo "cgroup2 $T/cg cgroup2 rw,nsdelegate 0 0" > "$T/proc/mounts"
	: > "$T/cg/cgroup.subtree_control"
	: > "$T/avb.env"
	: > "$T/ops.log"
}

# run_cg <env file> <args...>: run avb-cgroup.sh, output in $T/out
run_cg() {
	e=$1
	shift
	AVB_ENV="$e" AVB_CGROUPFS="$T/cg" AVB_PROC="$T/proc" AVB_RMDIR="$T/rmdir" \
		sh "$CGS" "$@" > "$T/out" 2>&1
}

# content_is <file> <expected>: compare one file's complete content
content_is() {
	[ -r "$1" ] && [ "$(cat "$1")" = "$2" ]
}

# say: flattened script output for a failure diagnostic
say() { tr '\n' ' ' < "$T/out"; }

reset_cg
echo "+cpuset +cpu +memory +pids" > "$T/cg/cgroup.subtree_control"
run_cg "$T/avb.env" telemetry make
rc=$?
limits=1
content_is "$T/cg/telemetry/cpuset.cpus" 0 || limits=0
content_is "$T/cg/telemetry/cpu.weight" 10 || limits=0
content_is "$T/cg/telemetry/memory.high" 6291456 || limits=0
content_is "$T/cg/telemetry/memory.max" 8388608 || limits=0
content_is "$T/cg/telemetry/memory.oom.group" 0 || limits=0
content_is "$T/cg/telemetry/pids.max" 8 || limits=0
if [ "$rc" -eq 0 ] && [ "$limits" -eq 1 ]; then
	ok "A1: telemetry make exits 0 and sets CPU, memory and pids limits"
else
	bad "A1: telemetry make exit $rc or wrong limits: $(say)"
fi

reset_cg
echo "+cpuset +cpu +memory +pids" > "$T/cg/cgroup.subtree_control"
echo AVB_CGROUPS=no > "$T/avb.env"
run_cg "$T/avb.env" telemetry make
rc=$?
if [ "$rc" -eq 1 ] && [ ! -e "$T/cg/telemetry" ]; then
	ok "A2: AVB_CGROUPS=no refuses telemetry make"
else
	bad "A2: exit $rc or group exists: $(say)"
fi

reset_cg
echo "+cpuset +cpu +pids" > "$T/cg/cgroup.subtree_control"
run_cg "$T/avb.env" telemetry make
rc=$?
if [ "$rc" -eq 1 ] && [ ! -e "$T/cg/telemetry" ]; then
	ok "A3: a missing memory controller refuses telemetry make"
else
	bad "A3: exit $rc or group exists: $(say)"
fi

reset_cg
echo "+cpuset +cpu +memory +pids" > "$T/cg/cgroup.subtree_control"
run_cg "$T/avb.env" telemetry make
make_rc=$?
echo 4321 > "$T/cg/telemetry/cgroup.procs" 2>/dev/null
run_cg "$T/avb.env" telemetry remove
rc=$?
if [ "$make_rc" -eq 0 ] && [ "$rc" -eq 0 ] && [ ! -e "$T/cg/telemetry" ] &&
   grep -qx 'kill 1' "$T/ops.log"; then
	ok "A4: telemetry remove kills group members before removal"
else
	bad "A4: make $make_rc, remove $rc, ops $(tr '\n' ';' < "$T/ops.log")"
fi

reset_cg
run_cg "$T/avb.env" telemetry remove
rc=$?
if [ "$rc" -eq 0 ]; then
	ok "A5: removing an absent telemetry group exits 0"
else
	bad "A5: exit $rc: $(say)"
fi

reset_cg
run_cg "$T/avb.env" telemetry bogus
rc=$?
if [ "$rc" -eq 2 ]; then
	ok "A6: telemetry bogus exits 2"
else
	bad "A6: exit $rc, not 2: $(say)"
fi

# --- Part B: S98telemetry with stubbed helpers ---
mkdir -p "$T/bin"
cat > "$T/bin/avb-diag" <<EOF
#!/bin/sh
echo "avb-diag \$*" >> "$T/ops.log"
[ -e "$T/diag-on" ]
EOF
cat > "$T/bin/cgroup" <<EOF
#!/bin/sh
echo "cgroup \$*" >> "$T/ops.log"
if [ "\${1:-}" = telemetry ] && [ "\${2:-}" = make ] && [ -e "$T/cgroup-fails" ]; then
	exit 1
fi
if [ "\${1:-}" = exec-required ]; then
	shift 2
	exec "\$@"
fi
exit 0
EOF
cat > "$T/bin/nft" <<EOF
#!/bin/sh
echo "nft \$*" >> "$T/ops.log"
if [ -e "$T/nft-fails" ]; then
	for a in "\$@"; do
		[ "\$a" != -f ] || exit 1
	done
fi
exit 0
EOF
cat > "$T/bin/chrt" <<EOF
#!/bin/sh
echo "chrt \$*" >> "$T/ops.log"
if [ "\${1:-}" = -o ] && [ "\${2:-}" = 0 ]; then
	shift 2
	exec "\$@"
fi
exit 0
EOF
cat > "$T/bin/ssd" <<EOF
#!/bin/sh
echo "ssd \$*" >> "$T/ops.log"
pidfile=
while [ "\$#" -gt 0 ] && [ "\$1" != -- ]; do
	if [ "\$1" = -p ]; then
		pidfile="\$2"
		shift 2
	else
		shift
	fi
done
sleep 30 </dev/null >/dev/null 2>&1 &
p=\$!
printf '%s\n' "\$p" > "\$pidfile" || exit 1
exit 0
EOF
cat > "$T/bin/chown" <<EOF
#!/bin/sh
echo "chown \$*" >> "$T/ops.log"
exit 0
EOF
for stub in avb-diag cgroup nft chrt ssd chown; do
	chmod +x "$T/bin/$stub"
done

# reset_s98: clear per-case flags, environment, output and runtime state
reset_s98() {
	rm -rf "$T/run"
	rm -f "$T/token" "$T/diag-on" "$T/cgroup-fails" "$T/nft-fails"
	: > "$T/s98.env"
	: > "$T/ops.log"
}

# run_s98 <args...>: run S98telemetry with all host paths redirected
run_s98() {
	AVB_ENV="$T/s98.env" AVB_DIAG_BIN="$T/bin/avb-diag" \
	AVB_CGROUP_HELPER="$T/bin/cgroup" TELEMETRY_NFT="$T/bin/nft" \
	TELEMETRY_RULES="$RULES" TELEMETRY_SUPERVISE=/usr/sbin/telemetry-supervise \
	TELEMETRY_SSD="$T/bin/ssd" TELEMETRY_CHRT="$T/bin/chrt" \
	TELEMETRY_CHOWN="$T/bin/chown" TELEMETRY_RUN="$T/run" \
	TELEMETRY_TOKEN="$T/token" sh "$INIT" "$@" > "$T/out" 2>&1
}

# no_service_lines: no cgroup, nft or ssd operation was recorded
no_service_lines() {
	! grep -q '^cgroup ' "$T/ops.log" &&
	! grep -q '^nft ' "$T/ops.log" &&
	! grep -q '^ssd ' "$T/ops.log"
}

# pid_alive <pid>: whether the process exists and is not a zombie
pid_alive() {
	[ -n "${1:-}" ] || return 1
	kill -0 "$1" 2>/dev/null || return 1
	if [ -r "/proc/$1/stat" ]; then
		state=$(sed -n 's/.*) \(.\)/\1/p' "/proc/$1/stat" 2>/dev/null)
		[ -n "$state" ] || return 1
		[ "$state" != Z ] || return 1
	fi
	return 0
}

# pid_is_sleep <pid>: whether a live, non-zombie process is sleep
pid_is_sleep() {
	pid_alive "$1" || return 1
	[ -r "/proc/$1/comm" ] || return 1
	comm=$(cat "/proc/$1/comm" 2>/dev/null)
	[ "$comm" = sleep ]
}

# cleanup_s98: kill and forget a supervisor started by the ssd stub
cleanup_s98() {
	p=
	if [ -r "$T/run/supervise.pid" ]; then
		p=$(cat "$T/run/supervise.pid")
		kill "$p" 2>/dev/null
	fi
	n=0
	while pid_alive "$p" && [ "$n" -lt 20 ]; do
		sleep 0.1
		n=$((n + 1))
	done
	rm -f "$T/run/supervise.pid" "$T/run/token"
}

# cleanup_all: leave no stubbed supervisor or exporter behind
cleanup_all() {
	cleanup_s98
	for f in "$T/supervisor.pid" "$T/exporter.pid"; do
		if [ -r "$f" ]; then
			p=$(cat "$f")
			kill "$p" 2>/dev/null
		fi
	done
}
trap 'cleanup_all; exit 1' INT TERM

# before <file> <first> <second>: ordered text; =prefix requires a whole line
before() {
	awk -v a="$2" -v b="$3" '
		function has_text(s, v) {
			return substr(v, 1, 1) == "=" ? s == substr(v, 2) : index(s, v)
		}
		has_text($0, a) && !x { x = NR }
		has_text($0, b) && !y { y = NR }
		END { exit !(x && y && x < y) }
	' "$1"
}

reset_s98
run_s98 start
rc=$?
if [ "$rc" -eq 0 ] && no_service_lines && grep -q 'diagnostics off' "$T/out"; then
	ok "B1: diagnostics off starts nothing"
else
	bad "B1: exit $rc, output $(say), ops $(tr '\n' ';' < "$T/ops.log")"
fi

reset_s98
: > "$T/diag-on"
echo AVB_TELEMETRY=no > "$T/s98.env"
run_s98 start
rc=$?
if [ "$rc" -eq 0 ] && no_service_lines; then
	ok "B2: AVB_TELEMETRY=no starts nothing with diagnostics on"
else
	bad "B2: exit $rc, ops $(tr '\n' ';' < "$T/ops.log")"
fi

reset_s98
: > "$T/diag-on"
: > "$T/cgroup-fails"
run_s98 start
rc=$?
if [ "$rc" -eq 1 ] && grep -qx 'cgroup telemetry make' "$T/ops.log" &&
   ! grep -q '^nft ' "$T/ops.log" && ! grep -q '^ssd ' "$T/ops.log"; then
	ok "B3: cgroup failure stops before nft and supervisor startup"
else
	bad "B3: exit $rc, ops $(tr '\n' ';' < "$T/ops.log")"
fi

reset_s98
: > "$T/diag-on"
: > "$T/nft-fails"
run_s98 start
rc=$?
printf '%s\n' "nft -D TELEMETRY_PORT=9101 -f $RULES" \
	'nft delete table inet telemetry' 'cgroup telemetry remove' > "$T/want-b4"
tail -n 3 "$T/ops.log" > "$T/got-b4"
if [ "$rc" -eq 1 ] && cmp -s "$T/want-b4" "$T/got-b4" &&
   ! grep -q '^ssd ' "$T/ops.log" &&
   ! grep -q '^cgroup exec-required ' "$T/ops.log" &&
   ! grep -q '^chrt ' "$T/ops.log"; then
	ok "B4: nft failure removes the telemetry cgroup and starts no supervisor"
else
	bad "B4: exit $rc, ops $(tr '\n' ';' < "$T/ops.log")"
fi

reset_s98
: > "$T/diag-on"
echo AVB_TELEMETRY_PORT=99999 > "$T/s98.env"
run_s98 start
rc=$?
if [ "$rc" -eq 1 ] && ! grep -q '^cgroup ' "$T/ops.log"; then
	ok "B5: an invalid port is rejected before cgroup setup"
else
	bad "B5: exit $rc, ops $(tr '\n' ';' < "$T/ops.log")"
fi

reset_s98
: > "$T/diag-on"
run_s98 start
rc=$?
p=
[ ! -r "$T/run/supervise.pid" ] || p=$(cat "$T/run/supervise.pid")
want="ssd -S -b -m -p $T/run/supervise.pid -c telemetry -N 19 -x /usr/sbin/telemetry-supervise -- -p 9101"
nftline="nft -D TELEMETRY_PORT=9101 -f $RULES"
order=0
if before "$T/ops.log" 'cgroup telemetry make' "$nftline" &&
   before "$T/ops.log" "$nftline" 'cgroup exec-required telemetry' &&
   before "$T/ops.log" 'cgroup exec-required telemetry' "=$want"; then
	order=1
fi
if [ "$rc" -eq 0 ] && [ "$order" -eq 1 ] && grep -qxF "$want" "$T/ops.log" &&
   [ -n "$p" ] && pid_is_sleep "$p"; then
	ok "B6: default start orders cgroup, nft and supervisor and leaves a live sleep PID"
else
	bad "B6: exit $rc, order $order, pid '$p', output $(say), ops $(tr '\n' ';' < "$T/ops.log")"
fi

# B7 continues B6's supervisor; only the operation log is reset.
: > "$T/ops.log"
p=
[ ! -r "$T/run/supervise.pid" ] || p=$(cat "$T/run/supervise.pid")
run_s98 status
status_rc=$?
run_s98 stop
stop_rc=$?
if [ "$status_rc" -eq 0 ] && [ "$stop_rc" -eq 0 ] && [ -n "$p" ] &&
   ! pid_alive "$p" && [ ! -e "$T/run/supervise.pid" ] &&
   before "$T/ops.log" 'nft delete table inet telemetry' 'cgroup telemetry remove'; then
	ok "B7: status runs and stop kills the supervisor and removes both guards"
else
	bad "B7: status $status_rc, stop $stop_rc, pid '$p', ops $(tr '\n' ';' < "$T/ops.log")"
fi
cleanup_s98

reset_s98
: > "$T/diag-on"
cat > "$T/s98.env" <<EOF
AVB_TELEMETRY_IDENTITY=1
TDM8_USB0_IP=192.0.2.7/24
EOF
printf '%s' abc > "$T/token"
run_s98 start
rc=$?
ssd_line=$(grep '^ssd ' "$T/ops.log" | tail -n 1)
suffix="-- -p 9101 -I -t $T/run/token -a 192.0.2.7"
suffix_state=0
case "$ssd_line" in
*"$suffix") suffix_state=1 ;;
esac
mode=
token_content=
if [ -r "$T/run/token" ]; then
	mode=$(ls -l "$T/run/token" | cut -c1-10)
	token_content=$(cat "$T/run/token")
fi
run_s98 stop
stop_rc=$?
cleanup_s98
if [ "$rc" -eq 0 ] && [ "$suffix_state" -eq 1 ] &&
   [ "$token_content" = abc ] && [ "$mode" = '-r--------' ] && [ "$stop_rc" -eq 0 ]; then
	ok "B8: identity, IPv4 listener and a mode-400 token reach the exporter"
else
	bad "B8: start $rc, stop $stop_rc, mode '$mode', ssd '$ssd_line'"
fi

reset_s98
: > "$T/diag-on"
echo TDM8_USB0_IP=fd00::1/64 > "$T/s98.env"
run_s98 start
rc=$?
ssd_line=$(grep '^ssd ' "$T/ops.log" | tail -n 1)
want="ssd -S -b -m -p $T/run/supervise.pid -c telemetry -N 19 -x /usr/sbin/telemetry-supervise -- -p 9101"
address_state=1
case " $ssd_line " in
*" -a "*) address_state=0 ;;
esac
run_s98 stop
stop_rc=$?
cleanup_s98
if [ "$rc" -eq 0 ] && [ "$stop_rc" -eq 0 ] && [ "$address_state" -eq 1 ] &&
   grep -qxF "$want" "$T/ops.log"; then
	ok "B9: an IPv6 usb0 address adds no exporter listener address"
else
	bad "B9: start $rc, stop $stop_rc, ssd '$ssd_line'"
fi

reset_s98
run_s98 status
rc=$?
if [ "$rc" -eq 3 ] && grep -q 'not running' "$T/out"; then
	ok "B10: status with nothing running exits 3 and reports not running"
else
	bad "B10: exit $rc, not 3: $(say)"
fi

# --- Part C: telemetry-supervise ---
cat > "$T/fake-exporter" <<EOF
#!/bin/sh
echo "run \$*" >> "$T/sup.log"
n=\$(cat "$T/runs")
n=\$((n + 1))
echo "\$n" > "$T/runs"
if [ "\$n" -eq 4 ]; then
	echo "800.00 0.00" > "$T/uptime"
	exit 1
fi
if [ "\$n" -eq 9 ]; then
	echo "\$\$" > "$T/exporter.pid"
	: > "$T/stop-now"
	exec sleep 30
fi
exit 1
EOF
cat > "$T/bin/fakesleep" <<EOF
#!/bin/sh
echo "sleep \$1" >> "$T/sup.log"
exit 0
EOF
cat > "$T/bin/fakelogger" <<EOF
#!/bin/sh
exit 0
EOF
chmod +x "$T/fake-exporter" "$T/bin/fakesleep" "$T/bin/fakelogger"

: > "$T/sup.log"
echo 0 > "$T/runs"
echo "100.00 0.00" > "$T/uptime"
rm -f "$T/stop-now" "$T/exporter.pid" "$T/supervisor.pid"
(
	export TELEMETRY_BIN="$T/fake-exporter" TELEMETRY_UPTIME="$T/uptime" \
		TELEMETRY_SLEEP="$T/bin/fakesleep" TELEMETRY_LOGGER="$T/bin/fakelogger"
	exec sh "$SUP" -p 9101
) > "$T/sup.out" 2>&1 &
sup=$!
echo "$sup" > "$T/supervisor.pid"
n=0
while [ ! -e "$T/stop-now" ] && [ "$n" -lt 100 ]; do
	sleep 0.1
	n=$((n + 1))
done
ready=0
n=0
while [ "$n" -lt 20 ]; do
	exp=
	[ ! -r "$T/exporter.pid" ] || exp=$(cat "$T/exporter.pid")
	if [ -e "$T/stop-now" ] && [ -n "$exp" ] &&
	   pid_is_sleep "$exp" && pid_alive "$sup"; then
		ready=1
		break
	fi
	sleep 0.1
	n=$((n + 1))
done
kill -TERM "$sup" 2>/dev/null
n=0
while [ "$n" -lt 20 ]; do
	if ! pid_alive "$sup"; then
		if [ -z "$exp" ] || ! pid_alive "$exp"; then
			break
		fi
	fi
	sleep 0.1
	n=$((n + 1))
done
if ! pid_alive "$sup"; then
	wait "$sup" 2>/dev/null
fi
c1_state=0
if [ "$ready" -eq 1 ] && [ -e "$T/stop-now" ] && [ -n "$exp" ] &&
   ! kill -0 "$sup" 2>/dev/null && ! kill -0 "$exp" 2>/dev/null; then
	c1_state=1
fi
if [ "$c1_state" -eq 1 ]; then
	ok "C1: SIGTERM stops the supervisor and its sleeping exporter within 2 s"
else
	kill -KILL "$sup" 2>/dev/null
	[ -z "$exp" ] || kill -KILL "$exp" 2>/dev/null
	wait "$sup" 2>/dev/null
	bad "C1: supervisor '$sup', exporter '$exp', stop-now $([ -e "$T/stop-now" ] && echo yes || echo no)"
fi
rm -f "$T/supervisor.pid" "$T/exporter.pid"
sup=
exp=

cat > "$T/want-sleeps" <<'EOF'
sleep 2
sleep 4
sleep 8
sleep 2
sleep 4
sleep 8
sleep 16
sleep 32
EOF
grep '^sleep ' "$T/sup.log" > "$T/got-sleeps"
if cmp -s "$T/want-sleeps" "$T/got-sleeps"; then
	ok "C2: restart waits are 2,4,8 then reset to 2 after a healthy run"
else
	bad "C2: sleeps $(tr '\n' ';' < "$T/got-sleeps")"
fi

: > "$T/want-runs"
i=0
while [ "$i" -le 8 ]; do
	echo "run -p 9101 -n $i" >> "$T/want-runs"
	i=$((i + 1))
done
grep '^run ' "$T/sup.log" > "$T/got-runs"
if cmp -s "$T/want-runs" "$T/got-runs"; then
	ok "C3: nine exporter runs are numbered -n 0 through -n 8"
else
	bad "C3: runs $(tr '\n' ';' < "$T/got-runs")"
fi

# C4 and C5 stand in for a cgroup OOM. The kernel's OOM kill is a SIGKILL
# of the task with the highest score, so a kill -9 of the exporter is that
# event; the score check shows the kernel would pick the exporter.
cat > "$T/oom-exporter" <<EOF
#!/bin/sh
echo "run \$*" >> "$T/oom.log"
n=\$(cat "$T/oom-runs")
n=\$((n + 1))
echo "\$n" > "$T/oom-runs"
echo "\$\$" > "$T/oom-exporter-\$n.pid"
exec sleep 30
EOF
cat > "$T/bin/oomlogger" <<EOF
#!/bin/sh
echo "log \$*" >> "$T/oom.log"
EOF
chmod +x "$T/oom-exporter" "$T/bin/oomlogger"

# wait_file <path>: up to 5 s for a file to appear; prints its content
wait_file() {
	n=0
	while [ ! -s "$1" ] && [ "$n" -lt 50 ]; do
		sleep 0.1
		n=$((n + 1))
	done
	[ ! -s "$1" ] || cat "$1"
}

: > "$T/oom.log"
echo 0 > "$T/oom-runs"
echo "100.00 0.00" > "$T/uptime"
rm -f "$T"/oom-exporter-*.pid
(
	export TELEMETRY_BIN="$T/oom-exporter" TELEMETRY_UPTIME="$T/uptime" \
		TELEMETRY_SLEEP="$T/bin/fakesleep" TELEMETRY_LOGGER="$T/bin/oomlogger"
	exec sh "$SUP" -p 9101
) > "$T/sup.out" 2>&1 &
sup=$!
echo "$sup" > "$T/supervisor.pid"
first=$(wait_file "$T/oom-exporter-1.pid")
[ -z "$first" ] || echo "$first" > "$T/exporter.pid"
first_score=
[ -z "$first" ] || first_score=$(cat "/proc/$first/oom_score_adj" 2>/dev/null)
sup_score=$(cat "/proc/$sup/oom_score_adj" 2>/dev/null)
[ -z "$first" ] || kill -KILL "$first" 2>/dev/null
second=$(wait_file "$T/oom-exporter-2.pid")
[ -z "$second" ] || echo "$second" > "$T/exporter.pid"
if [ -n "$first" ] && [ -n "$second" ] && [ "$second" != "$first" ] &&
   pid_alive "$sup" && pid_is_sleep "$second" &&
   grep -qx 'run -p 9101 -n 1' "$T/oom.log" &&
   grep -q '^log -t milan-telemetry exporter exited (137)' "$T/oom.log"; then
	ok "C4: after a kill -9 of the exporter the supervisor lives and starts run -n 1"
else
	bad "C4: supervisor '$sup' alive $(pid_alive "$sup" && echo yes || echo no), exporters '$first' then '$second', log $(tr '\n' ';' < "$T/oom.log")"
fi
if [ "$first_score" = 1000 ] && [ -n "$sup_score" ] && [ "$sup_score" != 1000 ]; then
	ok "C5: the exporter's oom_score_adj is 1000, the supervisor keeps $sup_score"
else
	bad "C5: exporter oom_score_adj '$first_score', supervisor '$sup_score'"
fi
kill -TERM "$sup" 2>/dev/null
n=0
while { pid_alive "$sup" || pid_alive "$second"; } && [ "$n" -lt 20 ]; do
	sleep 0.1
	n=$((n + 1))
done
wait "$sup" 2>/dev/null

cleanup_all

[ "$FAILS" -eq 0 ] || exit 1
exit 0
