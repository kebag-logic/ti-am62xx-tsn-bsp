#!/bin/bash
# SPDX-License-Identifier: MIT
# usb-audio-ab.sh against fake boards (test/fake-bench.sh), no board, usbmon or sudo needed: each case
# interrupts a run, fails a part of it, or runs it to its end, and checks what the boards and the run
# directory are left with. The fake boards answer as board.sh and aecp-ctl.py do; the fake sleep runs 20
# times faster (2 in a run that passes its control window, so that each phase holds whole seconds). The
# cases run at once, each on its own fake bench.
# usage: test/restore.sh [NEW_WORK_DIRECTORY]      exit 0: every case as expected
set -uo pipefail
H=$(cd "$(dirname "$0")/.." && pwd)
W=${1:-$(mktemp -d)}
mkdir -p "$W"
REAL_SLEEP=$(command -v sleep)
FULL=(FAKE_SPEED=2 "LADDER=0:3 0.3:3" TALT_N=1 QUIET=1.0:3)   # a short plan, run to its end

# setup CASE: a fresh fake bench in W/CASE, its boards' state as found in W/CASE/before.txt
setup() {
	HARNESS=$H bash "$H/test/fake-bench.sh" setup "$W/$1" > /dev/null || { echo "FAIL $1: fake bench"; return 1; }
	snapshot "$1" > "$W/$1/before.txt"
}
# snapshot CASE: both fake boards and the bridge's four inputs, as the run's found state sees them
snapshot() {
	local d=$W/$1 i
	for h in bridge partner; do python3 -I "$d/fake-board.py" board $h state; done
	for i in 0 1 2 3; do
		python3 -I "$d/h/aecp-ctl.py" fake0 "$d/aecp" getfmt 020000fffe000002 in $i
		python3 -I "$d/h/aecp-ctl.py" fake0 "$d/aecp" rx 020000fffe000002 $i
	done
}
# start CASE [NAME=VALUE ...]: the run t1 in the background with these settings, its PID in W/CASE/runner.pid
start() {
	local d=$W/$1
	shift
	(cd "$d" && exec env PATH="$d/bin:$PATH" BENCH="$d/bench.env" OUT="$d/out" "$@" bash "$d/h/usb-audio-ab.sh" t1 > "$d/runner.out" 2>&1) &
	echo $! > "$d/runner.pid"
}
# restore_by_hand CASE: usb-audio-ab.sh --restore t1, its exit status in W/CASE/restore-rc
restore_by_hand() {
	(cd "$W/$1" && PATH=$W/$1/bin:$PATH BENCH=$W/$1/bench.env OUT=$W/$1/out bash "$W/$1/h/usb-audio-ab.sh" --restore t1 > "$W/$1/restore.out" 2>&1)
	echo $? > "$W/$1/restore-rc"
}
# wait_for FILE PATTERN SECONDS: until FILE holds PATTERN (an extended regex)
wait_for() {
	local i=0
	until grep -qE -- "$2" "$1" 2> /dev/null; do
		i=$((i + 1))
		[ $i -le $(($3 * 10)) ] || return 1
		"$REAL_SLEEP" 0.1
	done
}
# kill_all CASE: the runner and its guard KILLed, as a host crash leaves them
kill_all() {
	local f
	for f in "$W/$1"/units/usb-audio-ab-guard-*.pid; do kill -KILL -- "-$(cat "$f")" 2> /dev/null; done
	kill -KILL "$(cat "$W/$1/runner.pid")"
}
# expect CASE WHAT COMMAND...: one check of a case
expect() {
	if "${@:3}"; then echo "ok   $1: $2"; else echo "FAIL $1: $2"; fi
}
as_found() { snapshot "$1" | diff "$W/$1/before.txt" - > "$W/$1/after.diff"; }
logged() { grep -qE -- "$2" "$W/$1/out/t1/run.log"; }
absent() { [ ! -e "$W/$1/out/t1/$2" ]; }
no_call() { ! grep -qE -- "$2" "$W/$1/calls.log" 2> /dev/null; }
no_board_change() { ! grep -qvE '^(bridge|partner) init$' "$W/$1/boards/changes.log"; }
ended() { local rc; wait "$(cat "$W/$1/runner.pid")" 2> /dev/null; rc=$?; echo "$rc" > "$W/$1/rc"; }
rc_is() { [ "$(cat "$W/$1/rc")" = "$2" ]; }
rc_not() { [ "$(cat "$W/$1/rc")" != "$2" ]; }
staged() { grep -q "^staged /tmp/usb-audio-ab-" <(python3 -I "$W/$1/fake-board.py" board bridge state); }

