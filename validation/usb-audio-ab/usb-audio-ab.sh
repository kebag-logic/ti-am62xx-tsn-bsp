#!/bin/bash
# SPDX-License-Identifier: MIT
# usb-audio-ab.sh: one image's pass through the USB audio A/B harness on a bridge and its partner.
# Run it once per image on the same bench, ladder and load: the verdict is the A/B between the two runs.
# What each step does and the load profile: README.md.
#
#   BENCH=bench.env usb-audio-ab.sh LABEL     LABEL names the image the bridge is booted on; receipts in out/LABEL
#
# Environment (defaults in brackets):
#   LADDER   "B:SECONDS ..." bursts in ms on the bridge's CPU 1 under the load   ["0:900 0.3:240 0.6:240 1.0:600"]
#   TALT_N   playback opens (and closes) under the load, one every 10 s          [60]
#   QUIET    "B:SECONDS" step with the load minus usb0's traffic, at the end      ["1.0:240"]
#   NCM_MBPS iperf3 TCP rate per direction on usb0 (the cap is 50)                [40]
#   RELAY_MBPS iperf3 UDP rate from the host through the bridge's relay to the partner [5]
# Stops at the first wire gap (the bridge's listener 1: sequence gap, stream interrupted or media unlocked), when the
# capture ends early or when the bridge stops answering; every stop restores both boards (trap) before it exits.
set -uo pipefail
LABEL=${1:?usage: usb-audio-ab.sh LABEL}
H=$(cd "$(dirname "$0")" && pwd)
O=${OUT:-$H/out}/$LABEL
BENCH=${BENCH:?usage: BENCH=bench.env usb-audio-ab.sh LABEL (see bench.env.example)}
. "$BENCH"
SSH=${SSH:-ssh}
PT=/tmp/usb-audio-ab                               # on both boards: everything staged lives here, removed at the end
U=usb-audio-ab                                     # host user units: $U-<part>
BRIDGE_INPUT=1                                     # the bridge's input the partner feeds; its counters are listener1's
LADDER=${LADDER:-0:900 0.3:240 0.6:240 1.0:600}
TALT_N=${TALT_N:-60}
QUIET=${QUIET:-1.0:240}
NCM_MBPS=${NCM_MBPS:-40}
RELAY_MBPS=${RELAY_MBPS:-5}

say() { echo "$(date -Ins) $*" | tee -a "$O/run.log"; }
post() { [ -z "${STATUS_FILE:-}" ] || echo "$(date +%H:%M) $*" >> "$STATUS_FILE"; say "posted: $*"; }
bc() { echo "$(date -Is) $* (usb-audio-ab $LABEL)" >> "${CHANGE_LOG:-$O/changes.log}"; }
bridge() { timeout 60 $SSH -n -T "$BRIDGE_SSH" "$@" 2>/dev/null ; }
bridge_long() { timeout 180 $SSH -n -T "$BRIDGE_SSH" "$@" 2>&1 ; }          # the stack restart (eth0 re-admitted, gPTP, the bridge)
partner() { timeout 30 $SSH -n -T "$PARTNER_SSH" "$@" 2>/dev/null ; }
CTL() { sudo -n timeout 30 python3 -I "$H/aecp-ctl.py" "$HOST_IF" "$O/aecp.jsonl" "$@" 2>/dev/null | tail -1; }
unit() { systemd-run --user -q --collect --unit "$U-$1" -p CPUAffinity="$2" "${@:3}"; }
units_stop() { for u in "$@"; do systemctl --user stop "$U-$u" 2>/dev/null; done; }
bridge_bulk() { echo "sh -c 'echo \$\$ > /sys/fs/cgroup/bulk/cgroup.procs && exec env $*'"; }   # bulk work, CPUs 0-3

mkdir -p "$O"
[ -e "$O/done" ] && { echo "$O: done already"; exit 0; }
[ -z "${LOCK_CHECK:-}" ] || sh -c "$LOCK_CHECK" || { echo "LOCK_CHECK failed: not started"; exit 2; }

