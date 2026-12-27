#!/bin/sh
# SPDX-License-Identifier: MIT
# The board side of a run, on the bridge and on the partner: ssh BOARD sh -s -- COMMAND ARGS < board.sh
# Everything it writes is in $D, but the load's file in /data. RUN is the run's name; its files are in $D/RUN.
# run-ab.py's commands:
#   state                the board's state, a fact a line
#   sample RUN           the bridge's 10 counters and its load once in each second of uptime, until the login ends
#   uptimes              for each line read, "UPTIME BOOT_ID" (the clock anchors)
#   start-load RUN SECS  the load in the background, and an iperf3 server for one client: "iperf3 -s running"
#   load RUN SECS        the bridge's half of the load for SECS (README), in the bulk cgroup
#   save RUN             all this board knows of the run, read only; its last line "saved whole", or exit 1
#   stop                 end the load and all else in $D; last line "left 0", or "left N: PIDS" and exit 1
#                        (a process that cannot be read counts as left, and is not killed)
set -u
# The roots a desk test replaces; on a board, the system's own.
D=${D:-/tmp/usb-audio-ab} PROC=${PROC:-/proc} DATA=${DATA:-/data} CGROUP=${CGROUP:-/sys/fs/cgroup}
OSREL=${OSREL:-/usr/lib/os-release} LOG=${LOG:-/var/log/messages} SYS=${SYS:-/sys}
F=$DATA/usb-audio-ab.load R=$D/${2:-none} PIDFILE=/run/avb/milan-mediad.pid

boot() { cat "$PROC/sys/kernel/random/boot_id"; }
bulk() { echo $$ > "$CGROUP/bulk/cgroup.procs"; }    # the bulk cgroup: CPUs 0-3, below the media
args() { tr '\0' ' ' 2> /dev/null < "$PROC/$1/cmdline"; }
sid() { sed 's/.*) //' "$PROC/$1/stat" 2> /dev/null | cut -d' ' -f4; }
# The processes of a run: each names usb-audio-ab in its command line. This login's own are left out. One whose
# session cannot be read is listed; one whose command line cannot be read is listed as ?PID.
run_pids() {
	me=$(sid $$)
	for d in "$PROC"/[0-9]*; do
		p=${d##*/}
		if c=$(args "$p"); then
			case $c in *usb-audio-ab*) [ "$(sid "$p")" = "${me:-none}" ] || [ ! -d "$d" ] || echo "$p" ;; esac
		elif [ -d "$d" ]; then echo "?$p"; fi
	done
}
end_pids() { s=$1; shift; for p; do case $p in \?*) ;; *) kill "$s" "$p" 2> /dev/null ;; esac; done; }
# The iperf3 server of DIR, port 5201 (0x1451) listening (state 0A) within 2 s.
serve() {
	bulk
	iperf3 -s ${2:-} -i 0.5 -D -I "$1/iperf3.pid" --logfile "$1/iperf3.log" --forceflush
	i=0
	while [ $i -lt 20 ]; do
		cat "$PROC/net/tcp" "$PROC/net/tcp6" 2> /dev/null | grep -q ':1451 [0-9A-F]*:0000 0A ' &&
			echo "iperf3 -s running" && return
		sleep 0.1
		i=$((i + 1))
	done
	return 1
}
load_state() {
	n=0 i=0
	for p in $(cat "$R/workers" 2> /dev/null); do kill -0 "$p" 2> /dev/null && n=$((n + 1)); done
	case $(args "$(cat "$R/iperf3.pid" 2> /dev/null)") in *usb-audio-ab*) i=1 ;; esac
	echo "load=$n iperf3=$i"
}
part() { echo "== $*"; o=$("$@" 2>&1) && [ -n "$o" ] || { o="$o unavailable: $*"; bad=1; }; echo "$o"; }

case ${1:-} in
state)
	BUILD_ID="" VERSION=""
	. "$OSREL"
	echo "build ${BUILD_ID:-${VERSION:-}}"     # the partner's image has no BUILD_ID
	echo "boot $(boot)"
	echo "id $(cat "$SYS/class/net/eth0/address")"
	for p in milan-ctrld milan-mediad flexptpd; do q=$(pidof $p); echo "$p: $([ -n "$q" ] && args "$q" || echo none)"; done
	echo "loops-refused $([ -e /run/avb/loops-refused ] && echo yes || echo no)"
	echo "missing-tools $(for t in milan-dp iperf3 ethtool tc; do command -v $t > /dev/null || printf '%s,' $t; done)none"
	echo "iperf3 $(pidof iperf3 > /dev/null && echo running || echo none)"
	echo "run_processes $(run_pids | wc -l)"
	echo "staged $([ -e "$D" ] && sha256sum "$D/board.sh" 2> /dev/null | cut -c1-64 || echo none)"
	echo "gptp $(milan-dp -g flexptpd.eth0 | grep -E '^(port_state|locked)=' | tr '\n' ' ')"
	milan-dp | grep -E '^(listener1_locked|talker_(late|underruns|send_errors))='
	;;