# ---- an interrupted run is restored, and checked against what it found ----
case_term_in_bind() {
	local c=term-in-bind
	setup $c || return
	touch "$W/$c/boards/term-in-bind"
	start $c
	ended $c
	expect $c "exits non-zero" rc_not $c 0
	expect $c "the signal is logged" logged $c "signal TERM"
	expect $c "the restore matched the found state" logged $c "restored: both boards"
	expect $c "the input bound during the TERM is unbound again" as_found $c
	expect $c "no recovery note" absent $c RECOVERY
	expect $c "no done marker" absent $c "done"
}

case_term_during_restore() {
	local c=term-during-restore
	setup $c || return
	touch "$W/$c/boards/term-in-bind"
	echo 2 > "$W/$c/boards/stack-sleep"
	start $c
	wait_for "$W/$c/out/t1/run.log" " restore: " 60 && "$REAL_SLEEP" 0.5 && kill -TERM "$(cat "$W/$c/runner.pid")"
	ended $c
	expect $c "the restore ran to its end" logged $c "restored: both boards"
	expect $c "both boards as found" as_found $c
}

case_kill_guard_restores() {
	local c=kill-guard-restores
	setup $c || return
	start $c
	wait_for "$W/$c/calls.log" "mediad-start .* -S 0" 60 && kill -KILL "$(cat "$W/$c/runner.pid")"
	ended $c
	expect $c "a recovery note is left at once" test -e "$W/$c/out/t1/RECOVERY"
	expect $c "the guard restores within 60 s" wait_for "$W/$c/out/t1/run.log" "restored: both boards" 60
	expect $c "it restored from the journal" logged $c "restore requested \(--restore\)"
	expect $c "both boards as found" as_found $c
	expect $c "the recovery note is removed" absent $c RECOVERY
}

case_kill_then_restore_by_hand() {
	local c=kill-then-restore-by-hand
	setup $c || return
	start $c
	wait_for "$W/$c/calls.log" "mediad-start .* -S 0" 60 && kill_all $c
	ended $c
	expect $c "the partner is left on -S 0 until restored" grep -q -- "-S 0" <(python3 -I "$W/$c/fake-board.py" board partner state)
	restore_by_hand $c
	expect $c "--restore exits 0" test "$(cat "$W/$c/restore-rc")" = 0
	expect $c "both boards as found" as_found $c
	expect $c "the recovery note is removed" absent $c RECOVERY
	expect $c "the journal is archived" test -e "$W/$c/out/t1/journal.restored"
}

case_restore_fails() {
	local c=restore-fails
	setup $c || return
	touch "$W/$c/boards/never-lock" "$W/$c/boards/unbind-fails"
	start $c
	ended $c
	expect $c "exits non-zero" rc_not $c 0
	expect $c "NOT RESTORED names the binding" logged $c "NOT RESTORED:.*input bindings"
	expect $c "posted" grep -q "NOT RESTORED" "$W/$c/status.txt"
	expect $c "the recovery note stays" test -e "$W/$c/out/t1/RECOVERY"
	expect $c "the journal stays" test -s "$W/$c/out/t1/journal"
	expect $c "no done marker" absent $c "done"
	"$REAL_SLEEP" 2
	expect $c "the guard does not restore a second time" bash -c "! grep -q 'restore requested' '$W/$c/out/t1/run.log'"
}

# the board's stop fails: the run directory and its PID records stay, and so does the recovery note
case_stop_fails() {
	local c=stop-fails
	setup $c || return
	touch "$W/$c/boards/stop-fails"
	start $c "${FULL[@]}"
	wait_for "$W/$c/out/t1/run.log" "load running" 120 && kill -TERM "$(cat "$W/$c/runner.pid")"
	ended $c
	expect $c "NOT RESTORED names the run's processes" logged $c "NOT RESTORED:.*run processes"
	expect $c "the bridge keeps the run's directory" staged $c
	expect $c "the run directory is kept, logged" logged $c "processes of the run are left"
	expect $c "the recovery note stays" test -e "$W/$c/out/t1/RECOVERY"
	expect $c "the journal stays" test -s "$W/$c/out/t1/journal"
	rm "$W/$c/boards/stop-fails"
	restore_by_hand $c
	expect $c "--restore restores once stop works" test "$(cat "$W/$c/restore-rc")" = 0
	expect $c "both boards as found" as_found $c
}

