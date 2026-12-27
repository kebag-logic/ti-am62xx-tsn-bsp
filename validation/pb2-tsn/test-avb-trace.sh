#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Host test of the daemons' record on the microSD (avb-trace.sh run), on a
# procfs tree of its own, with a flexptpd-status and a cyclictest that read
# and print what the test sets:
#
#   - gptp: flexptpd's port as it changes (grandmaster, lock, steps), a
#     second with no Sync and no update of the block, the block gone;
#   - wait: a daemon thread runnable and not run for 50 ms of a second, and
#     one in D, where it waits, and about how long;
#   - daemon: flexptpd restarted under another pid;
#   - probe: cyclictest's worst wake latency at flexptpd's priority and CPU;
#   - log: the syslog's lines from the boot's first, and flexptpd's log's;
#   - obs: milan-obs's summary while it runs; its frozen recorder saved
#     next to the record and re-armed; one save per OBS_SAVE_S, the rest
#     re-armed and counted;
#   - the record: on the "microSD" within a flush, kept through a kill -9;
#     a restart in the same boot appends and copies no log line twice; a
#     SIGTERM writes what is pending, one inside a flush too; one while a
#     log is copied doubles no line after a restart, one at the start is
#     recorded, one ends a probe that does not take it; two files of MAX_KB
#     at most;
#   - stop: exit 1, said, when the trace does not end.
#
# usage: test-avb-trace.sh [BSP root]
# Exit 0 = pass, 1 = fail.

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
BSP=${1:-$(cd "$HERE/../.." && pwd)}
TRACE=$BSP/br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-trace.sh
T=$(mktemp -d) && [ -n "$T" ] && [ -d "$T" ] || { echo "$0: no temporary directory (mktemp): not run" >&2; exit 1; }
export AVB_DIAG_FILE="$T/diag.env" AVB_DIAG_BIN="${TRACE%/*}/avb-diag"
"$AVB_DIAG_BIN" on || exit 1
RUNNER=
cleanup() {
	[ -n "$RUNNER" ] && { pkill -9 -P "$RUNNER" 2>/dev/null; kill -9 "$RUNNER" 2>/dev/null; }
	wait 2>/dev/null
	rm -rf "$T"
}
trap cleanup EXIT
trap 'exit 1' INT TERM
. "$HERE/await-event.sh"
FAILS=0

ok()  { echo "  ok    $*"; }
bad() { echo "  FAIL  $*"; FAILS=$((FAILS + 1)); }

P=$T/proc
KEEP=$T/keep

# a thread's stat line: proc(5)'s fields, state 3, processor 39, rt_priority 40
stat_line() { # pid comm state cpu prio
	f="$1 ($2) $3"
	i=4
	while [ "$i" -le 52 ]; do
		case $i in 39) f="$f $4" ;; 40) f="$f $5" ;; *) f="$f 0" ;; esac
		i=$((i + 1))
	done
	echo "$f"
}
thread() { # pid tid comm state cpu prio run_delay_ns
	mkdir -p "$P/$1/task/$2"
	stat_line "$2" "$3" "$4" "$5" "$6" > "$P/$1/task/$2/stat"
	echo "1000 $7 10" > "$P/$1/task/$2/schedstat"
	echo 0 > "$P/$1/task/$2/wchan"
	[ "$1" = "$2" ] && cp "$P/$1/task/$2/stat" "$P/$1/stat"
}

mkdir -p "$P/sys/kernel/random" "$T/run" "$T/bin" "$T/ram"
echo "100.00 50.00" > "$P/uptime"
echo 11111111-2222-3333-4444-555555555555 > "$P/sys/kernel/random/boot_id"
thread 101 101 flexptpd S 0 53 0
thread 202 202 milan-ctrld S 0 40 0
thread 202 203 aecp S 0 40 0
thread 303 303 milan-mediad S 2 70 0
echo 101 > "$T/run/flexptpd.pid"
echo 202 > "$T/run/milan-ctrld.pid"
echo 303 > "$T/run/milan-mediad.pid"

