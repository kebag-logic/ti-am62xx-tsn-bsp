#!/bin/bash
# SPDX-License-Identifier: MIT
# The USB audio A/B desk tests, no board, usbmon or sudo needed
# (README.md#desk-tests): the reader on synthetic defects, the grader's
# mutation closure, the reader's closure on damaged captures, the slip
# attribution table, the earlier graders' counterexamples, the live stop rule,
# board.sh's process probes and aecp-ctl.py's resends, and the runner's fault
# matrix on a fake bench, with the runner's mutants.
# The mutation closure runs on the fixture's run and on a run with no playback.
# usage: test/run.sh NEW_WORK_DIRECTORY      exit 0: all as expected
set -uo pipefail
H=$(cd "$(dirname "$0")/.." && pwd)
W=${1:?usage: test/run.sh NEW_WORK_DIRECTORY}
mkdir -p "$W"
cc -O2 -Wall -Wextra -DREADER_SRC="\"$(sha256sum "$H/usbiso-ramp.c" | cut -c1-16)\"" -o "$W/usbiso-ramp" \
	"$H/usbiso-ramp.c" || exit 2
export USBISO_RAMP=$W/usbiso-ramp
export TMPDIR=$W/tmp                    # the grader's replays of the capture
mkdir -p "$TMPDIR"
fail=()
bash "$H/test/ramp-bits.sh" "$W/ramp-bits" | tail -1 || fail+=(ramp-bits)
python3 -I "$H/test/attribution.py" | tail -1 || fail+=(attribution)
python3 -I "$H/test/regress.py" "$W/regress" | grep -v '^ok' || fail+=(regress)
python3 -I "$H/test/reader-closure.py" "$W/reader-closure" || fail+=(reader-closure)
python3 -I "$H/test/live.py" "$W/live" | tail -1 || fail+=(live)
{ python3 -I "$H/test/fixture.py" "$W/fixture" && python3 -I "$H/test/mutate.py" "$W/fixture" "$W/mutate"; } || fail+=(mutate)
echo '[{"name": "none", "secs": 2, "play": "none", "load": "full", "bursts": 0, "dose_us": 0, "toggles": 0}]' \
	> "$W/none.json"
{ python3 -I "$H/test/fixture.py" "$W/none" "$W/none.json" &&
	python3 -I "$H/test/mutate.py" "$W/none" "$W/mutate-none" --pairs 0 | tail -4; } || fail+=(mutate-none)
sh "$H/test/board-test.sh" "$W/board-test" | tail -1 || fail+=(board-test)
python3 -I "$H/test/aecp-ctl-test.py" | tail -1 || fail+=(aecp-ctl-test)
python3 -I "$H/test/faults.py" "$W/faults" | grep -v '^ok' || fail+=(faults)
python3 -I "$H/test/runner-mutants.py" "$W/runner-mutants" | grep -v '^ok' || fail+=(runner-mutants)
if [ ${#fail[@]} = 0 ]; then echo "usb-audio-ab desk tests: all as expected ($W)"
else echo "usb-audio-ab desk tests: FAILED: ${fail[*]} ($W)"; exit 1; fi