# ---- 0. the host's link to the bridge: NetworkManager can drop the host's link-local after a bridge boot ----
link() {
	[ -n "${HOST_LL:-}" ] || return 0
	ip -6 addr show dev "$HOST_IF" | grep -q "$HOST_LL" && return 0
	bc "host: nmcli device set $HOST_IF managed no + ip -6 addr add $HOST_LL/64 dev $HOST_IF nodad (the bridge's link-local lost after a boot)"
	sudo -n nmcli device set "$HOST_IF" managed no
	sudo -n ip -6 addr add "$HOST_LL/64" dev "$HOST_IF" nodad
}
link
bridge true || { echo "the bridge does not answer: not started"; exit 3; }

# ---- 1. found state: the image, the gadget, both media daemons, the formats ----
say "start $LABEL: ladder '$LADDER', T-ALT $TALT_N, quiet step '$QUIET', usb0 TCP $NCM_MBPS Mb/s each way + relay UDP $RELAY_MBPS Mb/s"
bridge '. /usr/lib/os-release; echo "build $BUILD_ID boot $(cat /proc/sys/kernel/random/boot_id) up $(cut -d" " -f1 /proc/uptime)"
	g=$(ls -d /sys/kernel/config/usb_gadget/*/functions); echo "req_number $(cat $g/uac2.0/req_number) submit_cpu $(cat $g/ncm.usb0/submit_cpu 2>/dev/null || echo none)"
	for p in milan-ctrld milan-mediad flexptpd; do echo "$p: $(tr "\0" " " < /proc/$(pidof $p)/cmdline)"; done
	for t in /proc/[0-9]*/task/[0-9]*; do c=$(cat $t/comm 2>/dev/null); case $c in u_ether*|irq/*dwc3*|napi/usb0*|milan-playout|milan-listener|milan-talker) echo "thread $c $(chrt -p ${t##*/} | sed -n "s/.*: //p" | tr "\n" " ")cpu $(awk "{print \$39}" $t/stat)";; esac; done
	sha256sum /data/etc/avb/local.env' > "$O/found-bridge.txt"
grep -q '^build ' "$O/found-bridge.txt" || { say "the bridge's found state not read: not started"; exit 3; }
say "the bridge: $(head -2 "$O/found-bridge.txt" | tr '\n' ' ')"
partner 'tr "\0" " " < /proc/$(cat /run/avb/milan-mediad.pid)/cmdline' > "$O/found-partner-mediad.txt"
PARTNER_ARGS=$(sed 's|^/usr/sbin/milan-mediad ||; s/ *$//' "$O/found-partner-mediad.txt")
case " $PARTNER_ARGS " in *" -i eth0 "*) ;; *) say "the partner's milan-mediad not read ($(cat "$O/found-partner-mediad.txt")): not started"; exit 3;; esac
case " $PARTNER_ARGS " in *" -S "*) say "the partner's milan-mediad already runs -S: not started"; exit 3;; esac
for i in 0 1 2 3; do CTL getfmt $BRIDGE_EID in $i; done > "$O/found-fmt.jsonl"
grep -c "\"fmt\": \"$FMT\"" "$O/found-fmt.jsonl" | grep -qx 4 || { say "the bridge's inputs not all at $FMT: not started"; exit 3; }
CTL rx $BRIDGE_EID $BRIDGE_INPUT > "$O/found-rx.json"
grep -q '"tk": "0000000000000000"' "$O/found-rx.json" || { say "the bridge's input $BRIDGE_INPUT already bound: not started"; exit 3; }

