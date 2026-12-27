#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Host test of the telemetry exporter's board side (milan-linux/telemetry/init
# and avb-cgroup.sh telemetry), on a cgroup2 tree of its own and stub tools:
#
#   - avb-cgroup.sh telemetry make sets CPU 0, cpu.weight 10, memory.high
#     6 MiB, memory.max 8 MiB, memory.oom.group 0 and 8 tasks; it refuses
#     with AVB_CGROUPS=no, a controller off or a limit refused, and leaves no
#     group then; remove sends SIGTERM to each task, then cgroup.kill, even
#     when the procs file reads with no size, removes the group, fails when
#     it stays, and passes with no group; running is root's supervisor in the
#     system group; exec runs in the group on CPU 0 or not at all; a group
#     is made readable to the exporter's user under any umask;
#   - S98telemetry starts nothing with neither DIAG nor AVB_MEDIA_TELEMETRY
#     on, or with AVB_TELEMETRY=no; fails
#     closed, in order, without a valid port, an installed exporter, the
#     cgroup, the nft table, a usable token of at most 255 bytes or a
#     supervisor seen running, and undoes what it made; starts the
#     supervisor in the system group at nice 19, with the port, -I, the token
#     root's and read by the group (0440) and usb0's IPv4 address (never an
#     IPv6 one); stop ends the supervisor, then the group's tasks, never a
#     process that a stale PID file names, then removes the table, and fails
#     keeping the table when the supervisor or the group stays; start ends an
#     orphaned exporter first; status fails without the table;
#   - with AVB_MEDIA_TELEMETRY_SAVE=ram or card it starts avb-tm-save too, in
#     the system group at nice 19, and stop ends it; never with DIAG on, nor
#     without AVB_MEDIA_TELEMETRY=1; the exporter runs without it all the same;
#   - telemetry-supervise runs the exporter in its group as user telemetry at
#     nice 19, waits 2, 4, 8 ... s between runs, back to 2 after a run of 10
#     minutes, numbers the runs with -n, makes the group again for each run,
#     never runs the exporter without one, kills an exporter that falls
#     silent, leaves one that beats alone, and ends within 2 s on SIGTERM.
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
[ ! -e "$T/rmdir-fails" ] || exit 1
if [ -f "\$1/cgroup.kill" ]; then
	echo "kill \$(cat "\$1/cgroup.kill")" >> "$T/ops.log"
fi
rm -rf "\$1"
EOF
# kill records the signal it would send: the fake group's PIDs are not real
printf '#!/bin/sh\necho "signal $*" >> "%s/ops.log"\n' "$T" > "$T/kill"
chmod +x "$T/rmdir" "$T/kill"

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
	AVB_ENV="$e" AVB_CGROUPFS="$T/cg" AVB_PROC="$T/proc" AVB_RMDIR="$T/rmdir" AVB_KILL="$T/kill" \
		AVB_SELF=302 sh "$CGS" "$@" > "$T/out" 2>&1
}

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
   before "$T/ops.log" '=signal 4321' '=kill 1'; then
	ok "A4: telemetry remove sends SIGTERM, then kills group members before removal"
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

# A7: an orphan in a group whose procs file has no size, as a virtual file
# never has: remove still sends cgroup.kill
reset_cg
echo "+cpuset +cpu +memory +pids" > "$T/cg/cgroup.subtree_control"
run_cg "$T/avb.env" telemetry make
ln -sf /proc/sys/kernel/pid_max "$T/cg/telemetry/cgroup.procs"
run_cg "$T/avb.env" telemetry remove
rc=$?
if [ "$rc" -eq 0 ] && [ ! -e "$T/cg/telemetry" ] && grep -qx 'kill 1' "$T/ops.log"; then
	ok "A7: remove kills a group whose procs file reads with no size"
else
	bad "A7: remove $rc, ops $(tr '\n' ';' < "$T/ops.log")"
fi

# A8: a group that will not go: remove fails and says what is left
reset_cg
echo "+cpuset +cpu +memory +pids" > "$T/cg/cgroup.subtree_control"
run_cg "$T/avb.env" telemetry make
echo 4321 > "$T/cg/telemetry/cgroup.procs"
: > "$T/rmdir-fails"
run_cg "$T/avb.env" telemetry remove
rc=$?
rm -f "$T/rmdir-fails"
if [ "$rc" -eq 1 ] && grep -q 'telemetry not removed, tasks left: 4321' "$T/out" &&
   grep -qx 'signal 4321' "$T/ops.log"; then
	ok "A8: a group that is not removed fails remove, its tasks named"
else
	bad "A8: remove $rc: $(say)"
fi

# A9: a limit or the CPUs the kernel refuses: make fails and leaves no group
# (a folder where the value would go refuses the write)
refused_case() { # <file the kernel refuses> <what>
	reset_cg
	echo "+cpuset +cpu +memory +pids" > "$T/cg/cgroup.subtree_control"
	mkdir -p "$T/cg/telemetry/$1"
	run_cg "$T/avb.env" telemetry make
	rc=$?
	if [ "$rc" -eq 1 ] && [ ! -e "$T/cg/telemetry" ]; then
		ok "A9: $2 fails make and leaves no group"
	else
		bad "A9: $2: make $rc, group $([ -e "$T/cg/telemetry" ] && echo left || echo gone): $(say)"
	fi
}
refused_case cpu.weight "a refused limit"
refused_case cpuset.cpus "a refusal of its CPUs"

# A10: running is the PID the PID file names, the supervisor, root's, in the
# system group: not any task, and not one that only took the supervisor's name
running_case() { # <comm> <cgroup> <uid> <exit> <what>: PID 801 as the kernel would show it
	reset_cg
	mkdir -p "$T/proc/801"
	echo "$1" > "$T/proc/801/comm"
	echo "0::$2" > "$T/proc/801/cgroup"
	printf 'Uid:\t%s\t%s\t%s\t%s\n' "$3" "$3" "$3" "$3" > "$T/proc/801/status"
	run_cg "$T/avb.env" telemetry running 801
	rc=$?
	if [ "$rc" -eq "$4" ]; then
		ok "A10: running, $5: exit $rc"
	else
		bad "A10: running, $5: exit $rc, not $4: $(say)"
	fi
}
running_case telemetry-super /system 0 0 "root's supervisor in system"
running_case milan-telemetry /telemetry 990 1 "the exporter's PID"
running_case telemetry-super /telemetry 990 1 "a task of the exporter's user under the supervisor's name"
running_case telemetry-super /system 990 1 "a task of the exporter's user in system under the supervisor's name"
running_case telemetry-super /sessions 0 1 "a supervisor started by hand in a login"
running_case sshd /system 0 1 "another daemon that took the PID"
run_cg "$T/avb.env" telemetry running
rc=$?
if [ "$rc" -eq 1 ]; then
	ok "A10: running with no PID: false"
else
	bad "A10: running with no PID: exit $rc"
fi
# with no such process (a first start), running is false and says nothing
reset_cg
run_cg "$T/avb.env" telemetry running 801
rc=$?
if [ "$rc" -eq 1 ] && [ ! -s "$T/out" ]; then
	ok "A10: running with no such process: false, nothing on stderr"
else
	bad "A10: running with no such process: exit $rc: $(say)"
fi

# A11: exec runs in the group on CPU 0 or not at all, whatever the profile
# says by the time it runs. This process (302) as the kernel would show it.
exec_case() { # <profile> <its cgroup> <its CPUs> <exit> <what>
	reset_cg
	echo "+cpuset +cpu +memory +pids" > "$T/cg/cgroup.subtree_control"
	run_cg "$T/avb.env" telemetry make
	mkdir -p "$T/proc/302"
	echo "0::$2" > "$T/proc/302/cgroup"
	printf 'Cpus_allowed_list:\t%s\n' "$3" > "$T/proc/302/status"
	run_cg "$1" telemetry exec sh -c 'echo ran'
	got=$?
	ran=no
	! grep -qx ran "$T/out" || ran=yes
	want_ran=no
	[ "$4" -ne 0 ] || want_ran=yes
	if [ "$got" -eq "$4" ] && [ "$ran" = "$want_ran" ]; then
		ok "A11: exec $5: exit $got, the command ran: $ran"
	else
		bad "A11: exec $5: exit $got, not $4, the command ran: $ran: $(say)"
	fi
}
echo AVB_CGROUPS=no > "$T/avb-no.env"
exec_case "$T/avb.env" /telemetry 0 0 "placed on CPU 0"
exec_case "$T/avb-no.env" /telemetry 0 1 "with AVB_CGROUPS=no since make"
exec_case "$T/avb.env" / 0 1 "with a move that did not hold"
exec_case "$T/avb.env" /telemetry 0-3 1 "on CPUs 0-3"

