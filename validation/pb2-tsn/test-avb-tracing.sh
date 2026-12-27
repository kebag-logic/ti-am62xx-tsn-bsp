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
sleep 1000 &
MEDIA=$!        # stands in for the media service that runs
trap 'kill $MEDIA 2>/dev/null; rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/run" "$T/proc/41" "$T/proc/42" "$T/proc/43"
FILE=$T/data/etc/avb/tracing.env

stand_in() { # <path> <body>
	printf '#!/bin/sh\n%s\n' "$2" > "$1"
	chmod 0755 "$1"
}
# each service notes the switch it would read at its start
stand_in "$T/service" "echo \"media \$1 \$(cat '$FILE')\" >> '$T/calls'; [ ! -e '$T/service-fails' ] || exit \$(cat '$T/service-fails')"
stand_in "$T/exporter" "echo \"exporter \$1 \$(cat '$FILE')\" >> '$T/calls'; [ ! -e '$T/exporter-fails' ]"
stand_in "$T/diag" "[ -e '$T/diag-on' ]"
stand_in "$T/bin/pidof" "[ -e '$T/rauc' ] && cat '$T/rauc'"
stand_in "$T/bin/logger" "echo \"\$*\" >> '$T/syslog'"
# what goes to the card, and with which switch in place; word by word, as
# dash would shorten "${*##*/}" as one text
stand_in "$T/bin/sync" "echo 'sync of every disk' >> '$T/card'"
stand_in "$T/bin/dd" "for word; do printf '%s ' \"\${word##*/}\" >> '$T/card'; done; echo \"over \$(cat '$FILE' 2>/dev/null), \$(wc -l < '$T/calls') calls\" >> '$T/card'; exec $(command -v dd) \"\$@\""
echo $MEDIA > "$T/run/milan-mediad.pid"
echo 43 > "$T/run/milan-ctrld.pid"
printf 'AVB_DIAGNOSTICS=0\0PATH=/bin\0' > "$T/proc/43/environ"
echo 'root=/dev/mmcblk1p2 rw' > "$T/proc/cmdline"
printf 'rauc\0status\0' > "$T/proc/41/cmdline"
printf 'rauc\0install\0/data/x.raucb\0' > "$T/proc/42/cmdline"

