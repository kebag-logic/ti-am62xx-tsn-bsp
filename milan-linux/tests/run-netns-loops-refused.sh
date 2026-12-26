#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-mediad -Z on an interface whose driver cannot run the loops (veth has no
# combined-napi flag), and with two of the loops' CPUs the same: each time it
# starts again without them, in the same process (the
# pid milan-bridge.sh knows), with the reason in its environment (shared-poll,
# options; src/media_mode.h), tells the board once (AVB_LOOPS_HELPER), and ends
# on SIGTERM. It keeps the CPUs it was started on, which S95avb chooses clear
# of the loops'. Without milan-ctrld it waits for the datapath block, short of
# the threads that need SCHED_FIFO.
# Runs in a private user and network namespace (unshare -rn).
#
# usage: run-netns-loops-refused.sh <build dir>

set -e
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-loops-refused.sh <build dir>}")
	exec timeout --kill-after=5s 60s unshare -rn sh "$0" --inside "$B"
fi
B=$2
TMP=$(mktemp -d)
P=
cleanup() {
	[ -z "$P" ] || kill "$P" 2>/dev/null || true
	wait 2>/dev/null || true
	rm -rf "$TMP"
}
trap cleanup EXIT

fail() {
	echo "FAIL $*"
	sed 's/^/    /' "$TMP/log"
	exit 1
}
# <count> <text>: the log has it that many times within 10 s
wait_log() {
	i=0
	while [ "$(grep -cF -- "$2" "$TMP/log")" -lt "$1" ]; do
		kill -0 "$P" 2>/dev/null || fail "milan-mediad is gone"
		i=$((i + 1))
		[ "$i" -lt 100 ] || fail "not logged $1 times: $2"
		sleep 0.1
	done
}

ip link add veth0 type veth peer name veth1
ip link set veth0 up
ip link set veth1 up
printf '#!/bin/sh\necho "$*" >> "%s/helper"\ngrep SigBlk /proc/self/status > "%s/blocked"\n' "$TMP" "$TMP" > "$TMP/board"
chmod +x "$TMP/board"

# one CPU of those this may run on
cpu=$(sed -n 's/^Cpus_allowed_list:[[:space:]]*\([0-9]*\).*/\1/p' /proc/self/status)
for case in 3:shared-poll 1:options; do
rt_cpu=${case%%:*} why=${case#*:}
: > "$TMP/log"
rm -f "$TMP/helper"
AVB_LOOPS_HELPER="$TMP/board" taskset -c "$cpu" "$B/milan-mediad" -i veth0 -S 0 -x 3,2 -Z -a "$rt_cpu" -b 2 -A 1 -P 70 \
	-d "/milan-dp-refused-$$" -m "/milan-media-refused-$$" 2> "$TMP/log" &
P=$!
wait_log 1 "starting again without the loops"
wait_log 1 "waiting for milan-ctrld's datapath block"
[ "$(grep -c "starting again" "$TMP/log")" -eq 1 ] || fail "started again more than once"
[ "$(cat "/proc/$P/comm")" = milan-mediad ] || fail "comm $(cat "/proc/$P/comm")"
tr '\0' ' ' < "/proc/$P/cmdline" | grep -q -- ' -Z ' || fail "another command line"
got=$(tr '\0' '\n' < "/proc/$P/environ" | sed -n 's/^MILAN_MEDIAD_LOOPS_REFUSED=//p')
[ "$got" = "$why" ] || fail "-a $rt_cpu: started again for '$got', not '$why'"
got=$(sed -n 's/^Cpus_allowed_list:[[:space:]]*//p' /proc/"$P"/task/*/status | sort -u)
[ "$got" = "$cpu" ] || fail "started again on CPU $got, not on the one it was started on ($cpu)"
[ "$(cat "$TMP/helper")" = "loops-refused $P" ] || fail "the board's helper got: $(cat "$TMP/helper" 2>&1)"
grep -q '[[:space:]]0*$' "$TMP/blocked" || fail "the board's helper runs with signals blocked: $(cat "$TMP/blocked" 2>&1)"
kill "$P"
i=0
while kill -0 "$P" 2>/dev/null; do
	i=$((i + 1))
	[ "$i" -lt 30 ] || fail "still there 3 s after SIGTERM"
	sleep 0.1
done
rc=0
wait "$P" || rc=$?
[ "$rc" = 0 ] || fail "stopped while it waited for the datapath block: exit status $rc"
P=
done
echo "PASS loops refused: started again without them in the same process, on its CPUs and for the reason, the board told once," \
	"SIGTERM ends it cleanly"
