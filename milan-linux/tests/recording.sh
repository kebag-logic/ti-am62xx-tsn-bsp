# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# What the disk did to the simulated USB host's recordings (src/audio_sim.c),
# sourced by the scripts that make one, with TMP set:
#   report_recording        the lines each recording's close left in the logs.
#                           Fails when the disk refused a write: the recording
#                           ends there, whatever the code under test did
#   report_early STATUS     the same in a script's cleanup, its daemons ended and
#                           TMP still there: for a run that failed before it came
#                           to report_recording, as on a full disk
RECORDING_REPORTED=
report_recording() {
	RECORDING_REPORTED=1
	disk=0
	grep -hs '^recording: ' "$TMP"/*.log |
		sed -e '/: the disk refused a write: /{s/^/[FAIL] /;b' -e '}' -e 's/^/[INFO] /'
	! grep -qs '^recording: .*: the disk refused a write: ' "$TMP"/*.log || disk=1
	# a full disk refuses the logs too, and with them the line above
	left=$(df --output=avail -k "$TMP" | tail -n 1 | tr -d ' ')
	if [ "$left" -lt 64 ]; then
		echo "[FAIL] the disk that holds $TMP is full ($left KiB left): recordings, logs and counts are cut short"
		disk=1
	fi
	return "$disk"
}
report_early() {
	[ "$1" = 0 ] || [ -n "$RECORDING_REPORTED" ] || report_recording || true
}
