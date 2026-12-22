#!/bin/sh

# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Host test of avb-irq.sh's usbprio step, on a procfs tree of its own and a
# chrt that records each call and writes the policy and priority it set into
# the thread's stat, as the kernel shows them; logger and sleep record too:
#   - the USB device controller's interrupt threads (irq/291-dwc3,
#     irq/291-s-dwc3, as on the board) at SCHED_FIFO 68 and 67 (the script's
#     own default, without AVB_USB_IRQ_PRIO), the host
#     controller's (irq/292-xhci-hcd:usb1) and every other thread left alone,
#     judged, "set" recorded; "pin" does it too, with the interrupt on
#     AVB_USB_IRQ_CPU;
#   - AVB_USB_IRQ_PRIO=0 leaves the kernel's priorities ("kernel"); no
#     interrupt and no usb0 yet: nothing set, no failure ("deferred"); usb0 up
#     but no matching interrupt: "missing", said;
#   - the pairs, against the playout (AVB_MEDIAD_PRIO - 1): accepted when the
#     threaded half is at most the primary, the primary below the playout, and
#     the pair 62/61 or the threaded half above 66; AVB_USB_IRQ_PRIO alone
#     (the rc5 form) gives the threaded half one below: 68 is 68/67, 50 is
#     refused, said with the rule and the playout's priority; a leading zero
#     (068, 08: octal to ash) is refused, and pin still places the relay; a
#     lower media priority refuses 68/67 and 62/61 too, and
#     AVB_MEDIAD_PRIO=0 every pair;
#   - a refused chrt, a missing threaded half, a priority that does not read
#     back, the interrupt effective on another CPU, a thread still allowed
#     elsewhere after the settle wait: "refused", said on the console and in
#     the system log, usbprio exits 1, and pin (fail-soft) exits 0; a
#     priority-only usbprio after a refused placement stays refused; once the
#     cause is gone, "set";
#   - the shipped avb.env's pair is an accepted one, and the script's own
#     default.
#
# usage: test-irq-usbprio.sh [path to avb-irq.sh]
# Exit 0 = pass, 1 = fail.

set -u

HERE=$(cd "$(dirname "$0")" && pwd)
IRQ=${1:-$HERE/../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/usr/sbin/avb-irq.sh}
T=$(mktemp -d) && [ -n "$T" ] && [ -d "$T" ] || { echo "$0: no temporary directory (mktemp): not run" >&2; exit 1; }
trap 'rm -rf "${T:?}"' EXIT INT TERM
FAILS=0

ok()  { echo "  ok    $*"; }
bad() { echo "  FAIL  $*"; FAILS=$((FAILS + 1)); }

