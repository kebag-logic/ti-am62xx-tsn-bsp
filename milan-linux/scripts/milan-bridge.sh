#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Start, stop and report the USB-to-Milan bridge daemons: what S95avb runs for
# AVB_STACK=native, after gPTP and the shaper are up.
#
#   milan-ctrld   the Milan control plane (ADP, ACMP, MAAP, AECP and SRP; the
#                 Mark II firmware of milan-fpga on the soft fabric), SCHED_FIFO
#                 AVB_CTRLD_PRIO, logging to syslog
#   milan-mediad  the media plane on the gadget's AVB_USB_CHANNELS channels: the
#                 AAF talkers (AVB_TALKER_CHANNELS) and the CRF talker on
#                 AVB_RT_CPU, the AAF listeners (AVB_LISTENER_CHANNELS) and the
#                 CRF input on AVB_RX_CPU, the playout to the host on
#                 AVB_PLAYOUT_CPU, SCHED_FIFO near AVB_MEDIAD_PRIO; with
#                 AVB_JACK_PCM, a headphone jack's playout too (the
#                 SK-AM62B-P1's codec, docs/integrator/bring-up-sk-am62b.md),
#                 after AVB_JACK_SETUP has set a mixer it finds; and the
#                 stream-port loopback, Loopback In to Loopback Out as a
#                 controller maps them (docs/avb-loopback.md)
#
# AVB_LOOPS (1: on, as avb.env ships it on the PocketBeagle 2 and the SK; empty
# or 0: off) runs milan-mediad with -Z: the talker and the listener as
# run-to-completion loops on AVB_RT_CPU and AVB_RX_CPU (src/loop.h). They need
# AF_XDP: an empty AVB_XSK turns them off. When a start-up check fails,
# milan-mediad logs why, starts again without -Z, and runs "AVB_LOOPS_HELPER
# loops-refused PID" (the board's script that places the NAPI threads), which leaves
# /run/avb/loops-refused: until it is gone, a start leaves the loops out, and
# tells milan-mediad why (MILAN_MEDIAD_LOOPS_REFUSED=earlier; =options when
# AVB_RTC_POLL_CPU excludes them). milan-mediad says the mode it runs in once
# per start, in a "media-mode:" line of the log, and in its media block; status
# prints it while that milan-mediad runs (src/media_mode.h).
# "undo" puts back what a milan-mediad killed with its loops on left changed
# (src/rtc_poll.h RTC_POLL_UNDO_FILE); stop does it too.
# Each loop writes every pass longer than AVB_LOOP_SLOW_US (empty: 60) with its
# phases and PMU counts to /run/avb/loop-slow.log (src/loop_prof.h). The counts
# need a developer kernel with sysctl kernel.perf_user_access=1; without it, or
# with AVB_LOOP_PROF=0 (empty: on), the passes are timed only.
# While a loop spins for its slot it prefetches what the slot's pass will touch
# (src/loop_prefetch.h), when AVB_LOOP_PREFETCH_MIN_US (empty: 20) or more of
# the spin is left; AVB_LOOP_PREFETCH=0 turns that off (empty: on).
# AVB_LOOP_STATS=1 (empty: off) adds the loops' counts for a measurement: a
# second "prof:" line a loop every 10 s, a bank of every pass's times in the
# slow file, and each playout's copy time (src/loop_prof.h prof_stats,
# prof_copy).
# AVB_MEDIA_TELEMETRY=1 (avb-tracing sets it; else off): with DIAG off, the media threads are the
# builds that keep a record of each pass (src/media_tm.h). With DIAG on they
# are always the plain ones, whose code DIAG needs.
# AVB_RTC_POLL_CPU (empty: off) runs milan-mediad with -Y instead: one loop on
# that CPU polls the whole interface (a prototype, src/rtc_poll.h). It needs a
# kernel with CONFIG_IO_URING, which the boards' kernels leave out.
#
# AVB_SRP_DOMAIN=none runs milan-ctrld with -n, for a direct link to a peer
# without SRP: a settled listener does not wait for a talker registration that
# cannot come, and a talker sends without a registered Listener.
#
# milan-ctrld's ENTITY gives the image's release as its firmware_version, read
# from the version tools/version.py stamped into the image, and the USB
# gadget's serial number (TDM8_SERIAL) as its serial_number (IEEE 1722.1-2021
# 7.2.1).
#
# When avb-shaper.sh shaped class A with a cbs qdisc, it wrote that qdisc's
# parent class to /run/avb/shaper-class-a: milan-ctrld -Q then sets its idle
# slope to what SRP admits. Without SRP the qdisc keeps the full budget.
#
# "status" logs both daemons' state to syslog (SIGUSR1) and prints the
# datapath and media blocks (milan-dp).
#
# "restart-media" starts milan-mediad alone again, with avb.env as it is now:
# milan-ctrld goes on, so the entity stays and its bindings too. One that does
# not run is not started, and the exit code is 3: whoever stopped it wants it
# so. One that the last "restart-media" did not bring back is tried again.
# Exit 0 says that it outlived its first second, not that it runs its loops:
# "status" tells.
#
# usage: milan-bridge.sh {start|stop|restart|restart-media|status|undo|journal-path|cluster-names-path}

