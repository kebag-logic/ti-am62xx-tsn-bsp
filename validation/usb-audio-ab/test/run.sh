#!/bin/bash
# SPDX-License-Identifier: MIT
# The desk tests of the USB audio A/B's reader, grader and runner, no board, usbmon or sudo
# needed (README.md#desk-tests). The parts do not depend on each other and run
# at the same time, each with its log in the work directory; the logs of those
# that failed are printed.
# usage: test/run.sh NEW_WORK_DIRECTORY      exit 0: all as expected
set -uo pipefail
H=$(cd "$(dirname "$0")/.." && pwd)
W=${1:?usage: test/run.sh NEW_WORK_DIRECTORY}
mkdir -p "$W"
W=$(cd "$W" && pwd)
cc -O2 -Wall -Wextra -DREADER_SRC="\"$(sha256sum "$H/usbiso-ramp.c" | cut -c1-16)\"" -o "$W/usbiso-ramp" \
	"$H/usbiso-ramp.c" || exit 2
export USBISO_RAMP=$W/usbiso-ramp
export TMPDIR=$W/tmp                    # the grader's replays of the capture
mkdir -p "$TMPDIR"

mutate() {                              # the closure of fixture.py's run $1
	python3 -I "$H/test/fixture.py" "$W/$1" "$1" && python3 -I "$H/test/mutate.py" "$W/$1" "$W/mutate-$1"
}

parts=()
part() {                                # part NAME COMMAND...: run beside the others; one that passes keeps no capture
	parts+=("$1:")
	{ "${@:2}" && { find "$W/$1" "$W/${1#mutate-}" -name '*.pcap' -delete 2> /dev/null || :; }; } >"$W/$1.log" 2>&1 &
	parts[-1]+=$!
}
part ramp-bits bash "$H/test/ramp-bits.sh" "$W/ramp-bits"
part attribution python3 -I "$H/test/attribution.py"
for t in faults regress reader-closure live; do part $t python3 -I "$H/test/$t.py" "$W/$t"; done
part mutate-held mutate held
part mutate-none mutate none
part board-test bash "$H/test/board-test.sh" "$W/board-test"
part aecp-ctl-test python3 -I "$H/test/aecp-ctl-test.py"
part runner-test python3 -I "$H/test/runner-test.py" "$W/runner-test"
part freshness python3 -I "$H/test/freshness.py"
for how in clean dropout unlogged; do part smoke-$how python3 -I "$H/test/smoke.py" "$W/smoke-$how" $how; done

fail=()
for p in "${parts[@]}"; do
	name=${p%%:*}
	if wait "${p#*:}"; then tail -1 "$W/$name.log"
	else fail+=("$name"); echo "== $name FAILED:"; grep -v '^ok' "$W/$name.log" | tail -60; fi
done
if [ ${#fail[@]} = 0 ]; then echo "usb-audio-ab desk tests: all as expected ($W)"
else echo "usb-audio-ab desk tests: FAILED: ${fail[*]} ($W)"; exit 1; fi