# a thread's stat (policy and priority) and status (allowed CPUs)
task() { # <pid> <comm> <policy> <priority> <allowed>
	mkdir -p "$T/proc/$1" && echo "$2" > "$T/proc/$1/comm"
	printf '%s (x) S%s %s %s\n' "$1" "$(printf ' 0%.0s' $(seq 36))" "$4" "$3" > "$T/proc/$1/stat"
	printf 'Name:\t%s\nCpus_allowed_list:\t%s\n' "$2" "$5" > "$T/proc/$1/status"
}
tree() { # [with the controller's interrupt: 1] [with its threaded half: 1] [its threads allowed on: 3]
	rm -rf "${T:?}/proc" "${T:?}/run" "${T:?}/sys"
	mkdir -p "$T/proc" "$T/sys/class/net"
	{
		echo "           CPU0       CPU1       CPU2       CPU3"
		[ "${1:-1}" = 1 ] && echo " 291:          0          0          0     812345     GICv3 258 Level     dwc3"
		echo " 292:          0          0          0          0     GICv3 261 Level     xhci-hcd:usb1"
		echo " 289:     123456          0          0          0     GICv3 134 Level     8000000.ethernet"
	} > "$T/proc/interrupts"
	for n in 289 291 292; do mkdir -p "$T/proc/irq/$n" && echo 0-3 > "$T/proc/irq/$n/smp_affinity_list"; done
	# the controller's interrupt where pin puts it, its threads there once they ran
	echo 3 > "$T/proc/irq/291/effective_affinity_list"
	task 1395 irq/291-dwc3 0 0 "${3:-3}"
	[ "${2:-1}" = 1 ] && task 1396 irq/291-s-dwc3 0 0 "${3:-3}"
	task 1500 irq/292-xhci-hcd:usb1 0 0 0-3
	task 1601 napi/eth0-0 0 0 0-3
	: > "$T/chrt.log"
	: > "$T/syslog"
	: > "$T/sleep.log"
}
# chrt -f -p <prio> <pid>: recorded; refused for the pids in CHRT_REFUSE;
# with CHRT_LOSE set, accepted but not taken (the stat stays as it was)
cat > "$T/chrt" <<'EOF'
#!/bin/sh
echo "$*" >> "$CHRT_DIR/chrt.log"
case " ${CHRT_REFUSE:-} " in *" $4 "*) exit 1 ;; esac
[ -z "${CHRT_LOSE:-}" ] || exit 0
printf '%s (x) S%s %s 1\n' "$4" "$(printf ' 0%.0s' $(seq 36))" "$3" > "$CHRT_DIR/proc/$4/stat"
EOF
printf '#!/bin/sh\necho "$*" >> "$CHRT_DIR/syslog"\n' > "$T/logger"
# sleep: recorded; with SLEEP_SETTLES, the threads take CPU 3 at the first one
cat > "$T/sleep" <<'EOF'
#!/bin/sh
echo "$*" >> "$CHRT_DIR/sleep.log"
[ -z "${SLEEP_SETTLES:-}" ] || sed -i 's/^Cpus_allowed_list:.*/Cpus_allowed_list:\t3/' "$CHRT_DIR/proc/1395/status" "$CHRT_DIR/proc/1396/status"
EOF
chmod +x "$T/chrt" "$T/logger" "$T/sleep"
run() { # <env file> <step>: its exit code, its output in $T/out
	CHRT_DIR="$T" AVB_ENV="$1" AVB_PROC="$T/proc" AVB_CHRT="$T/chrt" AVB_SYSFS="$T/sys" AVB_RUN_DIR="$T/run" \
		AVB_S95="$T/no-S95avb" AVB_LOGGER="$T/logger" AVB_SLEEP="$T/sleep" sh "$IRQ" "$2" > "$T/out" 2>&1
}
state() { cat "$T/run/usbprio" 2>/dev/null || echo none; }
loud() { grep -q "daemon.err WARNING: USB controller threads" "$T/syslog" && grep -q 'avb-irq: WARNING:' "$T/out"; }
env_with() { # <name> <lines...>: $T/<name>.env, the test's settings and the lines
	n=$1
	shift
	printf '%s\n' "$@" > "$T/$n.env"
	cat "$T/avb.env" >> "$T/$n.env"
}
printf '%s\n' "AVB_IRQ_MATCH='8000000\\.ethernet\$'" "AVB_USB_IRQ_MATCH='dwc3|xhci-hcd'" AVB_USB_IRQ_CPU=3 \
	AVB_USB_NET=usb0 > "$T/avb.env"
env_with avb0 AVB_USB_IRQ_PRIO=0
LOG=$T/chrt.log

tree
if run "$T/avb.env" usbprio && [ "$(cat "$LOG")" = "$(printf '%s\n' '-f -p 68 1395' '-f -p 67 1396')" ] &&
	[ "$(state)" = set ] && [ ! -s "$T/syslog" ]; then
	ok "usbprio: irq/291-dwc3 at SCHED_FIFO 68, irq/291-s-dwc3 at 67, judged, nothing else; set, nothing said"
else
	bad "usbprio: exit $?, state $(state), chrt calls: $(tr '\n' ';' < "$LOG") output: $(tr '\n' ' ' < "$T/out")"
fi

tree
if run "$T/avb.env" pin && grep -qx -- '-f -p 68 1395' "$LOG" && grep -qx -- '-f -p 67 1396' "$LOG" &&
	[ "$(wc -l < "$LOG")" = 2 ] && [ "$(cat "$T/proc/irq/291/smp_affinity_list")" = 3 ] && [ "$(state)" = set ]; then
	ok "pin: the controller's interrupt on CPU 3 and its threads at 68 and 67; set"
else
	bad "pin: state $(state), chrt calls: $(tr '\n' ';' < "$LOG") affinity $(cat "$T/proc/irq/291/smp_affinity_list") output: $(tr '\n' ' ' < "$T/out")"
fi

tree
if run "$T/avb0.env" usbprio && [ ! -s "$LOG" ] && [ "$(state)" = kernel ]; then
	ok "AVB_USB_IRQ_PRIO=0, the opt-out: the kernel's priorities kept; kernel"
else
	bad "AVB_USB_IRQ_PRIO=0: exit $?, state $(state), chrt calls: $(tr '\n' ';' < "$LOG")"
fi

tree 0
if run "$T/avb.env" usbprio && [ ! -s "$LOG" ] && [ "$(state)" = deferred ] && [ ! -s "$T/syslog" ]; then
	ok "no controller interrupt and no usb0 yet: nothing set, no failure; deferred"
else
	bad "no controller interrupt yet: exit $?, state $(state), chrt calls: $(tr '\n' ';' < "$LOG")"
fi

