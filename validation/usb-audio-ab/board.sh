#!/bin/sh
# SPDX-License-Identifier: MIT
# usb-audio-ab.sh's board side, on the bridge and on the partner. The host runs it as
#   ssh BOARD sh -s -- COMMAND ARGS < board.sh
# and the long-running parts from the run's staged copy, DIR/board.sh. DIR is the run's own
# directory, /tmp/usb-audio-ab-RUN: a run creates it, and only removes it and what it holds.
#
#   state                the board's state, compared before and after a run (one fact a line)
#   uptime               the board's uptime in seconds
#   stage DIR            create DIR (refused when it exists), with avb.env copied with AVB_SRP_DOMAIN=none
#   stack [ENV]          /etc/init.d/S95avb restart, with AVB_ENV=ENV when given
#   media                the running milan-mediad: its command line, refused loops, its last loop line
#   gptp                 flexptpd's port state and lock
#   listener N           listener N's lock and frames received
#   start-load DIR SECONDS  DIR/board.sh load in the background, its log in DIR/load.log
#   load DIR SECONDS     the board half of the load for SECONDS (README), in the bulk cgroup
#   load-check DIR       "load N/7 iperf3 N/1": the load's workers and the iperf3 server alive
#   iperf3-server DIR [-1]  an iperf3 server in the bulk cgroup, its PID in DIR/iperf3.pid, its log DIR/iperf3.log
#   iperf3-rate DIR      "AGE RATE UNIT": how many seconds ago the server logged its last interval, and its rate
#   burst DIR NAME MS SECONDS  fifo-burst on CPU 1 at SCHED_FIFO 65, in the bulk cgroup
#   burst-result DIR NAME  the bursts done, from fifo-burst's end line (nothing while it runs)
#   stop DIR             stop the processes DIR's PID files name, when their command line names DIR
#   unstage DIR          remove DIR and the load's file in /data
#   diag                 the bridge's counters once a second, its uptime first, until the login ends
#   mediad-args          the partner's milan-mediad arguments (its pidfile's process)
#   mediad-halt          stop milan-mediad as milan-bridge.sh halt does; last line "stopped" or "alive"
#   mediad-start ARGS    start milan-mediad as milan-bridge.sh does; prints its command line
set -u
PIDFILE=/run/avb/milan-mediad.pid

bulk() { echo $$ > /sys/fs/cgroup/bulk/cgroup.procs; }    # the bulk cgroup: CPUs 0-3, below the media
own() { [ -n "$2" ] && tr '\0' ' ' < "/proc/$2/cmdline" 2>/dev/null | grep -q -- "$1"; }   # DIR PID

case ${1:-} in
state)
	. /usr/lib/os-release
	echo "build $BUILD_ID"
	echo "boot $(cat /proc/sys/kernel/random/boot_id)"
	g=$(ls -d /sys/kernel/config/usb_gadget/*/functions 2> /dev/null | head -1)
	echo "req_number $(cat "$g/uac2.0/req_number" 2> /dev/null || echo none) submit_cpu $(cat "$g/ncm.usb0/submit_cpu" 2> /dev/null || echo none)"
	for p in milan-ctrld milan-mediad flexptpd; do
		q=$(pidof $p)
		echo "$p: $([ -n "$q" ] && tr '\0' ' ' < /proc/$q/cmdline || echo none)"
	done
	for t in /proc/[0-9]*/task/[0-9]*; do
		c=$(cat $t/comm 2> /dev/null)
		case $c in u_ether* | irq/*dwc3* | napi/usb0* | milan-playout | milan-listener | milan-talker)
			echo "thread $c $(chrt -p ${t##*/} | sed -n 's/.*: //p' | tr '\n' ' ')cpus $(sed -n 's/^Cpus_allowed_list:\t//p' $t/status)" ;;
		esac
	done | sort
	echo "loops-refused $([ -e /run/avb/loops-refused ] && echo yes || echo no)"
	echo "iperf3 $(pidof iperf3 > /dev/null && echo running || echo none)"
	echo "local.env $(sha256sum /data/etc/avb/local.env 2> /dev/null | cut -c1-64)"
	echo "staged $(ls -d /tmp/usb-audio-ab-* 2> /dev/null | tr '\n' ' ')none"
	;;
uptime)
	cut -d' ' -f1 /proc/uptime
	;;
stage)
	mkdir "$2" || exit 1
	sed 's/^AVB_SRP_DOMAIN=.*/AVB_SRP_DOMAIN=none/' /etc/avb/avb.env > "$2/avb.env"
	grep -c '^AVB_SRP_DOMAIN=none' "$2/avb.env"
	;;
stack)
	if [ -n "${2:-}" ]; then AVB_ENV=$2 /etc/init.d/S95avb restart; else /etc/init.d/S95avb restart; fi
	;;
media)
	p=$(pidof milan-mediad)
	tr '\0' ' ' < /proc/$p/cmdline
	echo
	[ -e /run/avb/loops-refused ] && echo loops-refused
	grep -E "milan-mediad\[$p\]: (media-mode|rtc-poll: listener loop:)" /var/log/messages | tail -1
	;;
gptp)
	milan-dp -g flexptpd.eth0 | grep -E '^(port_state|locked)='
	;;
listener)
	milan-dp | grep -E "^listener$2_(locked|frames_rx)="
	;;
start-load)
	setsid sh "$2/board.sh" load "$2" "$3" > "$2/load.log" 2>&1 < /dev/null &
	;;