sample)
	b=$(boot)
	c='^(playout_(underruns|placements|jumps)|usb_(in|out)_missed|listener1_(seq_mismatch|stream_interrupted|'
	c="${c}media_unlocked|late_timestamp|underruns))="
	while :; do
		u=$(cut -d' ' -f1 "$PROC/uptime")
		echo "$u $b $(milan-dp | grep -E "$c" | tr '\n' ' ')$(load_state)"
		# to the middle of the next second of uptime
		sleep "$(awk -v u="$u" '{ d = int(u) + 1.5 - $1; printf "%.3f", (d > 0 ? d : 0) }' "$PROC/uptime")"
	done ;;
uptimes) b=$(boot); while read -r _; do echo "$(cut -d' ' -f1 "$PROC/uptime") $b"; done ;;
start-load)
	[ ! -e "$R/saved" ] || { echo "refused: $2 is saved"; exit 1; }
	mkdir -p "$R"
	setsid sh "$D/board.sh" load "$2" "$3" > "$R/load.log" 2>&1 < /dev/null &
	serve "$R" -1 ;;
load)
	# Four SCHED_OTHER spinners, not pinned (isolcpus keeps them on CPU 0): one on CPU 1 to 3 would take 50 ms of
	# each second from the media loops there (the fair server). stress-ng on CPU 0, logger 10 lines a second, a
	# 4 KiB fsync'd write to $F each second. The timer sleeps a second at a time, so that nothing outlives a TERM.
	pids=
	trap 'kill $pids 2> /dev/null; exit 0' TERM INT     # before the first worker: a TERM at any point stops all
	bulk
	for c in 0 1 2 3; do sh -c 'while :; do :; done' usb-audio-ab-load & pids="$pids $!"; done
	stress-ng --cpu 1 --taskset 0 --timeout "$3" --quiet --keep-name --temp-path "$R" & pids="$pids $!"
	(while :; do logger -t usb-audio-ab-load "tick $(cut -d' ' -f1 "$PROC/uptime")"; sleep 0.1; done) & pids="$pids $!"
	(while dd if=/dev/zero of="$F" bs=4096 count=1 conv=fsync 2> /dev/null; do sleep 1; done) & pids="$pids $!"
	echo "$pids" > "$R/workers"
	end=$(($(cut -d. -f1 "$PROC/uptime") + $3))
	while [ "$(cut -d. -f1 "$PROC/uptime")" -lt "$end" ]; do sleep 1; done
	kill $pids 2> /dev/null ;;
save)
	bad=0
	mkdir -p "$R" && : > "$R/saved" || bad=1            # from here on start-load refuses this run
	echo "boot $(boot)"
	part cat "$PROC/uptime"
	part milan-dp
	part milan-dp -g flexptpd.eth0
	part ethtool -S eth0
	part tc -s qdisc show dev eth0
	part load_state
	for f in "$R/load.log" "$R/iperf3.log" "$D/iperf3.log"; do if [ -s "$f" ]; then part cat "$f"; fi; done
	part tail -n 300 "$LOG"
	[ $bad = 0 ] && echo "saved whole" ;;
stop)
	end_pids -TERM $(run_pids)
	i=0
	while [ -n "$(run_pids)" ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
	[ -z "$(run_pids)" ] || { end_pids -KILL $(run_pids); sleep 1; }
	left=$(run_pids)
	[ -z "$left" ] || { echo "left $(echo "$left" | wc -l): $(echo $left)"; exit 1; }
	echo "left 0" ;;

# ---- the operator's commands (README): run-ab.py makes none of them ----
stage) # [serve]: make $D with avb.env without SRP; serve: an iperf3 server there too
	mkdir "$D" && sed 's/^AVB_SRP_DOMAIN=.*/AVB_SRP_DOMAIN=none/' /etc/avb/avb.env > "$D/avb.env" || exit 1
	if [ "${2:-}" = serve ]; then serve "$D"; else grep '^AVB_SRP_DOMAIN=none' "$D/avb.env"; fi ;;
stack) # [staged]: S95avb restart, on $D/avb.env
	if [ "${2:-}" = staged ]; then export AVB_ENV="$D/avb.env"; fi
	/etc/init.d/S95avb restart ;;
mediad-halt) # TERM, 3 s, KILL, as milan-bridge.sh halt: "stopped" or "alive"
	p=$(cat $PIDFILE)
	start-stop-daemon -K -s TERM -p $PIDFILE
	i=0
	while kill -0 "$p" 2> /dev/null && [ $i -lt 30 ]; do sleep 0.1; i=$((i + 1)); done
	kill -0 "$p" 2> /dev/null && { kill -9 "$p"; sleep 1; }
	if kill -0 "$p" 2> /dev/null; then echo alive; else rm -f $PIDFILE; echo stopped; fi ;;
mediad-start) # ARGS: start milan-mediad as milan-bridge.sh does; prints its command line
	shift
	( echo -1000 > /proc/self/oom_score_adj
	start-stop-daemon -S -b -m -p $PIDFILE -x /usr/sbin/milan-mediad -- "$@" )
	sleep 1
	args "$(cat $PIDFILE)"; echo ;;
unstage) # remove $D and the load's file; exits with rm's status
	rm -rf "$D" "$F"; s=$?
	for p in "$D" "$F"; do if [ -e "$p" ]; then echo "$p left"; else echo "$p gone"; fi; done
	exit $s ;;
*) echo "usage: the commands at the top of board.sh" >&2; exit 2 ;;
esac