tree 0
mkdir -p "$T/sys/class/net/usb0"
if ! run "$T/avb.env" usbprio && [ "$(state)" = missing ] && loud; then
	ok "usb0 up but no interrupt matches dwc3: missing, said, usbprio exits 1"
else
	bad "usb0 up, no interrupt: state $(state), output: $(tr '\n' ' ' < "$T/out") syslog: $(tr '\n' ' ' < "$T/syslog")"
fi

# the pairs, under the playout at 69 (AVB_MEDIAD_PRIO 70 by default); "-" for
# AVB_USB_IRQ_PRIO_S unset; want the threaded half's priority or "refused"
for pair in "68 67 67" "62 61 61" "68 - 67" "62 - 61" "67 67 67" "71 70 refused" "70 69 refused" \
	"69 69 refused" "69 68 refused" "64 63 refused" "68 66 refused" "67 66 refused" "66 67 refused" \
	"62 60 refused" "6a 61 refused" "50 - refused" "71 - refused" "068 - refused" "08 - refused" \
	"68 067 refused"; do
	set -- $pair
	if [ "$2" = - ]; then env_with pair "AVB_USB_IRQ_PRIO=$1"; else env_with pair "AVB_USB_IRQ_PRIO=$1" "AVB_USB_IRQ_PRIO_S=$2"; fi
	tree
	run "$T/pair.env" usbprio
	rc=$?
	if [ "$3" != refused ] && [ "$rc" -eq 0 ] && [ "$(state)" = set ] &&
		[ "$(cat "$LOG")" = "$(printf '%s\n' "-f -p $1 1395" "-f -p $3 1396")" ]; then
		ok "$1 and ${2#-}: $1/$3 accepted and set"
	elif [ "$3" = refused ] && [ "$rc" -eq 1 ] && [ "$(state)" = refused ] && [ ! -s "$LOG" ] && loud; then
		ok "$1 and ${2#-}: refused and said, nothing set, usbprio exits 1"
	else
		bad "$1 and $2 (want $3): exit $rc, state $(state), chrt calls: $(tr '\n' ';' < "$LOG") output: $(tr '\n' ' ' < "$T/out")"
	fi
done
env_with pair AVB_USB_IRQ_PRIO=50
tree
if run "$T/pair.env" pin && [ "$(state)" = refused ] && [ ! -s "$LOG" ] && loud &&
	grep -q 'below the playout (FIFO 69), and 62 and 61 or a threaded half above 66' "$T/syslog"; then
	ok "an rc5-style local.env AVB_USB_IRQ_PRIO=50: pin exits 0 (fail-soft), refused and said with the rule"
else
	bad "AVB_USB_IRQ_PRIO=50 through pin: state $(state), output: $(tr '\n' ' ' < "$T/out")"
fi

env_with pair AVB_USB_IRQ_PRIO=068
tree
if run "$T/pair.env" pin && [ "$(state)" = refused ] && grep -q 'not plain numbers' "$T/syslog"; then
	ok "AVB_USB_IRQ_PRIO=068 through pin: the script runs on, pin exits 0, refused as not plain numbers"
else
	bad "AVB_USB_IRQ_PRIO=068 through pin: exit $?, state $(state), output: $(tr '\n' ' ' < "$T/out")"
fi

# a lower media priority: the playout's ceiling holds for every pair, the
# default 68/67 and 62/61 alike; "-" for the default pair
for m in "69 - refused" "70 - set" "61 62 refused" "63 62 refused" "64 62 set" "0 - refused"; do
	set -- $m
	if [ "$2" = - ]; then env_with media "AVB_MEDIAD_PRIO=$1"; else env_with media "AVB_MEDIAD_PRIO=$1" "AVB_USB_IRQ_PRIO=$2"; fi
	tree
	run "$T/media.env" usbprio
	if [ "$(state)" = "$3" ] && { [ "$3" = set ] || { [ ! -s "$LOG" ] && loud; }; }; then
		ok "AVB_MEDIAD_PRIO=$1 (the playout at $(($1 - 1))): $([ "$2" = - ] && echo 68/67 || echo 62/61) $3"
	else
		bad "AVB_MEDIAD_PRIO=$1, AVB_USB_IRQ_PRIO $2: want $3, state $(state), output: $(tr '\n' ' ' < "$T/out")"
	fi
done
grep -q 'time-shared' "$T/out" && ok "AVB_MEDIAD_PRIO=0: the reason said (the media threads time-shared)" ||
	bad "AVB_MEDIAD_PRIO=0: no reason: $(tr '\n' ' ' < "$T/out")"

