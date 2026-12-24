#!/bin/bash
# SPDX-License-Identifier: MIT
# usb-audio-ab.sh against fake boards (test/fake-bench.sh), no board, usbmon or sudo needed: each case
# interrupts a run, or fails a part of it, and checks what the boards and the run directory are left with.
# The fake boards answer as board.sh and aecp-ctl.py do; the fake sleep runs 20 times faster.
# usage: test/restore.sh [NEW_WORK_DIRECTORY]      exit 0: every case as expected
set -uo pipefail
H=$(cd "$(dirname "$0")/.." && pwd)
W=${1:-$(mktemp -d)}
mkdir -p "$W"
REAL_SLEEP=$(command -v sleep)
fail=0

# setup CASE: a fresh fake bench in W/CASE, its boards' state as found in W/CASE/before.txt
setup() {
	HARNESS=$H bash "$H/test/fake-bench.sh" setup "$W/$1" > /dev/null || { echo "FAIL $1: fake bench"; fail=1; return 1; }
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
# start CASE: the run t1 in the background, its PID in W/CASE/runner.pid
start() {
	local d=$W/$1
	(cd "$d" && PATH=$d/bin:$PATH BENCH=$d/bench.env OUT=$d/out exec bash "$d/h/usb-audio-ab.sh" t1 > "$d/runner.out" 2>&1) &
	echo $! > "$d/runner.pid"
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
# expect CASE WHAT COMMAND...: one check of a case
expect() {
	if "${@:3}"; then echo "ok   $1: $2"; else echo "FAIL $1: $2"; fail=1; fi
}
as_found() { snapshot "$1" | diff "$W/$1/before.txt" - > "$W/$1/after.diff"; }
logged() { grep -qE -- "$2" "$W/$1/out/t1/run.log"; }
absent() { [ ! -e "$W/$1/out/t1/$2" ]; }
no_call() { ! grep -qE -- "$2" "$W/$1/calls.log" 2> /dev/null; }
ended() { local rc; wait "$(cat "$W/$1/runner.pid")" 2> /dev/null; rc=$?; echo "$rc" > "$W/$1/rc"; }
rc_is() { [ "$(cat "$W/$1/rc")" = "$2" ]; }
rc_not() { [ "$(cat "$W/$1/rc")" != "$2" ]; }

c=term-in-bind
if setup $c; then
	touch "$W/$c/boards/term-in-bind"
	start $c
	ended $c
	expect $c "exits non-zero" rc_not $c 0
	expect $c "the signal is logged" logged $c "signal TERM"
	expect $c "the restore matched the found state" logged $c "restored: both boards"
	expect $c "the input bound during the TERM is unbound again" as_found $c
	expect $c "no recovery note" absent $c RECOVERY
	expect $c "no done marker" absent $c "done"
fi

c=term-during-restore
if setup $c; then
	touch "$W/$c/boards/term-in-bind"
	echo 2 > "$W/$c/boards/stack-sleep"
	start $c
	wait_for "$W/$c/out/t1/run.log" " restore: " 60 && "$REAL_SLEEP" 0.5 && kill -TERM "$(cat "$W/$c/runner.pid")"
	ended $c
	expect $c "the restore ran to its end" logged $c "restored: both boards"
	expect $c "both boards as found" as_found $c
fi

c=kill-guard-restores
if setup $c; then
	start $c
	wait_for "$W/$c/calls.log" "mediad-start .* -S 0" 60 && kill -KILL "$(cat "$W/$c/runner.pid")"
	ended $c
	expect $c "a recovery note is left at once" test -e "$W/$c/out/t1/RECOVERY"
	expect $c "the guard restores within 60 s" wait_for "$W/$c/out/t1/run.log" "restored: both boards" 60
	expect $c "it restored from the journal" logged $c "restore requested \(--restore\)"
	expect $c "both boards as found" as_found $c
	expect $c "the recovery note is removed" absent $c RECOVERY
fi

c=kill-then-restore-by-hand
if setup $c; then
	start $c
	if wait_for "$W/$c/calls.log" "mediad-start .* -S 0" 60; then
		for f in "$W/$c"/units/usb-audio-ab-guard-*.pid; do kill -KILL -- "-$(cat "$f")" 2> /dev/null; done
		kill -KILL "$(cat "$W/$c/runner.pid")"
	fi
	ended $c
	expect $c "the partner is left on -S 0 until restored" grep -q -- "-S 0" <(python3 -I "$W/$c/fake-board.py" board partner state)
	(cd "$W/$c" && PATH=$W/$c/bin:$PATH BENCH=$W/$c/bench.env OUT=$W/$c/out bash "$W/$c/h/usb-audio-ab.sh" --restore t1 > "$W/$c/restore.out" 2>&1)
	expect $c "--restore exits 0" test $? = 0
	expect $c "both boards as found" as_found $c
	expect $c "the recovery note is removed" absent $c RECOVERY
fi

c=restore-fails
if setup $c; then
	touch "$W/$c/boards/never-lock" "$W/$c/boards/unbind-fails"
	start $c
	ended $c
	expect $c "exits non-zero" rc_not $c 0
	expect $c "NOT RESTORED names the binding" logged $c "NOT RESTORED:.*input bindings"
	expect $c "posted" grep -q "NOT RESTORED" "$W/$c/status.txt"
	expect $c "the recovery note stays" test -e "$W/$c/out/t1/RECOVERY"
	expect $c "no done marker" absent $c "done"
	"$REAL_SLEEP" 2
	expect $c "the guard does not restore a second time" bash -c "! grep -q 'restore requested' '$W/$c/out/t1/run.log'"
fi

c=change-log-unwritable
if setup $c; then
	sed -i "s|^CHANGE_LOG=.*|CHANGE_LOG=$W/$c|" "$W/$c/bench.env"
	start $c
	ended $c
	expect $c "exits 3 (not started)" rc_is $c 3
	expect $c "no board touched" no_call $c "stage|stack|mediad-halt|mediad-start"
	expect $c "both boards as found" as_found $c
fi

c=run-directory-exists
if setup $c; then
	mkdir -p "$W/$c/out/t1"
	touch "$W/$c/out/t1/run.log"
	start $c
	ended $c
	expect $c "exits 3 (not started)" rc_is $c 3
	expect $c "no board contacted" no_call $c "."
fi

c=other-run-staged
if setup $c; then
	python3 -I "$W/$c/fake-board.py" board bridge stage /tmp/usb-audio-ab-other > /dev/null
	snapshot $c > "$W/$c/before.txt"
	start $c
	ended $c
	expect $c "exits 3 (not started)" rc_is $c 3
	expect $c "the reason is logged" logged $c "another run's directory"
	expect $c "nothing staged or restarted" no_call $c "stage|stack|mediad-halt"
	expect $c "the other run's directory is left" as_found $c
fi

[ $fail = 0 ] && echo "restore: all as expected ($W)" || echo "restore: FAILED ($W)"
exit $fail