# flexptpd-status: the port in gptp.txt, its Syncs and updates counting 8 a
# second from the clock unless gptp.pause holds them; none without gptp.txt.
# The trace asks once a round: rounds has a line for each
cat > "$T/bin/flexptpd-status" <<EOF
#!/bin/sh
echo round >> "$T/rounds"
[ "\$1" = flexptpd.eth0 ] && [ -r "$T/gptp.txt" ] || exit 1
n=\$((\$(date +%s) * 8))
[ -r "$T/gptp.pause" ] && n=\$(cat "$T/gptp.pause")
cat "$T/gptp.txt"
echo "updates \$n"
echo "syncRx \$n"
EOF
cat > "$T/bin/cyclictest" <<EOF
#!/bin/sh
echo "\$*" >> "$T/cyclictest.args"
d=1
while [ \$# -gt 0 ]; do [ "\$1" = -D ] && d=\$2; shift; done
sleep "\$d"
echo "T: 0 ( 999) P:53 I:5000 C:    200 Min:      4 Act:    9 Avg:    7 Max:    6123"
EOF
# milan-obs: its recorder's state in obs.state, its calls in obs.calls
cat > "$T/bin/milan-obs" <<EOF
#!/bin/sh
echo "\$1" >> "$T/obs.calls"
case "\$1" in
summary) echo "recorder state=\$(cat "$T/obs.state") records=12 triggers=1 reason=held"; echo "chan cpu2.timer runs=5" ;;
dump) echo "# recorder frozen; trigger held src=2 arg=4242" ;;
rearm) echo armed > "$T/obs.state" ;;
esac
EOF
echo armed > "$T/obs.state"
mkdir -p "$T/obsrun"
chmod +x "$T/bin/flexptpd-status" "$T/bin/cyclictest" "$T/bin/milan-obs"
port() { # gmIdentity locked steps
	printf 'portState SLAVE\nlinkUp 1\nasCapable 1\ngmPresent 1\nlocked %s\ngmIdentity %s\nsteps %s\n' \
		"$2" "$1" "$3" > "$T/gptp.txt.new"
	printf 'gmChanges 1\nlogSyncInterval -3\nsyncTimeouts 0\nannounceTimeouts 0\n' >> "$T/gptp.txt.new"
	mv "$T/gptp.txt.new" "$T/gptp.txt"
}
port 3cc0c6.fffe.0a0001 1 0

printf 'Dec  3 05:00:01 bridge kernel: booting\nDec  3 05:00:02 bridge milan-ctrld[202]: link up\n' > "$T/messages"
echo "flexptpd: started" > "$T/flexptpd.log"

export AVB_ENV=/dev/null AVB_INTERFACE=eth0 AVB_TRACE_DIR="$KEEP" AVB_TRACE_RUN="$T/ram" \
	AVB_TRACE_FLUSH_S=1 AVB_TRACE_PROBE_S=1 AVB_TRACE_WAIT_MS=20 AVB_TRACE_PROC="$P" \
	AVB_TRACE_PIDS="flexptpd=$T/run/flexptpd.pid milan-ctrld=$T/run/milan-ctrld.pid milan-mediad=$T/run/milan-mediad.pid" \
	AVB_TRACE_STATUS="$T/bin/flexptpd-status" AVB_TRACE_CYCLICTEST="$T/bin/cyclictest" \
	AVB_TRACE_SYSLOG="$T/messages" AVB_GPTP_LOG="$T/flexptpd.log" \
	AVB_TRACE_OBS="$T/bin/milan-obs" AVB_TRACE_OBS_S=1 AVB_TRACE_OBS_SAVE_S=3600 \
	MILAN_OBS_RUN="$T/obsrun"

start_runner() {
	# ended by the kernel if this test is killed
	setpriv --pdeathsig TERM sh "$TRACE" run > "$T/runner.out" 2>&1 &
	RUNNER=$!
}
runner_gone() { ! kill -0 "$RUNNER" 2>/dev/null; }
# Bound graceful shutdown so a target-shell failure cannot hang the suite.
stop_runner() {
	kill "$RUNNER"
	: > "$T/sent"
	if ! await runner_gone; then
		bad "SIGTERM did not stop the trace"
		pkill -9 -P "$RUNNER" 2>/dev/null
		kill -9 "$RUNNER" 2>/dev/null
	fi
	wait "$RUNNER" 2>/dev/null
	RUNNER=
}
# a line matching the pattern: in the record, in the file moved aside, or read
# by the trace (in RAM or in the record)
in_record() { grep -qs -- "$1" "$KEEP/trace.log"; }
moved_aside() { grep -qs -- "$1" "$KEEP/trace.log.1"; }
read_in() { grep -rqs -- "$1" "$T/ram" "$KEEP"; }
expect() { # description pattern
	if await in_record "$2"; then ok "$1"; else bad "$1: no line like '$2' in the record"; fi
}

