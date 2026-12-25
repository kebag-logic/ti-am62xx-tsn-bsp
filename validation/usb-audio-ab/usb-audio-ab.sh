#!/bin/bash
# SPDX-License-Identifier: MIT
# usb-audio-ab.sh: one image's pass through the USB audio A/B harness on a bridge and its partner.
# Run it once per image on the same bench, ladder and load: the verdict is the A/B between the two runs.
# What each phase does, the load, the grading and the recovery: README.md.
#
#   BENCH=bench.env usb-audio-ab.sh LABEL             a run, its receipts in OUT/LABEL (refused when that exists)
#   BENCH=bench.env usb-audio-ab.sh --restore LABEL   both boards back as OUT/LABEL found them, from its journal
#
# A run exits 0 when it graded CLEAN, 4 DEFECT, 5 INCOMPLETE; 1 when it stopped or a restore did not match the
# found state, 2 or 3 when it did not start (nothing changed). --restore exits 0 once both boards are as found
# (or nothing is left to restore), 1 when they are not, 2 when it may not restore (the bench check, the boards).
#
# Environment (defaults in brackets):
#   LADDER   "B:SECONDS ..." bursts in ms on the bridge's CPU 1 under the load   ["0:900 0.3:240 0.6:240 1.0:600"]
#   TALT_N   playback opens (and closes) under the load, one every 10 s          [60]
#   QUIET    "B:SECONDS" step with the load minus usb0's traffic, at the end      ["1.0:240"]
#   NCM_MBPS iperf3 TCP rate per direction on usb0 (the cap is 50)                [40]
#   RELAY_MBPS iperf3 UDP rate from the host through the bridge's relay to the partner [5]
#   OUT      where each LABEL's directory goes                                    [out, here]
# Each change is logged and journaled before it is made. Every exit restores both boards from the journal and
# checks them against their found state; a guard unit does it when the runner itself is killed. The bench's
# LOCK_CHECK (both boards reserved) must pass before the first board is contacted and before a --restore.
set -uo pipefail
RESTORE_ONLY=0
[ "${1:-}" = --restore ] && { RESTORE_ONLY=1; shift; }
LABEL=${1:?usage: usb-audio-ab.sh [--restore] LABEL}
case $LABEL in *[!A-Za-z0-9._-]* | .*) echo "LABEL: letters, digits, '.', '_' and '-' only"; exit 2 ;; esac
H=$(cd "$(dirname "$0")" && pwd)
OUT=$(realpath -m "${OUT:-$H/out}")
O=$OUT/$LABEL
BENCH=$(realpath "${BENCH:?usage: BENCH=bench.env usb-audio-ab.sh LABEL (see bench.env.example)}") || exit 2
# shellcheck source=bench.env.example
. "$BENCH"
SSH=${SSH:-ssh}
SYSFS=${SYSFS:-/sys}                               # the host's sysfs and usbmon nodes (the desk test's are fake)
USBMON=${USBMON:-/dev/usbmon}
U=usb-audio-ab                                     # host user units: $U-RUN-<part>, the guard $U-guard-RUN
BRIDGE_INPUT=1                                     # the bridge's input the partner feeds; its counters are listener1's
LADDER=${LADDER:-0:900 0.3:240 0.6:240 1.0:600}
TALT_N=${TALT_N:-60}
QUIET=${QUIET:-1.0:240}
NCM_MBPS=${NCM_MBPS:-40}
RELAY_MBPS=${RELAY_MBPS:-5}
CL=${CHANGE_LOG:-$O/changes.log}

say() { echo "$(date -Ins) $*" | tee -a "$O/run.log"; }
post() { [ -z "${STATUS_FILE:-}" ] || echo "$(date +%H:%M) $*" >> "$STATUS_FILE"; say "posted: $*"; }
die() { echo "$*" >&2; [ -d "$O" ] && say "not started: $*"; exit 3; }    # before the first change
stop() { say "STOP: $*"; post "AB $LABEL STOP: $*"; exit 1; }             # from the first change on: restores
log_change() { printf '%s %s (usb-audio-ab %s)\n' "$(date -Is)" "$*" "$LABEL" >> "$CL" 2> /dev/null; }
# change FLAG|- TEXT: the change logged, then its flag journaled, before the caller makes it
change() {
	log_change "${*:2}" || stop "the change log $CL is not writable: not made: ${*:2}"
	[ "$1" = - ] || echo "$1=1" >> "$O/journal" || stop "$O/journal is not writable: not made: ${*:2}"
}
# restore's log: the change log, or a fallback next to the journal; a restore never stops on it
rlog() { log_change "$@" || echo "$(date -Is) $* (usb-audio-ab $LABEL)" >> "$O/changes-fallback.log"; }

