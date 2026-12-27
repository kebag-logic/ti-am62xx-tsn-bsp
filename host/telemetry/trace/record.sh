#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Fetch what a board's media threads recorded and make a trace file of it (README.md). It changes nothing on the board.
#
# usage: record.sh BOARD OUT.json [COPIES, 1 to 9]   2 copies, as without it, make 13 s: they are 5 s apart
#
# BOARD is as ssh knows it. The rings hold the last 8 s, and the network takes longer than that for one: so the board copies
# both at one moment into its RAM first, at its lowest priority, 10 MB for each copy, and they go when they are fetched.

set -eu
HERE=$(cd "$(dirname "$0")" && pwd)

usage() {
	echo "usage: record.sh BOARD OUT.json [COPIES]" >&2
	exit 2
}

on_board() { ssh "$BOARD" "$@"; }

COPY='set -eu
d=$(mktemp -d /run/media-trace.XXXXXX)
trap "rm -r $d" EXIT
n=1
while [ "$n" -le "$COPIES" ]; do
	[ "$n" = 1 ] || sleep 5
	for t in talker listener; do nice -n 19 cp "/dev/shm/milan-media-tm-$t" "$d/$t.$n"; done
	n=$((n + 1))
done
cp /dev/shm/milan-media-tm "$d/block"
trap - EXIT
echo "$d"'

now() {
	on_board '[ -e /dev/shm/milan-media-tm ]' ||
		{ echo "record.sh: no recording on this board: is AVB_MEDIA_TELEMETRY=1 and the diagnostics off?" >&2; exit 1; }
	mine=$(mktemp -d)
	there=
	trap 'rm -rf "$mine"; [ -z "$there" ] || on_board "rm -r $there"' EXIT
	there=$(on_board "COPIES=$COPIES; $COPY")
	case $there in */media-trace.??????) ;; *) there=; echo "record.sh: the board made no copy" >&2; exit 1 ;; esac
	on_board "nice -n 19 tar -C $there -cf - ." | tar -C "$mine" -xf -
	python3 -I "$HERE/media-trace.py" "$OUT" "$mine/block" "$mine"/talker.* "$mine"/listener.*
}

[ $# = 2 ] || [ $# = 3 ] || usage
BOARD=$1 OUT=$2 COPIES=${3:-2}
case $COPIES in [1-9]) ;; *) usage ;; esac       # each takes 10 MB of the board's RAM
now
