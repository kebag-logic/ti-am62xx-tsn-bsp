#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# avb-tracing, the audio tracing's switch (docs/audio-tracing.md), on the host:
# what it writes, what it restarts and in which order, what it refuses, and
# that a failed write leaves the old switch whole. Then avb.env, which hands
# the switch to every program, after the owner's local.env.
# The services, avb-diag, pidof and logger are stand-ins.
#
# usage: test-avb-tracing.sh [SHELL]   (sh; the board's is busybox ash)

HERE=$(cd "$(dirname "$0")" && pwd)
OVERLAY=$HERE/../../br2-external/board/bb-pocketbeagle2/rootfs-overlay
SHELL_UNDER_TEST=${1:-sh}
T=$(mktemp -d) || exit 1
trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/proc/41" "$T/proc/42"
FILE=$T/data/etc/avb/tracing.env

stand_in() { # <path> <body>
	printf '#!/bin/sh\n%s\n' "$2" > "$1"
	chmod 0755 "$1"
}
# each service notes the switch it would read at its start
stand_in "$T/service" "echo \"media \$1 \$(cat '$FILE')\" >> '$T/calls'; [ ! -e '$T/service-fails' ]"
stand_in "$T/exporter" "echo \"exporter \$1 \$(cat '$FILE')\" >> '$T/calls'; [ ! -e '$T/exporter-fails' ]"
stand_in "$T/diag" "[ -e '$T/diag-on' ]"
stand_in "$T/bin/pidof" "[ -e '$T/rauc' ] && cat '$T/rauc'"
stand_in "$T/bin/logger" "echo \"\$*\" >> '$T/syslog'"
printf 'rauc\0status\0' > "$T/proc/41/cmdline"
printf 'rauc\0install\0/data/update/x.raucb\0' > "$T/proc/42/cmdline"

rc=0
# <what is tested> <expected exit> <expected file, or -> <expected calls> <verb...>
check() {
	what=$1 want_rc=$2 want_file=$3 want_calls=$4
	shift 4
	: > "$T/calls"
	: > "$T/syslog"
	PATH="$T/bin:$PATH" AVB_TRACING_FILE=$FILE AVB_DIAG_BIN="$T/diag" AVB_SERVICE="$T/service" \
		AVB_TELEMETRY_SERVICE=${EXPORTER:-$T/exporter} AVB_PROC="$T/proc" \
		"$SHELL_UNDER_TEST" "$OVERLAY/usr/sbin/avb-tracing" "$@" > "$T/out" 2>&1
	got_rc=$?
	got_file=$(cat "$FILE" 2>/dev/null || echo -)
	got_calls=$(cat "$T/calls")
	left=$(ls "${FILE%/*}" 2>/dev/null | grep -v '^tracing.env$')
	# a refusal says why, on the terminal and in the log
	told=yes
	if [ "$want_rc" = 1 ] && [ "${1:-enabled}" != enabled ]; then
		grep -q '^avb-tracing: ' "$T/out" && grep -q -- '-t avb-tracing' "$T/syslog" || told=no
	fi
	if [ "$got_rc" = "$want_rc" ] && [ "$got_file" = "$want_file" ] && [ "$got_calls" = "$want_calls" ] &&
		[ -z "$left" ] && [ "$told" = yes ]; then
		echo "PASS $what"
	else
		echo "FAIL $what: exit $got_rc, file '$got_file', calls '$got_calls', left '$left', told $told"
		sed 's/^/    /' "$T/out"
		rc=1
	fi
}
ON=AVB_MEDIA_TELEMETRY=1
OFF=AVB_MEDIA_TELEMETRY=0
both() { printf 'media restart-media %s\nexporter restart %s' "$1" "$1"; }

check "no file: off" 1 - "" enabled
check "on: written first, then the media service and the exporter restart" 0 $ON "$(both $ON)" on
check "on is read back" 0 $ON "" enabled
check "without a word: enabled" 0 $ON ""
check "on again: nothing restarts" 0 $ON "" on
check "off" 0 $OFF "$(both $OFF)" off
check "off is read back" 1 $OFF "" enabled
check "another word: refused" 2 $OFF "" toggle
grep -q '^usage: ' "$T/out" || { echo "FAIL another word: no usage line"; rc=1; }

touch "$T/diag-on"
check "diagnostics on: refused, nothing changed" 1 $OFF "" on
rm "$T/diag-on"
echo 41 > "$T/rauc"
check "rauc status is no update" 0 $ON "$(both $ON)" on
echo 41 42 > "$T/rauc"
check "an update being installed: refused, nothing changed" 1 $ON "" off
rm "$T/rauc"

touch "$T/service-fails"
check "the media service does not restart: said, the switch stays set" 1 $OFF "media restart-media $OFF" off
rm "$T/service-fails"
touch "$T/exporter-fails"
check "the exporter does not restart: said, the switch stays set" 1 $ON "$(both $ON)" on
rm "$T/exporter-fails"
EXPORTER=$T/none check "an image without the exporter" 0 $OFF "media restart-media $OFF" off

stand_in "$T/bin/dd" "head -c 5 > \"\${1#of=}\"; exit 1"
check "a full card: the old switch stays whole, nothing restarts" 1 $OFF "" on
rm "$T/bin/dd"
stand_in "$T/bin/mv" "exit 1"
check "the new file cannot take the old one's place: the same" 1 $OFF "" on
rm "$T/bin/mv"

# avb.env gives the switch to all, whatever local.env says
profile() { # <local.env's text>
	printf '%s\n' "$1" > "$T/local.env"
	sed "s|/data/etc/avb/local.env|$T/local.env|g; s|/data/etc/avb/tracing.env|$FILE|g" \
		"$OVERLAY/etc/avb/avb.env" > "$T/avb.env"
	"$SHELL_UNDER_TEST" -c '. "$1"; echo "${AVB_MEDIA_TELEMETRY:-unset}"' sh "$T/avb.env"
}
for value in 0 1; do
	echo "AVB_MEDIA_TELEMETRY=$value" > "$FILE"
	got=$(profile "AVB_MEDIA_TELEMETRY=$((1 - value))")
	if [ "$got" = "$value" ]; then
		echo "PASS avb.env: the switch at $value, over local.env"
	else
		echo "FAIL avb.env: the switch at $value reads '$got'"
		rc=1
	fi
done
exit $rc
