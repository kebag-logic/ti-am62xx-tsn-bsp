#!/bin/sh
# SPDX-License-Identifier: MIT
# Run as root inside a fresh, disposable Linux VM whose kernel has the
# bridge NCM patches, dummy_hcd, libcomposite with the NCM, RNDIS and ECM
# functions, and the cdc_ncm, rndis_host and cdc_ether host drivers, built
# in or loaded. Needs configfs mounted, iproute2 and python3; debugfs with
# kmemleak is used when present. All created links belong to dummy_udc.0.
#
# Usage: lifecycle.sh <output directory> <case>...
# A case is function[:submit_cpu[:bulk_mbps]], for example ncm:1:5 rndis:-1
# ecm. An empty submit_cpu leaves the attribute alone (a kernel without
# it); a bulk_mbps adds one transfer alone each way at that cap. A case
# without one measures one alone each way uncapped: put one first, so that
# the cap's floor is judged against this boot's VM.
#
# Each case: steady traffic, the cap, five interface downs and ups under
# traffic, a gadget unbind and bind, a host driver unbind and bind, an
# unplug and a host suspend attempt, each followed by verified traffic;
# then the function torn down. Afterwards dmesg and kmemleak are read. The result
# is in result.txt; the exit status is 0 only if every check passed.
set -u
out=$(realpath "${1:?existing output directory}")
shift
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
tool=$here/traffic.py
log=$out/result.txt
g=/sys/kernel/config/usb_gadget/paced-test
host_mac=02:00:00:12:34:02
fails=0
: > "$log"

say() { echo "$*" | tee -a "$log"; }
fail() { say "  FAIL  $*"; fails=$((fails + 1)); }
check() { if "$@" >> "$log" 2>&1; then say "  ok    $*"; else fail "$*"; fi; }
refuse() { if "$@" >> "$log" 2>&1; then fail "accepted: $*"; else say "  ok    refused: $*"; fi; }