ENV_FILE=${AVB_ENV:-/etc/avb/avb.env}
if [ -r "$ENV_FILE" ]; then . "$ENV_FILE"; fi

IF=${AVB_INTERFACE:-eth0}
VID=${AVB_VLAN_ID:-2}
PRIO=${AVB_CTRLD_PRIO:-40}
MPRIO=${AVB_MEDIAD_PRIO:-70}
CPU=${AVB_RT_CPU:-1}
RXCPU=${AVB_RX_CPU:-$CPU}
PLAYCPU=${AVB_PLAYOUT_CPU:-$CPU}
CARD=${AVB_GADGET_CARD:-MilanUSB}
USBCH=${AVB_USB_CHANNELS:-8}
TCH=${AVB_TALKER_CHANNELS:-$USBCH}
LCH=${AVB_LISTENER_CHANNELS:-$USBCH}
QUEUE=${AVB_PLAYOUT_QUEUE_NS:-500000}
# no input writes a frame the playout takes within this; 20833 is one frame
GUARD=${AVB_PLAYOUT_GUARD_NS:-20833}
XSK=${AVB_XSK-3,2}
RTCPOLL=${AVB_RTC_POLL_CPU:-}
LOOPS=${AVB_LOOPS:-}
[ "$LOOPS" != 0 ] && [ -n "$XSK" ] || LOOPS=
ENTITY=${AVB_ENTITY_CONF:-/etc/milan/entity.conf}
PTO=${AVB_PTO_NS:-2000000}
LEVEL=${AVB_TALKER_LEVEL:-48}
# 3 ms above the level: four times it would pass the gadget's capture buffer
LEVEL_MAX=${AVB_TALKER_LEVEL_MAX:-$((LEVEL + 144))}
# <requests> <bInterval>: their IN time in ns, 2^(bInterval - 1) x 125 us
# each, or nothing for numbers out of range (bInterval 1 to 4)
in_ns() {
	case "$1:$2" in [1-9]:[1-4] | [1-9][0-9]:[1-4]) echo "$(($1 * (125000 << ($2 - 1))))" ;; esac
}
# the gadget's IN time: the bound gadget's own (configfs, AVB_GADGET_CONFIGFS:
# the uac2 function of a gadget with a UDC, req_number and p_hs_bint), else
# as its profile sets it up at boot (AVB_GADGET_ENV: TDM8_REQ_NUMBER and
# TDM8_HS_BINT); empty with neither
GADGET_IN_NS=
for f in "${AVB_GADGET_CONFIGFS:-/sys/kernel/config/usb_gadget}"/*/functions/uac2.*; do
	[ -r "$f/req_number" ] && [ -n "$(cat "${f%/functions/*}/UDC" 2> /dev/null)" ] || continue
	GADGET_IN_NS=$(in_ns "$(cat "$f/req_number" 2> /dev/null)" "$(cat "$f/p_hs_bint" 2> /dev/null || echo 1)")
	break
done
[ -n "$GADGET_IN_NS" ] || GADGET_IN_NS=$( { [ -n "${AVB_GADGET_ENV:-}" ] && [ -r "$AVB_GADGET_ENV" ] &&
	. "$AVB_GADGET_ENV" && in_ns "${TDM8_REQ_NUMBER:-}" "${TDM8_HS_BINT:-}"; } 2> /dev/null | tail -n 1)
# milan-mediad -R: AVB_USB_IN_FLIGHT_NS, or the gadget's own when it is empty
# (4 x 125 us without a profile, as uac2-milan.env ships)
INFLIGHT=${AVB_USB_IN_FLIGHT_NS:-${GADGET_IN_NS:-500000}}
SRP=${AVB_SRP_DOMAIN:-msrp}
VERSION_FILE=${AVB_VERSION_FILE:-/etc/bsp-version}
SERIAL=${TDM8_SERIAL:-}
# the identify key's evdev device (milan-ctrld -b): the board's device tree
# decides which exists, pb2-identify or tps65219-pwrbutton (IDENTIFY.md)
BUTTON=${AVB_IDENTIFY_BUTTON:-pb2-identify}
INPUT=auto
# The SK-AM62B-P1 has no identify key: SW5 is its PMIC's power button. Its
# device tree (the test board-detect.sh makes) gives the LED alone, whatever
# avb.env or /data's local.env say.
if tr '\0' '\n' 2> /dev/null < "${AVB_DT_COMPAT:-/proc/device-tree/compatible}" | grep -qx 'ti,am625-sk'; then
	INPUT=none
	BUTTON=pb2-identify
fi
# Separate model journals preserve A/B rollback; a model without its journal
# starts on its defaults, and milan-ctrld leaves other models' journals as they are.
# Derive from entity.conf, the identity source shared with AEM and USB.
# Canonical uppercase spelling also locates the legacy journal on first boot.
MODEL=$(sed -n 's/^entity_model_id=0[xX]//p' "$ENTITY" 2>/dev/null | tr 'a-f' 'A-F' | sed 's/^0*//')
JOURNAL=${AVB_JOURNAL:-/var/lib/milan/journal-${MODEL:-unknown}.bin}
# An A/B data partition can retain an avb.env that pinned the previous
# canonical filename. Keep its directory, but select this slot's model.
# Explicit non-model filenames and "none" retain their operator meaning.
case "${JOURNAL##*/}" in
journal-*.bin)
	journal_id=${JOURNAL##*/}; journal_id=${journal_id#journal-}; journal_id=${journal_id%.bin}
	case "$journal_id" in
	''|*[!0-9a-fA-F]*) ;;
	*)
		case "$JOURNAL" in
		*/*) JOURNAL=${JOURNAL%/*}/journal-${MODEL:-unknown}.bin ;;
		*) JOURNAL=journal-${MODEL:-unknown}.bin ;;
		esac ;;
	esac ;;
esac
# A provisioned board's journal has a fixed name, journal-soc-<id>.bin
# (bridge-provision.sh), kept in local.env across updates. Each model takes
# its own file beside it, journal-soc-<id>-<model>.bin: a new model starts on
# its defaults there, and never writes the fixed name, which stays the
# previous image's for a fallback (model_update.c).
case "${JOURNAL##*/}" in
journal-soc-*-"${MODEL:-unknown}".bin) ;;
journal-soc-*.bin) JOURNAL=${JOURNAL%.bin}-${MODEL:-unknown}.bin ;;
esac
# The AUDIO_CLUSTERs' names, controller renames included, for the USB gadget's
# channel names at the next boot (tdm8-uac2.sh, docs/usb-names.md): per model,
# as the journal is. "none" writes no file.
CLUSTER_NAMES=${AVB_CLUSTER_NAMES:-/var/lib/milan/cluster-names-${MODEL:-unknown}}
RUN=${AVB_RUN_DIR:-/run/avb}
REFUSED=$RUN/loops-refused
# the board's cgroup helper (avb-cgroup.sh on the PocketBeagle 2): the daemons
# start outside a login's cgroup, wherever start was typed
CGROUP_HELPER=${AVB_CGROUP_HELPER:-}

