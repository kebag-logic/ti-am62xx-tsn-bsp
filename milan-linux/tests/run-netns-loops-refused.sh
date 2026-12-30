#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-mediad -Z on an interface whose driver cannot run the loops (veth has no
# combined-napi flag), with two of the loops' CPUs the same, and under each kind
# of command line that does not isolate the loops' CPUs, 3 and 2: each time it
# starts again without them, in the same process (the
# pid milan-bridge.sh knows), with the reason in its environment (shared-poll,
# options, isolation; src/media_mode.h), tells the board once (AVB_LOOPS_HELPER), and ends
# on SIGTERM. Without milan-ctrld it waits for the datapath block, short of the
# threads that need SCHED_FIFO.
# Runs in private user, network and mount namespaces (in-netns.sh): the kernel's
# lists of isolated and nohz_full CPUs are files of this test.
#
# usage: run-netns-loops-refused.sh <build dir>

set -e
# as make check runs it (Makefile): the daemons log and count their diagnostics, which
# the checks read (src/diagnostics.h)
export AVB_DIAGNOSTICS=1
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-netns-loops-refused.sh <build dir>}")
	exec sh "$(dirname "$0")/in-turn.sh" timeout --kill-after=5s 120s sh "$(dirname "$0")/in-netns.sh" sh "$0" --inside "$B"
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

mkdir "$TMP/cpu"
mount --bind "$TMP/cpu" /sys/devices/system/cpu

# -a's CPU:the isolated CPUs:the nohz_full CPUs:the reason; "no-file" for a
# kernel without CONFIG_NO_HZ_FULL, which has no such list. The released
# command line, "1-3" twice, gets past the check to the driver's flag. The last
# four each lack one loop's CPU in one list: one for each part of the check
for case in 3:1-3:1-3:shared-poll 3:2-3:2,3:shared-poll 1:1-3:1-3:options \
	3:::isolation 3:3:3:isolation 3:1-3::isolation 3::1-3:isolation 3:1-3:no-file:isolation \
	3:1-2:1-3:isolation 3:3:1-3:isolation 3:1-3:1-2:isolation 3:1-3:3:isolation; do
IFS=: read -r rt_cpu isolated nohz why <<EOF
$case
EOF
echo "$isolated" > "$TMP/cpu/isolated"
echo "$nohz" > "$TMP/cpu/nohz_full"
[ "$nohz" != no-file ] || { rm "$TMP/cpu/nohz_full"; nohz=; }
: > "$TMP/log"
rm -f "$TMP/helper"
AVB_LOOPS_HELPER="$TMP/board" "$B/milan-mediad" -i veth0 -S 0 -x 3,2 -Z -a "$rt_cpu" -b 2 -A 1 -P 70 \
	-d "/milan-dp-refused-$$" -m "/milan-media-refused-$$" 2> "$TMP/log" &
P=$!
wait_log 1 "starting again without the loops"
wait_log 1 "waiting for milan-ctrld's datapath block"
[ "$(grep -c "starting again" "$TMP/log")" -eq 1 ] || fail "started again more than once"
[ "$(cat "/proc/$P/comm")" = milan-mediad ] || fail "comm $(cat "/proc/$P/comm")"
tr '\0' ' ' < "/proc/$P/cmdline" | grep -q -- ' -Z ' || fail "another command line"
got=$(tr '\0' '\n' < "/proc/$P/environ" | sed -n 's/^MILAN_MEDIAD_LOOPS_REFUSED=//p')
[ "$got" = "$why" ] || fail "-a $rt_cpu, isolated '$isolated', nohz_full '$nohz': started again for '$got', not '$why'"
[ "$why" != isolation ] || grep -qF "isolated \"$isolated\", nohz_full \"$nohz\"" "$TMP/log" || fail "the lists not logged"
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
echo "PASS loops refused: started again without them in the same process and for the reason, the board told once," \
	"SIGTERM ends it cleanly"
