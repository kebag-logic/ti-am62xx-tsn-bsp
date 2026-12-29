# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# The host watched through a netns run (tests/host_ready.py, #150), sourced
# by the scripts that check the host first and by aecp-mrp-storm, with HERE and TMP set:
#   start_watch NAME   the watcher, in the background
#   stop_watch         it stopped and reaped, then forgotten: a PID the system
#                      reuses is never signalled
#   report_watch NAME  after a failed run, what it measured, as context, and
#                      the run's one verdict: NAME: FAIL
start_watch() {
	python3 -I "$HERE/host_ready.py" "$1" --watch "$TMP/host" &
	WATCH=$!
}
stop_watch() {
	[ -n "${WATCH:-}" ] || return 0
	kill "$WATCH" 2>/dev/null || true
	wait "$WATCH" 2>/dev/null || true
	WATCH=
}
report_watch() {
	stop_watch
	python3 -I "$HERE/host_ready.py" "$1" --report "$TMP/host"
	echo "$1: FAIL"
}