# ---- nothing changes before the bench check, the run directory and the boards' found state allow it ----
case_change_log_unwritable() {
	local c=change-log-unwritable
	setup $c || return
	sed -i "s|^CHANGE_LOG=.*|CHANGE_LOG=$W/$c|" "$W/$c/bench.env"
	start $c
	ended $c
	expect $c "exits 3 (not started)" rc_is $c 3
	expect $c "no board touched" no_call $c "stage|stack|mediad-halt|mediad-start"
	expect $c "both boards as found" as_found $c
}

case_run_directory_exists() {
	local c=run-directory-exists
	setup $c || return
	mkdir -p "$W/$c/out/t1"
	touch "$W/$c/out/t1/run.log"
	start $c
	ended $c
	expect $c "exits 3 (not started)" rc_is $c 3
	expect $c "no board contacted" no_call $c "."
}

case_other_run_staged() {
	local c=other-run-staged
	setup $c || return
	python3 -I "$W/$c/fake-board.py" board bridge stage /tmp/usb-audio-ab-other > /dev/null
	snapshot $c > "$W/$c/before.txt"
	start $c
	ended $c
	expect $c "exits 3 (not started)" rc_is $c 3
	expect $c "the reason is logged" logged $c "another run's directory"
	expect $c "nothing staged or restarted" no_call $c "stage|stack|mediad-halt"
	expect $c "the other run's directory is left" as_found $c
}

case_bench_not_reserved() {
	local c=bench-not-reserved
	setup $c || return
	touch "$W/$c/boards/unreserved"
	start $c
	ended $c
	expect $c "exits 3 (not started)" rc_is $c 3
	expect $c "the reason is logged" logged $c "LOCK_CHECK failed"
	expect $c "no board contacted" no_call $c "."
	expect $c "nothing changed on a board" no_board_change $c
}

case_bench_check_missing() {
	local c=bench-check-missing
	setup $c || return
	sed -i 's|^LOCK_CHECK=.*|LOCK_CHECK=|' "$W/$c/bench.env"
	start $c
	ended $c
	expect $c "exits 3 (not started)" rc_is $c 3
	expect $c "the reason is logged" logged $c "LOCK_CHECK is empty"
	expect $c "no board contacted" no_call $c "."
	expect $c "nothing changed on a board" no_board_change $c
}

# ---- the stream format, the burst's dose and the load: each refusal or shortfall stops the run ----
case_format_refused() {
	local c=format-refused
	setup $c || return
	touch "$W/$c/boards/setfmt-rejected"
	start $c
	ended $c
	expect $c "exits 1 (stopped)" rc_is $c 1
	expect $c "the refusal stops the run" logged $c "STOP: the bridge's input 1 did not take the stream format"
	expect $c "no bind was sent" bash -c "! grep -q '^bridge bind' '$W/$c/boards/changes.log'"
	expect $c "both boards as found" as_found $c
}

case_burst_short() {
	local c=burst-short
	setup $c || return
	touch "$W/$c/boards/burst-short"
	start $c FAKE_SPEED=2 "LADDER=0.3:3" TALT_N=1 QUIET=1.0:3
	ended $c
	expect $c "exits 1 (stopped)" rc_is $c 1
	expect $c "a burst short of its dose stops the run" logged $c "STOP: fifo-burst did 2 bursts, not 3"
	expect $c "both boards as found" as_found $c
}

case_load_lost() {
	local c=load-lost
	setup $c || return
	touch "$W/$c/boards/load-lost"
	start $c "${FULL[@]}"
	ended $c
	expect $c "exits 1 (stopped)" rc_is $c 1
	expect $c "the lost worker stops the run" logged $c "STOP: the bridge's load lost: load 6/7"
	expect $c "both boards as found" as_found $c
}

case_relay_low() {
	local c=relay-low
	setup $c || return
	touch "$W/$c/boards/iperf-low"
	start $c "${FULL[@]}"
	ended $c
	expect $c "exits 1 (stopped)" rc_is $c 1
	expect $c "the relay under 1 Mbit/s stops the run" logged $c "STOP: the relay's traffic not reaching the partner"
	expect $c "both boards as found" as_found $c
}

# ---- the wire and the playback: watched from the control window on ----
case_wire_gap_at_load_start() {
	local c=wire-gap-at-load-start
	setup $c || return
	start $c "${FULL[@]}"
	wait_for "$W/$c/out/t1/phases.tsv" "^load-start" 120 && touch "$W/$c/boards/wire-gap"
	ended $c
	expect $c "exits 1 (stopped)" rc_is $c 1
	expect $c "the gap stops the run" logged $c "STOP: the bridge's input 1 since the control window: wire seq/interrupted/unlocked \+1"
	expect $c "both boards as found" as_found $c
}

