#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Fetch what a board's media threads recorded and make trace files of it (README.md).
#
# usage: record.sh BOARD OUT.json          what they did in the last 8 s. Nothing of it stays on the board
#        record.sh --faults BOARD FOLDER   what the board saved at its faults: each file not in FOLDER yet, and its trace
#
# BOARD is as ssh knows it.

set -eu
HERE=$(cd "$(dirname "$0")" && pwd)

usage() {
	echo "usage: record.sh BOARD OUT.json    or    record.sh --faults BOARD FOLDER" >&2
	exit 2
}

on_board() { ssh "$BOARD" "$@"; }

convert() { python3 -I "$HERE/media-trace.py" --now "$BOOT" "$UPTIME" "$HERE_NOW" "$@"; }

# The board's, and this computer's at the same moment, for the date of every recording
clock() {
	BOOT=$(on_board 'cat /proc/sys/kernel/random/boot_id')
	UPTIME=$(on_board 'cut -d" " -f1 /proc/uptime')
	HERE_NOW=$(date +%s)
}

now() {
	mine=$(mktemp)
	trap 'rm "$mine"' EXIT
	on_board 'avb-tm-save -1' > "$mine"
	convert "$mine" "$OUT"
}

# A file that is not whole stays a .part, and is fetched again the next time
fetch() { # <file on the board>
	name=${1##*/}
	case $name in *[!a-z0-9.-]*) return 0 ;; esac
	[ ! -e "$OUT/$name" ] || return 0
	if on_board "nice -n 19 cat $1" < /dev/null > "$OUT/$name.part" && convert "$OUT/$name.part" "$OUT/${name%.mtf}.json"; then
		mv "$OUT/$name.part" "$OUT/$name"
	else
		echo "record.sh: $name: not fetched" >&2
		return 1
	fi
}

faults() {
	mkdir -p "$OUT"
	on_board '/etc/init.d/S98telemetry status' | grep -qx 'telemetry: avb-tm-save running' ||
		echo "record.sh: avb-tm-save does not run on this board: its next fault leaves no file" >&2
	files=$(on_board 'ls /data/log/avb-traces/fault-*.mtf /run/avb-traces/fault-*.mtf 2> /dev/null || :')
	rc=0
	for file in $files; do
		fetch "$file" || rc=1
	done
	return "$rc"
}

[ $# -gt 0 ] || usage
WHAT=now
[ "$1" != --faults ] || { WHAT=faults; shift; }
[ $# = 2 ] || usage
BOARD=$1 OUT=$2
clock
"$WHAT"