# board.sh on a board: B on the bridge, P on the partner; B_LONG for the stack restart
B() { timeout 60 $SSH -T "$BRIDGE_SSH" sh -s -- "$@" < "$H/board.sh" 2> /dev/null; }
B_LONG() { timeout 240 $SSH -T "$BRIDGE_SSH" sh -s -- "$@" < "$H/board.sh" 2>&1; }
P() { timeout 30 $SSH -T "$PARTNER_SSH" sh -s -- "$@" < "$H/board.sh" 2> /dev/null; }
put() { # FILE DEST: FILE copied to the bridge, its hash read back
	local h
	h=$(sha256sum "$1" | cut -c1-64)
	grep -q "^$h " <<< "$(timeout 60 $SSH -T "$BRIDGE_SSH" "cat > $2 && chmod 755 $2 && sha256sum $2" < "$1" 2> /dev/null)"
}
CTL() { sudo -n timeout 30 python3 -I "$H/aecp-ctl.py" --controller "$CONTROLLER_ID" "$HOST_IF" "$O/aecp" "$@" 2> /dev/null | tail -1; }
fields() { grep -oE '"(st|fmt|tk|tu)": ("[0-9a-f]*"|-?[0-9]+|null)' "$@" | tr '\n' ' '; }   # what found and restored compare
unit() { # NAME CPUS COMMAND...: a host user unit of this run, ended at UNIT_MAX seconds at the latest
	systemd-run --user -q --collect --unit "$U-$RUN-$1" -p CPUAffinity="$2" -p RuntimeMaxSec="$UNIT_MAX" "${@:3}"
}
unit_stop() { for u; do systemctl --user stop "$U-$RUN-$u" 2> /dev/null; done; }
lock_check() { bash -c "$LOCK_CHECK" > "$O/lock-check.txt" 2>&1; }      # the bench's: both boards reserved
active() { systemctl --user -q is-active "$U-$RUN-$1"; }
# mark NAME PLAYBACK: a phase starts, a named window to the next; the host's playback in it: play (held open),
# none (closed for some of it) or toggles (opened and closed)
mark() { printf '%s\t%s\t%s\n' "$1" "$(date +%s.%N)" "$2" >> "$O/phases.tsv"; }
new_controller() { # a random unicast, locally administered entity ID
	local b
	b=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')
	printf '%02x%s' $(((0x${b:0:2} & 0xfc) | 2)) "${b:2}"
}

# ---- restore: what the journal says changed, put back, then both boards checked against the found state ----
restore() {
	trap '' INT TERM HUP                           # a second signal does not cut it short (its commands inherit that)
	. "$O/journal"                                 # what changed, by this process or by one that died
	say "restore: $(grep -v '^PARTNER_ARGS=' "$O/journal" | tr '\n' ' ')"
	rlog "host: this run's user units stopped ($U-$RUN-*)"
	systemctl --user stop "$U-$RUN-*" 2> /dev/null
	local bridge_left=0 partner_left=0
	if [ "${STAGED:-0}" = 1 ]; then
		rlog "the bridge: the run's processes stopped (the load, iperf3 -s, fifo-burst: each names $PT's run)"
		B stop "$PT" > "$O/restore-stop-bridge.txt"
		grep -qx 'left 0' <<< "$(tail -1 "$O/restore-stop-bridge.txt")" || bridge_left=1
	fi
	if [ "${BOUND:-0}" = 1 ]; then
		rlog "the bridge: input $BRIDGE_INPUT unbound from the partner's output 0, its format set back to $FMT and read back"
		CTL unbind "$PARTNER_EID" 0 "$BRIDGE_EID" $BRIDGE_INPUT >> "$O/restore.jsonl"
		CTL setfmt "$BRIDGE_EID" in $BRIDGE_INPUT "$FMT" >> "$O/restore.jsonl"
	fi
	if [ "${PARTNER_SIM:-0}" = 1 ]; then
		rlog "the partner: milan-mediad stopped (TERM, as milan-bridge.sh halt) and started with its found arguments (no -S)"
		P mediad-halt >> "$O/restore.txt"
		# shellcheck disable=SC2086 # the found arguments, split as milan-bridge.sh passes them
		P mediad-start $PARTNER_ARGS >> "$O/restore.txt"
	fi
	if [ "${PARTNER_STAGED:-0}" = 1 ]; then
		rlog "the partner: its transient iperf3 -s stopped (it names $PT's run)"
		P stop "$PT" > "$O/restore-stop-partner.txt"
		if grep -qx 'left 0' <<< "$(tail -1 "$O/restore-stop-partner.txt")"; then
			rlog "the partner: $PT removed"
			P unstage "$PT" >> "$O/restore.txt"
		else
			partner_left=1
			say "restore: the partner's run processes not all stopped ($(tail -1 "$O/restore-stop-partner.txt")): $PT kept"
		fi
	fi
	if [ "${BRIDGE:-0}" = 1 ]; then
		rlog "the bridge: /etc/init.d/S95avb restart (back to /etc/avb/avb.env; eth0 re-admitted, the loops tried again; the USB gadget untouched)"
		B_LONG stack > "$O/restore-bridge.txt"
		sleep 15
	fi
	if [ "${STAGED:-0}" = 1 ] && [ $bridge_left = 0 ]; then
		rlog "the bridge: $PT and its load file in /data removed"
		B unstage "$PT" >> "$O/restore.txt"
	elif [ "${STAGED:-0}" = 1 ]; then
		say "restore: the bridge's run processes not all stopped ($(tail -1 "$O/restore-stop-bridge.txt")): $PT kept"
	fi
	[ $((bridge_left + partner_left)) = 0 ] || say "restore: $PT kept where processes of the run are left; run --restore again"
	touch "$O/restore.end"
	verify
}
verify() { # 0 when both boards, the bridge's inputs and the host's units are as found
	local why=
	B state > "$O/restored-bridge.txt"
	P state > "$O/restored-partner.txt"
	for b in bridge partner; do                    # a reboot is reported; the rest must still match
		[ "$(grep '^boot ' "$O/found-$b.txt")" = "$(grep '^boot ' "$O/restored-$b.txt")" ] ||
			say "restore: the $b rebooted since the run began ($(grep '^boot ' "$O/found-$b.txt" | cut -c6-), now $(grep '^boot ' "$O/restored-$b.txt" | cut -c6-))"
	done
	for i in 0 1 2 3; do CTL getfmt "$BRIDGE_EID" in $i; done > "$O/restored-fmt.jsonl"
	for i in 0 1 2 3; do CTL rx "$BRIDGE_EID" $i; done > "$O/restored-rx.jsonl"
	diff <(grep -v '^boot ' "$O/found-bridge.txt") <(grep -v '^boot ' "$O/restored-bridge.txt") > "$O/restored-bridge.diff" ||
		why="$why the bridge: $(grep '^[<>]' "$O/restored-bridge.diff" | tr '\n' ' ' | cut -c1-300);"
	diff <(grep -v '^boot ' "$O/found-partner.txt") <(grep -v '^boot ' "$O/restored-partner.txt") > "$O/restored-partner.diff" ||
		why="$why the partner: $(grep '^[<>]' "$O/restored-partner.diff" | tr '\n' ' ' | cut -c1-300);"
	[ "$(fields "$O/found-fmt.jsonl")" = "$(fields "$O/restored-fmt.jsonl")" ] ||
		why="$why the bridge's input formats: found $(fields "$O/found-fmt.jsonl"), now $(fields "$O/restored-fmt.jsonl");"
	[ "$(fields "$O/found-rx.jsonl")" = "$(fields "$O/restored-rx.jsonl")" ] ||
		why="$why the bridge's input bindings: found $(fields "$O/found-rx.jsonl"), now $(fields "$O/restored-rx.jsonl");"
	grep -q . <<< "$(systemctl --user list-units --no-legend --state=active "$U-$RUN-*" 2> /dev/null)" &&
		why="$why host units still active;"
	if [ -z "$why" ]; then
		say "restored: both boards, the bridge's input formats and bindings as found; no unit of the run left"
		mv "$O/journal" "$O/journal.restored"      # done: a later --restore finds nothing to replay
		rm -f "$O/RECOVERY"
		return 0
	fi
	say "NOT RESTORED:$why"
	post "AB $LABEL NOT RESTORED:${why:0:300} ($O/RECOVERY)"
	return 1
}