echo "--- avb-trace.sh run, on a procfs of its own ---"
start_runner
expect "it starts, with the boot's id" " start avb-trace [0-9]* on boot 11111111-2222"
expect "the syslog from the boot's first line" " log syslog Dec  3 05:00:01 bridge kernel: booting"
expect "flexptpd's log" " log flexptpd flexptpd: started"
expect "flexptpd's port at the start" " gptp portState SLAVE; gmIdentity 3cc0c6.fffe.0a0001; locked 1; steps 0;"
expect "a probe at flexptpd's priority and CPU, its worst wake latency" \
	" probe flexptpd's priority 53 on CPU 0: wake latency at most 6123 us, 7 us on average"
grep -q -- "-p 53 -a 0 -i 5000 -D 1" "$T/cyclictest.args" 2>/dev/null &&
	ok "cyclictest asked for the daemon's priority and CPU" ||
	bad "cyclictest's arguments: $(sort -u "$T/cyclictest.args" 2>/dev/null)"

port 3cc0c6.fffe.0b0002 0 2
expect "a grandmaster change, with the lock and the step count" \
	" gptp locked 1 -> 0; gmIdentity 3cc0c6.fffe.0a0001 -> 3cc0c6.fffe.0b0002; steps 0 -> 2;"

echo $(($(date +%s) * 8)) > "$T/gptp.pause"
expect "a second with no Sync" " gptp 0 Syncs in the last second, 8 asked (logSyncInterval -3)"
expect "a second with no update of the block" " gptp the block not updated in the last second"
rm -f "$T/gptp.pause"

mv "$T/gptp.txt" "$T/gptp.gone"
expect "the block gone" " gptp no status block flexptpd.eth0"
mv "$T/gptp.gone" "$T/gptp.txt"
expect "the block back" " gptp status block flexptpd.eth0 back"

echo "1000 50000000 12" > "$P/202/task/203/schedstat"
expect "a thread runnable and not run 50 ms of a second" \
	" wait milan-ctrld tid 203 (aecp) runnable and not run for 50 ms of the last second"

# where first, D after it: the trace names the place once, at its first look at a thread in D
echo jbd2_log_wait_commit > "$P/202/task/202/wchan"
stat_line 202 milan-ctrld D 0 40 > "$P/202/task/202/stat"
expect "a thread in D, where it waits" " wait milan-ctrld tid 202 (milan-ctrld) in D, waiting in jbd2_log_wait_commit"
sleep 0.6
stat_line 202 milan-ctrld S 0 40 > "$P/202/task/202/stat"
expect "out of D, and about how long" " wait milan-ctrld tid 202 (milan-ctrld) out of D after about [0-9]* ms"

thread 111 111 flexptpd S 0 53 0
# whole at once: an empty pid file is a daemon gone
echo 111 > "$T/run/flexptpd.pid.new"
mv "$T/run/flexptpd.pid.new" "$T/run/flexptpd.pid"
expect "flexptpd restarted under another pid" " daemon flexptpd pid 101 -> 111"

# on the microSD within a flush: counted in the trace's own rounds, which a slow
# host makes longer, not more
before=$(wc -l < "$T/rounds")
echo "Dec  3 05:01:00 bridge milan-ctrld[202]: grandmaster 3cc0c6fffe0b0002" >> "$T/messages"
expect "a syslog line as it comes" " log syslog Dec  3 05:01:00 bridge milan-ctrld\[202\]: grandmaster"
rounds=$(($(wc -l < "$T/rounds") - before))
[ "$rounds" -le 3 ] && ok "in the record within 3 of the trace's rounds, a flush each" ||
	bad "in the record after $rounds of the trace's rounds, not within 3, a flush each"
expect "the wall clock with each flush" " clock 20[0-9-]*T[0-9:]*Z"

[ -s "$T/obs.calls" ] && bad "milan-obs asked while it was not running" ||
	ok "milan-obs not asked while it does not run"
# ten saved in earlier runs, with a later date than this run's: the board starts in 1970 each time
for i in 01 02 03 04 05 06 07 08 09 10; do
	touch -d '2099-01-01 10:00' "$KEEP/obs-0000$i-50.00.txt"
done
# and one of an older release, whose names had no number
touch -d '2099-01-01 10:00' "$KEEP/obs-8000.00.txt"
touch "$T/obsrun/found"
expect "the observer's summary while it runs" " obs recorder state=armed records=12"
expect "each line of it" " obs chan cpu2.timer runs=5"
echo frozen > "$T/obs.state"
expect "a frozen recorder, saved and re-armed" " obs recorder state=frozen .*; saved as obs-000011-100.00.txt, re-armed"
grep -q "trigger held src=2" "$KEEP/obs-000011-100.00.txt" 2>/dev/null && grep -q rearm "$T/obs.calls" &&
	ok "the recorder's dump next to the record, then re-armed" || bad "no saved dump or no re-arm"
