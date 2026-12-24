#!/bin/sh
# SPDX-License-Identifier: MIT
# usb-audio-ab.sh's bridge side (staged to /tmp/usb-audio-ab, run in the bulk cgroup):
#   bridge-load.sh load SECONDS   the board half of the load profile for SECONDS, then it ends by itself;
#                                 SIGTERM ends it and all its workers at once. Its PID in /tmp/usb-audio-ab/load.pid.
#   bridge-load.sh diag           the bridge's counters once a second, its uptime first, until the login ends
# The load: four SCHED_OTHER spinners, not pinned (isolcpus keeps them on CPU 0, where the product puts user work),
# stress-ng --cpu 1 on CPU 0, logger 10 lines a second, and a 4 KiB fsync'd write to the file /data/usb-audio-ab-load once a second.
# Not pinned on purpose: a SCHED_OTHER task pinned to CPU 1-3 takes 50 ms of each second from the SCHED_FIFO media
# loops there (the fair server), which interrupts every stream once a second whatever the USB path does (README).
D=/tmp/usb-audio-ab
case $1 in
load)
	secs=$2
	echo $$ > $D/load.pid
	pids=
	for c in 0 1 2 3; do
		sh -c 'while :; do :; done' &
		pids="$pids $!"
	done
	stress-ng --cpu 1 --taskset 0 --timeout "$secs" --quiet &
	pids="$pids $!"
	(while :; do logger -t usb-audio-ab-load "tick $(cut -d' ' -f1 /proc/uptime)"; sleep 0.1; done) &
	pids="$pids $!"
	(while :; do dd if=/dev/zero of=/data/usb-audio-ab-load bs=4096 count=1 conv=fsync 2> /dev/null; sleep 1; done) &
	pids="$pids $!"
	trap 'kill $pids 2> /dev/null; exit 0' TERM INT
	sleep "$secs" &
	wait $!
	kill $pids 2> /dev/null
	;;
diag)
	while :; do
		echo "$(cut -d' ' -f1 /proc/uptime) $(milan-dp | grep -E '^(listener1_(frames_rx|stream_interrupted|media_unlocked|media_locked|seq_mismatch|late_timestamp|xsk_drops)|playout_(frames|jumps|placements|underruns|queue_frames)|talker_stops|usb_in_missed|usb_out_missed)=' | tr '\n' ' ') load $(cut -d' ' -f1-3 /proc/loadavg)"
		sleep 1
	done
	;;
*)
	echo "usage: bridge-load.sh load SECONDS | diag" >&2
	exit 2
	;;
esac
