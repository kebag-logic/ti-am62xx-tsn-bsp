#!/bin/sh
# SPDX-License-Identifier: MIT
# run-ab.py's board side, on the bridge and on the partner. The host runs it as
#   ssh BOARD sh -s -- COMMAND ARGS < board.sh
# and the long-running parts (sample, uptimes) from the run's staged copy, sh DIR/board.sh. DIR is
# the run's own directory, /tmp/usb-audio-ab-RUN: a run creates it, and only removes it and what it holds.
#
#   state                the board's state, compared before and after a run (one fact a line)
#   uptime               the board's uptime in seconds
#   stage DIR            create DIR (refused when it exists), with avb.env copied with AVB_SRP_DOMAIN=none
#   stack [ENV]          /etc/init.d/S95avb restart, with AVB_ENV=ENV when given
#   media                the running milan-mediad: its command line, refused loops, its last loop line
#   gptp                 flexptpd's port state and lock
#   listener N           listener N's lock and frames received
#   start-load DIR SECONDS [-1]  DIR/board.sh load in the background, its log in DIR/load.log; with -1 then
#                        iperf3-server DIR -1
#   load DIR SECONDS     the board half of the load for SECONDS (README), in the bulk cgroup
#   load-check DIR       "load N/7 iperf3 N/1": the load's workers and the iperf3 server alive
#   iperf3-server DIR [-1]  an iperf3 server in the bulk cgroup, its PID in DIR/iperf3.pid, its log DIR/iperf3.log;
#                        "iperf3 -s running" once it listens, within 2 s
#   iperf3-log DIR       the server's log as it grows, until the login ends
#   burst DIR NAME MS SECONDS  fifo-burst on CPU 1 at SCHED_FIFO 65, in the bulk cgroup
#   burst-state DIR NAME   "running", "ended" (its end line written) or "none"
#   burst-result DIR NAME  "BURSTS DOSE_US": the bursts done and their length, from fifo-burst's own lines
#                        (nothing before its end line)
#   stop DIR             stop the run's processes (each names DIR's run in its command line), then
#                        "left 0", or "left N: PIDS" and exit 1 when some outlive TERM and KILL or
#                        cannot be read (a process whose command line cannot be read counts, unkilled)
#   unstage DIR          remove DIR and the load's file in /data
#   sample               the bridge's 8 counters once in each second of uptime, until the login ends:
#                        "UPTIME BOOT_ID NAME=VALUE ..." a line, read near the middle of the second
#   uptimes              for each line read, "UPTIME BOOT_ID" (the host's clock anchors)
#   mediad-args          the partner's milan-mediad arguments (its pidfile's process)
#   mediad-halt          stop milan-mediad as milan-bridge.sh halt does; last line "stopped" or "alive"
#   mediad-start ARGS    start milan-mediad as milan-bridge.sh does; prints its command line
set -u
PIDFILE=/run/avb/milan-mediad.pid
# The roots a desk test replaces (test/board-test.sh); on a board, the system's own.
PROC=${PROC:-/proc} DATA=${DATA:-/data} CGROUP=${CGROUP:-/sys/fs/cgroup} OSREL=${OSREL:-/usr/lib/os-release}