# A12: S98telemetry's umask, which the supervisor inherits, closes no group to
# the exporter's user, who shows the group's memory on the page
reset_cg
echo "+cpuset +cpu +memory +pids" > "$T/cg/cgroup.subtree_control"
(umask 027; run_cg "$T/avb.env" telemetry make)
rc=$?
mode=$(stat -c %a "$T/cg/telemetry" 2>/dev/null)
if [ "$rc" -eq 0 ] && [ "$mode" = 755 ]; then
	ok "A12: make under umask 027 leaves the group open to read: mode $mode"
else
	bad "A12: make under umask 027: exit $rc, the group's mode '$mode', not 755: $(say)"
fi

# --- Part B: S98telemetry with stubbed helpers ---
# The cgroup stub keeps the exporter's group as a list of PIDs (group.procs):
# remove kills them, and records a supervisor that still lives; running asks
# whether the supervisor (group-supervisor) lives.
mkdir -p "$T/bin"
cat > "$T/bin/avb-diag" <<EOF
#!/bin/sh
echo "avb-diag \$*" >> "$T/ops.log"
[ -e "$T/diag-on" ]
EOF
cat > "$T/bin/cgroup" <<EOF
#!/bin/sh
echo "cgroup \$*" >> "$T/ops.log"
alive() {
	[ -n "\$1" ] && kill -0 "\$1" 2>/dev/null &&
		[ "\$(sed -n 's/.*) \\(.\\).*/\\1/p' "/proc/\$1/stat" 2>/dev/null)" != Z ]
}
case "\${1:-} \${2:-}" in
"telemetry make")
	[ ! -e "$T/cgroup-fails" ] || exit 1
	;;
"telemetry remove")
	[ ! -e "$T/remove-fails" ] || exit 1
	! alive "\$(cat "$T/group-supervisor" 2>/dev/null)" || echo "supervisor still alive" >> "$T/ops.log"
	for p in \$(cat "$T/group.procs" 2>/dev/null); do
		kill "\$p" 2>/dev/null
	done
	: > "$T/group.procs"
	;;
"telemetry running")
	# the PID S98 asks about must be the one the launch wrote
	[ "\${3:-}" = "\$(cat "$T/group-supervisor" 2>/dev/null)" ] && alive "\$3"
	exit
	;;
"exec-required system")
	shift 2
	exec "\$@"
	;;
esac
exit 0
EOF
# nft keeps the table as a file (nft-table): -f loads it, delete removes it
# (unless nft-delete-fails), list tables shows it (fails with nft-list-fails)
cat > "$T/bin/nft" <<EOF
#!/bin/sh
echo "nft \$*" >> "$T/ops.log"
case "\$*" in
"list tables")
	[ ! -e "$T/nft-list-fails" ] || exit 1
	[ ! -e "$T/nft-table" ] || echo "table inet telemetry"
	exit 0
	;;
"delete table inet telemetry")
	[ ! -e "$T/nft-delete-fails" ] && [ -e "$T/nft-table" ] || exit 1
	rm -f "$T/nft-table"
	exit 0
	;;
esac
for a in "\$@"; do
	[ "\$a" != -f ] || [ ! -e "$T/nft-fails" ] || exit 1
	[ "\$a" != list ] || [ ! -e "$T/nft-no-table" ] || exit 1
done
case " \$* " in *" -f "*) : > "$T/nft-table" ;; esac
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
# start-stop-daemon -b: a sleep stands in for the supervisor, and another for
# its exporter, in the group.
# With ssd-no-supervisor it returns 0 and starts nothing, as busybox's does
# when the program it forked cannot run.
cat > "$T/bin/ssd" <<EOF
#!/bin/sh
echo "ssd \$*" >> "$T/ops.log"
pidfile= program=
while [ "\$#" -gt 0 ] && [ "\$1" != -- ]; do
	case "\$1" in
	-p) pidfile="\$2"; shift ;;
	-x) program="\$2"; shift ;;
	esac
	shift
done
if [ "\$program" = "$T/bin/avb-tm-save" ]; then
	[ ! -e "$T/saver-fails" ] || exit 1
	[ ! -e "$T/busy-saver" ] || seconds=\$(cat "$T/busy-saver")
	[ -z "\${seconds:-}" ] || trap '' TERM
	{
		"\$program" "\${seconds:-30}" &
		echo "\$!" > "\$pidfile"
		echo "\$!" >> "$T/savers"
		wait "\$!" && echo "\$!" >> "$T/savers-ended"
	} </dev/null >/dev/null 2>&1 &
	until [ -s "\$pidfile" ]; do sleep 0.05; done
	exit 0
fi
[ ! -e "$T/ssd-no-supervisor" ] || exit 0
sleep 30 </dev/null >/dev/null 2>&1 &
echo "\$!" >> "$T/group.procs"
if [ -e "$T/deaf-supervisor" ]; then
	(trap '' TERM; exec sleep 30) </dev/null >/dev/null 2>&1 &
else
	sleep 30 </dev/null >/dev/null 2>&1 &
fi
p=\$!
printf '%s\n' "\$p" > "\$pidfile" || exit 1
echo "\$p" > "$T/group-supervisor"
exit 0
EOF
cat > "$T/bin/chown" <<EOF
#!/bin/sh
echo "chown \$*" >> "$T/ops.log"
exit 0
EOF
# a copy that runs out of room: three bytes written, then a failure
cat > "$T/bin/dd-full" <<EOF
#!/bin/sh
for a in "\$@"; do
	case "\$a" in of=*) printf abc > "\${a#of=}" ;; esac
done
exit 1
EOF
# avb-tm-save is a program, which its own path in /proc tells: sleep's, under its name
cp "$(command -v sleep)" "$T/bin/avb-tm-save"
# mount: the table it changes is a file too
cat > "$T/bin/mount" <<EOF
#!/bin/sh
echo "mount \$*" >> "$T/ops.log"
[ ! -e "$T/mount-fails" ] || exit 1
for a in "\$@"; do last=\$a; done
echo "tmpfs \$last tmpfs rw 0 0" >> "$T/mounts"
EOF
# the two programs S98 checks are installed; never run here
printf '#!/bin/sh\nexit 0\n' > "$T/bin/telemetry-supervise"
printf '#!/bin/sh\nexit 0\n' > "$T/bin/milan-telemetryd"
for stub in avb-diag cgroup nft chrt ssd chown mount dd-full telemetry-supervise milan-telemetryd; do
	chmod +x "$T/bin/$stub"
done