tree
if ! CHRT_REFUSE=1396 run "$T/avb.env" usbprio && [ "$(state)" = refused ] && loud &&
	tree && CHRT_REFUSE=1396 run "$T/avb.env" pin && [ "$(state)" = refused ] && loud; then
	ok "the threaded half refuses SCHED_FIFO 67: usbprio exits 1, pin 0 (fail-soft); refused and said"
else
	bad "the threaded half refuses: state $(state), output: $(tr '\n' ' ' < "$T/out")"
fi

tree 1 0
if ! run "$T/avb.env" usbprio && [ "$(state)" = refused ] && grep -q 'threaded halves' "$T/syslog" &&
	tree 1 0 && run "$T/avb.env" pin && [ "$(state)" = refused ]; then
	ok "no threaded half (irq/291-s-dwc3): usbprio exits 1, pin 0; refused, the reason logged"
else
	bad "no threaded half: state $(state), output: $(tr '\n' ' ' < "$T/out")"
fi

tree
if ! CHRT_LOSE=1 run "$T/avb.env" usbprio && [ "$(state)" = refused ] && grep -q 'reads back' "$T/syslog"; then
	ok "a priority that does not read back: usbprio exits 1; refused"
else
	bad "a priority that does not read back: state $(state), output: $(tr '\n' ' ' < "$T/out")"
fi

tree
echo 0 > "$T/proc/irq/291/effective_affinity_list"
if run "$T/avb.env" pin && [ "$(state)" = refused ] && grep -q "effective on CPU '0'" "$T/syslog" &&
	! run "$T/avb.env" usbprio && [ "$(state)" = refused ]; then
	ok "the interrupt effective on CPU 0, not 3: pin 0 and refused; a priority-only usbprio after it stays refused"
else
	bad "interrupt off its CPU: state $(state), output: $(tr '\n' ' ' < "$T/out")"
fi
echo 3 > "$T/proc/irq/291/effective_affinity_list"
if run "$T/avb.env" usbprio && [ "$(state)" = set ]; then
	ok "usbprio again once it is effective on CPU 3: set"
else
	bad "usbprio again: exit $?, state $(state), output: $(tr '\n' ' ' < "$T/out")"
fi

tree 1 1 0-3
if ! run "$T/avb.env" usbprio && [ "$(state)" = refused ] && [ "$(wc -l < "$T/sleep.log")" = 10 ] &&
	grep -q "allowed on CPUs '0-3'" "$T/syslog"; then
	ok "threads still allowed on 0-3 after the 1 s wait (10 x 0.1 s): refused, said"
else
	bad "allowed lists: state $(state), sleeps $(wc -l < "$T/sleep.log"), output: $(tr '\n' ' ' < "$T/out")"
fi
tree 1 1 0-3
if SLEEP_SETTLES=1 run "$T/avb.env" usbprio && [ "$(state)" = set ] && [ "$(wc -l < "$T/sleep.log")" = 1 ]; then
	ok "threads that take CPU 3 during the wait: set after one 0.1 s"
else
	bad "settling threads: state $(state), sleeps $(wc -l < "$T/sleep.log"), output: $(tr '\n' ' ' < "$T/out")"
fi

# the shipped settings: an accepted pair, under the shipped playout
SHIPPED=$(dirname "$IRQ")/../../etc/avb/avb.env
p=$(sed -n 's/^AVB_USB_IRQ_PRIO=//p' "$SHIPPED")
s=$(sed -n 's/^AVB_USB_IRQ_PRIO_S=//p' "$SHIPPED")
m=$(sed -n 's/^AVB_MEDIAD_PRIO=//p' "$SHIPPED")
env_with shipped "AVB_USB_IRQ_PRIO=$p" "AVB_USB_IRQ_PRIO_S=$s" "AVB_MEDIAD_PRIO=$m"
tree
if [ -n "$p" ] && [ -n "$m" ] && run "$T/shipped.env" usbprio && [ "$(state)" = set ]; then
	ok "shipped avb.env: $p and '${s}' ($(sed -n 's/^-f -p \([0-9]*\) 1396$/\1/p' "$LOG")) accepted under milan-playout at $((m - 1))"
else
	bad "shipped avb.env: AVB_USB_IRQ_PRIO '$p', AVB_USB_IRQ_PRIO_S '$s', AVB_MEDIAD_PRIO '$m': $(tr '\n' ' ' < "$T/out")"
fi
own=$(sed -n 's/^USB_PRIO=\${AVB_USB_IRQ_PRIO:-\([0-9]*\)}$/\1/p' "$IRQ")
if [ -n "$own" ] && [ "$own" = "$p" ] && [ -z "$s" ]; then
	ok "the script's own default ($own, the threaded half one below) is the shipped avb.env's"
else
	bad "the script's default '$own' against the shipped '$p' and '$s'"
fi

[ "$FAILS" -eq 0 ] && exit 0 || exit 1