bulk() { echo $$ > "$CGROUP/bulk/cgroup.procs"; }    # the bulk cgroup: CPUs 0-3, below the media
own() { [ -n "$2" ] && tr '\0' ' ' < "$PROC/$2/cmdline" 2>/dev/null | grep -q -- "$1"; }   # DIR PID
sid() { sed 's/.*) //' "$PROC/$1/stat" 2> /dev/null | cut -d' ' -f4; }                  # PID's session
# run_pids WORD: the processes whose command line holds WORD, but this login's own (its greps hold it too).
# Every process of a run holds its tag, usb-audio-ab-RUN: its directory, its load file or its name.
# A process that exists but cannot be read is not taken as absent: one whose command line holds WORD and
# whose session cannot be read is listed; one whose command line cannot be read is listed as ?PID (unknown:
# counted, never killed). A process gone while it was read is not listed.
run_pids() {
	me=$(sid $$)
	for d in "$PROC"/[0-9]*; do
		p=${d##*/}
		if ! c=$(tr '\0' ' ' < "$d/cmdline" 2> /dev/null); then
			[ -d "$d" ] && echo "?$p"
			continue
		fi
		case $c in *"$1"*) ;; *) continue ;; esac
		q=$(sid "$p")
		if [ -z "$q" ]; then
			[ -d "$d" ] && echo "$p"
		elif [ "$q" != "$me" ]; then
			echo "$p"
		fi
	done
}
# serve DIR [-1]: the iperf3 server. Port 5201 (0x1451) listening (state 0A) in PROC/net/tcp or tcp6: it is up.
serve() {
	bulk
	iperf3 -s ${2:-} -i 0.5 -D -I "$1/iperf3.pid" --logfile "$1/iperf3.log" --forceflush
	i=0
	while [ $i -lt 20 ]; do
		own "$1" "$(cat "$1/iperf3.pid" 2> /dev/null)" &&
			cat "$PROC/net/tcp" "$PROC/net/tcp6" 2> /dev/null | grep -q ':1451 [0-9A-F]*:0000 0A ' &&
			echo "iperf3 -s running" && return
		sleep 0.1
		i=$((i + 1))
	done
	return 1
}
# kill_known SIGNAL PIDS: the listed processes but the unknown ones.
kill_known() {
	s=$1
	shift
	for p; do case $p in \?*) ;; *) kill "$s" "$p" 2> /dev/null ;; esac; done
}

case ${1:-} in
state)
	BUILD_ID="" VERSION=""
	. "$OSREL"
	echo "build ${BUILD_ID:-${VERSION:-}}"     # the partner's image has no BUILD_ID
	echo "boot $(cat /proc/sys/kernel/random/boot_id)"
	echo "id $(cat /sys/class/net/eth0/address)"
	g=$(ls -d /sys/kernel/config/usb_gadget/*/functions 2> /dev/null | head -1)
	r=$(cat "$g/uac2.0/req_number" 2> /dev/null || echo none)
	echo "req_number $r submit_cpu $(cat "$g/ncm.usb0/submit_cpu" 2> /dev/null || echo none)"
	for p in milan-ctrld milan-mediad flexptpd; do
		q=$(pidof $p)
		echo "$p: $([ -n "$q" ] && tr '\0' ' ' < /proc/$q/cmdline || echo none)"
	done
	for t in "$PROC"/[0-9]*/task/[0-9]*; do
		c=$(cat $t/comm 2> /dev/null)
		case $c in u_ether* | irq/*dwc3* | napi/usb0* | milan-playout | milan-listener | milan-talker)
			s=$(chrt -p "${t##*/}" | sed -n 's/.*: //p' | tr '\n' ' ')
			echo "thread $c ${s}cpus $(sed -n 's/^Cpus_allowed_list:\t//p' "$t/status")" ;;
		esac
	done | sort
	echo "loops-refused $([ -e /run/avb/loops-refused ] && echo yes || echo no)"
	echo "iperf3 $(pidof iperf3 > /dev/null && echo running || echo none)"
	echo "run_processes $(run_pids usb-audio-ab- | wc -l)"
	echo "local.env $(sha256sum "$DATA/etc/avb/local.env" 2> /dev/null | cut -c1-64)"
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
	[ -z "${4:-}" ] || serve "$2" "$4"
	;;
load)
	# four SCHED_OTHER spinners, not pinned (isolcpus keeps them on CPU 0, where the product puts user work),
	# stress-ng --cpu 1 on CPU 0, logger 10 lines a second, a 4 KiB fsync'd write to one file in /data each second.
	# Not pinned on purpose: a SCHED_OTHER task pinned to CPU 1-3 takes 50 ms of each second from the SCHED_FIFO
	# media loops there (the fair server), which interrupts every stream once a second whatever the USB path does.
	# Each worker's command line names the run (stop finds them so): its tag, this directory or its file.
	# Its timer is this process: a second's sleep at a time against the uptime, so nothing it starts outlives
	# a TERM by more than a second.
	d=$2 secs=$3 f=$DATA/$(basename "$2").load tag=$(basename "$2")-load
	bulk
	echo $$ > "$d/load.pid"
	pids=
	trap 'kill $pids 2> /dev/null; exit 0' TERM INT     # before the first worker: a TERM at any point stops all
	for c in 0 1 2 3; do
		sh -c 'while :; do :; done' "$tag" &
		pids="$pids $!"
	done
	stress-ng --cpu 1 --taskset 0 --timeout "$secs" --quiet --keep-name --temp-path "$d" &
	pids="$pids $!"
	(while :; do logger -t "$tag" "tick $(cut -d' ' -f1 /proc/uptime)"; sleep 0.1; done) &
	pids="$pids $!"
	(while :; do dd if=/dev/zero of="$f" bs=4096 count=1 conv=fsync 2> /dev/null; sleep 1; done) &
	pids="$pids $!"
	echo $pids > "$d/load.workers"
	end=$(($(cut -d. -f1 "$PROC/uptime") + secs))
	while [ "$(cut -d. -f1 "$PROC/uptime")" -lt "$end" ]; do sleep 1; done
	kill $pids 2> /dev/null
	;;