case_playback_ends() {
	local c=playback-ends
	setup $c || return
	start $c "${FULL[@]}"
	if wait_for "$W/$c/out/t1/run.log" "load running" 120; then
		for f in "$W/$c"/units/usb-audio-ab-*-aplay.pid; do kill -- "-$(cat "$f")"; done
	fi
	ended $c
	expect $c "exits 1 (stopped)" rc_is $c 1
	expect $c "the playback's end stops the run" logged $c "STOP: host aplay ended while the playback is to be held open"
	expect $c "both boards as found" as_found $c
}

# ---- a run to its end: CLEAN only on complete evidence; once restored, its journal is not replayed ----
case_full_run() {
	local c=full-run n
	setup $c || return
	start $c "${FULL[@]}"
	ended $c
	expect $c "exits 0 (CLEAN)" rc_is $c 0
	expect $c "RUN CLEAN" logged $c "end: RUN CLEAN"
	expect $c "the done marker" test -e "$W/$c/out/t1/done"
	expect $c "both boards as found" as_found $c
	n=$(wc -l < "$W/$c/calls.log")
	restore_by_hand $c
	expect $c "a second --restore exits 0" test "$(cat "$W/$c/restore-rc")" = 0
	expect $c "it says nothing is left to restore" grep -q "nothing to restore" "$W/$c/restore.out"
	expect $c "and contacts no board" test "$(wc -l < "$W/$c/calls.log")" = "$n"
	expect $c "both boards still as found" as_found $c
}

case_talt_opens_fail() {
	local c=talt-opens-fail
	setup $c || return
	touch "$W/$c/boards/aplay-fails"
	start $c "${FULL[@]}"
	ended $c
	expect $c "exits 5 (INCOMPLETE)" rc_is $c 5
	expect $c "the run is INCOMPLETE in talt" logged $c "RUN INCOMPLETE: .*INCOMPLETE in talt"
	expect $c "the done marker" test -e "$W/$c/out/t1/done"
	expect $c "both boards as found" as_found $c
}

# ---- --restore replays a journal only on its bench and boards, with the bench check ----
case_restore_checks() {
	local c=restore-checks
	setup $c || return
	start $c
	wait_for "$W/$c/calls.log" "mediad-start .* -S 0" 60 && kill_all $c
	ended $c
	touch "$W/$c/boards/unreserved"
	restore_by_hand $c
	expect $c "an unreserved bench: --restore exits 2" test "$(cat "$W/$c/restore-rc")" = 2
	expect $c "the recovery note stays" test -e "$W/$c/out/t1/RECOVERY"
	rm "$W/$c/boards/unreserved"
	sed -i 's|^BRIDGE_EID=.*|BRIDGE_EID=020000fffe000009|' "$W/$c/bench.env"
	restore_by_hand $c
	expect $c "another bench file: --restore exits 2" test "$(cat "$W/$c/restore-rc")" = 2
	expect $c "the bench's difference is named" logged $c "restore refused: the bench's BRIDGE_EID"
	sed -i 's|^BRIDGE_EID=.*|BRIDGE_EID=020000fffe000002|' "$W/$c/bench.env"
	touch "$W/$c/boards/rebooted-bridge"
	restore_by_hand $c
	expect $c "a rebooted bridge: --restore exits 0" test "$(cat "$W/$c/restore-rc")" = 0
	expect $c "the reboot is reported" logged $c "the bridge rebooted since the run began"
	expect $c "the recovery note is removed" absent $c RECOVERY
}

cases=(term_in_bind term_during_restore kill_guard_restores kill_then_restore_by_hand restore_fails stop_fails
	change_log_unwritable run_directory_exists other_run_staged bench_not_reserved bench_check_missing
	format_refused burst_short load_lost relay_low wire_gap_at_load_start playback_ends full_run talt_opens_fail
	restore_checks)
for c in "${cases[@]}"; do "case_$c" > "$W/$c.result" 2>&1 & done
wait
fail=0
for c in "${cases[@]}"; do
	cat "$W/$c.result"
	grep -q '^FAIL' "$W/$c.result" && fail=1
done
[ $fail = 0 ] && echo "restore: all as expected ($W)" || echo "restore: FAILED ($W)"
exit $fail