host_nic() {
	for _ in $(seq 50); do
		for nic in /sys/class/net/*; do
			[ "$(cat "$nic/address" 2> /dev/null)" = "$host_mac" ] && { basename "$nic"; return 0; }
		done
		sleep 0.1
	done
	return 1
}

# The host half of the link into netns h, both ends addressed and up.
link_up() {
	nic=$(host_nic) || { fail "no host interface"; return 1; }
	ip link set "$nic" netns h
	ip -n h addr add 10.9.0.2/24 dev "$nic"
	ip -n h link set "$nic" up
	ip addr add 10.9.0.1/24 dev "$dev" 2> /dev/null
	ip link set "$dev" up
	for _ in $(seq 50); do
		ping -c 1 -W 1 10.9.0.2 > /dev/null 2>&1 && return 0
	done
	fail "no ping across the link"
	link_state >> "$log" 2>&1
	# usbnet's __handle_link_change() can lose a link-up that lands while it runs.
	if ip -n h link show dev "$nic" | grep -q NO-CARRIER && ip link show dev "$dev" | grep -q LOWER_UP; then
		say "  note  host at NO-CARRIER, gadget LOWER_UP: the host's usbnet missed the link-up"
	fi
	return 1
}

# Both ends' counters and the threads that move their frames, for a link that stopped.
link_state() {
	ip -s -d link show dev "$dev"
	ip -n h -s -d link show dev "$nic"
	tc -s qdisc show dev "$dev"
	for c in /proc/[0-9]*/comm; do
		case $(cat "$c" 2> /dev/null) in
		u_ether/* | napi/*)
			p=${c%/comm}
			echo "$(cat "$c"), pid ${p#/proc/}: $(grep -E '^State|ctxt_switches' "$p/status" | tr -s '\t\n' '  ')"
			cat "$p/stack" 2> /dev/null
			;;
		esac
	done
}

# Waits up to 30 s for a socket listening on port 15001 (3A99), in netns $1 if given.
listening() {
	for _ in $(seq 300); do
		${1:+ip netns exec "$1"} grep -q ':3A99 00000000:0000 0A' /proc/net/tcp && return 0
		sleep 0.1
	done
	echo "no server on port 15001" >&2
	return 1
}

servers() {
	pkill -f "$tool serve" 2> /dev/null
	sleep 0.3
	python3 "$tool" serve --bind 10.9.0.1 --port 15001 > /dev/null 2>&1 &
	ip netns exec h python3 "$tool" serve --bind 10.9.0.2 --port 15001 > /dev/null 2>&1 &
	listening && listening h
}

# Two TCP transfers each way at once, with small UDP datagrams both ways beside them.
traffic() { # <label> <bytes>
	pids=
	for d in U D; do
		python3 "$tool" client --connect 10.9.0.2 --port 15001 --mode $d --bytes "$2" --timeout 180 \
			> "$out/c-g$d.json" 2>&1 &
		pids="$pids $!"
		ip netns exec h python3 "$tool" client --connect 10.9.0.1 --port 15001 --mode $d --bytes "$2" \
			--timeout 180 > "$out/c-h$d.json" 2>&1 &
		pids="$pids $!"
	done
	python3 "$tool" udpsink --bind 10.9.0.1 --port 15002 --seconds 8 > "$out/u-g.json" 2>&1 &
	upids=$!
	ip netns exec h python3 "$tool" udpsink --bind 10.9.0.2 --port 15002 --seconds 8 > "$out/u-h.json" 2>&1 &
	upids="$upids $!"
	python3 "$tool" udpsend --connect 10.9.0.2 --port 15002 --size 64 --seconds 6 > /dev/null 2>&1 &
	upids="$upids $!"
	ip netns exec h python3 "$tool" udpsend --connect 10.9.0.1 --port 15002 --size 64 --seconds 6 \
		> /dev/null 2>&1 &
	upids="$upids $!"
	ok=yes
	for p in $pids; do wait "$p" || ok=; done
	for p in $upids; do wait "$p"; done
	cat "$out"/c-*.json "$out"/u-*.json >> "$log"
	if [ -n "$ok" ]; then say "  ok    $1: 4 TCP transfers of $2 bytes verified"; else
		fail "$1: a TCP transfer failed"; fi
	if grep -q '"received": [1-9]' "$out/u-g.json" && grep -q '"received": [1-9]' "$out/u-h.json"; then
		say "  ok    $1: UDP received both ways"
	else
		fail "$1: UDP lost a direction"
	fi
}

# One TCP transfer alone one way: g gadget to host, h host to gadget. Prints
# its goodput in Mbit/s, -1 if it failed.
one_way() { # <g|h> <bytes> <label>
	if [ "$1" = g ]; then run= to=10.9.0.2; else run="ip netns exec h" to=10.9.0.1; fi
	$run python3 "$tool" client --connect $to --port 15001 --mode U --bytes "$2" \
		--timeout 120 > "$out/$3-$1.json" 2>&1
	cat "$out/$3-$1.json" >> "$log"
	python3 -c 'import json, sys; d = json.load(open(sys.argv[1])); print(d["mbps"] if d["ok"] else -1)' \
		"$out/$3-$1.json" 2> /dev/null || echo -1
}

# An uncapped link's rate alone each way, the reference for the cap's floor
# in the cases after it in this boot: a loaded host slows the VM below any
# cap, and the floor would then blame the gate.
uncapped_g= uncapped_h=
uncapped() {
	uncapped_g=$(one_way g 20000000 uncapped)
	uncapped_h=$(one_way h 20000000 uncapped)
	say "  --    uncapped alone: gadget to host $uncapped_g Mbit/s, host to gadget $uncapped_h Mbit/s"
}

# One TCP transfer alone each way, about 8 s at the cap: its goodput at most
# the cap, and at least 70 % of it. The headers take about 5 %, and the gate
# gives no credit for a refill that comes late. The floor is judged only when
# an uncapped link in this boot ran at twice the cap or more.
cap() { # <mbps>
	for side in g h; do
		if [ $side = g ]; then dir="gadget to host" u=$uncapped_g; else dir="host to gadget" u=$uncapped_h; fi
		r=$(one_way $side $(($1 * 1000000)) cap)
		if awk -v r="$r" -v c="$1" 'BEGIN { exit !(r >= 0 && r <= c) }'; then
			say "  ok    cap $dir: $r Mbit/s at bulk_mbps $1, at most the cap"
		else
			fail "cap $dir: $r Mbit/s at bulk_mbps $1, want at most $1"
		fi
		if [ -z "$u" ] || awk -v u="$u" -v c="$1" 'BEGIN { exit !(u < 2 * c) }'; then
			say "  --    cap $dir: floor not judged, uncapped ${u:-not measured in this boot} Mbit/s"
		elif awk -v r="$r" -v c="$1" 'BEGIN { exit !(r >= 0.7 * c) }'; then
			say "  ok    cap $dir: $r Mbit/s, at least 70 % (uncapped $u Mbit/s)"
		else
			fail "cap $dir: $r Mbit/s at bulk_mbps $1 with $u Mbit/s uncapped, want at least 70 %"
		fi
	done
}

# The pid of the u_ether/<cpu> thread, or nothing.
submit_pid() {
	for c in /proc/[0-9]*/comm; do
		[ "$(cat "$c" 2> /dev/null)" = "u_ether/$1" ] && { c=${c%/comm}; echo "${c#/proc/}"; return; }
	done
}