echo frozen > "$T/obs.state"
expect "frozen again within OBS_SAVE_S: re-armed, counted, not saved" \
	" obs 1 frozen recorder(s) re-armed unsaved (one save per 3600 s)"
[ "$(cd "$KEEP" && echo obs-*)" = "$(cd "$KEEP" && echo obs-00000[2-9]-* obs-00001[01]-*)" ] &&
	ok "the one without a number and the lowest number went, whatever the files' dates" || bad "kept: $(cd "$KEEP" && echo obs-*)"
[ "$(grep -c '^dump' "$T/obs.calls")" = 1 ] && [ "$(grep -c '^rearm' "$T/obs.calls")" = 2 ] &&
	ok "one dump for two triggers" || bad "dumps: $(grep -c '^dump' "$T/obs.calls"), want 1"
rm -f "$T/obsrun/found"

echo "--- kept through a kill -9 ---"
before=$(wc -l < "$KEEP/trace.log")
pkill -9 -P "$RUNNER"; kill -9 "$RUNNER"; wait "$RUNNER" 2>/dev/null; RUNNER=
[ "$(wc -l < "$KEEP/trace.log")" -ge "$before" ] && [ "$before" -gt 10 ] &&
	ok "the record holds its $before lines after a kill -9" || bad "the record after a kill -9: $(wc -l < "$KEEP/trace.log") lines"

echo "--- a restart in the same boot ---"
echo "Dec  3 05:02:00 bridge kernel: after the restart" >> "$T/messages"
start_runner
expect "the restart appends" " log syslog Dec  3 05:02:00 bridge kernel: after the restart"
n=$(grep -c " start avb-trace " "$KEEP/trace.log")
[ "$n" = 2 ] && ok "both starts in the one record" || bad "$n starts in the record"
n=$(grep -c "bridge kernel: booting" "$KEEP/trace.log")
[ "$n" = 1 ] && ok "no syslog line copied twice" || bad "the boot's first syslog line $n times"

echo "--- a SIGTERM writes what is pending ---"
sleep 1.2
echo "Dec  3 05:03:00 bridge kernel: the last line" >> "$T/messages"
await read_in "bridge kernel: the last line" || bad "the last line before the SIGTERM never read"
stop_runner
grep -q " log syslog Dec  3 05:03:00 bridge kernel: the last line" "$KEEP/trace.log" &&
	grep -q " stop avb-trace " "$KEEP/trace.log" &&
	ok "the last line and the stop, written at the SIGTERM" || bad "the SIGTERM: $(tail -n 3 "$KEEP/trace.log")"

# start_held <command> <pattern>: the trace with a stand-in for COMMAND, which does its work and then, if it wrote
# a line with PATTERN, holds the script until the SIGTERM is sent, 60 s at most
start_held() {
	rm -rf "$T/slow" "$T/sent" "$T/aside"
	mkdir "$T/slow"
	cat > "$T/slow/$1" <<EOF
#!/bin/sh
PATH=/usr/bin:/bin
out=$T/slow/out.\$\$
$1 "\$@" > "\$out" || exit
cat "\$out"
[ $1 = mv ] && out=\$2
grep -qs "$2" "\$out" || exit 0
: > "$T/aside"
i=0
while [ ! -e "$T/sent" ] && [ "\$i" -lt 600 ]; do sleep 0.1; i=\$((i + 1)); done
EOF
	chmod +x "$T/slow/$1"
	fast=$PATH
	PATH=$T/slow:$PATH
	start_runner
	PATH=$fast
}

echo "--- a SIGTERM inside a flush ---"
start_held mv "inside the flush"
echo "Dec  3 05:03:30 bridge kernel: inside the flush" >> "$T/messages"
await [ -e "$T/aside" ] || bad "the line never moved aside by a flush"
stop_runner
grep -q " log syslog Dec  3 05:03:30 bridge kernel: inside the flush" "$KEEP/trace.log" &&
	[ "$(tail -n 2 "$KEEP/trace.log" | grep -c " stop avb-trace ")" = 1 ] &&
	ok "the lines of the flush, then the stop" || bad "the SIGTERM inside a flush: $(tail -n 3 "$KEEP/trace.log")"