load)
	# four SCHED_OTHER spinners, not pinned (isolcpus keeps them on CPU 0, where the product puts user work),
	# stress-ng --cpu 1 on CPU 0, logger 10 lines a second, a 4 KiB fsync'd write to one file in /data each second.
	# Not pinned on purpose: a SCHED_OTHER task pinned to CPU 1-3 takes 50 ms of each second from the SCHED_FIFO
	# media loops there (the fair server), which interrupts every stream once a second whatever the USB path does.
	d=$2 secs=$3 f=/data/$(basename "$2").load
	bulk
	echo $$ > "$d/load.pid"
	pids=
	for c in 0 1 2 3; do
		sh -c 'while :; do :; done' &
		pids="$pids $!"
	done
	stress-ng --cpu 1 --taskset 0 --timeout "$secs" --quiet &
	pids="$pids $!"
	(while :; do logger -t usb-audio-ab-load "tick $(cut -d' ' -f1 /proc/uptime)"; sleep 0.1; done) &
	pids="$pids $!"
	(while :; do dd if=/dev/zero of="$f" bs=4096 count=1 conv=fsync 2> /dev/null; sleep 1; done) &
	pids="$pids $!"
	echo $pids > "$d/load.workers"
	trap 'kill $pids 2> /dev/null; exit 0' TERM INT
	sleep "$secs" &
	wait $!
	kill $pids 2> /dev/null
	;;
load-check)
	n=0
	for p in $(cat "$2/load.workers" 2> /dev/null); do kill -0 $p 2> /dev/null && n=$((n + 1)); done
	i=0; own "$2" "$(cat "$2/iperf3.pid" 2> /dev/null)" && i=1
	echo "load $n/7 iperf3 $i/1"
	;;
iperf3-server)
	bulk
	iperf3 -s ${3:-} -i 10 -D -I "$2/iperf3.pid" --logfile "$2/iperf3.log" --forceflush
	sleep 1
	own "$2" "$(cat "$2/iperf3.pid" 2> /dev/null)" && echo "iperf3 -s running"
	;;
iperf3-rate)
	f=$2/iperf3.log
	echo "$(($(date +%s) - $(stat -c %Y "$f" 2> /dev/null || echo 0))) $(grep 'bits/sec' "$f" 2> /dev/null | tail -1 | grep -oE '[0-9.]+ [KMG]?bits/sec' | tail -1)"
	;;
burst-result)
	sed -n 's/^fifo-burst: end, \([0-9]*\) bursts.*/\1/p' "$2/burst-$3.txt"
	;;
burst)
	bulk
	setsid "$2/fifo-burst" "$4" "$5" 1 65 > "$2/burst-$3.txt" 2>&1 < /dev/null &
	echo $! > "$2/burst.pid"
	;;
stop)
	for f in "$2"/*.pid; do
		[ -e "$f" ] || continue
		p=$(cat "$f")
		if own "$2" "$p"; then kill $p && echo "stopped $(basename "$f" .pid) $p"; else echo "not running: $(basename "$f" .pid)"; fi
	done
	for p in $(cat "$2/load.workers" 2> /dev/null); do kill $p 2> /dev/null; done
	;;
unstage)
	case $2 in /tmp/usb-audio-ab-?*) ;; *) echo "refused: $2"; exit 1 ;; esac
	rm -rf "$2" "/data/$(basename "$2").load"
	echo unstaged
	;;
diag)
	while :; do
		echo "$(cut -d' ' -f1 /proc/uptime) $(milan-dp | grep -E '^(listener1_(frames_rx|stream_interrupted|media_unlocked|media_locked|seq_mismatch|late_timestamp|xsk_drops)|playout_(frames|jumps|placements|underruns|queue_frames)|talker_stops|usb_in_missed|usb_out_missed)=' | tr '\n' ' ') load $(cut -d' ' -f1-3 /proc/loadavg)"
		sleep 1
	done
	;;
mediad-args)
	tr '\0' ' ' < "/proc/$(cat $PIDFILE)/cmdline" | sed 's|^/usr/sbin/milan-mediad ||; s/ *$//'
	echo
	;;
mediad-halt)
	# TERM, 3 s of grace, then kill -9 and the pidfile removed: its TERM shutdown can hang with the listener in recv
	p=$(cat $PIDFILE)
	start-stop-daemon -K -s TERM -p $PIDFILE
	i=0
	while kill -0 $p 2> /dev/null && [ $i -lt 30 ]; do sleep 0.1; i=$((i + 1)); done
	kill -0 $p 2> /dev/null && { echo "did not stop in 3 s: kill -9"; kill -9 $p; sleep 1; }
	if kill -0 $p 2> /dev/null; then echo alive; else rm -f $PIDFILE; echo stopped; fi
	;;
mediad-start)
	shift
	start-stop-daemon -S -b -m -p $PIDFILE -x /usr/sbin/milan-mediad -- "$@"
	sleep 1
	tr '\0' ' ' < "/proc/$(cat $PIDFILE)/cmdline"
	echo
	;;
*)
	echo "usage: board.sh state | uptime | stage DIR | stack [ENV] | media | gptp | listener N" \
		"| start-load DIR SECONDS | load DIR SECONDS" \
		"| load-check DIR | iperf3-server DIR [-1] | iperf3-rate DIR | burst DIR NAME MS SECONDS | burst-result DIR NAME" \
		"| stop DIR | unstage DIR | diag" \
		"| mediad-args | mediad-halt | mediad-start ARGS" >&2
	exit 2
	;;
esac