# "<SCHED_FIFO?> <priority> <CPUs>" of that thread, or "none".
submit_thread() { # <cpu>
	pid=$(submit_pid "$1")
	[ -n "$pid" ] || { echo none; return; }
	python3 -c 'import os, sys; p = int(sys.argv[1]); print(os.sched_getscheduler(p) == os.SCHED_FIFO,
os.sched_getparam(p).sched_priority, ",".join(map(str, sorted(os.sched_getaffinity(p)))))' "$pid"
}

switches() { # <pid>: its voluntary and involuntary context switches
	awk '/ctxt_switches/ { n += $2 } END { print n + 0 }' "/proc/$1/status"
}

# The device's interface 0, the function's control interface: "<driver> <interface>".
# Root hubs (N-0:1.0) are skipped.
host_intf() {
	for i in /sys/bus/usb/devices/*-[1-9]*:1.0; do
		[ -e "$i/driver" ] && { echo "$(basename "$(readlink "$i/driver")") $(basename "$i")"; return 0; }
	done
	return 1
}

# The host driver unbound and bound again, the gadget left bound: the host
# sets the data interface's alternate settings 0 and 1 where the function
# has them (NCM, ECM), so the function disconnects and connects.
host_rebind() {
	hi=$(host_intf) || { fail "no host driver bound"; return 1; }
	set -- $hi
	echo "$2" > "/sys/bus/usb/drivers/$1/unbind"
	sleep 1
	echo "$2" > "/sys/bus/usb/drivers/$1/bind"
	say "  ok    host $1 unbound and bound again on $2"
}

# The root hub's driver unbound and bound again, as an unplug and a plug: the
# gadget sees a disconnect, then a reset and a new enumeration.
host_unplug() {
	echo 1-0:1.0 > /sys/bus/usb/drivers/hub/unbind
	sleep 1
	echo 1-0:1.0 > /sys/bus/usb/drivers/hub/bind
	say "  ok    host root hub unbound and bound again"
}

# The host lets the device suspend (its interface down, autosuspend at once),
# then resumes it. A host that keeps the device active is reported, not failed.
host_suspend() {
	hi=$(host_intf) || { fail "no host driver bound"; return 1; }
	set -- $hi
	d=/sys/bus/usb/devices/${2%%:*}
	ip -n h link set "$nic" down
	echo 0 > "$d/power/autosuspend_delay_ms"
	echo auto > "$d/power/control"
	state=active
	for _ in $(seq 100); do
		state=$(cat "$d/power/runtime_status")
		[ "$state" = suspended ] && break
		sleep 0.1
	done
	echo on > "$d/power/control"
	ip -n h link set "$nic" up
	if [ "$state" = suspended ]; then say "  ok    host suspended the device and resumed it"; else
		say "  --    host did not suspend the device ($1: $state)"; fi
	for _ in $(seq 50); do
		ping -c 1 -W 1 10.9.0.2 > /dev/null 2>&1 && return 0
	done
	fail "no ping after the resume"
	return 1
}

# Traffic from both ends in the background, $1 seconds at most.
background() { # <seconds> <mode>
	python3 "$tool" client --connect 10.9.0.2 --port 15001 --mode "$2" --bytes 200000000 --timeout "$1" \
		> /dev/null 2>&1 &
	bg="$!"
	ip netns exec h python3 "$tool" client --connect 10.9.0.1 --port 15001 --mode "$2" --bytes 200000000 \
		--timeout "$1" > /dev/null 2>&1 &
	bg="$bg $!"
}

stop_background() {
	kill $bg 2> /dev/null
	wait $bg
}

one_case() { # <function> [<submit_cpu>] [<bulk_mbps>]
	fn=$1 cpu=$2 mbps=$3
	paced=
	case $fn in ncm | rndis) paced=yes ;; esac
	thread=
	[ -n "$paced" ] && [ -n "$cpu" ] && [ "$cpu" -ge 0 ] && thread=yes
	# 2 x 2 transfers of this size take about 16 s at a cap
	bytes=${mbps:+$((mbps * 1000000))}
	say "== case $fn${cpu:+ submit_cpu $cpu}${mbps:+ bulk_mbps $mbps}"
	ip netns add h
	mkdir "$g" && cd "$g" || { fail "gadget $g"; return 1; }
	echo 0x1d6b > idVendor
	echo 0x0104 > idProduct
	f=functions/$fn.paced
	mkdir "$f"
	echo 'pt%d' > "$f/ifname"
	echo 02:00:00:12:34:01 > "$f/dev_addr"
	echo "$host_mac" > "$f/host_addr"
	if [ -n "$paced" ] && [ -n "$mbps" ]; then
		check sh -c "echo $mbps > $f/bulk_mbps"
		check test "$(cat "$f/bulk_mbps")" = "$mbps"
	fi
	if [ -n "$paced" ] && [ -n "$cpu" ]; then
		check test "$(cat "$f/submit_cpu")" = -1
		refuse sh -c "echo $(nproc --all) > $f/submit_cpu"
		refuse sh -c "echo -2 > $f/submit_cpu"
		check sh -c "echo $cpu > $f/submit_cpu"
		check test "$(cat "$f/submit_cpu")" = "$cpu"
		[ -n "$thread" ] && check test "$(submit_thread "$cpu")" = "True 1 $cpu"
	fi
	mkdir configs/c.1
	ln -s "$g/$f" configs/c.1/
	[ -n "$paced" ] && [ -n "$cpu" ] && refuse sh -c "echo 0 > $f/submit_cpu"
	echo dummy_udc.0 > UDC
	dev=$(cat "$f/ifname")
	link_up || return 1
	servers
	[ -n "$thread" ] && pid=$(submit_pid "$cpu") && before=$(switches "$pid")
	traffic "steady" "${bytes:-30000000}"
	# the paced requests go through the thread: it must have run
	if [ -n "$thread" ]; then
		n=$(($(switches "$pid") - before))
		if [ "$n" -ge 100 ]; then say "  ok    u_ether/$cpu ran $n times under traffic"; else
			fail "u_ether/$cpu ran $n times under traffic, want 100 or more"; fi
	fi
	if [ -n "$mbps" ]; then cap "$mbps"; else uncapped; fi

	# the gadget's interface down and up five times under traffic
	background 30 D
	for _ in 1 2 3 4 5; do
		sleep 0.7
		ip link set "$dev" down
		sleep 0.3
		ip link set "$dev" up
	done
	ip addr add 10.9.0.1/24 dev "$dev" 2> /dev/null
	stop_background
	sleep 2
	servers
	traffic "after 5 down/up" "${bytes:-10000000}"

	# the gadget unbound and bound again under traffic
	background 30 U
	sleep 1.5
	echo "" > UDC
	sleep 0.5
	stop_background
	echo dummy_udc.0 > UDC
	link_up && servers && traffic "after unbind/bind" "${bytes:-10000000}"

	# the host's driver unbound and bound again under traffic; with
	# dummy-hcd-late-giveback.patch, the requests come back after the
	# function's disconnect returned
	background 30 U
	sleep 1.5
	[ -w "$late" ] && echo 1 > "$late"
	host_rebind
	stop_background
	[ -w "$late" ] && echo 0 > "$late"
	link_up && servers && traffic "after host rebind" "${bytes:-10000000}"

	# unplugged and plugged again under traffic
	background 30 U
	sleep 1.5
	host_unplug
	stop_background
	link_up && servers && traffic "after unplug" "${bytes:-10000000}"
	host_suspend && servers && traffic "after suspend" "${bytes:-10000000}"

	# torn down: the attribute writable again once unlinked, the thread gone with the instance
	echo "" > UDC
	rm "configs/c.1/$fn.paced"
	rmdir configs/c.1
	if [ -n "$paced" ] && [ -n "$cpu" ]; then
		check sh -c "echo -1 > $f/submit_cpu"
		check sh -c "echo $cpu > $f/submit_cpu"
	fi
	# linked again: the requests go through the new thread, which a work
	# still naming the old one trips (kthread's sanity WARN, the dmesg check)
	if [ -n "$thread" ]; then
		mkdir configs/c.1
		ln -s "$g/$f" configs/c.1/
		echo dummy_udc.0 > UDC
		if link_up && servers; then
			pid=$(submit_pid "$cpu") && before=$(switches "$pid")
			traffic "on a new thread" "${bytes:-10000000}"
			n=$(($(switches "$pid") - before))
			if [ "$n" -ge 100 ]; then say "  ok    the new u_ether/$cpu ran $n times under traffic"; else
				fail "the new u_ether/$cpu ran $n times under traffic, want 100 or more"; fi
		fi
		echo "" > UDC
		rm "configs/c.1/$fn.paced"
		rmdir configs/c.1
	fi
	rmdir "$f"
	cd /
	rmdir "$g"
	[ -n "$thread" ] && check test "$(submit_thread "$cpu")" = none
	pkill -f "$tool" 2> /dev/null
	ip netns del h
	sleep 1
}

[ -e /sys/class/udc/dummy_udc.0 ] || { echo "no dummy_udc.0" >&2; exit 2; }
late=/sys/module/dummy_hcd/parameters/late_giveback
if [ -w "$late" ]; then say "  --    late giveback at the host rebind"; else
	say "  --    late giveback: not in this kernel"; fi
for c in "$@"; do
	IFS=: read -r fn cpu mbps << EOF
$c
EOF
	one_case "$fn" "$cpu" "$mbps"
done

dmesg > "$out/dmesg.txt"
bad=$(grep -c -E 'BUG:|WARNING:|possible circular locking|possible recursive locking|inconsistent lock state|suspicious RCU usage|sleeping function called|KASAN|Oops|refcount_t:' \
	"$out/dmesg.txt")
if [ "$bad" = 0 ]; then say "  ok    dmesg: no BUG, WARNING, lockdep or KASAN report"; else
	fail "dmesg: $bad report lines"; fi

# kmemleak: two scans; an object allocated through u_ether, the functions
# or the UDC's requests fails, the others are only counted
k=/sys/kernel/debug/kmemleak
if [ -w "$k" ]; then
	echo scan > "$k"
	sleep 6
	echo scan > "$k"
	cat "$k" > "$out/kmemleak.txt"
	all=$(grep -c 'unreferenced object' "$out/kmemleak.txt")
	ours=$(awk '/^unreferenced object/ { n++ }
		/u_ether|f_ncm|f_rndis|f_ecm|gether_|alloc_requests|usb_ep_alloc_request/ { hit[n] = 1 }
		END { for (i in hit) c++; print c + 0 }' "$out/kmemleak.txt")
	if [ "$ours" = 0 ]; then say "  ok    kmemleak: no gadget network object among $all unreferenced"; else
		fail "kmemleak: $ours of $all unreferenced objects allocated through the gadget's network"; fi
else
	say "  --    kmemleak: not in this kernel"
fi
say "RESULT fails=$fails"
[ "$fails" = 0 ]