# host: the bridge's USB device, its usbmon bus, its sound card
dev=; for d in /sys/bus/usb/devices/*; do [ "$(cat "$d/serial" 2>/dev/null)" = "$BRIDGE_USB_SERIAL" ] && dev=$d && break; done
[ -n "$dev" ] || { say "no USB device with serial $BRIDGE_USB_SERIAL: not started"; exit 3; }
BUS=$(cat "$dev/busnum"); DEV=$(cat "$dev/devnum")
CARD=; for c in /sys/class/sound/card*; do case $(readlink -f "$c/device") in "$(readlink -f "$dev")"/*) CARD=$(cat "$c/id");; esac; done
[ -n "$CARD" ] && [ -c "/dev/usbmon$BUS" ] || { say "the bridge's card '$CARD' or /dev/usbmon$BUS missing: not started"; exit 3; }
say "host: the bridge $(basename "$dev") bus $BUS dev $DEV card $CARD"

# ---- restore: both boards back as found; runs on every exit from here on ----
STAGED=0 BRIDGE=0 PARTNER_SIM=0 BOUND=0 PARTNER_IPERF=0
restore() {
	trap - EXIT INT TERM
	say "restore"
	units_stop aplay talt arecord iperf-ncm iperf-relay sshcycle aecp diag cap jit
	if [ $STAGED = 1 ]; then
		bridge "[ -f $PT/load.pid ] && kill \$(cat $PT/load.pid); [ -f $PT/iperf3.pid ] && kill \$(cat $PT/iperf3.pid); killall -TERM fifo-burst" 2>/dev/null
		bc "the bridge: load, iperf3 -s and fifo-burst stopped"
	fi
	if [ $BOUND = 1 ]; then
		bc "the bridge: input $BRIDGE_INPUT unbound from the partner's output 0, its format set back to $FMT and read back"
		CTL unbind $PARTNER_EID 0 $BRIDGE_EID $BRIDGE_INPUT >> "$O/restore.jsonl"; CTL setfmt $BRIDGE_EID in $BRIDGE_INPUT $FMT >> "$O/restore.jsonl"
		CTL getfmt $BRIDGE_EID in $BRIDGE_INPUT >> "$O/restore.jsonl"
	fi
	if [ $PARTNER_SIM = 1 ]; then
		bc "the partner: milan-mediad stopped (TERM, as milan-bridge.sh halt) and started by start-stop-daemon with the found arguments (no -S)"
		partner "$PARTNER_HALT" > "$O/restore-partner-halt.txt"
		tail -1 "$O/restore-partner-halt.txt" | grep -qx stopped || say "the partner's milan-mediad -S did not stop: $(cat "$O/restore-partner-halt.txt")"
		partner_start "$PARTNER_ARGS" > "$O/restore-partner.txt"
	fi
	if [ $PARTNER_IPERF = 1 ]; then
		bc "the partner: the transient iperf3 -s stopped by PID, $PT removed"
		partner "kill \$(cat $PT/iperf3.pid) 2>/dev/null; rm -rf $PT"
	fi
	if [ $BRIDGE = 1 ]; then
		bc "the bridge: /etc/init.d/S95avb restart (back to /etc/avb/avb.env; eth0 re-admitted, loops tried again; the USB gadget untouched)"
		bridge_long "/etc/init.d/S95avb restart" > "$O/restore-bridge.txt"
		sleep 10
	fi
	if [ $STAGED = 1 ]; then
		bc "the bridge: $PT and /data/usb-audio-ab-load removed"
		bridge "rm -rf $PT /data/usb-audio-ab-load"
	fi
	bridge 'for p in milan-ctrld milan-mediad flexptpd; do echo "$p: $(tr "\0" " " < /proc/$(pidof $p)/cmdline)"; done; sha256sum /data/etc/avb/local.env' > "$O/restored-bridge.txt"
	if diff <(grep -E '^(milan|flexptpd|[0-9a-f]{64})' "$O/found-bridge.txt") "$O/restored-bridge.txt" > "$O/restored-bridge.diff" &&
	   [ "$(sed -n 's/^\/usr\/sbin\/milan-mediad //p' "$O/restore-partner.txt" 2>/dev/null | sed 's/ *$//')" = "$PARTNER_ARGS" -o $PARTNER_SIM = 0 ]; then
		say "restored: the bridge's daemons and local.env as found, the partner's milan-mediad on its found arguments"
	else
		say "RESTORE MISMATCH: $(tr '\n' ' ' < "$O/restored-bridge.diff" | cut -c1-300) | the partner: $(cut -c1-200 "$O/restore-partner.txt" 2>/dev/null)"
	fi
}
trap restore EXIT
trap 'say "signal"; exit 1' INT TERM
stop() { say "STOP: $*"; post "AB $LABEL STOP: $*"; exit 1; }
# the partner: its milan-mediad stopped exactly as milan-bridge.sh halt stops it: TERM, 3 s of grace, then kill -9 and the
# pidfile removed (its TERM shutdown can hang with the listener blocked in recv). Last line: "stopped" or "alive".
PARTNER_HALT="f=/run/avb/milan-mediad.pid; p=\$(cat \$f); start-stop-daemon -K -s TERM -p \$f; i=0; while kill -0 \$p 2>/dev/null && [ \$i -lt 30 ]; do sleep 0.1; i=\$((i+1)); done
	kill -0 \$p 2>/dev/null && { echo \"did not stop in 3 s: kill -9\"; kill -9 \$p; sleep 1; }; kill -0 \$p 2>/dev/null && echo alive || { rm -f \$f; echo stopped; }"
partner_start() { # <milan-mediad arguments>: started as milan-bridge.sh starts it; prints its command line
	partner "start-stop-daemon -S -b -m -p /run/avb/milan-mediad.pid -x /usr/sbin/milan-mediad -- $*; sleep 1; tr '\0' ' ' < /proc/\$(cat /run/avb/milan-mediad.pid)/cmdline"
}

# ---- 2. the source: the partner's simulated USB host ramp into the bridge's input 1 ----
bc "the bridge: stage $PT (avb.env with AVB_SRP_DOMAIN=none, load.sh, fifo-burst); AVB_ENV=$PT/avb.env /etc/init.d/S95avb restart (direct-link mode, runtime only: eth0 re-admitted, gPTP and the bridge restarted, the loops as found; the USB gadget untouched)"
bridge "mkdir -p $PT && sed 's/^AVB_SRP_DOMAIN=.*/AVB_SRP_DOMAIN=none/' /etc/avb/avb.env > $PT/avb.env && grep -c '^AVB_SRP_DOMAIN=none' $PT/avb.env" | grep -qx 1 || stop "avb.env copy not made"
STAGED=1
BURST=$H/build/fifo-burst-arm64; BS=$(sha256sum "$BURST" | cut -c1-64)
timeout 60 $SSH -T "$BRIDGE_SSH" "cat > $PT/fifo-burst && chmod 755 $PT/fifo-burst && sha256sum $PT/fifo-burst" < "$BURST" | grep -q "^$BS " || stop "fifo-burst not staged"
timeout 60 $SSH -T "$BRIDGE_SSH" "cat > $PT/load.sh" < "$H/bridge-load.sh"
bridge "sh -n $PT/load.sh" || stop "load.sh not staged"
BRIDGE=1
bridge_long "AVB_ENV=$PT/avb.env /etc/init.d/S95avb restart" > "$O/bridge.txt"
sleep 15
# the loops run when the new milan-mediad logs its 10 s listener-loop line (both images do; 4.0.4 has no media-mode line)
bridge 'p=$(pidof milan-mediad); tr "\0" " " < /proc/$p/cmdline; echo; ls /run/avb/loops-refused 2>/dev/null; grep -E "milan-mediad\[$p\]: (media-mode|rtc-poll: listener loop:)" /var/log/messages | tail -1' > "$O/mediad-run.txt"
say "the bridge's stack restarted: $(tr '\n' ' ' < "$O/mediad-run.txt" | cut -c1-400)"
# the image's media mode as found: the loops (-Z) when it was found with them
if grep -q -- ' -Z ' "$O/found-bridge.txt"; then
	grep -q -- ' -Z ' "$O/mediad-run.txt" && ! grep -q loops-refused "$O/mediad-run.txt" && grep -q -E 'mode=loops|listener loop:' "$O/mediad-run.txt" ||
		stop "the bridge's loops did not start after the stack restart: $(tr '\n' ' ' < "$O/mediad-run.txt" | cut -c1-300)"