# The SK-AM62B-P1's headphone jack (milan-mediad -j): its playback PCM, empty
# for none, as on the PocketBeagle 2; the frames its playout keeps queued in the
# codec; and what sets the codec's mixer before milan-mediad opens it, if its
# card is there (at boot it registers later, and the board's udev rule sets it)
JACK_PCM=${AVB_JACK_PCM:-}
JACK_QUEUE=${AVB_JACK_QUEUE_NS:-4000000}
JACK_SETUP=${AVB_JACK_SETUP:-}

# milan-mediad -U: the talker's slots run on while no output streams, as 4.0.3's
# USB loopback kept them on the default profile. The gadget's ios profile
# (AVB_GADGET_ENV, TDM8_USB_PROFILE) had no USB loopback, so its talker idled
# without a stream, as it still does. The stream-port loopback needs neither:
# it goes out in a stream, which runs the slots.
RUN_ON=$( { [ -n "${AVB_GADGET_ENV:-}" ] && [ -r "$AVB_GADGET_ENV" ] && . "$AVB_GADGET_ENV"; } >/dev/null 2>&1
	[ "${TDM8_USB_PROFILE:-}" = ios ] || echo -U)

# milan-ctrld's datapath block (datapath.h MILAN_DP_NAME), which milan-mediad
# waits for
DP_SHM=${AVB_DP_SHM:-/dev/shm/milan-datapath}