# pid_alive <pid>: whether the process exists and is not a zombie
pid_alive() {
	[ -n "${1:-}" ] || return 1
	kill -0 "$1" 2>/dev/null || return 1
	if [ -r "/proc/$1/stat" ]; then
		state=$(sed -n 's/.*) \(.\).*/\1/p' "/proc/$1/stat" 2>/dev/null)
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

# wait_gone <pid>: up to 2 s for it to end; whether it did
wait_gone() {
	n=0
	while pid_alive "$1" && [ "$n" -lt 20 ]; do
		sleep 0.1
		n=$((n + 1))
	done
	! pid_alive "$1"
}

# cleanup_s98: end every stand-in a case started
cleanup_s98() {
	for p in $(cat "$T/group.procs" "$T/group-supervisor" "$T/savers" 2>/dev/null) ${UNRELATED:-}; do
		kill "$p" 2>/dev/null
		wait_gone "$p" || kill -KILL "$p" 2>/dev/null
	done
	UNRELATED=
	: > "$T/group.procs"
	: > "$T/savers"
}

# cleanup_all: leave no stubbed supervisor or exporter behind
cleanup_all() {
	# PIDs of the bystander's namespace: here they name other tasks
	[ ! -e "$T/in-namespace" ] || rm -f "$T/sup.group"
	cleanup_s98
	for p in $(cat "$T/supervisor.pid" "$T/sup.group" 2>/dev/null); do
		kill -KILL "$p" 2>/dev/null
	done
}
trap 'cleanup_all; exit 1' INT TERM

# reset_s98: clear per-case flags, environment, output and runtime state
reset_s98() {
	cleanup_s98
	rm -rf "$T/run" "$T/token"
	rm -f "$T/diag-on" "$T/cgroup-fails" "$T/nft-fails" "$T/nft-no-table" "$T/remove-fails" \
		"$T/ssd-no-supervisor" "$T/deaf-supervisor" "$T/group-supervisor" "$T/supervise.pid" "$T/nft-table" \
		"$T/nft-delete-fails" "$T/nft-list-fails" "$T/saver-fails" "$T/busy-saver" "$T/savers-ended" \
		"$T/mount-fails" "$T/saver.pid"
	: > "$T/s98.env"
	: > "$T/ops.log"
	: > "$T/mounts"
	S98_EXPORTER=$T/bin/milan-telemetryd
	S98_DD=dd
}

# run_s98 <args...>: run S98telemetry with all host paths redirected
run_s98() {
	AVB_ENV="$T/s98.env" AVB_DIAG_BIN="$T/bin/avb-diag" \
	AVB_CGROUP_HELPER="$T/bin/cgroup" TELEMETRY_NFT="$T/bin/nft" \
	TELEMETRY_RULES="$RULES" TELEMETRY_SUPERVISE="$T/bin/telemetry-supervise" \
	TELEMETRY_EXPORTER="$S98_EXPORTER" TELEMETRY_DD="$S98_DD" \
	TELEMETRY_SSD="$T/bin/ssd" TELEMETRY_CHRT="$T/bin/chrt" \
	TELEMETRY_CHOWN="$T/bin/chown" TELEMETRY_RUN="$T/run" TELEMETRY_PIDFILE="$T/supervise.pid" \
	TELEMETRY_SAVER_ENDS=20 TELEMETRY_SAVER="$T/bin/avb-tm-save" TELEMETRY_SAVER_PIDFILE="$T/saver.pid" \
	TELEMETRY_MOUNT="$T/bin/mount" TELEMETRY_MOUNTS="$T/mounts" \
	TELEMETRY_SAVE_RAM="$T/save-ram" TELEMETRY_SAVE_CARD="$T/save-card" \
	TELEMETRY_TOKEN="$T/token" sh "$INIT" "$@" > "$T/out" 2>&1
}

# no_service_lines: no cgroup change, nft or ssd operation was recorded (the
# question whether it runs changes nothing)
no_service_lines() {
	! grep -Ev '^cgroup telemetry running( |$)' "$T/ops.log" | grep -q '^cgroup ' &&
	! grep -q '^nft ' "$T/ops.log" &&
	! grep -q '^ssd ' "$T/ops.log"
}

# after <file> <text>: the lines after the last one that holds text
after() {
	awk -v t="$2" 'index($0, t) { n = NR } { line[NR] = $0 } END { for (i = n + 1; i <= NR; i++) print line[i] }' "$1"
}

# the ssd line of a start, the exporter's options after --
ssd_want="ssd -S -b -m -p $T/supervise.pid -N 19 -x $T/bin/telemetry-supervise --"
nftline="nft -D TELEMETRY_PORT=9101 -f $RULES"

reset_s98
run_s98 start
rc=$?
if [ "$rc" -eq 0 ] && no_service_lines && grep -q 'diagnostics off' "$T/out"; then
	ok "B1: diagnostics off starts nothing"
else
	bad "B1: exit $rc, output $(say), ops $(tr '\n' ';' < "$T/ops.log")"
fi

for value in 0 '' 2; do
	reset_s98
	echo "AVB_MEDIA_TELEMETRY=$value" > "$T/s98.env"
	run_s98 start
	rc=$?
	if [ "$rc" -eq 0 ] && no_service_lines && grep -q 'diagnostics off' "$T/out"; then
		ok "B1: AVB_MEDIA_TELEMETRY='$value' starts nothing"
	else
		bad "B1: AVB_MEDIA_TELEMETRY='$value': exit $rc, output $(say), ops $(tr '\n' ';' < "$T/ops.log")"
	fi
done

reset_s98
echo AVB_MEDIA_TELEMETRY=1 > "$T/s98.env"
run_s98 start
rc=$?
p=$(cat "$T/supervise.pid" 2>/dev/null)
if [ "$rc" -eq 0 ] && [ -n "$p" ] && pid_is_sleep "$p" && grep -q 'started on usb0' "$T/out"; then
	ok "B1: AVB_MEDIA_TELEMETRY=1 starts it with diagnostics off"
else
	bad "B1: AVB_MEDIA_TELEMETRY=1: exit $rc, output $(say), ops $(tr '\n' ';' < "$T/ops.log")"
fi

for on in diag-on media; do
	reset_s98
	echo AVB_TELEMETRY=no > "$T/s98.env"
	if [ "$on" = media ]; then
		echo AVB_MEDIA_TELEMETRY=1 >> "$T/s98.env"
	else
		: > "$T/diag-on"
	fi
	run_s98 start
	rc=$?
	if [ "$rc" -eq 0 ] && no_service_lines; then
		ok "B2: AVB_TELEMETRY=no starts nothing, $on"
	else
		bad "B2: $on: exit $rc, ops $(tr '\n' ';' < "$T/ops.log")"
	fi
done

reset_s98
: > "$T/diag-on"
: > "$T/cgroup-fails"
run_s98 start
rc=$?
if [ "$rc" -eq 1 ] && grep -qx 'cgroup telemetry make' "$T/ops.log" &&
   ! grep -qxF "$nftline" "$T/ops.log" && ! grep -q '^ssd ' "$T/ops.log"; then
	ok "B3: cgroup failure stops before the nft table and the supervisor"
else
	bad "B3: exit $rc, ops $(tr '\n' ';' < "$T/ops.log")"
fi

reset_s98
: > "$T/diag-on"
: > "$T/nft-fails"
run_s98 start
rc=$?
printf '%s\n' 'cgroup telemetry running ' 'cgroup telemetry remove' 'nft delete table inet telemetry' 'nft list tables' > "$T/want-b4"
after "$T/ops.log" "$nftline" > "$T/got-b4"
if [ "$rc" -eq 1 ] && cmp -s "$T/want-b4" "$T/got-b4" &&
   ! grep -q '^ssd ' "$T/ops.log" && ! grep -q '^cgroup exec-required ' "$T/ops.log" &&
   ! grep -q '^chrt ' "$T/ops.log"; then
	ok "B4: nft failure removes the group, then the table, and starts no supervisor"
else
	bad "B4: exit $rc, ops $(tr '\n' ';' < "$T/ops.log")"
fi

reset_s98
: > "$T/diag-on"
echo AVB_TELEMETRY_PORT=99999 > "$T/s98.env"
run_s98 start
rc=$?
if [ "$rc" -eq 1 ] && no_service_lines; then
	ok "B5: an invalid port is rejected before cgroup setup"
else
	bad "B5: exit $rc, ops $(tr '\n' ';' < "$T/ops.log")"
fi

reset_s98
: > "$T/diag-on"
run_s98 start
rc=$?
p=$(cat "$T/supervise.pid" 2>/dev/null)
want="$ssd_want -p 9101"
order=0
if before "$T/ops.log" 'cgroup telemetry make' "$nftline" &&
   before "$T/ops.log" "$nftline" 'cgroup exec-required system' &&
   before "$T/ops.log" 'cgroup exec-required system' "=$want"; then
	order=1
fi
if [ "$rc" -eq 0 ] && [ "$order" -eq 1 ] && grep -qxF "$want" "$T/ops.log" &&
   [ -n "$p" ] && pid_is_sleep "$p" && grep -qxF "chown root:telemetry $T/run" "$T/ops.log"; then
	ok "B6: start orders cgroup, nft and supervisor, the run folder root's, and leaves a live supervisor"
else
	bad "B6: exit $rc, order $order, pid '$p', output $(say), ops $(tr '\n' ';' < "$T/ops.log")"
fi

# B7 continues B6's supervisor; only the operation log is reset.
exporter=$(cat "$T/group.procs")
: > "$T/ops.log"
run_s98 status
status_rc=$?
run_s98 stop
stop_rc=$?
if [ "$status_rc" -eq 0 ] && [ "$stop_rc" -eq 0 ] && [ -n "$p" ] && wait_gone "$p" &&
   [ -n "$exporter" ] && wait_gone "$exporter" && [ ! -e "$T/supervise.pid" ] &&
   ! grep -q 'supervisor still alive' "$T/ops.log" &&
   before "$T/ops.log" 'cgroup telemetry remove' 'nft delete table inet telemetry'; then
	ok "B7: status runs; stop ends the supervisor, then the group's tasks, then removes the table"
else
	bad "B7: status $status_rc, stop $stop_rc, pid '$p', ops $(tr '\n' ';' < "$T/ops.log")"
fi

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
mode=
token_content=
if [ -r "$T/run/token" ]; then
	mode=$(ls -l "$T/run/token" | cut -c1-10)
	token_content=$(cat "$T/run/token")
fi
run_s98 stop
stop_rc=$?
if [ "$rc" -eq 0 ] && [ "$ssd_line" = "$ssd_want -p 9101 -I -t $T/run/token -a 192.0.2.7" ] &&
   [ "$token_content" = abc ] && [ "$mode" = '-r--r-----' ] && [ "$stop_rc" -eq 0 ] &&
   grep -qxF "chown root:telemetry $T/run/token.new" "$T/ops.log"; then
	ok "B8: identity, IPv4 listener and a token root's, read by the group, reach the exporter"
else
	bad "B8: start $rc, stop $stop_rc, mode '$mode', ssd '$ssd_line'"
fi

reset_s98
: > "$T/diag-on"
echo TDM8_USB0_IP=fd00::1/64 > "$T/s98.env"
run_s98 start
rc=$?
ssd_line=$(grep '^ssd ' "$T/ops.log" | tail -n 1)
run_s98 stop
stop_rc=$?
if [ "$rc" -eq 0 ] && [ "$stop_rc" -eq 0 ] && [ "$ssd_line" = "$ssd_want -p 9101" ]; then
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

# B11: a PID file naming another process, in the old place and the new one:
# stop ends the group's tasks, never a PID a file names
reset_s98
sleep 30 </dev/null >/dev/null 2>&1 &
UNRELATED=$!
mkdir -p "$T/run"
echo "$UNRELATED" > "$T/run/supervise.pid"
echo "$UNRELATED" > "$T/supervise.pid"
run_s98 stop
rc=$?
if [ "$rc" -eq 0 ] && pid_is_sleep "$UNRELATED"; then
	ok "B11: stop leaves a process a PID file names alone"
else
	bad "B11: exit $rc, the named process $(pid_alive "$UNRELATED" && echo lives || echo was killed)"
fi

# B12: a group that will not go: stop fails and keeps the table, restart
# starts nothing
reset_s98
: > "$T/diag-on"
run_s98 start
: > "$T/remove-fails"
: > "$T/ops.log"
run_s98 stop
stop_rc=$?
kept_table=1
after "$T/ops.log" 'cgroup telemetry remove' | grep -q '^nft delete' && kept_table=0
: > "$T/ops.log"
run_s98 restart
restart_rc=$?
if [ "$stop_rc" -eq 1 ] && [ "$kept_table" -eq 1 ] && [ "$restart_rc" -eq 1 ] &&
   ! grep -q '^ssd ' "$T/ops.log" && ! grep -q '^nft delete' "$T/ops.log"; then
	ok "B12: a group that is not removed fails stop and restart, its table kept"
else
	bad "B12: stop $stop_rc, table kept $kept_table, restart $restart_rc, ops $(tr '\n' ';' < "$T/ops.log")"
fi
rm -f "$T/remove-fails"

# B13: restart once diagnostics went off: nothing of the run is left
reset_s98
: > "$T/diag-on"
run_s98 start
p=$(cat "$T/group-supervisor" 2>/dev/null)
rm -f "$T/diag-on"
run_s98 restart
rc=$?
if [ "$rc" -eq 0 ] && grep -q 'diagnostics off' "$T/out" && [ -n "$p" ] && wait_gone "$p" &&
   [ ! -s "$T/group.procs" ] && [ ! -e "$T/supervise.pid" ] && [ ! -e "$T/nft-table" ]; then
	ok "B13: restart after diagnostics went off leaves no task, no PID file and no table"
else
	bad "B13: exit $rc, supervisor '$p', group '$(cat "$T/group.procs" 2>/dev/null)'," \
		"table $([ -e "$T/nft-table" ] && echo left || echo gone): $(say)"
fi
# B13: stop with no table loaded (the delete fails, nothing to remove): success
reset_s98
run_s98 stop
rc=$?
if [ "$rc" -eq 0 ] && grep -qx 'nft list tables' "$T/ops.log"; then
	ok "B13: stop with no table loaded succeeds once nft lists none"
else
	bad "B13: stop with no table: exit $rc, ops $(tr '\n' ';' < "$T/ops.log"): $(say)"
fi
# B13: a delete that fails, or a list that fails, with diagnostics off: stop
# and restart fail and never say off
table_kept_case() { # <flag file> <what>
	reset_s98
	: > "$T/diag-on"
	run_s98 start
	rm -f "$T/diag-on"
	: > "$T/$1"
	run_s98 stop
	stop_rc=$?
	run_s98 restart
	restart_rc=$?
	if [ "$stop_rc" -eq 1 ] && [ "$restart_rc" -eq 1 ] && ! grep -q 'diagnostics off' "$T/out" &&
	   grep -q 'the nft table telemetry is still loaded, or nft cannot list the tables' "$T/out"; then
		ok "B13: $2 with diagnostics off: stop and restart fail, and say why"
	else
		bad "B13: $2: stop $stop_rc, restart $restart_rc: $(say)"
	fi
	rm -f "$T/$1"
}
table_kept_case nft-delete-fails "a delete that fails"
table_kept_case nft-list-fails "a table list that fails"

# B14: a launcher that returns 0 and starts nothing: start fails, all undone
reset_s98
: > "$T/diag-on"
printf '%s' abc > "$T/token"
: > "$T/ssd-no-supervisor"
run_s98 start
rc=$?
after "$T/ops.log" 'ssd ' > "$T/got-b14"
if [ "$rc" -eq 1 ] && grep -q 'the supervisor did not run' "$T/out" &&
   grep -qx 'cgroup telemetry remove' "$T/got-b14" &&
   before "$T/got-b14" '=cgroup telemetry remove' '=nft delete table inet telemetry' &&
   [ ! -e "$T/run/token" ]; then
	ok "B14: a launch that starts no supervisor fails, its group, table and token undone"
else
	bad "B14: exit $rc, output $(say), ops $(tr '\n' ';' < "$T/ops.log")"
fi

# B15: the exporter not installed: nothing is set up
reset_s98
: > "$T/diag-on"
S98_EXPORTER=$T/bin/no-such-exporter
run_s98 start
rc=$?
if [ "$rc" -eq 1 ] && grep -q 'is not installed' "$T/out" && no_service_lines; then
	ok "B15: a missing exporter starts nothing and sets nothing up"
else
	bad "B15: exit $rc, output $(say), ops $(tr '\n' ';' < "$T/ops.log")"
fi

# B16: tokens at the bound and past it, unusable entries, a copy that fails
token_case() { # <what> <start's exit>: start with $T/token as the case left it
	: > "$T/diag-on"
	run_s98 start
	got=$?
	launched=no
	! grep -q '^ssd ' "$T/ops.log" || launched=yes
	want_launched=no
	[ "$2" -ne 0 ] || want_launched=yes
	leftover=no
	[ ! -e "$T/run/token.new" ] || leftover=yes
	run_s98 stop
	if [ "$got" -eq "$2" ] && [ "$launched" = "$want_launched" ] && [ "$leftover" = no ]; then
		ok "B16: token $1: start exit $got"
	else
		bad "B16: token $1: start exit $got, not $2, launched $launched, partial copy $leftover: $(say)"
	fi
}
reset_s98
head -c 254 /dev/zero | tr '\0' a > "$T/token"
echo >> "$T/token"
token_case "of 255 bytes, its newline included" 0
reset_s98
head -c 256 /dev/zero | tr '\0' a > "$T/token"
token_case "of 256 bytes" 1
reset_s98
ln -s "$T/no-such-token" "$T/token"
token_case "a dangling link" 1
reset_s98
mkfifo "$T/token"
token_case "a FIFO" 1
reset_s98
mkdir "$T/token"
token_case "a folder" 1
reset_s98
printf '%s' abc > "$T/token"
S98_DD=$T/bin/dd-full
token_case "copied to a full file system" 1

# B17: the table gone while the supervisor runs: status says so
reset_s98
: > "$T/diag-on"
run_s98 start
: > "$T/nft-no-table"
run_s98 status
rc=$?
if [ "$rc" -eq 1 ] && grep -q 'running without its nft table' "$T/out"; then
	ok "B17: status without the nft table exits 1"
else
	bad "B17: exit $rc: $(say)"
fi
rm -f "$T/nft-no-table"

# B18: the supervisor died, its exporter still serves: start ends it first
reset_s98
: > "$T/diag-on"
sleep 30 </dev/null >/dev/null 2>&1 &
orphan=$!
echo "$orphan" > "$T/group.procs"
run_s98 start
rc=$?
new=$(cat "$T/group-supervisor" 2>/dev/null)
if [ "$rc" -eq 0 ] && wait_gone "$orphan" && [ -n "$new" ] && pid_is_sleep "$new" &&
   before "$T/ops.log" 'cgroup telemetry remove' 'cgroup telemetry make'; then
	ok "B18: start ends an orphaned exporter before it starts again"
else
	kill "$orphan" 2>/dev/null
	bad "B18: exit $rc, orphan $(pid_alive "$orphan" && echo lives || echo gone), ops $(tr '\n' ';' < "$T/ops.log")"
fi
cleanup_s98

# B19: running asks about the PID the root-owned PID file names, not any task
reset_s98
: > "$T/diag-on"
run_s98 start
run_s98 status
named=$?
sleep 30 </dev/null >/dev/null 2>&1 &
UNRELATED=$!
echo "$UNRELATED" > "$T/supervise.pid"
run_s98 status
other=$?
if [ "$named" -eq 0 ] && [ "$other" -eq 3 ] && grep -q 'not running' "$T/out" &&
   grep -qx "cgroup telemetry running $UNRELATED" "$T/ops.log"; then
	ok "B19: status asks about the PID file's supervisor: another PID there is not running"
else
	bad "B19: status $named with the launch's PID, $other with another: $(say)"
fi
cleanup_s98

# B20: a supervisor that does not end: stop fails, and leaves its exporter's
# group and the table as they are
reset_s98
: > "$T/diag-on"
: > "$T/deaf-supervisor"
run_s98 start
: > "$T/ops.log"
run_s98 stop
rc=$?
if [ "$rc" -eq 1 ] && grep -q 'the supervisor does not stop' "$T/out" &&
   ! grep -q '^cgroup telemetry remove' "$T/ops.log" && ! grep -q '^nft delete' "$T/ops.log"; then
	ok "B20: a supervisor that does not end fails stop, the group and its table kept"
else
	bad "B20: exit $rc, ops $(tr '\n' ';' < "$T/ops.log"): $(say)"
fi
cleanup_s98

# B21 to B24: the program that keeps the media threads' records at a fault
saver_want="ssd -S -b -m -p $T/saver.pid -N 19 -x $T/bin/avb-tm-save --"
mount_want="mount -t tmpfs -o size=40m,mode=0750,nosuid,nodev,noexec tmpfs $T/save-ram"
started() { [ "$rc" -eq 0 ] && grep -q 'started on usb0' "$T/out"; }
saver_env() { printf 'AVB_MEDIA_TELEMETRY=1\nAVB_MEDIA_TELEMETRY_SAVE=%s\n' "$1" > "$T/s98.env"; }
card_is() { if [ "$1" = card ]; then [ -d "$T/save-card" ]; else [ ! -e "$T/save-card" ]; fi; }      # files in RAM touch nothing on it
is_saver() { pid_alive "$1" && [ "$(readlink "/proc/$1/exe")" = "$T/bin/avb-tm-save" ]; }
for to in ram card; do
	reset_s98
	saver_env "$to"
	run_s98 start
	rc=$?
	want=$saver_want
	[ "$to" = ram ] || want="$saver_want -D"
	p=$(cat "$T/saver.pid" 2>/dev/null)
	if started && grep -qxF "$want" "$T/ops.log" && grep -qxF "$mount_want" "$T/ops.log" && card_is "$to" &&
	   grep -qxF "cgroup exec-required system $T/bin/chrt -o 0 $T/bin/$want" "$T/ops.log" && is_saver "$p"; then
		ok "B21: AVB_MEDIA_TELEMETRY_SAVE=$to starts avb-tm-save, in the system group, best effort, at nice 19"
	else
		bad "B21: $to: exit $rc, ops $(tr '\n' ';' < "$T/ops.log"): $(say)"
	fi
	run_s98 status
	if grep -qx 'telemetry: avb-tm-save running' "$T/out"; then ok "B21: $to: status says so"; else bad "B21: $to: status: $(say)"; fi
	left=1                  # on the card, when that is not this one's place
	[ "$to" = ram ] || left=0
	: > "$T/save-ram/fault-000001.mtf.part"
	mkdir -p "$T/save-card" && : > "$T/save-card/fault-000001.mtf" && : > "$T/save-card/fault-000002.mtf.part"
	run_s98 stop
	rc=$?
	if [ "$rc" -eq 0 ] && wait_gone "$p" && [ ! -e "$T/saver.pid" ] && [ ! -e "$T/save-ram/fault-000001.mtf.part" ] &&
	   [ -e "$T/save-card/fault-000001.mtf" ] && [ "$(ls "$T/save-card" | grep -c part)" = "$left" ]; then
		ok "B21: $to: stop ends it, and its unfinished file goes"
	else
		bad "B21: $to: stop: exit $rc, PID $p: $(say)"
	fi
	run_s98 start
	if [ "$(grep -c '^mount ' "$T/ops.log")" = 1 ]; then
		ok "B21: $to: its file system is mounted once"
	else
		bad "B21: $to: mounts: $(tr '\n' ';' < "$T/ops.log")"
	fi
done

# no_saver <name> <env lines>: the exporter runs, avb-tm-save does not
no_saver() {
	printf '%b' "$2" > "$T/s98.env"
	run_s98 start
	rc=$?
	if started && ! grep -q 'avb-tm-save' "$T/ops.log"; then
		ok "B22: $1: no avb-tm-save, the exporter runs"
	else
		bad "B22: $1: exit $rc, ops $(tr '\n' ';' < "$T/ops.log"): $(say)"
	fi
}
reset_s98
no_saver "AVB_MEDIA_TELEMETRY_SAVE empty" 'AVB_MEDIA_TELEMETRY=1\n'
reset_s98
: > "$T/diag-on"
no_saver "with DIAG on" 'AVB_MEDIA_TELEMETRY=1\nAVB_MEDIA_TELEMETRY_SAVE=ram\n'
reset_s98
: > "$T/diag-on"
no_saver "without the media threads' timing" 'AVB_MEDIA_TELEMETRY_SAVE=card\n'
reset_s98
no_saver "a value it does not know" 'AVB_MEDIA_TELEMETRY=1\nAVB_MEDIA_TELEMETRY_SAVE=yes\n'
grep -q "'yes' is not ram or card" "$T/out" && ok "B22: and says so" || bad "B22: not said: $(say)"

# the exporter's start and stop do not fail for it
for fault in saver-fails mount-fails; do
	reset_s98
	: > "$T/$fault"
	saver_env ram
	run_s98 start
	rc=$?
	if started && grep -q 'a fault leaves no file' "$T/out" && [ ! -e "$T/saver.pid" ]; then
		ok "B23: $fault: said, and the exporter runs"
	else
		bad "B23: $fault: exit $rc: $(say)"
	fi
done
run_s98 status
rc=$?
if [ "$rc" -eq 0 ] && grep -qx 'telemetry: avb-tm-save not running: a fault leaves no file' "$T/out"; then
	ok "B23: status says that it does not run"
else
	bad "B23: status: exit $rc: $(say)"
fi
# busy_saver <seconds>: one that has a file in hand for so long, whatever it is told
busy_saver() {
	reset_s98
	echo "$1" > "$T/busy-saver"
	saver_env card
	run_s98 start
	p=$(cat "$T/saver.pid" 2>/dev/null)
	is_saver "$p" || bad "B24: it does not run: $(say)"
}
busy_saver 1
run_s98 restart
rc=$?
new=$(cat "$T/saver.pid" 2>/dev/null)
if [ "$rc" -eq 0 ] && grep -qx "$p" "$T/savers-ended" && [ "$new" != "$p" ] && is_saver "$new"; then
	ok "B24: restarted while a file goes to the card: it ends by itself, and the next one runs"
else
	bad "B24: restart: exit $rc, PID $p then $new: $(say)"
fi
busy_saver 30
run_s98 stop
rc=$?
if [ "$rc" -eq 0 ] && wait_gone "$p" && [ ! -e "$T/savers-ended" ]; then
	ok "B24: one that does not end is killed, and stop does not fail"
else
	bad "B24: exit $rc, PID $p: $(say)"
fi
reset_s98
sleep 30 </dev/null >/dev/null 2>&1 &
UNRELATED=$!
echo "$UNRELATED" > "$T/saver.pid"
run_s98 stop
if pid_alive "$UNRELATED"; then ok "B24: a stale PID file: that process is left alone"; else bad "B24: another process was ended"; fi
cleanup_s98

# --- Part C: telemetry-supervise ---
# The loop reads its exporter's beats with read -t and -n, which a POSIX sh
# such as dash lacks. The board's sh is bash (BR2_SYSTEM_BIN_SH_BASH), so bash
# runs it here too, never BusyBox's ash: ash leaves without the SIGTERM trap
# when the signal ends its open of the pipe, and the child stays behind (C14).
SUP_SH=bash

# The group is a file of PIDs: exec adds the exporter, remove kills what is
# in it and takes the file away, make needs it gone.
cat > "$T/bin/sup-cgroup" <<EOF
#!/bin/sh
case "\$1 \$2" in
"telemetry make")
	echo make >> "$T/sup.log"
	if [ -e "$T/make-fails-once" ]; then
		rm -f "$T/make-fails-once"
		exit 1
	fi
	[ ! -e "$T/sup.group" ] || exit 1
	: > "$T/sup.group"
	;;