fi
n=0; until bridge 'milan-dp -g flexptpd.eth0' | grep -q -E '^(locked=1|port_state=MASTER)' || [ $n -ge 30 ]; do n=$((n+1)); sleep 2; done
say "the bridge's gPTP: $(bridge 'milan-dp -g flexptpd.eth0' | grep -E '^(port_state|locked)=' | tr '\n' ' ') after $((2 * n)) s"
bc "the partner: milan-mediad stopped (TERM, as milan-bridge.sh halt) and started by start-stop-daemon with the found arguments plus -S 0 (simulated USB host ramp locked to gPTP)"
PARTNER_SIM=1
partner "$PARTNER_HALT" > "$O/partner-halt.txt"
tail -1 "$O/partner-halt.txt" | grep -qx stopped || stop "the partner's milan-mediad did not stop: $(cat "$O/partner-halt.txt")"
partner_start "$PARTNER_ARGS -S 0" > "$O/partner-sim.txt"
grep -q -- ' -S 0' "$O/partner-sim.txt" || stop "the partner's milan-mediad -S 0 not running ($(cat "$O/partner-sim.txt"))"
sleep 5
bc "the bridge: input $BRIDGE_INPUT SET_STREAM_FORMAT $FMT + read back, then ACMP bind to the partner ($PARTNER_EID) output 0"
for try in 1 2 3; do
	CTL setfmt $BRIDGE_EID in $BRIDGE_INPUT $FMT > "$O/fmt-set-$try.json"
	CTL getfmt $BRIDGE_EID in $BRIDGE_INPUT > "$O/fmt-read-$try.json"
	grep -q '"ok": true' "$O/fmt-set-$try.json" && grep -q "\"fmt\": \"$FMT\"" "$O/fmt-read-$try.json" || { say "format set/read back not ok (try $try): no bind"; sleep 5; continue; }
	CTL bind $PARTNER_EID 0 $BRIDGE_EID $BRIDGE_INPUT > "$O/bind-$try.json"; BOUND=1
	sleep 5
	bridge 'milan-dp | grep -E "^listener1_(locked|frames_rx)="' | tr '\n' ' ' > "$O/listen-$try.txt"
	grep -q 'listener1_locked=1' "$O/listen-$try.txt" && break
	say "input $BRIDGE_INPUT not locked after bind $try: $(cat "$O/listen-$try.txt")"
