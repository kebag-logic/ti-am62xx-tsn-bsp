#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# gPTP (802.1AS) on the PocketBeagle 2 Ethernet Cap (issues #4, #19):
# flexptpd, our IEEE 802.1AS-2020 end station (kebag-logic/flexPTP), on the
# CPTS hardware clock of eth0.
#
# It steers the PHC onto the grandmaster and publishes the port's state in
# /dev/shm/flexptpd.<interface>, which milan-ctrld reads for ADP and
# `milan-dp -g` prints. Nothing steers the system clocks: the media plane
# models the PHC itself. The daemon's event log goes to AVB_GPTP_LOG.
#
# usage: avb-gptp.sh {start|stop|restart|status}

set -e

ENV_FILE=${AVB_ENV:-/etc/avb/avb.env}
if [ -r "$ENV_FILE" ]; then . "$ENV_FILE"; fi

IF=${AVB_INTERFACE:-eth0}
CONF=${AVB_GPTP_CONF:-/etc/avb/flexptpd.conf}
# one file per PHY, <PHY ID>.conf: its latency at each link speed
PHY_CONFS=${AVB_GPTP_PHY_DIR:-/etc/avb/phy}
PRIO=${AVB_GPTP_PRIO:-60}
LOG=${AVB_GPTP_LOG:-/var/log/flexptpd.log}

RUN=${AVB_RUN_DIR:-/run/avb}
PIDF=$RUN/flexptpd.pid
# its status block, the last thing it makes as it starts, after the clock and
# the sockets (flexptpd -m, by default flexptpd.<interface>)
SHM=${AVB_GPTP_SHM:-/dev/shm/flexptpd.$IF}

die() {
	echo "avb-gptp: $*" >&2
	exit 1
}

running() {
	[ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null
}

warn() {
	echo "avb-gptp: $*" >&2
	logger -t avb-gptp -p daemon.warning "$*" 2>/dev/null || true
}

# Writes CONF to a new file, the PHY's two latency commands in place of its
# "#@phy-latency" line. A configuration without that line is an owner's: its
# commands stay as they are. Prints what the owner should know of the latency.
# An incomplete latency file is refused: flexptpd would start without one.
configure() { # NEW_FILE
	read -r answer phy _ 2>/dev/null < "$RUN/phy" && [ "$answer" = match ] ||
		die "no matching PHY for the open port (avb-phy.sh status): gPTP not started"
	latency=$PHY_CONFS/$phy.conf
	[ -r "$latency" ] || latency=/dev/null
	: > "$1" || die "$1 not written"
	awk -v new="$1" -v phy="$phy" '
		FILENAME == ARGV[1] {
			if (/^measured (yes|no)$/) measured = $2
			if (/^ptp latency [0-9]+ [0-9]+$/) gigabit = $0
			if (/^ptp latency [0-9]+ [0-9]+ 100$/) fast = $0
			next
		}
		$0 == "#@phy-latency" {
			if (!measured || !gigabit || !fast) exit 1
			managed = 1
			$0 = gigabit "\n" fast
		}
		/^[ \t]*ptp[ \t]+latency[ \t]/ { any = 1 }
		{ print >> new }
		END {
			if (!any) print ARGV[2] " sets no PHY latency: expect a time offset"
			else if (!managed) print "the latency is the one " ARGV[2] " sets, not that of PHY " phy
			else if (measured == "no") print "the latency of PHY " phy " is not measured: expect a time offset"
		}' "$latency" "$CONF" || die "$PHY_CONFS/$phy.conf needs a measured line and a latency for each speed: gPTP not started"
}

start() {
	[ -d "/sys/class/net/$IF" ] || die "no $IF (booted without the ethcap label?)"
	[ -r "$CONF" ] || die "no $CONF"

	mkdir -p "$RUN"

	if running; then
		echo "avb-gptp: flexptpd already running (pid $(cat "$PIDF"))"
		return 0
	fi

	# out of a login's cgroup, if start was typed in one (avb-cgroup.sh)
	/usr/sbin/avb-cgroup.sh daemons $$ || die "flexptpd would start in a login's cgroup"

	# a status block not there yet (at boot: /dev/shm is new) is this
	# flexptpd's once it appears
	fresh=
	[ -e "$SHM" ] || fresh=1

	# renamed once complete: CONF may be the old file itself, or a link to it
	new=$RUN/flexptpd.conf.new
	note=$(configure "$new") || exit 1
	[ -z "$note" ] || warn "$note"
	if ! "${AVB_DIAG_BIN:-/usr/sbin/avb-diag}" enabled; then
		# The protocol configuration applied, silence its optional log channels.
		for channel in def corr ts info locked bmca logid; do
			printf '\nptp log %s off\n' "$channel"
		done >> "$new" || return 1
	fi
	mv "$new" "$RUN/flexptpd.conf" || return 1
	CONF=$RUN/flexptpd.conf

	# the shell execs flexptpd, so the pid file names the daemon; -P puts
	# every thread of it on SCHED_FIFO
	start-stop-daemon -S -b -m -p "$PIDF" -x /bin/sh -- -c \
		"exec /usr/sbin/flexptpd -i $IF -c $CONF -P $PRIO -q >> $LOG 2>&1"

	# a second to fail in, or, with a fresh block, until flexptpd has made
	# it: past its start-up, it only stops for a signal
	i=0
	while [ "$i" -lt 20 ] && running; do
		if [ -n "$fresh" ] && [ -e "$SHM" ]; then break; fi
		sleep 0.05
		i=$((i + 1))
	done

	running || die "flexptpd exited at once (see $LOG)"
	echo "avb-gptp: flexptpd pid $(cat "$PIDF") on $IF, SCHED_FIFO $PRIO"
}

stop() {
	if ! running; then
		rm -f "$PIDF"
		return 0
	fi

	start-stop-daemon -K -q -p "$PIDF" || true

	i=0
	while running && [ "$i" -lt 20 ]; do
		sleep 0.1
		i=$((i + 1))
	done

	rm -f "$PIDF"
}

# The fields that say whether the port is a synchronized gPTP slave.
status() {
	if running; then
		echo "flexptpd: running (pid $(cat "$PIDF"))"
	else
		echo "flexptpd: not running"
	fi

	milan-dp -g "flexptpd.$IF" 2>/dev/null |
		awk -F= '$1 ~ /^(port_state|as_capable|gm_identity|steps_removed|mean_link_delay_ns|time_error_ns|locked)$/ { print "  " $1 " " $2 }'
}

case "${1:-status}" in
start)   start ;;
stop)    stop ;;
restart) stop; start ;;
status)  status ;;
*) echo "usage: $0 {start|stop|restart|status}" >&2; exit 1 ;;
esac