"telemetry remove")
	echo remove >> "$T/sup.log"
	[ ! -e "$T/remove-is-slow" ] || sleep 2
	left=\$(cat "$T/remove-fails-n" 2>/dev/null)
	if [ "\${left:-0}" -gt 0 ]; then
		echo \$((left - 1)) > "$T/remove-fails-n"
		exit 1
	fi
	for p in \$(cat "$T/sup.group" 2>/dev/null); do
		kill -KILL "\$p" 2>/dev/null
	done
	rm -f "$T/sup.group"
	;;
"telemetry exec")
	if [ -e "$T/enters-late" ]; then
		rm -f "$T/enters-late"
		echo "\$\$" > "$T/late.pid"
		sleep 6
	fi
	[ -e "$T/sup.group" ] || { echo "exec with no group" >> "$T/sup.log"; exit 1; }
	echo "\$\$" >> "$T/sup.group"
	shift 2
	exec "\$@"
	;;
esac
exit 0
EOF
# start-stop-daemon in the foreground: the program in its place
cat > "$T/bin/sup-ssd" <<EOF
#!/bin/sh
echo "ssd \$1 \$2 \$3 \$4 \$5" >> "$T/sup.log"
while [ "\$1" != -x ]; do shift; done
bin=\$2
shift 3
exec "\$bin" "\$@"
EOF
cat > "$T/bin/fakesleep" <<EOF
#!/bin/sh
echo "sleep \$1" >> "$T/sup.log"
EOF
# a real sleep, its PID in a file
cat > "$T/bin/noted-sleep" <<EOF
#!/bin/sh
echo "\$\$" > "$T/nap.pid"
exec sleep "\$1"
EOF
cat > "$T/bin/fakelogger" <<EOF
#!/bin/sh
echo "log \$*" >> "$T/sup.log"
EOF
# The exporter: how run N goes is the script $T/run-N, or run-last
cat > "$T/fake-exporter" <<EOF
#!/bin/sh
echo "run \$*" >> "$T/sup.log"
n=\$((\$(cat "$T/runs") + 1))
echo "\$n" > "$T/runs"
echo "\$\$" > "$T/exporter-\$n.pid"
[ -e "$T/run-\$n" ] || n=last
. "$T/run-\$n"
EOF
chmod +x "$T/bin/sup-cgroup" "$T/bin/sup-ssd" "$T/bin/fakesleep" "$T/bin/noted-sleep" "$T/bin/fakelogger" \
	"$T/fake-exporter"