done
grep -q 'listener1_locked=1' "$O/listen-$try.txt" || stop "the bridge's input $BRIDGE_INPUT not locked to the partner after 3 binds (the bench setup, not a verdict on the image)"
say "the bridge's input $BRIDGE_INPUT bound and locked: $(cat "$O/listen-$try.txt")"

# ---- 3. the capture: usbiso-ramp on the bridge's IN endpoint, the host holding capture and playback open ----
{ echo "start $(date +%s.%N) $(date -Is)"; echo "device $(basename "$dev") bus $BUS dev $DEV serial $BRIDGE_USB_SERIAL product $(cat "$dev/product")"
  echo "usbiso-ramp sha256 $(sha256sum "$H/build/usbiso-ramp" | cut -c1-64) ramp-bits 3 (milan-mediad -S, 8 channels) on IN channels 8-15"; } > "$O/usbcap.txt"
SECS=7200
unit cap $CPU_CAP sudo -n chrt -f 50 taskset -c $CPU_CAP "$H/build/usbiso-ramp" --live "$BUS" --dev "$DEV" --ep 0x82 --ramp-bits 3 \
	--seconds $SECS --out "$O/usb" --ring-mb 128 --evidence-mb 256
unit jit $CPU_JIT python3 -I "$H/hostjitter.py" "$O/hostjitter.jsonl" $SECS
unit arecord $CPUS_AUDIO sudo -n chrt -f 60 taskset -c $CPUS_AUDIO arecord -q -D "hw:CARD=$CARD,DEV=0" -t raw -c 32 -f S32_LE -r 48000 --buffer-time=200000 /dev/null
unit aplay $CPUS_AUDIO sudo -n chrt -f 60 taskset -c $CPUS_AUDIO aplay -q -D "hw:CARD=$CARD,DEV=0" -t raw -c 32 -f S32_LE -r 48000 --buffer-time=200000 /dev/zero
say "clock anchor: host $(date +%s.%N) bridge uptime $(bridge 'cut -d" " -f1 /proc/uptime')"
# the bridge's counters once a second over one long login (also the load profile's long session)
unit diag $CPUS_GEN bash -c "exec timeout $((SECS + 60)) $SSH -n -T $BRIDGE_SSH sh $PT/load.sh diag > $O/diag-1hz.txt 2> $O/diag-1hz.err"
sleep 25
grep -q '"ev":"ramp_start"' "$O/usb/events.jsonl" 2>/dev/null || stop "no ramp on IN channels 8-15 after 25 s ($(tail -c 300 "$O/usb/events.jsonl" 2>/dev/null | tr '\n' ' '))"
a=$(date +%s.%N); sleep 20; b=$(date +%s.%N)
python3 -I "$H/grade.py" step "$O" "$a" "$b" > "$O/control.txt"
say "control (20 s, no load): $(cat "$O/control.txt")"
grep -q '^CLEAN' "$O/control.txt" || stop "the 20 s control window is not clean: $(cut -c1-300 "$O/control.txt")"