pidf() { echo "$RUN/$1.pid"; }
# there from restart-media's stop of milan-mediad until it runs again
MEDIA_DOWN=$RUN/media-down
# runs <pid>: 1 when that process has ended, also when its parent, init, has not
# cleared it yet: kill -0 still finds it then. It is in state Z, but so is one
# whose first thread alone has ended, and another may still hold the gadget's
# PCMs: the number of its threads tells (proc_pid_stat(5), fields 3 and 20)
runs() {
	[ -n "$1" ] || return 1
	stat=
	{ read -r stat < "/proc/$1/stat"; } 2>/dev/null
	# shellcheck disable=SC2086 # the fields after the name
	set -- ${stat##*) }
	case "${1:-X}" in
	Z) [ "${18}" -gt 1 ] ;;
	X) return 1 ;;
	esac
}
running() { [ -f "$(pidf "$1")" ] && runs "$(cat "$(pidf "$1")")"; }

# daemon <name> <args...>: started in the background, unless it runs already
# (launched then says which); alive <name> afterwards tells whether it
# outlived its first second. The kernel's out-of-memory kill is asked to spare
# it: it inherits the subshell's score
daemon() {
	n=$1; shift
	launched=
	if running "$n"; then
		echo "milan-bridge: $n already running (pid $(cat "$(pidf "$n")"))"
		return 0
	fi
	(
		{ echo -1000 > /proc/self/oom_score_adj; } 2>/dev/null ||
			echo "milan-bridge: $n starts without protection from an out-of-memory kill" >&2
		start-stop-daemon -S -b -m -p "$(pidf "$n")" -x "/usr/sbin/$n" -- "$@"
	)
	launched=$n
}

alive() { # <name>
	if ! running "$1"; then
		echo "milan-bridge: $1 exited at once (see /var/log/messages)" >&2
		return 1
	fi
}

# dp_ready <pid>: the datapath block is that milan-ctrld's (shmblk.h: its
# header's fourth word, writer_pid, is the pid of the writer that created it)
dp_ready() {
	# shellcheck disable=SC2046 # od's one word, or none, is meant to split
	set -- "$1" $(od -An -tu4 -j12 -N4 "$DP_SHM" 2>/dev/null)
	[ "${2:-}" = "$1" ]
}

# wait_dp <pid>: until that milan-ctrld has made its datapath block, at most
# 3 s, so milan-mediad finds the block at once and does not poll for it a
# second; 1 when milan-ctrld is gone
wait_dp() {
	i=0
	while ! dp_ready "$1" && [ "$i" -lt 60 ]; do
		runs "$1" || return 1
		sleep 0.05
		i=$((i + 1))
	done
	return 0
}

# in the background: a logger that a full log queue blocks holds up neither the
# kill nor the rest of the stop
log_err() { # <message>
	logger -t milan-bridge -p daemon.err "$1" </dev/null >/dev/null 2>&1 &
}