# --restore: under the run's lock, only a journal not yet restored, on the bench and the boards it was made on
if [ $RESTORE_ONLY = 1 ]; then
	[ -d "$O" ] || { echo "$O: no such run"; exit 2; }
	exec 9>> "$O/lock"
	flock -w 900 9 || { echo "$O: another run or restore holds it"; exit 2; }
	if [ ! -s "$O/journal" ]; then
		[ -e "$O/journal.restored" ] && { echo "$O: restored already ($O/journal.restored): nothing to restore"; exit 0; }
		echo "$O/journal: no run to restore"; exit 2
	fi
	. "$O/journal"
	for v in BRIDGE_SSH PARTNER_SSH BRIDGE_EID PARTNER_EID HOST_IF; do
		j=JOURNAL_$v
		[ "${!j:-}" = "${!v:-}" ] || { say "restore refused: the bench's $v is '${!v:-}', the run's was '${!j:-}'"; exit 2; }
	done
	[ -n "${LOCK_CHECK:-}" ] && lock_check || { say "restore refused: the bench check LOCK_CHECK failed: $(tail -1 "$O/lock-check.txt" 2> /dev/null)"; exit 2; }
	for b in bridge partner; do
		if [ $b = bridge ]; then id=$(B state | grep '^id '); else id=$(P state | grep '^id '); fi
		[ "$id" = "$(grep '^id ' "$O/found-$b.txt")" ] ||
			{ say "restore refused: the $b answers as '${id:-nothing}', the run found '$(grep '^id ' "$O/found-$b.txt")'"; exit 2; }
	done
	say "restore requested (--restore)"
	restore
	exit $?
fi