# ---- 4. the load profile (README: what each item is) ----
LS=3600
bc "the bridge: load for <= $LS s in the bulk cgroup: four SCHED_OTHER spinners (not pinned), stress-ng --cpu 1 on CPU 0, logger 10/s, fsync'd writes to /data/usb-audio-ab-load; iperf3 -s"
bridge "$(bridge_bulk "setsid sh $PT/load.sh load $LS") > $PT/load.log 2>&1 < /dev/null &"
bridge "$(bridge_bulk "setsid iperf3 -s -1 -D -I $PT/iperf3.pid")"
sleep 3
bridge "cat $PT/load.pid $PT/iperf3.pid" | tr '\n' ' ' > "$O/load-pids.txt"
[ "$(wc -w < "$O/load-pids.txt")" = 2 ] || stop "the bridge's load not started ($(cat "$O/load-pids.txt"))"
bc "the partner: a transient iperf3 -s (the relay's peer), killed by PID at the end"
PARTNER_IPERF=1
partner "mkdir -p $PT; iperf3 -s -D -I $PT/iperf3.pid; sleep 1; cat $PT/iperf3.pid" > "$O/partner-iperf.txt"
bc "host: iperf3 $NCM_MBPS Mb/s TCP each way to the bridge over usb0, $RELAY_MBPS Mb/s UDP to the partner through the bridge's relay, ssh every 10 s, AECP reads every 2 s"
unit iperf-ncm $CPUS_GEN "${IPERF3:-iperf3}" -c "$BRIDGE_LL%$HOST_IF" --bidir -b "${NCM_MBPS}M" -t $LS -i 10 --forceflush --logfile "$O/iperf-ncm.txt"
unit iperf-relay $CPUS_GEN "${IPERF3:-iperf3}" -c "$PARTNER_LL%$HOST_IF" -u -b "${RELAY_MBPS}M" -l 1200 -t $LS -i 10 --forceflush --logfile "$O/iperf-relay.txt"
unit sshcycle $CPUS_GEN bash -c "while :; do timeout 30 $SSH -n -T $BRIDGE_SSH 'cat /proc/loadavg' >> $O/sshcycle.txt 2>&1 || echo \"\$(date +%s) ssh rc=\$?\" >> $O/sshcycle.txt; sleep 10; done"
unit aecp $CPUS_GEN bash -c "while :; do sudo -n timeout 10 python3 -I $H/aecp-ctl.py $HOST_IF $O/aecp-poll.jsonl getfmt $BRIDGE_EID in $BRIDGE_INPUT > /dev/null 2>&1; sudo -n timeout 10 python3 -I $H/aecp-ctl.py $HOST_IF $O/aecp-poll.jsonl cnt $BRIDGE_EID in $BRIDGE_INPUT > /dev/null 2>&1; sleep 2; done"
sleep 30
say "load running: the bridge $(bridge 'cut -d" " -f1-3 /proc/loadavg'), ncm $(grep -E 'sec .*bits/sec' "$O/iperf-ncm.txt" | tail -2 | awk '{print $(NF-1), $NF}' | tr '\n' ' '), relay $(grep -E 'sec .*bits/sec' "$O/iperf-relay.txt" | tail -1 | grep -oE '[0-9.]+ [KM]bits/sec')"