# the time since the board's start, in 1/100 s, to $now
clock() {
	read -r now _ < /proc/uptime
	now=${now%.*}${now#*.}
}

# ends_within <seconds> <pid>: 1 when it still runs after that time. By the
# clock: on a full CPU one turn of this wait can take a second
ends_within() {
	clock
	deadline=$((now + $1 * 100))
	while runs "$2"; do
		[ "$now" -lt "$deadline" ] || return 1
		sleep 0.1
		clock
	done
}

# forget <name> <pid>: its PID file goes with it: the number may be another
# program's by the next stop. One that names a newer daemon by now stays
forget() {
	[ "$(cat "$(pidf "$1")" 2>/dev/null)" != "$2" ] || rm -f "$(pidf "$1")"
}

halt() { # <name>
	pid=$(cat "$(pidf "$1")" 2>/dev/null)
	if ! runs "$pid"; then
		forget "$1" "$pid"
		return 0
	fi

	kill -TERM "$pid" 2>/dev/null

	# one that outlives its grace would keep the gadget's PCMs from the next
	if ends_within 3 "$pid"; then
		: # it stopped
	elif ! kill -9 "$pid" 2>/dev/null; then
		log_err "$1 (pid $pid) still present after 3 s: the SIGKILL could not be sent"
	else
		echo "milan-bridge: $1 still present after 3 s, SIGKILL sent" >&2
		log_err "$1 (pid $pid) still present after 3 s: SIGKILL sent"
		# until it is gone: undo leaves the record of one that still runs
		if ! ends_within 1 "$pid"; then
			echo "milan-bridge: $1 is still there 1 s after the SIGKILL" >&2
			log_err "$1 (pid $pid) is still there 1 s after the SIGKILL"
		fi
	fi

	forget "$1" "$pid"
}

start() {
	AVB_DIAGNOSTICS=0
	"${AVB_DIAG_BIN:-/usr/sbin/avb-diag}" enabled && AVB_DIAGNOSTICS=1
	export AVB_DIAGNOSTICS
	if [ -n "${AVB_MEDIA_TELEMETRY:-}" ]; then
		export AVB_MEDIA_TELEMETRY
	fi
	if [ -n "$CGROUP_HELPER" ]; then
		"$CGROUP_HELPER" daemons $$ || return 1
	fi
	mkdir -p "$RUN"
	# the journal's directory, or, when it is a link not yet resolving, its target
	jdir=$(dirname "$JOURNAL")
	if [ ! -d "$jdir" ]; then
		mkdir -p "$(readlink "$jdir" || echo "$jdir")"
	fi

	firmware=
	[ ! -r "$VERSION_FILE" ] || read -r firmware < "$VERSION_FILE"
	nosrp=
	shaper=
	if [ "$SRP" = none ]; then
		nosrp=-n
	elif [ -r "$RUN/shaper-class-a" ]; then
		shaper="-Q $(cat "$RUN/shaper-class-a")"
	fi

	daemon milan-ctrld \
		-i "$IF" \
		-B "$INPUT" \
		-b "$BUTTON" \
		-e "$ENTITY" \
		-V "$VID" \
		-N "$JOURNAL" \
		-C "$CLUSTER_NAMES" \
		-F "$firmware" \
		-S "$SERIAL" \
		$nosrp \
		$shaper \
		-s || return 1

	pid=$(cat "$(pidf milan-ctrld)")
	wait_dp "$pid" || { alive milan-ctrld; return 1; }
	chrt -f -p "$PRIO" "$pid" >/dev/null
	echo "milan-bridge: milan-ctrld pid $pid on $IF, SCHED_FIFO $PRIO"

	# each thread sets its own priority and CPU; it waits for the gadget.
	# Frames past LEVEL_MAX are dropped (an overrun).
	xsk=
	if [ -n "$XSK" ]; then
		xsk="-x $XSK"
	fi
	rtc=
	if [ -n "$LOOPS" ] && [ -e "$REFUSED" ]; then
		echo "milan-bridge: the loops did not start before ($REFUSED): left out" >&2
		LOOPS=
		export MILAN_MEDIAD_LOOPS_REFUSED=earlier
	fi
	if [ -n "$RTCPOLL" ]; then
		rtc="-Y $RTCPOLL"
	fi
	if [ -n "$LOOPS" ]; then
		if [ -n "$RTCPOLL" ]; then
			echo "milan-bridge: AVB_LOOPS and AVB_RTC_POLL_CPU exclude each other: the loops are off" >&2
			export MILAN_MEDIAD_LOOPS_REFUSED=options
		else
			rtc="-Z"
			export AVB_LOOPS_HELPER="${AVB_LOOPS_HELPER:-}"
			# avb.env's settings of the loops, which milan-mediad reads from its environment
			if [ -n "${AVB_LOOP_SLOW_US:-}" ]; then
				export AVB_LOOP_SLOW_US
			fi
			if [ -n "${AVB_LOOP_PROF:-}" ]; then
				export AVB_LOOP_PROF
			fi
			if [ -n "${AVB_LOOP_PREFETCH:-}" ]; then
				export AVB_LOOP_PREFETCH
			fi
			if [ -n "${AVB_LOOP_PREFETCH_MIN_US:-}" ]; then
				export AVB_LOOP_PREFETCH_MIN_US
			fi
			if [ -n "${AVB_LOOP_STATS:-}" ]; then
				export AVB_LOOP_STATS
			fi
		fi
	fi
	# a -R that is not the gadget's IN time puts every frame at another time
	# at the USB host than playout_usb_latency_ns says: said, and kept
	if [ -n "$GADGET_IN_NS" ] && [ "$INFLIGHT" != "$GADGET_IN_NS" ]; then
		echo "milan-bridge: AVB_USB_IN_FLIGHT_NS $INFLIGHT is not the gadget's IN time $GADGET_IN_NS" \
			"(its IN requests x their interval): playout_usb_latency_ns is off by the difference" >&2
	fi
	jack=
	if [ -n "$JACK_PCM" ]; then
		if [ -n "$JACK_SETUP" ] && ! "$JACK_SETUP"; then
			echo "milan-bridge: $JACK_SETUP failed: the jack may stay silent" >&2
		fi
		jack="-j $JACK_PCM -q $JACK_QUEUE"
	fi
	daemon milan-mediad \
		-i "$IF" \
		$xsk \
		$rtc \
		-D "hw:CARD=$CARD,DEV=0" \
		-E "hw:CARD=$CARD,DEV=0" \
		-C "hw:CARD=$CARD" \
		-c "$USBCH" \
		$RUN_ON \
		-t "$TCH" \
		-l "$LCH" \
		-o "$PTO" \
		-L "$LEVEL" \
		-M "$LEVEL_MAX" \
		-R "$INFLIGHT" \
		-Q "$QUEUE" \
		-J "$GUARD" \
		-P "$MPRIO" \
		-a "$CPU" \
		-b "$RXCPU" \
		-A "$PLAYCPU" \
		$jack \
		-s || return 1

	# both have had their first second; without milan-ctrld, a milan-mediad
	# started here goes too, as it was never started before
	m=$launched
	sleep 1
	if ! alive milan-ctrld; then
		[ "$m" != milan-mediad ] || halt milan-mediad
		return 1
	fi
	alive milan-mediad || return 1
	rm -f "$MEDIA_DOWN"
	pid=$(cat "$(pidf milan-mediad)")
	echo "milan-bridge: milan-mediad pid $pid on hw:CARD=$CARD ($USBCH channels each way): talkers" \
	     "($TCH) SCHED_FIFO $MPRIO on CPU $CPU, listeners ($LCH) on CPU $RXCPU, playout on CPU $PLAYCPU"
}

# milan-mediad -z without -s: it says what it does on stderr, which goes to the
# log from the background, as log_err's lines do. That job keeps none of this
# script's own output open, or a reader of it would wait for the log too
undo() {
	[ -e "$RUN/loops-undo" ] && ! running milan-mediad || return 0
	said=$(milan-mediad -z 2>&1)
	if [ -n "$said" ]; then
		{ printf '%s\n' "$said" | logger -t milan-mediad -p daemon.warning; } >/dev/null 2>&1 &
	fi
}

stop() {
	halt milan-mediad
	undo
	rm -f "$MEDIA_DOWN"
	# SIGTERM: ADP sends ENTITY_DEPARTING before milan-ctrld exits
	halt milan-ctrld
}

# <milan-dp's output> <milan-mediad's pid>: how that milan-mediad runs its streams, and what keeps them from running
# as configured (its faults), from its media block. A block another one wrote (one that stopped, or a new one before
# its first report) is not reported yet.
mode_line() {
	writer=$(printf '%s\n' "$1" | sed -n 's/^media_writer_pid=//p')
	mode=$(printf '%s\n' "$1" | sed -n 's/^media_mode=//p')
	why=$(printf '%s\n' "$1" | sed -n 's/^media_mode_why=//p')
	[ -n "$mode" ] || return 0
	[ "$writer" = "$2" ] || mode=unset
	case "$mode:$why" in
	unset:*) echo "milan-mediad: mode not reported yet"; return 0 ;;
	unknown:*) echo "milan-mediad: mode unknown to this status (a newer milan-mediad)" ;;
	loops:*) echo "milan-mediad: mode loops" ;;
	threads:none) echo "milan-mediad: mode threads, as configured (no -Z)" ;;
	threads:one-role) echo "milan-mediad: mode threads: -Z needs both the talker and the listener" ;;
	threads:isolation) echo "milan-mediad: mode threads, FALLBACK (isolation): the boot loader's command line does not" \
		"isolate the loops' CPUs: install the released boot loader" ;;
	*) echo "milan-mediad: mode $mode, FALLBACK ($why): the loops did not start; the log's media-mode line says why" ;;
	esac
	if printf '%s\n' "$1" | grep -qx 'media_pto_short=1'; then
		echo "milan-mediad: WARNING an output's presentation time offset is under 2 ms while the threads run"
	fi
	if printf '%s\n' "$1" | grep -qx 'media_fault_napi=1'; then
		echo "milan-mediad: ERROR the talker's streams are held: class A's fallback NAPI thread's placement" \
			"unconfirmed (/etc/init.d/S95avb restart places it)"
	fi
	if printf '%s\n' "$1" | grep -qx 'media_fault_talker_xsk=1'; then
		echo "milan-mediad: ERROR the talker asked for AF_XDP and sends on its packet socket, through the qdisc"
	fi
	if printf '%s\n' "$1" | grep -qx 'media_fault_listener_xsk=1'; then
		echo "milan-mediad: ERROR the listener asked for AF_XDP and receives on its packet socket"
	fi
}