# start_sup <silence s> <uptime file> <sleep>: a supervisor, in $sup, its
# first group made as S98telemetry does; its last look takes 1 s, or LOOK_S
start_sup() {
	: > "$T/sup.log"
	: > "$T/sup.group"
	echo 0 > "$T/runs"
	rm -f "$T"/exporter-*.pid
	# shellcheck disable=SC2086 # C14 puts taskset and nice before it
	TELEMETRY_BIN="$T/fake-exporter" AVB_CGROUP_HELPER="$T/bin/sup-cgroup" TELEMETRY_CHRT="$T/bin/chrt" \
		TELEMETRY_SSD="$T/bin/sup-ssd" TELEMETRY_BEATS="$T/beats" TELEMETRY_SILENCE_S="$1" \
		TELEMETRY_LAST_LOOK_S="${LOOK_S:-1}" \
		TELEMETRY_UPTIME="$2" TELEMETRY_SLEEP="$3" TELEMETRY_LOGGER="$T/bin/fakelogger" \
		$SUP_SH "$SUP" -p 9101 > "$T/sup.out" 2>&1 &
	sup=$!
	echo "$sup" > "$T/supervisor.pid"
}

# end_sup: SIGTERM, up to 2 s for the supervisor to end, and whether it did;
# then its exporter
end_sup() {
	kill -TERM "$sup" 2>/dev/null
	wait_gone "$sup"
	ended=$?
	kill -KILL "$sup" 2>/dev/null
	wait "$sup" 2>/dev/null
	for p in $(cat "$T/sup.group" 2>/dev/null); do
		kill -KILL "$p" 2>/dev/null
	done
	rm -f "$T"/run-* "$T/supervisor.pid" "$T/sup.group"
	return "$ended"
}