# a step: B ms bursts on the bridge's CPU 1 at SCHED_FIFO 65 once a second for D s, graded over [start, end]
alive() {
	systemctl --user -q is-active "$U-cap" || stop "usbiso-ramp ended ($(tail -1 "$O/usb/events.jsonl"))"
	systemctl --user -q is-active "$U-arecord" || stop "host arecord ended"
	systemctl --user -q is-active "$U-diag" || stop "the bridge's counter login ended (the bridge not answering?): $(tail -1 "$O/diag-1hz.err")"
	python3 -I "$H/grade.py" wire "$O" "$1" "$(date +%s.%N)" > /dev/null || stop "wire gap at the bridge's input $BRIDGE_INPUT: $(python3 -I "$H/grade.py" wire "$O" "$1" "$(date +%s.%N)")"
}
step() { # <name> <B:D>
	local name=$1 b=${2%%:*} d=${2#*:} a e r t0
	if [ "$b" != 0 ]; then
		bc "the bridge: $PT/fifo-burst $b $d 1 65 (CPU 1 SCHED_FIFO 65, $b ms once a second for $d s; step $name)"
		bridge "$(bridge_bulk "setsid $PT/fifo-burst $b $d 1 65") > $PT/burst-$name.txt 2>&1 < /dev/null &"
		sleep 3
		bridge "pidof fifo-burst" | grep -q . || stop "fifo-burst not running ($(bridge "cat $PT/burst-$name.txt"))"
	fi
	a=$(date +%s.%N); say "step $name B=$b ms ${d} s"
	t0=$(date +%s)
	while [ $(( $(date +%s) - t0 )) -lt "$d" ]; do sleep 10; alive "$a"; done
	sleep 3; e=$(date +%s.%N)
	[ "$b" != 0 ] && say "fifo-burst: $(bridge "tail -1 $PT/burst-$name.txt")"
	r=$(python3 -I "$H/grade.py" step "$O" "$a" "$e")
	printf '%s\t%s\t%s\t%s\n' "$name" "$a" "$e" "$r" >> "$O/steps.tsv"
	say "step $name B=$b: $r"
	post "AB $LABEL $name B=$b ms ${d} s: $r"
}

# ---- 5. the ladder under the load ----
for s in $LADDER; do step "B${s%%:*}" "$s"; done

# ---- 6. T-ALT: playback opened and closed under the load, capture continuous ----
units_stop aplay
sleep 20; a=$(date +%s.%N); sleep 20; e=$(date +%s.%N)
say "capture only, 20 s: $(python3 -I "$H/grade.py" step "$O" "$a" "$e")"
: > "$O/toggles.tsv"
ta=$(date +%s.%N)
for i in $(seq 1 "$TALT_N"); do
	c0=$(date +%s); o=$(date +%s.%N)
	taskset -c $CPUS_AUDIO aplay -q -D "hw:CARD=$CARD,DEV=0" -t raw -c 32 -f S32_LE -r 48000 -d 5 /dev/zero > "$O/talt-aplay.err" 2>&1; rc=$?
	printf '%s\t%s\t%s\n' "$o" "$(date +%s.%N)" "$rc" >> "$O/toggles.tsv"
	[ $rc = 0 ] || say "T-ALT aplay $i rc=$rc: $(tail -1 "$O/talt-aplay.err")"
	alive "$ta"
	sleep $(( c0 + 10 - $(date +%s) > 0 ? c0 + 10 - $(date +%s) : 0 ))
done
sleep 2
python3 -I "$H/grade.py" talt "$O" "$O/toggles.tsv" > "$O/talt.txt"
say "T-ALT: $(head -1 "$O/talt.txt")"
post "AB $LABEL T-ALT: $(head -1 "$O/talt.txt") (aplay rc!=0: $(awk -F'\t' '$3 != 0' "$O/toggles.tsv" | wc -l))"
unit aplay $CPUS_AUDIO sudo -n chrt -f 60 taskset -c $CPUS_AUDIO aplay -q -D "hw:CARD=$CARD,DEV=0" -t raw -c 32 -f S32_LE -r 48000 --buffer-time=200000 /dev/zero

# ---- 7. the quiet step: the same burst and load without usb0's traffic (attribution) ----
units_stop iperf-ncm iperf-relay
sleep 10
step "quiet-B${QUIET%%:*}" "$QUIET"

# ---- 8. end: load and capture stopped, both boards restored (trap), the summary ----
units_stop aecp sshcycle
grep -E 'sender|receiver' "$O/iperf-ncm.txt" "$O/iperf-relay.txt" > "$O/iperf-summary.txt" 2>/dev/null
say "iperf3 totals: $(tr -s ' ' < "$O/iperf-summary.txt" | cut -c1-400 | tr '\n' ';')"
units_stop aplay arecord cap jit diag
restore
touch "$O/done"
say "end"