status() {
	for n in milan-ctrld milan-mediad; do
		if running "$n"; then
			echo "$n: running (pid $(cat "$(pidf "$n")")), state logged to syslog"
			kill -USR1 "$(cat "$(pidf "$n")")"
		else
			echo "$n: not running"
		fi
	done
	# a page, or why there is none; with both stopped there may be no block to read
	if dp=$(milan-dp 2>&1); then
		printf '%s\n' "$dp"
	else
		if running milan-ctrld || running milan-mediad; then
			printf '%s\n' "$dp"
		fi
		dp=
	fi
	if running milan-mediad; then
		mode_line "$dp" "$(cat "$(pidf milan-mediad)")"
	fi
}

restart_media() {
	if ! running milan-mediad && [ ! -e "$MEDIA_DOWN" ]; then
		echo "milan-bridge: milan-mediad is not running: not started" >&2
		return 3
	fi
	# start would start it too, and controllers would see the board leave
	if ! running milan-ctrld; then
		echo "milan-bridge: milan-ctrld is not running: milan-mediad is left as it is" >&2
		return 1
	fi
	: > "$MEDIA_DOWN"
	halt milan-mediad
	undo
	start
}

case "${1:-status}" in
start)   start ;;
stop)    stop ;;
restart) stop; start ;;
restart-media) restart_media ;;
status)  status ;;
undo)    undo ;;
journal-path) printf '%s\n' "$JOURNAL" ;;
cluster-names-path) printf '%s\n' "$CLUSTER_NAMES" ;;
*) echo "usage: $0 {start|stop|restart|restart-media|status|undo|journal-path|cluster-names-path}" >&2; exit 1 ;;
esac