echo "--- a SIGTERM while a log's lines are copied ---"
start_held head "inside the copy"
echo "Dec  3 05:03:40 bridge kernel: inside the copy" >> "$T/messages"
await [ -e "$T/aside" ] || bad "the line never copied"
stop_runner
echo "Dec  3 05:03:41 bridge kernel: after the copy" >> "$T/messages"
start_runner
expect "the restart goes on after it" " log syslog Dec  3 05:03:41 bridge kernel: after the copy"
stop_runner
n=$(grep -c "bridge kernel: inside the copy" "$KEEP/trace.log")
[ "$n" = 1 ] && ok "the line copied once" || bad "the line copied at the SIGTERM is in the record $n times"

echo "--- a SIGTERM at the start ---"
stops=$(grep -c " stop avb-trace " "$KEEP/trace.log")
start_held cut "^100.00"
await [ -e "$T/aside" ] || bad "the start never recorded"
stop_runner
[ "$(grep -c " stop avb-trace " "$KEEP/trace.log")" = $((stops + 1)) ] &&
	ok "the stop is recorded: no probe starts before a SIGTERM is handled" || bad "ended by the SIGTERM with no stop recorded"

echo "--- a probe that a SIGTERM does not end ---"
# One just forked can lose it, in about 1 of 50 stops within 6 ms of the start: too rare for a row here. A suspended
# probe does not take it either, each time. It is the oldest child, once a probe has run
probes=$(grep -c " probe " "$KEEP/trace.log")
probed() { [ "$(grep -c " probe " "$KEEP/trace.log")" -gt "$probes" ]; }
start_runner
await probed || bad "no probe ran"
probe=$(pgrep -o -P "$RUNNER")
kill -STOP "$probe"
stop_runner
kill -0 "$probe" 2>/dev/null && bad "the probe is left" || ok "the trace ends, and the probe with it"

echo "--- the shell's read ---"
# a child that BusyBox ash forks as a signal arrives can spin in it for ever; a host's sh does not show it
n=$(grep -cE '\|[^|]*read |while (IFS= )?read ' "$TRACE")
[ "$n" = 0 ] && ok "no loop on the shell's read, no read behind a pipe" || bad "the shell's read in $n loops or pipes"

echo "--- stop, and a trace that does not end ---"
sh -c 'trap "" TERM; : > "$1"; while [ -d "$2" ]; do /bin/sleep 0.2; done' stuck "$T/stuck" "$T/ram" &
RUNNER=$!
echo "$RUNNER" > "$T/ram/avb-trace.pid"
await [ -e "$T/stuck" ]
sh "$TRACE" stop 2> "$T/stop.err" && bad "stop: exit 0 with the trace still there" ||
	ok "stop: exit 1"
grep -q "still running after the stop (pid $RUNNER)" "$T/stop.err" && [ -s "$T/ram/avb-trace.pid" ] &&
	ok "said, the pid file kept: a start starts no second one" || bad "stop: said $(cat "$T/stop.err")"
kill -9 "$RUNNER"
wait "$RUNNER" 2>/dev/null
RUNNER=
sh "$TRACE" stop && ok "stop with none running: exit 0" || bad "stop with none running failed"
rm -f "$T/ram/avb-trace.pid"

echo "--- two files of MAX_KB at most ---"
i=0
while [ "$i" -lt 200 ]; do echo "Dec  3 05:04:00 bridge filler line $i of the syslog, to fill the record"; i=$((i + 1)); done >> "$T/messages"
AVB_TRACE_MAX_KB=4 start_runner
await moved_aside "05:04:00 bridge filler line 199 " || bad "the first 200 lines never moved aside"
i=0
while [ "$i" -lt 200 ]; do echo "Dec  3 05:05:00 bridge filler line $i of the syslog, to fill the record"; i=$((i + 1)); done >> "$T/messages"
await moved_aside "05:05:00 bridge filler line 199 " || bad "the next 200 lines never moved aside"
stop_runner
a=$(wc -c < "$KEEP/trace.log"); b=$(wc -c < "$KEEP/trace.log.1" 2>/dev/null || echo 0)
# a file is moved aside past 4 KB: each holds at most 4 KB and the last flush
[ "$b" -gt 4096 ] && [ "$b" -lt 40000 ] && [ "$a" -lt 40000 ] &&
	ok "trace.log.1 moved aside past 4 KB ($b octets), trace.log $a octets" ||
	bad "the files past MAX_KB: trace.log $a, trace.log.1 $b octets"

if [ "$FAILS" -ne 0 ]; then
	echo "--- the record ---"; cat "$KEEP/trace.log.1" "$KEEP/trace.log" 2>/dev/null | tail -n 60
	echo "--- the runner ---"; cat "$T/runner.out"
	echo "test-avb-trace: FAIL ($FAILS)"
	exit 1
fi
echo "test-avb-trace: PASS"