# wait_file <path>: up to 10 s for a file to hold something; prints it
wait_file() {
	n=0
	while [ ! -s "$1" ] && [ "$n" -lt 100 ]; do
		sleep 0.1
		n=$((n + 1))
	done
	[ ! -s "$1" ] || cat "$1"
}

sup_log() { tr '\n' ';' < "$T/sup.log"; }

# C1-C4: eight runs that end at once, the fourth after 700 s, then one that stays
echo "100.00 0.00" > "$T/uptime"
echo 'exit 1' > "$T/run-last"
printf 'echo "800.00 0.00" > "%s"\nexit 1\n' "$T/uptime" > "$T/run-4"
echo 'exec sleep 30' > "$T/run-9"
start_sup 30 "$T/uptime" "$T/bin/fakesleep"
ninth=$(wait_file "$T/exporter-9.pid")
cp "$T/sup.log" "$T/sup-c1.log"
end_sup
rc=$?
if [ -n "$ninth" ] && [ "$rc" -eq 0 ]; then
	ok "C1: SIGTERM ends the supervisor within 2 s while its exporter runs"
else
	bad "C1: ninth exporter '$ninth', the supervisor's end: $rc: $(sup_log)"
fi
printf 'sleep %s\n' 2 4 8 2 4 8 16 32 > "$T/want-sleeps"
grep '^sleep ' "$T/sup-c1.log" > "$T/got-sleeps"
if cmp -s "$T/want-sleeps" "$T/got-sleeps"; then
	ok "C2: restart waits are 2,4,8 then reset to 2 after a healthy run"
else
	bad "C2: sleeps $(tr '\n' ';' < "$T/got-sleeps")"
fi
for i in 0 1 2 3 4 5 6 7 8; do echo "run -b -p 9101 -n $i"; done > "$T/want-runs"
grep '^run ' "$T/sup-c1.log" > "$T/got-runs"
if cmp -s "$T/want-runs" "$T/got-runs"; then
	ok "C3: nine exporter runs, asked for beats, are numbered -n 0 through -n 8"
else
	bad "C3: runs $(tr '\n' ';' < "$T/got-runs")"
fi
printf '%s\n' "ssd -S -c telemetry -N 19" "run -b -p 9101 -n 0" remove \
	"log -t milan-telemetry exporter exited (1) after 0 s, its group removed; again in 2 s" "sleep 2" remove make \
	"ssd -S -c telemetry -N 19" "run -b -p 9101 -n 1" > "$T/want-c4"
head -n 9 "$T/sup-c1.log" > "$T/got-c4"
if cmp -s "$T/want-c4" "$T/got-c4"; then
	ok "C4: the exporter runs as user telemetry at nice 19, and each new run gets a new group"
else
	bad "C4: $(tr '\n' ';' < "$T/got-c4")"
fi

# C5: the kernel's OOM kill is a SIGKILL of a task of the group. The
# supervisor is not one of them, and starts the exporter again.
echo 'exec sleep 30' > "$T/run-last"
start_sup 30 "$T/uptime" "$T/bin/fakesleep"
first=$(wait_file "$T/exporter-1.pid")
score=$(cat "/proc/$first/oom_score_adj" 2>/dev/null)
in_group=$(cat "$T/sup.group")
sup_score=$(cat "/proc/$sup/oom_score_adj" 2>/dev/null)
[ -z "$first" ] || kill -KILL "$first" 2>/dev/null
second=$(wait_file "$T/exporter-2.pid")
if [ -n "$second" ] && [ "$in_group" = "$first" ] && pid_alive "$sup" &&
   grep -q 'exporter exited (137) after 0 s' "$T/sup.log"; then
	ok "C5: the exporter is its group's one task; killed there, it starts again as run -n 1"
else
	bad "C5: exporters '$first' then '$second', group '$in_group', supervisor '$sup': $(sup_log)"
fi
if [ "$score" = 1000 ] && [ -n "$sup_score" ] && [ "$sup_score" != 1000 ]; then
	ok "C5: the exporter's oom_score_adj is 1000, the supervisor keeps $sup_score"
else
	bad "C5: exporter oom_score_adj '$score', supervisor '$sup_score'"
fi
end_sup || bad "C5: SIGTERM did not end the supervisor"

# C6: beats, then silence with the pipe still open, as in a stall: killed
# with its group, and a new run in a new group
printf 'echo; echo; echo\nexec sleep 30\n' > "$T/run-1"
echo 'while :; do echo; sleep 0.2; done' > "$T/run-last"
start_sup 4 /proc/uptime "$T/bin/fakesleep"
first=$(wait_file "$T/exporter-1.pid")
second=$(wait_file "$T/exporter-2.pid")
if [ -n "$second" ] && ! pid_alive "$first" &&
   grep -q 'exporter silent for [5-7] s, killed after [5-9] s, its group removed; again in 2 s' "$T/sup.log" &&
   before "$T/sup.log" '=make' '=run -b -p 9101 -n 1'; then
	ok "C6: an exporter that falls silent is killed with its group, and runs again in a new one"