load-check)
	n=0
	for p in $(cat "$2/load.workers" 2> /dev/null); do kill -0 $p 2> /dev/null && n=$((n + 1)); done
	i=0; own "$2" "$(cat "$2/iperf3.pid" 2> /dev/null)" && i=1
	echo "load $n/7 iperf3 $i/1"
	;;
iperf3-server)
	serve "$2" ${3:-}
	;;
iperf3-log)
	exec tail -n +1 -f "$2/iperf3.log"
	;;
burst-state)
	if grep -q '^fifo-burst: end, ' "$2/burst-$3.txt" 2> /dev/null; then echo ended
	elif own "$2" "$(cat "$2/burst.pid" 2> /dev/null)"; then echo running
	else echo none; fi
	;;
burst-result)
	n=$(sed -n 's/^fifo-burst: end, \([0-9][0-9]*\) bursts, .*/\1/p' "$2/burst-$3.txt" 2> /dev/null)
	ms=$(sed -n 's/^fifo-burst: \([0-9.]*\) ms every .*/\1/p' "$2/burst-$3.txt" 2> /dev/null)
	[ -n "$n" ] && [ -n "$ms" ] && echo "$n $(echo "$ms" | awk '{ printf "%d", $1 * 1000 + 0.5 }')"
	;;
burst)
	bulk
	setsid "$2/fifo-burst" "$4" "$5" 1 65 > "$2/burst-$3.txt" 2>&1 < /dev/null &
	echo $! > "$2/burst.pid"
	;;
stop)
	t=$(basename "$2")
	pids=$(run_pids "$t")
	# shellcheck disable=SC2086 # a list of PIDs
	kill_known -TERM $pids
	i=0
	while [ -n "$(run_pids "$t")" ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i + 1)); done
	left=$(run_pids "$t")
	if [ -n "$left" ]; then
		# shellcheck disable=SC2086
		kill_known -KILL $left
		sleep 1
		left=$(run_pids "$t")
	fi
	echo "stopped $(echo $pids | wc -w) processes of $t"
	[ -z "$left" ] || { echo "left $(echo $left | wc -w): $(echo $left)"; exit 1; }
	echo "left 0"
	;;
unstage)
	case $2 in /tmp/usb-audio-ab-?*) ;; *) echo "refused: $2"; exit 1 ;; esac
	rm -rf "$2" "$DATA/$(basename "$2").load"
	echo unstaged
	;;
sample)
	b=$(cat /proc/sys/kernel/random/boot_id)
	c='^(playout_(underruns|placements|jumps)|usb_(in|out)_missed|'
	c="${c}listener1_(seq_mismatch|stream_interrupted|media_unlocked))="
	while :; do
		u=$(cut -d' ' -f1 /proc/uptime)
		echo "$u $b $(milan-dp | grep -E "$c" | tr '\n' ' ')"
		# to the middle of the next second of uptime; late, at once (the grader sees the missed second)
		sleep "$(awk -v u="$u" '{ d = int(u) + 1.5 - $1; printf "%.3f", (d > 0 ? d : 0) }' /proc/uptime)"
	done
	;;
uptimes)
	b=$(cat /proc/sys/kernel/random/boot_id)
	while read -r _; do echo "$(cut -d' ' -f1 /proc/uptime) $b"; done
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
		"| load-check DIR | iperf3-server DIR [-1] | iperf3-log DIR | burst DIR NAME MS SECONDS" \
		"| burst-state DIR NAME | burst-result DIR NAME | stop DIR | unstage DIR | sample | uptimes" \
		"| mediad-args | mediad-halt | mediad-start ARGS" >&2
	exit 2
	;;
esac