# ---- 0. before any change: a fresh run directory, the host's prerequisites, nothing else running ----
mkdir -p "$OUT" && mkdir "$O" 2> /dev/null || { echo "$O exists: take a new LABEL (a run directory holds one attempt)"; exit 3; }
exec 9>> "$O/lock"
flock -n 9 || die "$O: another run holds it"
for f in "$H/build/usbiso-ramp" "$H/build/fifo-burst-arm64" "$H/board.sh"; do [ -s "$f" ] || die "$f missing (README: building)"; done
for c in aplay arecord "${IPERF3:-iperf3}" systemd-run flock python3; do command -v "$c" > /dev/null || die "$c not found"; done
sudo -n true 2> /dev/null || die "sudo -n asks for a password"
grep -q . <<< "$(systemctl --user list-units --no-legend --state=active "$U-*" 2> /dev/null)" && die "another usb-audio-ab run's units are active on this host"
[ -n "${LOCK_CHECK:-}" ] || die "the bench's LOCK_CHECK is empty: it is the check that both boards are reserved for this run"
lock_check || die "the bench check LOCK_CHECK failed (both boards reserved?): $(tail -1 "$O/lock-check.txt")"
log_change "usb-audio-ab $LABEL: run starting (no change yet)" || die "the change log $CL is not writable"
RUN=$(date +%Y%m%d%H%M%S)-$$
PT=/tmp/usb-audio-ab-$RUN                          # the run's directory on both boards
CONTROLLER_ID=${CONTROLLER_ID:-$(new_controller)}

# the host's link to the bridge: NetworkManager can drop the host's link-local after a bridge boot
if [ -n "${HOST_LL:-}" ] && ! grep -q "$HOST_LL" <<< "$(ip -6 addr show dev "$HOST_IF")"; then
	log_change "host: nmcli device set $HOST_IF managed no + ip -6 addr add $HOST_LL/64 dev $HOST_IF nodad (the bridge's link-local lost after a boot)" || die "change log"
	sudo -n nmcli device set "$HOST_IF" managed no
	sudo -n ip -6 addr add "$HOST_LL/64" dev "$HOST_IF" nodad
fi
B uptime > /dev/null || die "the bridge does not answer"

# ---- 1. found state: both boards, the bridge's inputs; refused unless as expected ----
say "start $LABEL (run $RUN, controller $CONTROLLER_ID): ladder '$LADDER', T-ALT $TALT_N, quiet step '$QUIET', usb0 TCP $NCM_MBPS Mb/s each way + relay UDP $RELAY_MBPS Mb/s"
B state > "$O/found-bridge.txt"
grep -q '^build ' "$O/found-bridge.txt" || die "the bridge's found state not read"
grep -qx 'staged none' "$O/found-bridge.txt" || die "the bridge holds another run's directory ($(grep '^staged' "$O/found-bridge.txt")): restore that run first"
grep -q ': none$' "$O/found-bridge.txt" && die "a media daemon of the bridge is not running: $(grep ': none$' "$O/found-bridge.txt" | tr '\n' ' ')"
grep -qx 'run processes 0' "$O/found-bridge.txt" || die "processes of another run are running on the bridge ($(grep '^run processes' "$O/found-bridge.txt"))"
say "the bridge: $(grep -E '^(build|boot|req_number)' "$O/found-bridge.txt" | tr '\n' ' ') up $(B uptime)"
P state > "$O/found-partner.txt"
grep -qx 'staged none' "$O/found-partner.txt" || die "the partner's found state not read, or it holds another run's directory"
grep -qx 'run processes 0' "$O/found-partner.txt" || die "processes of another run are running on the partner ($(grep '^run processes' "$O/found-partner.txt"))"
PARTNER_ARGS=$(P mediad-args)
case " $PARTNER_ARGS " in *" -i eth0 "*) ;; *) die "the partner's milan-mediad not read ($PARTNER_ARGS)" ;; esac
case " $PARTNER_ARGS " in *" -S "*) die "the partner's milan-mediad already runs -S" ;; esac
for i in 0 1 2 3; do CTL getfmt "$BRIDGE_EID" in $i; done > "$O/found-fmt.jsonl"
[ "$(grep -c "\"st\": 0, \"fmt\": \"$FMT\"" "$O/found-fmt.jsonl")" = 4 ] || die "the bridge's inputs not all at $FMT: $(fields "$O/found-fmt.jsonl")"
for i in 0 1 2 3; do CTL rx "$BRIDGE_EID" $i; done > "$O/found-rx.jsonl"
[ "$(grep -c '"st": 0' "$O/found-rx.jsonl")" = 4 ] || die "the bridge's input bindings not all read: $(fields "$O/found-rx.jsonl")"
grep -q '"tk": "0000000000000000"' <<< "$(sed -n "$((BRIDGE_INPUT + 1))p" "$O/found-rx.jsonl")" || die "the bridge's input $BRIDGE_INPUT already bound"