else
	bad "C6: exporters '$first' ($(pid_alive "$first" && echo alive || echo gone)) then '$second': $(sup_log)"
fi
# C7 goes on with C6's second run, which beats: well past the limit, untouched
sleep 8
if [ -n "$second" ] && pid_alive "$second" && [ "$(cat "$T/runs")" = 2 ]; then
	ok "C7: an exporter that beats is left alone past the silence limit"
else
	bad "C7: exporter '$second' gone, $(cat "$T/runs") runs: $(sup_log)"
fi
mode=$(ls -l "$T/beats" 2>/dev/null | cut -c1-10)
if [ "$mode" = prw------- ]; then
	ok "C7: the beats' pipe is the supervisor's user's alone"
else
	bad "C7: the beats' pipe is '$mode', not 'prw-------'"
fi
end_sup || bad "C7: SIGTERM did not end the supervisor"

# C8: whatever the exporter writes in a flood, line ends, zero bytes or text
# without an end, the run ends within seconds, like a silent one
for flood in 'yes ""' 'cat /dev/zero' 'yes x | tr -d "\n"'; do
	printf 'exec 2> /dev/null\n%s\n' "$flood" > "$T/run-1"
	echo 'while :; do echo; sleep 0.2; done' > "$T/run-last"
	start_sup 30 /proc/uptime "$T/bin/fakesleep"
	second=$(wait_file "$T/exporter-2.pid")
	# on stderr nothing but bash's own word on the job it killed
	if [ -n "$second" ] && ! grep -qv ' Killed  ' "$T/sup.out" &&
	   grep -q 'exporter wrote over 50 beats in a second, killed after [0-3] s, its group removed; again in 2 s' "$T/sup.log"; then
		ok "C8: a flood by '$flood' ends the run"
	else
		bad "C8: a flood by '$flood': second exporter '$second', stderr '$(head -c 200 "$T/sup.out")': $(sup_log)"
	fi
	end_sup || bad "C8: SIGTERM did not end the supervisor"
done
# but the beats that wait after a time in which this loop did not run are none,
# and each second is counted for itself: over 50 in all are none either
printf 'i=0; while [ $i -lt 40 ]; do echo; i=$((i + 1)); done\nwhile :; do echo; sleep 0.2; done\n' > "$T/run-last"
start_sup 30 /proc/uptime "$T/bin/fakesleep"
first=$(wait_file "$T/exporter-1.pid")
sleep 5
if pid_alive "$first" && [ "$(cat "$T/runs")" = 1 ]; then
	ok "C8: 40 beats at once, and 5 a second after them, are no flood"
else
	bad "C8: 40 beats at once: exporter '$first' gone, $(cat "$T/runs") runs: $(sup_log)"
fi
end_sup || bad "C8: SIGTERM did not end the supervisor"
# nor may an exporter leave the loop's sight by closing its pipe
printf 'exec > /dev/null\nexec sleep 30\n' > "$T/run-1"
echo 'exec sleep 30' > "$T/run-last"
start_sup 30 /proc/uptime "$T/bin/fakesleep"
first=$(wait_file "$T/exporter-1.pid")
second=$(wait_file "$T/exporter-2.pid")
if [ -n "$second" ] && ! pid_alive "$first" && grep -q 'exporter exited (137) after [0-3] s' "$T/sup.log"; then
	ok "C8: an exporter that closes its pipe is ended and runs again"
else
	bad "C8: an exporter that closed its pipe: '$first' then '$second': $(sup_log)"
fi
end_sup || bad "C8: SIGTERM did not end the supervisor"

# C9: no group, no exporter: a make that fails is tried again after 5 s
echo 'exit 1' > "$T/run-1"
echo 'exec sleep 30' > "$T/run-last"
: > "$T/make-fails-once"
start_sup 30 "$T/uptime" "$T/bin/fakesleep"
second=$(wait_file "$T/exporter-2.pid")
if [ -n "$second" ] && ! grep -q 'exec with no group' "$T/sup.log" &&
   before "$T/sup.log" 'no new telemetry group; again in 5 s' '=sleep 5' &&
   before "$T/sup.log" '=sleep 5' '=run -b -p 9101 -n 1'; then
	ok "C9: with no new group the exporter waits: tried again after 5 s"
else
	bad "C9: second exporter '$second': $(sup_log)"
fi
end_sup || bad "C9: SIGTERM did not end the supervisor"

# C10: SIGTERM in a wait between two runs ends the loop and its sleep at once
echo 'exit 1' > "$T/run-last"
rm -f "$T/nap.pid"
start_sup 30 "$T/uptime" "$T/bin/noted-sleep"
nap=$(wait_file "$T/nap.pid")
if end_sup && [ "$(cat "$T/runs")" = 1 ] && [ -n "$nap" ] && ! pid_alive "$nap"; then
	ok "C10: SIGTERM between two runs ends the supervisor within 2 s, and its sleep"
else
	bad "C10: the supervisor did not end, ran on, or left '$nap': $(sup_log)"
fi

# C10: no signal goes to a child that is gone: its PID may be another task's by
# now. In a PID namespace of its own the next PID can be set, so a bystander
# takes the number of a child that ended, and must live through the
# supervisor's next kill. That child is an exporter that forked and ended while
# its fork beats on, as the exporter's user can arrange, or a sleep that is over.
cat > "$T/bin/beats-on" <<EOF
#!/bin/sh
echo "\$\$" >> "$T/sup.group"
while [ ! -e "$T/silence" ] && [ ! -e "$T/flood" ]; do
	echo
	sleep 0.2
done
[ ! -e "$T/flood" ] || exec yes ""
exec sleep 60
EOF
# <stop|silence|flood|nap> <supervisor...>. Exit 0: the bystander lives, 1: it
# was killed, 2: it never had that PID, or the supervisor did not go on
cat > "$T/bin/beside-bystander" <<EOF
#!/bin/sh
T=$T
EOF
cat >> "$T/bin/beside-bystander" <<'EOF'
how=$1
shift
"$@" &
sup=$!
tries=0
again() { # a pause, 100 at most
	tries=$((tries + 1))
	[ "$tries" -le 100 ] || exit 2
	sleep 0.1
}
ended=$T/exporter-1.pid
[ "$how" != nap ] || ended=$T/nap.pid
until [ -s "$ended" ] && [ ! -e "/proc/$(cat "$ended")" ]; do again; done
pid=$(cat "$ended")
# a real group does not list a task that ended
[ "$how" = nap ] || sed -i "/^$pid\$/d" "$T/sup.group"
bystander=
until [ "$bystander" = "$pid" ]; do
	[ -z "$bystander" ] || { kill "$bystander"; again; }
	echo $((pid - 1)) > /proc/sys/kernel/ns_last_pid
	sleep 60 &
	bystander=$!
done
case $how in
stop | nap)
	kill -TERM "$sup"
	(sleep 10; kill -KILL "$sup") &
	wait "$sup"
	;;
*)
	: > "$T/$how"
	until grep -q 'killed after' "$T/sup.log"; do again; done
	;;
esac
kill -TERM "$bystander"
wait "$bystander"
[ $? -eq 143 ]
EOF
chmod +x "$T/bin/beats-on" "$T/bin/beside-bystander"
namespace=
for options in -Urpf -pf; do # as a user, then as root
	[ -z "$namespace" ] || break
	unshare "$options" --kill-child --mount-proc sh -c 'echo 100 > /proc/sys/kernel/ns_last_pid' 2>/dev/null &&
		namespace="unshare $options --kill-child --mount-proc"
done
if [ -z "$namespace" ]; then
	echo "  --    C10: SKIPPED, NOT TESTED: no signal to a child that is gone (this host allows no PID namespace)"
else
	plain_sh=$SUP_SH
	for how in stop silence flood nap; do
		rm -f "$T/silence" "$T/flood" "$T/nap.pid" "$T/remove-is-slow"
		echo 'exec sleep 30' > "$T/run-last"
		if [ "$how" = nap ]; then
			echo 'exit 1' > "$T/run-1"
			: > "$T/remove-is-slow" # the time after the sleep, for the bystander and SIGTERM
		else
			printf '"%s" &\nexit 0\n' "$T/bin/beats-on" > "$T/run-1"
		fi
		: > "$T/in-namespace"
		SUP_SH="$namespace $T/bin/beside-bystander $how $plain_sh"
		start_sup 2 /proc/uptime "$T/bin/noted-sleep"
		wait "$sup"
		rc=$?
		rm -f "$T/sup.group" "$T/in-namespace" "$T/supervisor.pid" "$T"/exporter-*.pid "$T"/run-*
		case $rc in
		0) ok "C10: a bystander with the PID of a child that is gone lives through the supervisor's kill ($how)" ;;
		1) bad "C10: the supervisor killed a bystander with the PID of a child that was gone ($how): $(sup_log)" ;;
		*) bad "C10: the bystander's case ($how) was not reached, exit $rc: $(head -c 200 "$T/sup.out"): $(sup_log)" ;;
		esac
	done
	SUP_SH=$plain_sh
	rm -f "$T/silence" "$T/flood" "$T/nap.pid" "$T/remove-is-slow"
