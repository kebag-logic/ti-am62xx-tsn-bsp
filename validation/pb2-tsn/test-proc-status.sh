#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Host test of how avb-irq.sh and avb-cgroup.sh read a busy thread in /proc
# (#317). The kernel writes /proc/<pid>/status anew for each read that goes
# back in the file, and its length changes with the thread's state. A reader
# that goes back after each line, as bash's read does, then loses lines: a
# NAPI thread in its right place read as "CPU ?", and S95avb took eth0 down.
#
#   - a process that works half of the time, READS reads each: thread_state
#     gives its CPUs every time, ppid_of its parent every time;
#   - that process was seen both running and sleeping, or the test shows
#     nothing;
#   - CPUs that cannot be read stay a failure: "CPU ?" in napi-verify's line.
#
# The functions are taken out of the scripts and run by bash, the board's
# /bin/sh (BR2_SYSTEM_BIN_SH_BASH): dash does not go back in the file.
#
# usage: test-proc-status.sh [BSP root]
# Exit 0 = pass, 1 = fail.

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
SBIN=${1:-$HERE/../..}/br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin
READS=2000
T=$(mktemp -d) && [ -n "$T" ] && [ -d "$T" ] || { echo "$0: no temporary directory (mktemp): not run" >&2; exit 1; }
BUSY=
trap '[ -z "$BUSY" ] || kill "$BUSY" 2>/dev/null; rm -rf "$T"' EXIT INT TERM
FAILS=0

ok()  { echo "  ok    $*"; }
bad() { echo "  FAIL  $*"; FAILS=$((FAILS + 1)); }

function_of() { # <script> <function>: its text, which must be there
	sed -n "/^$2() {/,/^}/p" "$SBIN/$1" | grep . || { echo "$0: no $2 in $1" >&2; exit 1; }
}
{
	function_of avb-irq.sh thread_state && function_of avb-irq.sh allowed_of && function_of avb-irq.sh verify_line &&
		function_of avb-cgroup.sh ppid_of
} > "$T/functions" || exit 1

# awake for half a millisecond, asleep for the next
python3 -I -c '
import time
while True:
    end = time.perf_counter() + 0.0005
    while time.perf_counter() < end:
        pass
    time.sleep(0.0005)' &
BUSY=$!

cat > "$T/reads" <<'EOF'
PROC=/proc
. "$1"
pid=$2 parent=$3 cpus=$4 reads=$5
other_cpus=0 other_parent=0 running=0 sleeping=0 i=0
while [ "$i" -lt "$reads" ]; do
	i=$((i + 1))
	state=$(thread_state "$pid")
	set -- $state
	[ "${4:-}" = "$cpus" ] || other_cpus=$((other_cpus + 1))
	[ "$(ppid_of "$pid")" = "$parent" ] || other_parent=$((other_parent + 1))
	read -r stat < "/proc/$pid/stat"
	case "${stat##*) }" in R*) running=$((running + 1)) ;; S*) sleeping=$((sleeping + 1)) ;; esac
done
echo "$other_cpus $other_parent $running $sleeping"
EOF
CPUS=$(awk '$1 == "Cpus_allowed_list:" { print $2 }' "/proc/$BUSY/status")
# shellcheck disable=SC2046 # four counts
set -- $(bash --posix "$T/reads" "$T/functions" "$BUSY" $$ "$CPUS" "$READS")
[ "$#" = 4 ] || { echo "$0: the reads did not end: '$*'" >&2; exit 1; }

if [ "$3" -ge $((READS / 100)) ] && [ "$4" -ge $((READS / 100)) ]; then
	ok "the process read was running $3 times and sleeping $4 times of $READS"
else
	bad "the process read was running $3 times and sleeping $4 times of $READS: too few to show anything"
fi
if [ "$1" = 0 ]; then ok "thread_state: its CPUs, $CPUS, in each of $READS reads"
else bad "thread_state: other CPUs than $CPUS in $1 of $READS reads"; fi
if [ "$2" = 0 ]; then ok "ppid_of: its parent in each of $READS reads"
else bad "ppid_of: another parent, or none, in $2 of $READS reads"; fi

# a status without the line
mkdir -p "$T/proc/$BUSY"
cat "/proc/$BUSY/stat" > "$T/proc/$BUSY/stat"
echo "0::/" > "$T/proc/$BUSY/cgroup"
grep -v '^Cpus_allowed_list:' "/proc/$BUSY/status" > "$T/proc/$BUSY/status"
line=$(PROC=$T/proc vfails=0 bash --posix -c '. "$1"; verify_line thread "$2" 0 0 0; echo "failures $vfails"' _ "$T/functions" "$BUSY")
case "$line" in
*FAIL*"CPU ? "*"failures 1") ok "no CPUs in status: a failure of napi-verify, with CPU ?" ;;
*) bad "no CPUs in status: $line" ;;
esac

[ "$FAILS" = 0 ] || { echo "test-proc-status: $FAILS failed" >&2; exit 1; }
echo "test-proc-status: PASS"