# host: the bridge's USB device, its usbmon bus, its sound card
dev=
for d in "$SYSFS"/bus/usb/devices/*; do [ "$(cat "$d/serial" 2> /dev/null)" = "$BRIDGE_USB_SERIAL" ] && dev=$d && break; done
[ -n "$dev" ] || die "no USB device with serial $BRIDGE_USB_SERIAL"
BUS=$(cat "$dev/busnum") DEV=$(cat "$dev/devnum") CARD=
for c in "$SYSFS"/class/sound/card*; do case $(readlink -f "$c/device") in "$(readlink -f "$dev")"/*) CARD=$(cat "$c/id") ;; esac; done
[ -n "$CARD" ] && [ -c "$USBMON$BUS" ] || die "the bridge's card '$CARD' or $USBMON$BUS missing"
say "host: the bridge $(basename "$dev") bus $BUS dev $DEV card $CARD"

# lifetimes from the plan: the load and every unit end on their own if nothing else ends them
PLAN=$((20 + 40 + 20 + 40 + TALT_N * 10 + ${QUIET#*:} + 10))
for s in $LADDER; do PLAN=$((PLAN + ${s#*:} + 15)); done
LS=$((PLAN + 300)) SECS=$((PLAN + 600)) UNIT_MAX=$((PLAN + 900))
printf '%s=%s\n' LADDER "$LADDER" TALT_N "$TALT_N" QUIET "$QUIET" NCM_MBPS "$NCM_MBPS" RELAY_MBPS "$RELAY_MBPS" > "$O/plan.env"

# ---- from here on every exit restores: the journal and the recovery note first, then the guard ----
printf '%s=%q\n' RUN "$RUN" PT "$PT" CONTROLLER_ID "$CONTROLLER_ID" PARTNER_ARGS "$PARTNER_ARGS" \
	JOURNAL_BRIDGE_SSH "$BRIDGE_SSH" JOURNAL_PARTNER_SSH "$PARTNER_SSH" JOURNAL_BRIDGE_EID "$BRIDGE_EID" \
	JOURNAL_PARTNER_EID "$PARTNER_EID" JOURNAL_HOST_IF "$HOST_IF" > "$O/journal"
cat > "$O/RECOVERY" << EOF
A usb-audio-ab run changed the boards and has not restored them, or its restore did not match the found state.
The journal (what changed) and the found state are in this directory. To restore both boards:
  BENCH=$BENCH OUT=$OUT $H/usb-audio-ab.sh --restore $LABEL
EOF
on_exit() {
	trap '' INT TERM HUP
	trap - EXIT
	restore
	exit 1
}
trap on_exit EXIT
trap 'say "signal TERM"; exit 1' TERM
trap 'say "signal INT"; exit 1' INT
trap 'say "signal HUP"; exit 1' HUP
change - "host: unit $U-guard-$RUN, which restores both boards from $O/journal if this run ends without restoring"
systemd-run --user -q --collect --unit "$U-guard-$RUN" -p RuntimeMaxSec=$((UNIT_MAX + 3600)) \
	-E BENCH="$BENCH" -E OUT="$OUT" -E SSH="$SSH" -E CHANGE_LOG="${CHANGE_LOG:-}" -E STATUS_FILE="${STATUS_FILE:-}" -E PATH="$PATH" \
	bash -c "while kill -0 $$ 2> /dev/null; do sleep 2; done; [ -e '$O/RECOVERY' ] && [ ! -e '$O/restore.end' ] && exec '$H/usb-audio-ab.sh' --restore '$LABEL'" ||
	stop "the guard unit not started"

# ---- 2. the source: the partner's simulated USB host ramp into the bridge's input 1 ----
change STAGED "the bridge: stage $PT (avb.env with AVB_SRP_DOMAIN=none, board.sh, fifo-burst)"
[ "$(B stage "$PT")" = 1 ] || stop "$PT not staged"
put "$H/board.sh" "$PT/board.sh" || stop "board.sh not staged"
put "$H/build/fifo-burst-arm64" "$PT/fifo-burst" || stop "fifo-burst not staged"
change BRIDGE "the bridge: AVB_ENV=$PT/avb.env /etc/init.d/S95avb restart (direct-link mode, runtime only: eth0 re-admitted, gPTP and the bridge restarted, the loops as found; the USB gadget untouched)"
B_LONG stack "$PT/avb.env" > "$O/bridge.txt"
sleep 15
# the loops run when the new milan-mediad logs its 10 s listener-loop line (both images do; 4.0.4 has no media-mode line)
B media > "$O/mediad-run.txt"
say "the bridge's stack restarted: $(tr '\n' ' ' < "$O/mediad-run.txt" | cut -c1-400)"
if grep -q -- ' -Z ' "$O/found-bridge.txt"; then
	grep -q -- ' -Z ' "$O/mediad-run.txt" && ! grep -q loops-refused "$O/mediad-run.txt" && grep -q -E 'mode=loops|listener loop:' "$O/mediad-run.txt" ||
		stop "the bridge's loops did not start after the stack restart: $(tr '\n' ' ' < "$O/mediad-run.txt" | cut -c1-300)"
fi
n=0
until grep -q -E '^(locked=1|port_state=MASTER)' <<< "$(B gptp)"; do
	n=$((n + 1))
	[ $n -lt 30 ] || stop "the bridge's gPTP neither locked nor master after 60 s: $(B gptp | tr '\n' ' ')"
	sleep 2
done
say "the bridge's gPTP: $(B gptp | tr '\n' ' ') after $((2 * n)) s"
change PARTNER_SIM "the partner: milan-mediad stopped (TERM, as milan-bridge.sh halt) and started by start-stop-daemon with the found arguments plus -S 0 (simulated USB host ramp locked to gPTP)"
P mediad-halt > "$O/partner-halt.txt"
[ "$(tail -1 "$O/partner-halt.txt")" = stopped ] || stop "the partner's milan-mediad did not stop: $(cat "$O/partner-halt.txt")"
# shellcheck disable=SC2086 # the found arguments, split as milan-bridge.sh passes them
P mediad-start $PARTNER_ARGS -S 0 > "$O/partner-sim.txt"
grep -q -- ' -S 0' "$O/partner-sim.txt" || stop "the partner's milan-mediad -S 0 not running ($(cat "$O/partner-sim.txt"))"
sleep 5
# each bind follows a format set and read back; a format the input refuses or reads back otherwise stops the run
bound=0
for try in 1 2 3; do
	change - "the bridge: input $BRIDGE_INPUT SET_STREAM_FORMAT $FMT + read back (try $try)"
	CTL setfmt "$BRIDGE_EID" in $BRIDGE_INPUT "$FMT" > "$O/fmt-set-$try.json"
	grep -q '"ok": true' "$O/fmt-set-$try.json" ||
		stop "the bridge's input $BRIDGE_INPUT did not take the stream format $FMT and read it back: no bind ($(fields "$O/fmt-set-$try.json") $(grep -o '"readback": [^,]*' "$O/fmt-set-$try.json"))"
	change BOUND "the bridge: input $BRIDGE_INPUT ACMP BIND_RX to the partner ($PARTNER_EID) output 0 (try $try)"
	CTL bind "$PARTNER_EID" 0 "$BRIDGE_EID" $BRIDGE_INPUT > "$O/bind-$try.json"
	sleep 5
	CTL rx "$BRIDGE_EID" $BRIDGE_INPUT > "$O/rx-$try.json"
	B listener $BRIDGE_INPUT | tr '\n' ' ' > "$O/listen-$try.txt"
	if grep -q '"st": 0' "$O/bind-$try.json" && grep -q "\"st\": 0, .*\"tk\": \"$PARTNER_EID\", \"tu\": 0," "$O/rx-$try.json" &&
		grep -q "listener${BRIDGE_INPUT}_locked=1" "$O/listen-$try.txt"; then
		bound=1
		break
	fi
	say "input $BRIDGE_INPUT not bound to the partner's output 0 and locked after bind $try: $(fields "$O/bind-$try.json" "$O/rx-$try.json") $(cat "$O/listen-$try.txt")"
done
[ $bound = 1 ] || stop "the bridge's input $BRIDGE_INPUT not bound and locked to the partner after 3 binds (the bench setup, not a verdict on the image)"
say "the bridge's input $BRIDGE_INPUT bound to the partner's output 0 and locked: $(cat "$O/listen-$try.txt")"

# ---- 3. the capture: usbiso-ramp on the bridge's IN endpoint, the host holding capture and playback open ----
{ echo "start $(date +%s.%N) $(date -Is)"; echo "device $(basename "$dev") bus $BUS dev $DEV serial $BRIDGE_USB_SERIAL product $(cat "$dev/product")"
  echo "usbiso-ramp sha256 $(sha256sum "$H/build/usbiso-ramp" | cut -c1-64) ramp-bits 3 (milan-mediad -S, 8 channels) on IN channels 8-15"; } > "$O/usbcap.txt"
APLAY="sudo -n chrt -f 60 taskset -c $CPUS_AUDIO aplay -q -D hw:CARD=$CARD,DEV=0 -t raw -c 32 -f S32_LE -r 48000 --buffer-time=200000"
change - "host: usbiso-ramp (usbmon $BUS, read only), arecord and aplay holding the bridge's card open, a stall check, for <= $SECS s"
unit cap "$CPU_CAP" sudo -n chrt -f 50 taskset -c "$CPU_CAP" "$H/build/usbiso-ramp" --live "$BUS" --dev "$DEV" --ep 0x82 --ramp-bits 3 \
	--seconds $SECS --out "$O/usb" --ring-mb 128 --evidence-mb 256
unit jit "$CPU_JIT" python3 -I "$H/hostjitter.py" "$O/hostjitter.jsonl" $SECS
unit arecord "$CPUS_AUDIO" sudo -n chrt -f 60 taskset -c "$CPUS_AUDIO" arecord -q -D "hw:CARD=$CARD,DEV=0" -t raw -c 32 -f S32_LE -r 48000 --buffer-time=200000 /dev/null
# shellcheck disable=SC2086 # APLAY is a command line
unit aplay "$CPUS_AUDIO" $APLAY /dev/zero
PLAYING=1
say "clock anchor: host $(date +%s.%N) bridge uptime $(B uptime)"
# the bridge's counters once a second over one long login (also the load profile's long session)
unit diag "$CPUS_GEN" bash -c "exec timeout $SECS $SSH -T $BRIDGE_SSH sh -s -- diag < $H/board.sh > $O/diag-1hz.txt 2> $O/diag-1hz.err"
sleep 25
grep -q '"ev":"ramp_start"' "$O/usb/events.jsonl" 2> /dev/null || stop "no ramp on IN channels 8-15 after 25 s ($(tail -c 300 "$O/usb/events.jsonl" 2> /dev/null | tr '\n' ' '))"
LOADED=0 NCM_ON=0

# the stop rules: the capture, the playback while it is held open, the counters' login, the wire since the
# control window began (one baseline for the whole run), the load
alive() {
	local l w
	active cap || stop "usbiso-ramp ended ($(tail -1 "$O/usb/events.jsonl"))"
	active arecord || stop "host arecord ended"
	[ $PLAYING = 0 ] || active aplay || stop "host aplay ended while the playback is to be held open"
	active diag || stop "the bridge's counter login ended (the bridge not answering?): $(tail -1 "$O/diag-1hz.err")"
	w=$(python3 -I "$H/grade.py" wire "$O" "$BASE" "$(date +%s.%N)")
	case $? in
	0) ;;
	1) stop "the bridge's input $BRIDGE_INPUT since the control window: $w" ;;
	*) stop "the wire since the control window not known: $w" ;;
	esac
	[ $LOADED = 1 ] || return 0
	l=$(B load-check "$PT")
	case "$l" in "load 7/7 iperf3 $NCM_ON/1") ;; *) stop "the bridge's load lost: ${l:-no answer}" ;; esac
	[ $NCM_ON = 1 ] || return 0
	active iperf-ncm && active iperf-relay || stop "a host iperf3 client ended"
	python3 -I "$H/grade.py" load "$O" > "$O/load-check.txt" || stop "the load's traffic lost: $(cat "$O/load-check.txt")"
	l=$(P iperf3-rate "$PT")
	awk '{ m = $2 * ($3 ~ /^G/ ? 1000 : $3 ~ /^M/ ? 1 : $3 ~ /^K/ ? 0.001 : 1e-6) } END { exit !(NR && $1 < 25 && m >= 1) }' <<< "$l" ||
		stop "the relay's traffic not reaching the partner (its iperf3 -s: last interval, rate: ${l:-no answer})"
}
# hold SECONDS: wait, the stop rules every 10 s
hold() {
	local left=$1
	while [ "$left" -gt 0 ]; do
		sleep $((left < 10 ? left : 10))
		left=$((left - 10))
		alive
	done
}
# grade WHAT ARGS...: grade.py's verdict line(s); a failure to grade stops the run
grade() {
	local what=$1 r
	shift
	r=$(python3 -I "$H/grade.py" "$@" 2> "$O/grade.err") || stop "grade.py failed on $what: $(tail -1 "$O/grade.err")"
	echo "$r"
}

mark control play
BASE=$(date +%s.%N)
a=$BASE
hold 20
e=$(date +%s.%N)
mark load-start play
hold 5
grade control step "$O" "$a" "$e" play > "$O/control.txt" || exit 1
say "control (20 s, no load): $(cat "$O/control.txt")"
grep -q '^CLEAN' "$O/control.txt" || stop "the 20 s control window is not clean: $(cut -c1-300 "$O/control.txt")"

# ---- 4. the load (README: what each item is) ----
change - "the bridge: load for <= $LS s in the bulk cgroup: four SCHED_OTHER spinners (not pinned), stress-ng --cpu 1 on CPU 0, logger 10/s, fsync'd writes to /data/$(basename "$PT").load; iperf3 -s"
B start-load "$PT" $LS
grep -q running <<< "$(B iperf3-server "$PT" -1)" || stop "the bridge's iperf3 -s not started"
change PARTNER_STAGED "the partner: $PT with a transient iperf3 -s (the relay's peer), stopped at the end"
P stage "$PT" > /dev/null && grep -q running <<< "$(P iperf3-server "$PT")" || stop "the partner's iperf3 -s not started"
change - "host: iperf3 $NCM_MBPS Mb/s TCP each way to the bridge over usb0, $RELAY_MBPS Mb/s UDP to the partner through the bridge's relay, ssh every 10 s, AECP reads every 2 s, for <= $LS s"
IPERF="${IPERF3:-iperf3} -t $LS -i 10 --timestamps=%s --forceflush"
# shellcheck disable=SC2086 # IPERF is a command line
unit iperf-ncm "$CPUS_GEN" $IPERF -c "$BRIDGE_LL%$HOST_IF" --bidir -b "${NCM_MBPS}M" --logfile "$O/iperf-ncm.txt"
# shellcheck disable=SC2086
unit iperf-relay "$CPUS_GEN" $IPERF -c "$PARTNER_LL%$HOST_IF" -u -b "${RELAY_MBPS}M" -l 1200 --logfile "$O/iperf-relay.txt"
unit sshcycle "$CPUS_GEN" bash -c "while :; do timeout 30 $SSH -n -T $BRIDGE_SSH 'cat /proc/loadavg' >> $O/sshcycle.txt 2>&1 || echo \"\$(date +%s) ssh rc=\$?\" >> $O/sshcycle.txt; sleep 10; done"
AECP="sudo -n timeout 10 python3 -I $H/aecp-ctl.py --controller $CONTROLLER_ID $HOST_IF $O/aecp-poll"
unit aecp "$CPUS_GEN" bash -c "while :; do $AECP getfmt $BRIDGE_EID in $BRIDGE_INPUT > /dev/null 2>&1; $AECP cnt $BRIDGE_EID in $BRIDGE_INPUT > /dev/null 2>&1; sleep 2; done"
hold 30
LOADED=1 NCM_ON=1
say "load running: the bridge $(B load-check "$PT"), $(python3 -I "$H/grade.py" load "$O"), the partner's iperf3 -s $(P iperf3-rate "$PT")"
alive

# a step: B ms bursts on the bridge's CPU 1 at SCHED_FIFO 65 once a second for D s, graded as the phase NAME
step() { # NAME B:D
	local name=$1 b=${2%%:*} d=${2#*:} a e r t0 got
	mark "$name" play
	a=$(date +%s.%N)
	if [ "$b" != 0 ]; then
		change - "the bridge: $PT/fifo-burst $b $d 1 65 (CPU 1 SCHED_FIFO 65, $b ms once a second for $d s; phase $name)"
		B burst "$PT" "$name" "$b" "$d"
	fi
	say "step $name B=$b ms ${d} s"
	t0=$(date +%s)
	while [ $(($(date +%s) - t0)) -lt "$d" ]; do sleep 10; alive; done
	hold 3
	e=$(date +%s.%N)
	mark "after-$name" play
	if [ "$b" != 0 ]; then
		got=$(B burst-result "$PT" "$name")
		say "fifo-burst: ${got:-no end line} bursts of $d"
		[ "$got" = "$d" ] || stop "fifo-burst did ${got:-an unknown number of} bursts, not $d (phase $name)"
	fi
	hold 5                                     # the closing evidence: the capture's last second, a counter sample
	r=$(grade "$name" step "$O" "$a" "$e" play) || exit 1
	printf '%s\t%s\t%s\t%s\n' "$name" "$a" "$e" "$r" >> "$O/steps.tsv"
	say "step $name B=$b: $r"
	post "AB $LABEL $name B=$b ms ${d} s: ${r:0:300}"
}

# ---- 5. the ladder under the load ----
for s in $LADDER; do step "B${s%%:*}" "$s"; done

# ---- 6. T-ALT: playback opened and closed under the load, capture continuous ----
mark playback-stop none
change - "host: aplay closed, then opened for 5 s and closed $TALT_N times, one every 10 s"
PLAYING=0
unit_stop aplay
hold 20
mark capture-only none
hold 20
: > "$O/toggles.tsv"
mark talt toggles
for i in $(seq 1 "$TALT_N"); do
	c0=$(date +%s) o=$(date +%s.%N)
	# shellcheck disable=SC2086 # APLAY is a command line
	$APLAY -d 5 /dev/zero > "$O/talt-aplay.err" 2>&1
	rc=$?
	printf '%s\t%s\t%s\t%s\n' "$o" "$(date +%s.%N)" "$rc" 5 >> "$O/toggles.tsv"
	[ $rc = 0 ] || say "T-ALT aplay $i rc=$rc: $(tail -1 "$O/talt-aplay.err")"
	alive
	sleep $((c0 + 10 - $(date +%s) > 0 ? c0 + 10 - $(date +%s) : 0))
done
mark quiet-change none
hold 5
grade T-ALT talt "$O" "$O/toggles.tsv" "$TALT_N" > "$O/talt.txt" || exit 1
say "T-ALT: $(head -1 "$O/talt.txt")"
post "AB $LABEL T-ALT: $(head -1 "$O/talt.txt" | cut -c1-300)"

# ---- 7. the quiet step: the same burst and load without usb0's traffic (attribution) ----
change - "host: aplay holding the bridge's card open again; the host's iperf3 clients stopped"
# shellcheck disable=SC2086 # APLAY is a command line
unit aplay "$CPUS_AUDIO" $APLAY /dev/zero
PLAYING=1
unit_stop iperf-ncm iperf-relay
NCM_ON=0
hold 10
step "quiet-B${QUIET%%:*}" "$QUIET"

# ---- 8. end: the run graded phase by phase, load and capture stopped, both boards restored and checked ----
mark end none
hold 5
grade run run "$O" > "$O/run-grade.txt" || exit 1
verdict=$(tail -1 "$O/run-grade.txt" | sed -n 's/^RUN \([A-Z]*\):.*/\1/p')
say "$(tail -1 "$O/run-grade.txt")"
post "AB $LABEL $(tail -1 "$O/run-grade.txt" | cut -c1-400)"
grep -E 'sender|receiver' "$O/iperf-ncm.txt" "$O/iperf-relay.txt" > "$O/iperf-summary.txt" 2> /dev/null
say "iperf3 totals: $(tr -s ' ' < "$O/iperf-summary.txt" | cut -c1-400 | tr '\n' ';')"
trap '' INT TERM HUP
trap - EXIT
restore || exit 1
touch "$O/done"
say "end: RUN ${verdict:-INCOMPLETE}"
case $verdict in CLEAN) exit 0 ;; DEFECT) exit 4 ;; *) exit 5 ;; esac