fi

# C11: a beat that comes just after the limit, as from a machine that stood
# still: seen in the last look, the exporter stays. Silent for good, it is
# killed after the limit and one last look, 2 and 4 s
printf 'echo; sleep 3; for i in 1 2 3 4 5 6; do echo; sleep 0.5; done; exec sleep 30\n' > "$T/run-1"
echo 'exec sleep 30' > "$T/run-last"
LOOK_S=4 start_sup 2 /proc/uptime "$T/bin/fakesleep"
first=$(wait_file "$T/exporter-1.pid")
sleep 5
if pid_alive "$first" && [ "$(cat "$T/runs")" = 1 ]; then
	ok "C11: an exporter that beats again in the last look is left alone"
else
	bad "C11: exporter '$first' gone, $(cat "$T/runs") runs: $(sup_log)"
fi
second=$(wait_file "$T/exporter-2.pid")
if [ -n "$second" ] && grep -q 'exporter silent for [6-8] s, killed' "$T/sup.log"; then
	ok "C11: with no beat in the last look it is killed at that look's end"
else
	bad "C11: second exporter '$second': $(sup_log)"
fi
end_sup || bad "C11: SIGTERM did not end the supervisor"

# C12: a group that will not go: the log says so, and it is tried again after
# 2, 5 and 10 s
echo 'exit 1' > "$T/run-1"
echo 'exec sleep 30' > "$T/run-last"
echo 3 > "$T/remove-fails-n"
start_sup 30 "$T/uptime" "$T/bin/fakesleep"
second=$(wait_file "$T/exporter-2.pid")
if [ -n "$second" ] && grep -q 'its group not removed yet; again in 2 s' "$T/sup.log" &&
   [ "$(grep '^sleep ' "$T/sup.log" | tr '\n' ' ')" = "sleep 2 sleep 5 sleep 10 " ]; then
	ok "C12: a group slow to go is said to stay, and tried again after 2, 5 and 10 s"
else
	bad "C12: second exporter '$second': $(sup_log)"
fi
end_sup || bad "C12: SIGTERM did not end the supervisor"

# C13: a child that has not entered its group when the run is given up: killed
# by its PID, it does not enter the next run's
echo 'while :; do echo; sleep 0.2; done' > "$T/run-last"
: > "$T/enters-late"
start_sup 1 /proc/uptime "$T/bin/fakesleep"
late=$(wait_file "$T/late.pid")
first=$(wait_file "$T/exporter-1.pid")
sleep 5
if [ -n "$late" ] && ! pid_alive "$late" && [ "$(cat "$T/sup.group")" = "$first" ] && [ "$(cat "$T/runs")" = 1 ]; then
	ok "C13: a child too slow to enter its group does not enter the next one"
else
	bad "C13: late child '$late', group '$(tr '\n' ' ' < "$T/sup.group")': $(sup_log)"
fi
end_sup || bad "C13: SIGTERM did not end the supervisor"

# C14: SIGTERM before that child is in the group: it goes with the supervisor,
# since no removal of the group would reach it
: > "$T/enters-late"
rm -f "$T/late.pid"
start_sup 30 /proc/uptime "$T/bin/fakesleep"
late=$(wait_file "$T/late.pid")
if end_sup && [ -n "$late" ] && wait_gone "$late"; then
	ok "C14: SIGTERM ends a child that has not entered its group"
else
	bad "C14: child '$late' left behind: $(sup_log)"
fi
# the service started again at once: that child is not in the new group
echo 'while :; do echo; sleep 0.2; done' > "$T/run-last"
start_sup 30 /proc/uptime "$T/bin/fakesleep"
first=$(wait_file "$T/exporter-1.pid")
sleep 5
if [ -n "$first" ] && [ "$(cat "$T/sup.group")" = "$first" ] && [ "$(cat "$T/runs")" = 1 ]; then
	ok "C14: a restart at that moment leaves one exporter, the new supervisor's"
else
	bad "C14: after the restart the group holds '$(tr '\n' ' ' < "$T/sup.group")', not '$first': $(sup_log)"
fi
end_sup || bad "C14: SIGTERM did not end the supervisor"

# C14: SIGTERM while the supervisor waits in its open of the pipe, its child not
# there yet, as on a busy CPU 0. The child must not stay behind, asleep in its
# own open for good. A loop keeps their CPU busy, so a new child waits for its
# first turn, and SIGSTOP reaches it before that. Tried until the state was
# reached: the child stopped with its old output, and the supervisor asleep
# with no pipe yet, which it is only in that open.
held_child() { # sets child when the state is reached
	child=
	i=0
	until [ -p "$T/beats" ] || [ "$i" -ge 500000 ]; do i=$((i + 1)); done
	read -r own < "/proc/$sup/comm"
	i=0
	name=
	# the mkfifo before it may still be there: the child has the shell's name
	while [ "$name" != "$own" ] && [ "$i" -lt 100000 ]; do
		child=
		read -r child _ < "/proc/$sup/task/$sup/children"
		name=
		[ -z "$child" ] || read -r name < "/proc/$child/comm"
		i=$((i + 1))
	done 2>/dev/null
	[ -n "$child" ] && kill -STOP "$child" 2>/dev/null || return 1
	sleep 0.3
	[ "$(readlink "/proc/$child/fd/1" 2>/dev/null)" = "$T/sup.out" ] && [ ! -e "/proc/$sup/fd/3" ] &&
		[ "$(sed 's/.*) //' "/proc/$sup/stat" 2>/dev/null | cut -d' ' -f1)" = S ]
}
if [ ! -e "/proc/$$/task/$$/children" ]; then
	echo "  --    C14: SKIPPED, NOT TESTED: SIGTERM before the child opened the pipe (this kernel lists no children)"
else
	cpu=$(sed -n 's/^Cpus_allowed_list:[^0-9]*\([0-9]*\).*/\1/p' /proc/self/status)
	taskset -c "$cpu" sh -c 'while :; do :; done' &
	busy=$!
	plain_sh=$SUP_SH
	SUP_SH="taskset -c $cpu nice -n 10 $SUP_SH"
	tries=0
	reached=no
	while [ "$reached" = no ] && [ "$tries" -lt 40 ]; do
		tries=$((tries + 1))
		rm -f "$T/beats"
		start_sup 30 /proc/uptime "$T/bin/fakesleep"
		if held_child; then
			reached=yes
		else
			[ -z "$child" ] || kill -CONT "$child" 2>/dev/null
			end_sup
		fi
	done
	if [ "$reached" = yes ]; then
		kill -TERM "$sup"
		sleep 0.2
		kill -CONT "$child" 2>/dev/null
		if wait_gone "$sup" && wait_gone "$child"; then
			ok "C14: SIGTERM before the child opened the pipe leaves no process (try $tries)"
		else
			bad "C14: the child '$child' stayed after SIGTERM: $(sup_log)"
			kill -KILL "$child" 2>/dev/null
		fi
		end_sup
	else
		bad "C14: the supervisor was never seen waiting for its child in $tries tries"
	fi
	SUP_SH=$plain_sh
	kill -KILL "$busy"
	wait "$busy" 2>/dev/null
fi

# C15: the shipped times fit the exporter's beats
beat_s=$(sed -n 's/^#define TM_BEAT_NS \([0-9]*\)000000000LL.*/\1/p' "$BSP/milan-linux/telemetry/tm_server.h")
silence_s=$(sed -n 's/^SILENCE_S=.*:-\([0-9]*\)}.*/\1/p' "$SUP")
look_s=$(sed -n 's/^LAST_LOOK_S=.*:-\([0-9]*\)}.*/\1/p' "$SUP")
if [ "${beat_s:-0}" -gt 0 ] && [ "${silence_s:-0}" -eq $((6 * beat_s)) ] && [ "${look_s:-0}" -gt "$beat_s" ] &&
   [ "$look_s" -le $((2 * beat_s)) ]; then
	ok "C15: silence is 6 beat periods ($silence_s s), the last look over one ($look_s s)"
else
	bad "C15: beats every '$beat_s' s, silence '$silence_s' s, last look '$look_s' s"
fi

cleanup_all

[ "$FAILS" -eq 0 ] || exit 1
exit 0