rc=0
# <what is tested> <expected exit> <expected file, or -> <expected calls> <verb...>
check() {
	what=$1 want_rc=$2 want_file=$3 want_calls=$4
	shift 4
	: > "$T/calls"
	: > "$T/syslog"
	: > "$T/card"
	PATH="$T/bin:$PATH" AVB_TRACING_FILE=$FILE AVB_DIAG_BIN="$T/diag" AVB_SERVICE="$T/service" \
		AVB_TELEMETRY_SERVICE=${EXPORTER:-$T/exporter} AVB_PROC="$T/proc" AVB_RUN_DIR="$T/run" AVB_BOOTGOOD="$T/bootgood" \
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
check "off without a file: nothing restarts" 0 - "" off
check "on: written first, then the media service and the exporter restart" 0 $ON "$(both $ON)" on
if [ "$(cat "$T/card")" = "tracing.env.new conv=fsync over , 0 calls
null tracing.env conv=notrunc,fsync over $ON, 0 calls" ]; then
	echo "PASS on: the file, then its new name on the card, before anything restarts"
else
	echo "FAIL on: to the card: $(cat "$T/card")"
	rc=1
fi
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
printf 'PATH=/bin\0AVB_DIAGNOSTICS=1\0' > "$T/proc/43/environ"
check "diagnostics off, but the daemons still have them: refused, nothing changed" 1 $OFF "" on
printf 'AVB_DIAGNOSTICS=0\0PATH=/bin\0' > "$T/proc/43/environ"
echo 'root=/dev/mmcblk1p2 rauc.slot=A rw' > "$T/proc/cmdline"
check "a slot without a verdict: refused, nothing changed" 1 $OFF "" on
grep -q 'up to 2 minutes' "$T/out" || { echo "FAIL a slot without a verdict: not said how long"; rc=1; }
echo unhealthy > "$T/bootgood"
check "an unhealthy slot: refused, nothing changed" 1 $OFF "" on
grep -q 'found unhealthy, the log says why' "$T/out" ||
	{ echo "FAIL an unhealthy slot: not said that waiting does not help"; rc=1; }
echo uncommitted > "$T/bootgood"
check "a healthy slot that nothing could mark: switched" 0 $ON "$(both $ON)" on
check "and off" 0 $OFF "$(both $OFF)" off
echo good > "$T/bootgood"
echo 41 > "$T/rauc"
check "rauc status is no update" 0 $ON "$(both $ON)" on
echo 41 42 > "$T/rauc"
check "an update being installed: refused, nothing changed" 1 $ON "" off
rm "$T/rauc"

echo 1 > "$T/service-fails"
check "the media service does not restart: said, the switch stays set" 1 $OFF "media restart-media $OFF" off
# the same word tries again, until the service is back; a program that died
# leaves its PID file
sh -c 'echo $$' > "$T/run/milan-mediad.pid"
check "the same again, the service still down: tried again, no success told" 1 $OFF "media restart-media $OFF" off
rm "$T/service-fails"
check "the same again, the service comes back" 0 $OFF "$(both $OFF)" off
echo $MEDIA > "$T/run/milan-mediad.pid"
echo 3 > "$T/service-fails"
check "the media service was not running: no success told" 1 $ON "media restart-media $ON" on
grep -q 'was not running and is not started' "$T/out" || { echo "FAIL the media service was not running: not said"; rc=1; }
rm "$T/service-fails"
check "off again" 0 $OFF "$(both $OFF)" off
touch "$T/exporter-fails"
check "the exporter does not restart: said, the switch stays set" 1 $ON "$(both $ON)" on
check "the same again, the exporter still down: it alone is tried, no success told" 1 $ON "exporter restart $ON" on
rm "$T/exporter-fails"
check "the same again, the exporter comes back" 0 $ON "exporter restart $ON" on
check "and once more: nothing restarts" 0 $ON "" on
EXPORTER=$T/none check "an image without the exporter" 0 $OFF "media restart-media $OFF" off

cp "$T/bin/dd" "$T/dd.was"
stand_in "$T/bin/dd" "head -c 5 > \"\${1#of=}\"; exit 1"
check "a full card: the old switch stays whole, nothing restarts" 1 $OFF "" on
stand_in "$T/bin/dd" "[ \"\${1#if=}\" = \"\$1\" ] || exit 1; exec $(command -v dd) \"\$@\""
check "the new name is not confirmed by the card: switched all the same" 0 $ON "$(both $ON)" on
if grep -q 'did not confirm' "$T/out" && grep -q 'did not confirm' "$T/syslog"; then
	echo "PASS and said, on the terminal and in the log"
else
	echo "FAIL the card's missing confirmation is not said"
	rc=1
fi
mv "$T/dd.was" "$T/bin/dd"
check "off again" 0 $OFF "$(both $OFF)" off
stand_in "$T/bin/mv" "exit 1"
check "the new file cannot take the old one's place: the same" 1 $OFF "" on
rm "$T/bin/mv"

# two calls at once: the second waits for the first, and what they start does not keep the lock
stand_in "$T/service" "echo \"media begins\" >> '$T/calls'; sleep 0.5; echo \"media ends\" >> '$T/calls'; sleep 20 &"
: > "$T/calls"
began=$(date +%s)
for word in on off; do
	PATH="$T/bin:$PATH" AVB_TRACING_FILE=$FILE AVB_DIAG_BIN="$T/diag" AVB_SERVICE="$T/service" AVB_PROC="$T/proc" \
		AVB_TELEMETRY_SERVICE="$T/none" AVB_RUN_DIR="$T/run" AVB_BOOTGOOD="$T/bootgood" \
		"$SHELL_UNDER_TEST" "$OVERLAY/usr/sbin/avb-tracing" $word > /dev/null 2>&1 &
	eval "$word=\$!"
	sleep 0.2
done
wait "$on" "$off"
if [ "$(cat "$T/calls")" = "$(printf 'media begins\nmedia ends\nmedia begins\nmedia ends')" ] && [ "$(cat "$FILE")" = $OFF ] &&
	[ $(($(date +%s) - began)) -lt 15 ]; then
	echo "PASS two calls at once: one after the other"
else
	echo "FAIL two calls at once: $(tr '\n' ',' < "$T/calls") $(cat "$FILE")"
	rc=1
fi

# what it starts does not get the out-of-memory score of whoever called it. On
# a copy that sets 1000 for 0: only root may lower a score
sed 's|echo 0 > /proc/self/oom_score_adj|echo 1000 > /proc/self/oom_score_adj|' \
	"$OVERLAY/usr/sbin/avb-tracing" > "$T/avb-tracing-score"
stand_in "$T/service" "cat /proc/self/oom_score_adj > '$T/score.media'"
stand_in "$T/exporter" "cat /proc/self/oom_score_adj > '$T/score.exporter'"
PATH="$T/bin:$PATH" AVB_TRACING_FILE=$FILE AVB_DIAG_BIN="$T/diag" AVB_SERVICE="$T/service" AVB_PROC="$T/proc" \
	AVB_TELEMETRY_SERVICE="$T/exporter" AVB_RUN_DIR="$T/run" AVB_BOOTGOOD="$T/bootgood" \
	"$SHELL_UNDER_TEST" "$T/avb-tracing-score" on > "$T/out" 2>&1
got="$(cat "$T/score.media" "$T/score.exporter" 2>&1 | tr '\n' ' ')"
if [ "$got" = "1000 1000 " ]; then
	echo "PASS an out-of-memory score of its own, for what it starts too"
else
	echo "FAIL the out-of-memory score of what it starts: '$got'"
	rc=1
fi

# avb.env gives the switch to all, whatever local.env says
profile() { # <local.env's text>
	printf '%s\n' "$1" > "$T/local.env"
	sed "s|/data/etc/avb/local.env|$T/local.env|g; s|/data/etc/avb/tracing.env|$FILE|g" \
		"$OVERLAY/etc/avb/avb.env" > "$T/avb.env"
	"$SHELL_UNDER_TEST" -c '. "$1"; echo "${AVB_MEDIA_TELEMETRY:-unset}"' sh "$T/avb.env"
}
rm -f "$FILE"
got=$(profile "AVB_MEDIA_TELEMETRY=1")
if [ "$got" = 0 ]; then
	echo "PASS avb.env: off without the switch's file, over local.env"
else
	echo "FAIL avb.env: without the switch's file it reads '$got'"
	rc=1
fi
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
