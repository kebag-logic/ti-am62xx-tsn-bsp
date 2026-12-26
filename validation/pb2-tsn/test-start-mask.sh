#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
#
# The CPUs S95avb starts the Milan daemons on. milan-mediad refuses its loops
# when another thread of it may run on a loop's CPU, and those threads keep the
# mask it starts with:
#   - with the real milan-bridge.sh and taskset, from a mask of every CPU (a
#     boot loader that isolates none): milan-mediad and milan-ctrld start on
#     the CPUs that are neither the loops' nor the playout's, at the start, at
#     a restart and on the early boot path;
#   - the list for each layout, with taskset recorded: the release's isolation
#     (the mask it has anyway), more and fewer CPUs, avb.env's other values;
#   - no taskset at all with the loops off, with no CPU left or none read.
# start-stop-daemon records the mask in place of the daemons.
set -eu
. "$(dirname "$0")/avb-early-fixture.sh"
bridge=$(cd "$(dirname "$0")/../../milan-linux/scripts" && pwd)/milan-bridge.sh
online="$t/sys/devices/system/cpu/online"
mkdir -p "$t/etc/avb" "${online%/*}"

fail=0
check() { # <what> <got> <wanted>
	if [ "$2" = "$3" ]; then echo "PASS $1: $2"; else echo "FAIL $1: '$2', want '$3'"; fail=1; fi
}
allowed() { sed -n 's/^Cpus_allowed_list:[[:space:]]*//p' /proc/self/status; }
expand() { # <CPU list>: one CPU a word
	echo "$1" | tr , '\n' | awk -F- '{ for (c = $1; c <= $NF; ++c) printf "%s ", c }'
}

# real masks: this process's first four CPUs stand for the board's
# shellcheck disable=SC2046 # one word a CPU
set -- $(expand "$(allowed)")
[ $# -ge 4 ] || { echo "start-mask: needs four CPUs"; exit 1; }
hk=$1 playout=$2 listener=$3 talker=$4
echo "$hk,$playout,$listener,$talker" > "$online"
cat > "$t/etc/avb/avb.env" <<ENV
AVB_LOOPS=1
AVB_XSK=3,2
AVB_RT_CPU=$talker
AVB_RX_CPU=$listener
AVB_PLAYOUT_CPU=$playout
ENV
cat > "$t/bin/start-stop-daemon" <<'STUB'
#!/bin/sh
# -S ... -p PIDFILE -x EXE ...: EXE's name and the mask it would start with to
# $MASKS, a stand-in's PID to PIDFILE; -K ... -p PIDFILE: the stand-in ends
mode=$1 pidfile='' exe=''
while [ $# -gt 0 ]; do
	case "$1" in
	-p) pidfile=$2; shift 2 ;;
	-x) exe=${2##*/}; shift 2 ;;
	--) break ;;
	*) shift ;;
	esac
done
if [ "$mode" = -K ]; then kill "$(cat "$pidfile")"; exit; fi
echo "$exe $(sed -n 's/^Cpus_allowed_list:[[:space:]]*//p' /proc/self/status)" >> "$MASKS"
sleep 30 > /dev/null 2>&1 &
echo $! > "$pidfile"
STUB
printf '#!/bin/sh\n' > "$t/bin/chrt"
cp "$t/usr/sbin/milan-bridge.sh" "$t/bridge.stub"
cat > "$t/usr/sbin/milan-bridge.sh" <<STUB
#!/bin/sh
exec env AVB_ENV="$t/etc/avb/avb.env" AVB_DIAG_BIN=false AVB_JOURNAL="$t/journal.bin" \
	AVB_DP_SHM="$t/no-block" AVB_GADGET_CONFIGFS="$t/none" sh "$bridge" "\$1"
STUB
chmod +x "$t/bin/start-stop-daemon" "$t/bin/chrt"
export MASKS="$t/masks"
started_on() { # <what>: both daemons started on the housekeeping CPU, then stopped
	check "$1, milan-mediad" "$(sed -n 's/^milan-mediad //p' "$MASKS")" "$hk"
	check "$1, milan-ctrld" "$(sed -n 's/^milan-ctrld //p' "$MASKS")" "$hk"
	: > "$MASKS"
}
: > "$MASKS"
reset_boot
s95 > /dev/null
started_on "start"
"$t/etc/init.d/S95avb" restart > /dev/null
started_on "restart"
"$t/etc/init.d/S95avb" stop > /dev/null
reset_boot
s05 > /dev/null
s07 > /dev/null
started_on "early start"
"$t/etc/init.d/S95avb" stop > /dev/null

# layouts: the list given to taskset, "as it is" when it does not run
cp "$t/bridge.stub" "$t/usr/sbin/milan-bridge.sh"
cat > "$t/bin/taskset" <<'STUB'
#!/bin/sh
echo "$2" > "$MASKS"
shift 2
exec "$@"
STUB
chmod +x "$t/bin/taskset"
layout() { # <what> <CPUs online> <list wanted> [VAR=value]...
	what=$1 want=$3
	[ -z "$2" ] || echo "$2" > "$online"
	shift 3
	printf '%s\n' AVB_LOOPS=1 AVB_XSK=3,2 AVB_RT_CPU=3 AVB_RX_CPU=2 AVB_PLAYOUT_CPU=1 "$@" > "$t/etc/avb/avb.env"
	echo "as it is" > "$MASKS"
	reset_boot
	s95 > /dev/null
	grep -qx 'milan-bridge.sh start' "$TRACE" || { echo "FAIL $what: the bridge not started"; fail=1; }
	check "$what" "$(cat "$MASKS")" "$want"
}
layout "four CPUs, as released" 0-3 0
layout "eight CPUs" 0-7 0,4,5,6,7
layout "twelve CPUs, two digits" 0-11 0,4,5,6,7,8,9,10,11
layout "a gap in the CPUs online" 0,2-4 0,4
layout "two CPUs" 0-1 0
layout "one CPU" 0 0
layout "the playout beside the listener" 0-3 0,1 AVB_PLAYOUT_CPU=2
layout "the CPUs not set: the bridge's defaults" 0-3 0,2,3 AVB_RT_CPU= AVB_RX_CPU= AVB_PLAYOUT_CPU=
layout "AVB_LOOPS=0" 0-3 "as it is" AVB_LOOPS=0
layout "AVB_LOOPS empty" 0-3 "as it is" AVB_LOOPS=
layout "AVB_XSK empty" 0-3 "as it is" AVB_XSK=
layout "AVB_RTC_POLL_CPU set" 0-3 "as it is" AVB_RTC_POLL_CPU=3
layout "no CPU left" 1-3 "as it is"
rm "$online"
layout "the CPUs online not read" "" "as it is"

[ "$fail" = 0 ] && echo "start-mask: PASS" || { echo "start-mask: FAIL"; exit 1; }
