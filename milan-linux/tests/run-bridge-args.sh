#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# The daemons' command lines milan-bridge.sh start builds. milan-ctrld gets the
# ENTITY's firmware_version, the image's release (the version file
# tools/version.py stamps from VERSION), and its serial_number, the USB
# gadget's TDM8_SERIAL (IEEE 1722.1-2021 7.2.1). It leaves the AUDIO_CLUSTERs'
# names where the USB gadget reads them (-C, docs/usb-names.md). milan-mediad
# runs the loops (-Z) with AVB_LOOPS, not once they were refused or without
# AF_XDP, and is told why when they were refused; what one killed with its
# loops on left is put back at undo and stop. One that outlives SIGTERM by 3 s, by
# the clock, is killed, logged as an error, and gone before its record is put
# back; one that has ended is gone, cleared by its parent or not. status says
# the mode it runs in. restart-media starts milan-mediad alone again, with the
# profile as it is then, and starts none that was stopped.
# start-stop-daemon and chrt are stubs that record each daemon's command line;
# private user and mount namespaces give the script a /run of its own, and for
# its waits at a stop a /proc/uptime that only these waits move: no time here
# is the computer's.
#
# usage: run-bridge-args.sh [SHELL]   (sh; the board's is busybox ash)

set -e
HERE=$(cd "$(dirname "$0")" && pwd)

if [ "${1:-}" != --inside ]; then
	exec unshare -rm sh "$0" --inside "${1:-sh}"
fi
RUNSH=$2
unset AVB_MEDIA_TELEMETRY      # here only avb.env gives it
mount -t tmpfs none /run
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

mkdir "$TMP/bin"
cat > "$TMP/bin/start-stop-daemon" <<'EOF'
#!/bin/sh
# -S ... -p PIDFILE -x EXE -- ARGS: the command line, and the loops' refusal and
# the telemetry's setting in the environment, to $STUB_LOG, a stand-in's PID to
# PIDFILE. With a file "dies" beside the log milan-mediad ends at once
pidfile=; exe=
while [ $# -gt 0 ]; do
	case "$1" in
	-p) pidfile=$2; shift 2 ;;
	-x) exe=$2; shift 2 ;;
	--) shift; break ;;
	*) shift ;;
	esac
done
{
	printf '%s' "${exe##*/}"
	for a in "$@"; do printf ' [%s]' "$a"; done
	[ -z "${MILAN_MEDIAD_LOOPS_REFUSED+set}" ] || printf ' {MILAN_MEDIAD_LOOPS_REFUSED=%s}' "$MILAN_MEDIAD_LOOPS_REFUSED"
	[ -z "${AVB_MEDIA_TELEMETRY+set}" ] || printf ' {AVB_MEDIA_TELEMETRY=%s}' "$AVB_MEDIA_TELEMETRY"
	echo
} >> "$STUB_LOG"
case "$exe" in
*milan-mediad) [ ! -e "${STUB_LOG%/*}/dies" ] || { true & echo $! > "$pidfile"; wait; exit 0; } ;;
esac
sleep 120 &     # longer than this test, also on a busy host
echo $! > "$pidfile"
EOF
printf '#!/bin/sh\n' > "$TMP/bin/chrt"
chmod +x "$TMP/bin/start-stop-daemon" "$TMP/bin/chrt"

release=$(cat "$HERE/../../VERSION")
serial=$(sed -n 's/^entity_model_id=0x//p' "$HERE/../config/entity.conf")-0a1b2c3d4e5f
printf '%s\n' "$release" > "$TMP/bsp-version"
cat > "$TMP/avb.env" <<EOF
AVB_ENTITY_CONF=$HERE/../config/entity.conf
AVB_JOURNAL=$TMP/journal.bin
AVB_VERSION_FILE=$TMP/bsp-version
TDM8_SERIAL=$serial
EOF

fail=0
check() { # <what> <expected> <milan-ctrld's command line>
	case "$3" in
	*"$2"*) echo "PASS $1" ;;
	*) echo "FAIL $1: no '$2' in: $3"; fail=1 ;;
	esac
}

bridge() { # <start|stop|restart-media>; one that runs for five minutes does not end, however busy the computer is
	rc=0
	PATH=$TMP/bin:$PATH AVB_ENV=$TMP/avb.env STUB_LOG=$TMP/log \
		timeout -k 10 300 "$RUNSH" "$HERE/../scripts/milan-bridge.sh" "$1" > /dev/null || rc=$?
	case $rc in 124 | 137) echo "FAIL $1: it does not end"; exit 1 ;; esac
	return "$rc"
}

bridge start
bridge stop
line=$(grep '^milan-ctrld ' "$TMP/log")
check "ENTITY firmware_version: the release, $release" " [-F] [$release] " "$line"
check "ENTITY serial_number: the USB serial, $serial" " [-S] [$serial] " "$line"
# the file tdm8-uac2.sh names the USB channels from: per model, as the journal
model=$(sed -n 's/^entity_model_id=0[xX]//p' "$HERE/../config/entity.conf" | tr a-f A-F | sed 's/^0*//')
check "cluster names for the USB gadget: per model, $model" " [-C] [/var/lib/milan/cluster-names-$model] " "$line"
check "journal: AVB_JOURNAL as it is" " [-N] [$TMP/journal.bin] " "$line"

# a service start that opened the port is a startup like any other: ADP takes its
# 0 to 2 s startup draw (Milan v1.2 5.6.3.5.2), and no option asks for another
: > "$TMP/log"
AVB_PORT_OPENED=1 bridge start
bridge stop
check "a start that opened the port: milan-ctrld's command line is any start's" "$line" "$(grep '^milan-ctrld ' "$TMP/log")"

# a provisioned board's fixed journal-soc-<id>.bin: each model its own file beside it
for name in journal-soc-0a1b2c3d4e5f.bin "journal-soc-0a1b2c3d4e5f-$model.bin"; do
	: > "$TMP/log"
	sed -i "/^AVB_JOURNAL=/s|=.*|=$TMP/$name|" "$TMP/avb.env"
	bridge start
	bridge stop
	check "provisioned journal $name: the model's own" " [-N] [$TMP/journal-soc-0a1b2c3d4e5f-$model.bin] " \
		"$(grep '^milan-ctrld ' "$TMP/log")"
done
sed -i "/^AVB_JOURNAL=/s|=.*|=$TMP/journal.bin|" "$TMP/avb.env"

# without a version file, or a serial, milan-ctrld keeps the generated image's
: > "$TMP/log"
sed -i '/^AVB_VERSION_FILE=/s|=.*|=/nonexistent|; /^TDM8_SERIAL=/d' "$TMP/avb.env"
bridge start
bridge stop
line=$(grep '^milan-ctrld ' "$TMP/log")
check "no version file: -F empty, the generated firmware_version" " [-F] [] " "$line"
check "no TDM8_SERIAL: -S empty, the generated serial_number" " [-S] [] " "$line"
line=$(grep '^milan-mediad ' "$TMP/log")
case "$line" in
*"[-j]"*) echo "FAIL no AVB_JACK_PCM: milan-mediad has no jack: $line"; fail=1 ;;
*) echo "PASS no AVB_JACK_PCM: milan-mediad has no jack" ;;
esac
# the stream-port loopback is no USB channel: no -u under either profile. The talker thread runs on with no
# output stream (-U) under the default profile, as 4.0.3's USB loopback kept it; under ios it idles, as in 4.0.3
for profile in default ios; do
	: > "$TMP/log"
	{ [ "$profile" = default ] || echo TDM8_USB_PROFILE=ios; cat "$HERE/../../br2-external/board/bb-pocketbeagle2/rootfs-overlay/etc/avb/uac2-milan.env"; } \
		> "$TMP/gadget-$profile.env"
	printf 'AVB_GADGET_ENV=%s\n' "$TMP/gadget-$profile.env" >> "$TMP/avb.env"
	bridge start
	bridge stop
	sed -i '/^AVB_GADGET_ENV=/d' "$TMP/avb.env"
	line=$(grep '^milan-mediad ' "$TMP/log")
	if [ "$profile" = default ]; then
		check "default profile: the gadget's channels, the talker thread running on (-U)" " [-c] [8] [-U] [-t] " "$line"
	else
		check "ios profile: the gadget's channels, the talker thread idle with no stream (no -U)" " [-c] [8] [-t] " "$line"
	fi
	case "$line" in
	*"[-u]"*) echo "FAIL $profile profile: no USB loopback channels (-u): $line"; fail=1 ;;
	*) echo "PASS $profile profile: no USB loopback channels (-u)" ;;
	esac
done

# the SK-AM62B-P1's headphone jack: its PCM and queue to milan-mediad, its mixer set once before
: > "$TMP/log"
printf '#!/bin/sh\necho set >> "%s"\n' "$TMP/setup.log" > "$TMP/bin/jack-setup"
chmod +x "$TMP/bin/jack-setup"
printf 'AVB_JACK_PCM=hw:CARD=AM62xSKEVM,DEV=0\nAVB_JACK_SETUP=%s\n' "$TMP/bin/jack-setup" >> "$TMP/avb.env"
bridge start
bridge stop
line=$(grep '^milan-mediad ' "$TMP/log")
check "AVB_JACK_PCM: milan-mediad plays the jack on it" " [-j] [hw:CARD=AM62xSKEVM,DEV=0] [-q] [4000000] " "$line"
check "AVB_JACK_SETUP: run once, before milan-mediad" "set" "$(cat "$TMP/setup.log" 2>/dev/null)"

# the loops (-Z)
loops() { # <what> <yes|no> [VAR=value]...
	what=$1 want=$2
	shift 2
	cp "$TMP/avb.env" "$TMP/avb.env.was"
	printf '%s\n' "$@" >> "$TMP/avb.env"
	: > "$TMP/log"
	bridge start 2> /dev/null
	bridge stop
	mv "$TMP/avb.env.was" "$TMP/avb.env"
	case "$(grep '^milan-mediad ' "$TMP/log")" in *" [-Z] "*) got=yes ;; *) got=no ;; esac
	if [ "$got" = "$want" ]; then echo "PASS $what: the loops $got"; else echo "FAIL $what: the loops $got"; fail=1; fi
}
told() { # <what> <reason|no>: the reason the last start gave milan-mediad for leaving the loops out
	got=$(grep '^milan-mediad ' "$TMP/log" | sed -n 's/.* {MILAN_MEDIAD_LOOPS_REFUSED=\([^}]*\)}.*/\1/p')
	got=${got:-no}
	if [ "$got" = "$2" ]; then echo "PASS $1: refusal told $got"; else echo "FAIL $1: refusal told $got"; fail=1; fi
}
loops "AVB_LOOPS=1" yes AVB_LOOPS=1
told "AVB_LOOPS=1" no
loops "AVB_LOOPS=0" no AVB_LOOPS=0
told "AVB_LOOPS=0" no
loops "AVB_LOOPS=1, AVB_XSK empty" no AVB_LOOPS=1 AVB_XSK=
told "AVB_LOOPS=1, AVB_XSK empty" no
# -Y and the loops exclude each other: a loops request left out is a fallback, -Y alone is not
loops "AVB_LOOPS=1 with AVB_RTC_POLL_CPU" no AVB_LOOPS=1 AVB_RTC_POLL_CPU=1
told "AVB_LOOPS=1 with AVB_RTC_POLL_CPU" options
loops "AVB_LOOPS=0 with AVB_RTC_POLL_CPU" no AVB_LOOPS=0 AVB_RTC_POLL_CPU=1
told "AVB_LOOPS=0 with AVB_RTC_POLL_CPU" no
: > /run/avb/loops-refused
loops "AVB_LOOPS=1 after loops-refused" no AVB_LOOPS=1
told "AVB_LOOPS=1 after loops-refused" earlier
loops "AVB_LOOPS=1 with AVB_RTC_POLL_CPU after loops-refused" no AVB_LOOPS=1 AVB_RTC_POLL_CPU=1
told "AVB_LOOPS=1 with AVB_RTC_POLL_CPU after loops-refused" earlier
rm /run/avb/loops-refused

# the media telemetry's setting reaches milan-mediad, which decides (src/media_tm.c); empty is not set
loops "AVB_MEDIA_TELEMETRY=1" no AVB_MEDIA_TELEMETRY=1
check "AVB_MEDIA_TELEMETRY=1: told to milan-mediad" " {AVB_MEDIA_TELEMETRY=1}" "$(grep '^milan-mediad ' "$TMP/log")"
loops "AVB_MEDIA_TELEMETRY empty" no AVB_MEDIA_TELEMETRY=
case "$(cat "$TMP/log")" in
*AVB_MEDIA_TELEMETRY*) echo "FAIL AVB_MEDIA_TELEMETRY empty: told"; fail=1 ;;
*) echo "PASS AVB_MEDIA_TELEMETRY empty: not told" ;;
esac

# restart-media: milan-mediad again with the changed profile, milan-ctrld the same one
pid_of() { cat "/run/avb/$1.pid" 2>/dev/null; }
says() { # <what> <expected> <got>
	if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: '$3', not '$2'"; fail=1; fi
}
: > "$TMP/log"
bridge start
ctrld=$(pid_of milan-ctrld) mediad=$(pid_of milan-mediad)
cp "$TMP/avb.env" "$TMP/avb.env.was"
echo AVB_TALKER_LEVEL=77 >> "$TMP/avb.env"
# the old one killed with its loops on: its record is put back before the new one starts
printf '#!/bin/sh\necho "$* after $(wc -l < "%s") starts" >> "%s"\nrm /run/avb/loops-undo\n' "$TMP/log" "$TMP/undone" \
	> "$TMP/bin/milan-mediad"
chmod +x "$TMP/bin/milan-mediad"
: > /run/avb/loops-undo
bridge restart-media
says "restart-media: a killed milan-mediad's record put back first" "-z after 2 starts" "$(cat "$TMP/undone" 2>&1)"
rm -f "$TMP/bin/milan-mediad" "$TMP/undone" /run/avb/loops-undo
says "restart-media: no mark left" "" "$(ls /run/avb/media-down 2>/dev/null)"
says "restart-media: milan-ctrld goes on" "$ctrld" "$(pid_of milan-ctrld)"
says "restart-media: started once each, milan-mediad twice" "milan-ctrld milan-mediad milan-mediad " \
	"$(sed 's/ .*//' "$TMP/log" | tr '\n' ' ')"
if [ "$(pid_of milan-mediad)" != "$mediad" ] && ! kill -0 "$mediad" 2>/dev/null; then
	echo "PASS restart-media: the old milan-mediad is gone"
else
	echo "FAIL restart-media: milan-mediad $mediad is still there"; fail=1
fi
check "restart-media: with the profile as it is now" " [-L] [77] " "$(tail -n 1 "$TMP/log")"
# one that does not come back leaves a mark, and the next restart-media tries again
rc_of() { bridge "$1" 2>/dev/null && echo 0 || echo $?; }
: > "$TMP/dies"
says "restart-media, milan-mediad ends at once: told" 1 "$(rc_of restart-media)"
: > "$TMP/log"
says "restart-media again, it still ends at once: told" 1 "$(rc_of restart-media)"
says "restart-media again: it was tried" "milan-mediad " "$(sed 's/ .*//' "$TMP/log" | tr '\n' ' ')"
rm "$TMP/dies"
says "restart-media once more, it stays" 0 "$(rc_of restart-media)"
says "restart-media once more: no mark left" "" "$(ls /run/avb/media-down 2>/dev/null)"
# without milan-ctrld: refused, and the milan-mediad that runs goes on
mediad=$(pid_of milan-mediad)
mv /run/avb/milan-ctrld.pid "$TMP/ctrld.pid"
: > "$TMP/log"
says "restart-media without milan-ctrld: refused" 1 "$(rc_of restart-media)"
says "restart-media without milan-ctrld: nothing starts, milan-mediad goes on" " $mediad" "$(cat "$TMP/log") $(pid_of milan-mediad)"
mv "$TMP/ctrld.pid" /run/avb/milan-ctrld.pid
# ended by itself, or by hand: not started, and told apart
kill "$(pid_of milan-mediad)"
: > "$TMP/log"
says "restart-media, milan-mediad gone before: exit code" 3 "$(rc_of restart-media)"
says "restart-media, milan-mediad gone before: nothing starts" "" "$(cat "$TMP/log")"
: > "$TMP/dies"
rc_of start > /dev/null
rm "$TMP/dies"
: > /run/avb/media-down
bridge stop
: > "$TMP/log"
says "restart-media with the bridge stopped: exit code" 3 "$(rc_of restart-media)"
says "restart-media with the bridge stopped: nothing starts" "" "$(cat "$TMP/log")"
mv "$TMP/avb.env.was" "$TMP/avb.env"

# status: the mode line, from milan-dp's keys, only for the milan-mediad that runs and wrote them. The stand-in
# ignores status's SIGUSR1.
sh -c 'trap "" USR1; while :; do sleep 1; done' &
LIVE=$!
dp_stub() { # <milan-dp's output>
	printf '#!/bin/sh\nprintf "%%b" "%s"\n' "$1" > "$TMP/bin/milan-dp"
	chmod +x "$TMP/bin/milan-dp"
}
bridge_out() {
	PATH=$TMP/bin:$PATH AVB_ENV=$TMP/avb.env STUB_LOG=$TMP/log "$RUNSH" "$HERE/../scripts/milan-bridge.sh" "$1" 2>&1
}
dp_says() { # <what> <expected line> <milan-dp's media keys>, written by the running milan-mediad
	echo "$LIVE" > /run/avb/milan-mediad.pid
	dp_stub "media_writer_pid=$LIVE\n$3"
	check "status, $1" "$2" "$(bridge_out status)"
}
dp_says "loops" "milan-mediad: mode loops" 'media_mode=loops\nmedia_mode_why=none\nmedia_pto_short=0\n'
dp_says "threads as configured" "milan-mediad: mode threads, as configured" \
	'media_mode=threads\nmedia_mode_why=none\nmedia_pto_short=0\n'
dp_says "a fallback" "milan-mediad: mode threads, FALLBACK (bind)" 'media_mode=threads\nmedia_mode_why=bind\nmedia_pto_short=0\n'
dp_says "a fallback for the boot loader: its cure" \
	"milan-mediad: mode threads, FALLBACK (isolation): the boot loader's command line does not isolate the loops' CPUs: install the released boot loader" \
	'media_mode=threads\nmedia_mode_why=isolation\nmedia_pto_short=0\n'
dp_says "a short PTO" "WARNING an output's presentation time offset is under 2 ms" \
	'media_mode=threads\nmedia_mode_why=earlier\nmedia_pto_short=1\n'
dp_says "the fallback NAPI thread's placement unconfirmed" \
	"milan-mediad: ERROR the talker's streams are held: class A's fallback NAPI thread's placement unconfirmed" \
	'media_mode=loops\nmedia_mode_why=none\nmedia_pto_short=0\nmedia_fault_napi=1\n'
dp_says "the talker's AF_XDP not opened" \
	"milan-mediad: ERROR the talker asked for AF_XDP and sends on its packet socket" \
	'media_mode=threads\nmedia_mode_why=none\nmedia_pto_short=0\nmedia_fault_talker_xsk=1\n'
dp_says "the listener's AF_XDP not opened" \
	"milan-mediad: ERROR the listener asked for AF_XDP and receives on its packet socket" \
	'media_mode=threads\nmedia_mode_why=none\nmedia_pto_short=0\nmedia_fault_listener_xsk=1\n'
dp_says "no fault" "milan-mediad: mode loops" \
	'media_mode=loops\nmedia_mode_why=none\nmedia_pto_short=0\nmedia_fault_napi=0\nmedia_fault_talker_xsk=0\n'
case "$(bridge_out status)" in *ERROR*) echo "FAIL status: an error with no fault"; fail=1 ;;
*) echo "PASS status, no fault: no error" ;; esac
dp_says "a newer writer's mode" "milan-mediad: mode unknown to this status" \
	'media_mode=unknown\nmedia_mode_why=none\nmedia_pto_short=0\n'
dp_says "a block of another milan-mediad" "milan-mediad: mode not reported yet" \
	'media_writer_pid=1\nmedia_mode=threads\nmedia_mode_why=bind\nmedia_pto_short=1\nmedia_fault_napi=1\n'
case "$(bridge_out status)" in
*FALLBACK* | *WARNING* | *ERROR*) echo "FAIL status: another writer's mode shown"; fail=1 ;;
*) echo "PASS status, a block of another milan-mediad: its mode not shown" ;; esac
dp_says "media_pto_short=0" "milan-mediad: mode threads, FALLBACK (earlier)" \
	'media_mode=threads\nmedia_mode_why=earlier\nmedia_pto_short=0\n'
case "$(bridge_out status)" in *WARNING*) echo "FAIL status: a warning with media_pto_short=0"; fail=1 ;;
*) echo "PASS status, media_pto_short=0: no warning" ;; esac
# milan-dp could not read a block whole: status says why, and no mode
printf '#!/bin/sh\necho "milan-dp: /milan-media is being written without end" >&2\nexit 1\n' > "$TMP/bin/milan-dp"
check "status, no page from milan-dp: the reason" "milan-dp: /milan-media is being written without end" "$(bridge_out status)"
case "$(bridge_out status)" in *"milan-mediad: mode"*) echo "FAIL status: a mode without a page"; fail=1 ;;
*) echo "PASS status, no page from milan-dp: no mode line" ;; esac
# stopped: its block stays, its mode is no longer the board's
rm /run/avb/milan-mediad.pid
case "$(bridge_out status)" in *"written without end"*) echo "FAIL status: milan-dp's error with both stopped"; fail=1 ;;
*) echo "PASS status, both stopped: milan-dp's error not shown" ;; esac
dp_stub 'media_writer_pid=1\nmedia_mode=threads\nmedia_mode_why=bind\nmedia_pto_short=1\n'
case "$(bridge_out status)" in *"milan-mediad: mode"* | *WARNING*) echo "FAIL status: a stopped milan-mediad's mode shown"; fail=1 ;;
*) echo "PASS status, milan-mediad stopped: no mode line" ;; esac
kill "$LIVE"
wait "$LIVE" 2>/dev/null || true
rm "$TMP/bin/milan-dp"
case "$(bridge_out status)" in *"milan-mediad: mode"*) echo "FAIL status: a mode line without a media block"; fail=1 ;;
*) echo "PASS status without a media block: no mode line" ;; esac

# a killed milan-mediad's record: put back (-z), not while a milan-mediad runs
printf '#!/bin/sh\necho "$*" >> "%s"\nrm /run/avb/loops-undo\n' "$TMP/undone" > "$TMP/bin/milan-mediad"
chmod +x "$TMP/bin/milan-mediad"
bridge undo
[ ! -e "$TMP/undone" ] || { echo "FAIL undo without a record ran: $(cat "$TMP/undone")"; fail=1; }
: > /run/avb/loops-undo
bridge undo
check "undo: milan-mediad -z puts the record back" "-z" "$(cat "$TMP/undone" 2>/dev/null)"
bridge start
: > "$TMP/undone"
: > /run/avb/loops-undo
bridge undo
if [ -s "$TMP/undone" ]; then echo "FAIL undo while milan-mediad runs"; fail=1
else echo "PASS undo: nothing while milan-mediad runs"; fi
bridge stop
check "stop: the record put back" "-z" "$(cat "$TMP/undone")"

# a milan-mediad that stops slowly, or not at all, with a logger that a full log queue blocks
cat > "$TMP/bin/logger" <<'EOF'
#!/bin/sh
# it blocks until the stop is over; a stop that waits for it finds it gone after two minutes, with a file "held"
echo "$*" >> "$SYSLOG"
PATH=${PATH#*:}         # the computer's own sleep
i=0
while [ -d "${ENDS%/*}" ] && [ ! -e "$ENDS.over" ]; do
	[ "$i" -lt 1200 ] || { : > "$ENDS.held"; exit; }
	sleep 0.1
	i=$((i + 1))
done
EOF
echo "1000.00 0.00" > "$TMP/uptime"
# -z: whether the record's owner had ended by then; one that its parent has not cleared yet (state Z) has
cat > "$TMP/bin/milan-mediad" <<'EOF'
#!/bin/sh
if grep -q '^State:[[:space:]]*[^Z[:space:]]' "/proc/$(cat "$ENDS")/status" 2>/dev/null; then echo "$* while it runs"
else echo "$* after it"; fi >> "$UNDONE"
EOF
chmod +x "$TMP/bin/logger"
# usage: ends.py PIDFILE HOW HELD CLEARED: a stand-in whose PID goes to PIDFILE, and how and when it ended to PIDFILE.end
#   HOW      ends: at SIGTERM; deaf: it ignores SIGTERM; thread: deaf too, and its first thread has ended
#   HELD     held: its end waits for PIDFILE.go after the SIGKILL, as in a driver that does not let it go; free: it does not
#   CLEARED  kept: its parent does not clear it while this test runs; cleared: at once
cat > "$TMP/ends.py" <<'EOF'
import ctypes, os, platform, signal, sys, threading, time
pidfile, how, held, kept = sys.argv[1], sys.argv[2], sys.argv[3] == "held", sys.argv[4] == "kept"
libc = ctypes.CDLL(None, use_errno=True)
PTRACE_CONT, PTRACE_SEIZE, PTRACE_O_TRACEEXIT, PTRACE_EVENT_EXIT = 7, 0x4206, 0x40, 6

def write(name, text):
    with open(name + ".new", "w") as f:
        f.write(text)
    os.rename(name + ".new", name)

def ptrace(request, pid, data):
    if libc.ptrace(ctypes.c_long(request), ctypes.c_long(pid), None, ctypes.c_void_p(data)) != 0:
        sys.exit(f"ptrace {request}: {os.strerror(ctypes.get_errno())}")

def rest():
    time.sleep(120)
    os._exit(0)

def wait_for(name):
    while os.path.isdir(os.path.dirname(pidfile)) and not os.path.exists(name):     # or until this test is over
        time.sleep(0.01)

if how != "ends":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
pid = os.fork()
if pid == 0:
    if how == "thread":
        threading.Thread(target=rest).start()
        libc.syscall(ctypes.c_long(60 if platform.machine() == "x86_64" else 93), 0)     # exit: this thread alone
    rest()
if how == "thread":
    while open(f"/proc/{pid}/stat").read().rpartition(")")[2].split()[0] != "Z":
        time.sleep(0.01)
if held:
    ptrace(PTRACE_SEIZE, pid, PTRACE_O_TRACEEXIT)
write(pidfile, str(pid))
if held:
    while os.waitpid(pid, 0)[1] >> 16 != PTRACE_EVENT_EXIT:
        ptrace(PTRACE_CONT, pid, 0)
    wait_for(pidfile + ".go")
    ptrace(PTRACE_CONT, pid, 0)
end = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
how = "signal" if end.si_code == os.CLD_KILLED else "exit"
write(pidfile + ".end", f"{how} {end.si_status} at {open('/proc/uptime').read().split()[0]}")
if kept:
    wait_for(pidfile + ".never")
os.waitpid(pid, 0)
EOF
# the script's clock during a stop, from 1000.00 on: a turn of its wait first lets happen what is due at this time
# ($TMP/due), then the clock goes on by the turn
mount --bind "$TMP/uptime" /proc/uptime
sleep=$(command -v sleep)
cat > "$TMP/turn" <<EOF
#!/bin/sh
ended() {
	i=0
	while [ ! -s "\$ENDS.end" ]; do
		[ "\$i" -lt 6000 ] || echo "it goes on for a minute" > "\$ENDS.end"
		$sleep 0.01
		i=\$((i + 1))
	done
}
read -r now _ < /proc/uptime
[ "\${now%.*}" -lt 1060 ] || { kill "\$PPID"; exit; }         # a stop that waits for a minute does not end
. "$TMP/due"
now=\$((\${now%.*}\${now#*.} + \$(awk "BEGIN { print \${TURN:-\$1} * 100 }")))
echo "\$((now / 100)).\$(printf %02d \$((now % 100))) 0.00" > /proc/uptime
EOF
chmod +x "$TMP/turn"
# <name> <how> <held> <cleared>: it runs, as milan-mediad, with a record
stands_in() {
	python3 "$TMP/ends.py" "$TMP/$1" "$2" "$3" "$4" &
	i=0
	while [ ! -s "$TMP/$1" ] && [ "$i" -lt 600 ]; do sleep 0.1; i=$((i + 1)); done
	pid=$(cat "$TMP/$1")
	cp "$TMP/$1" /run/avb/milan-mediad.pid
	: > /run/avb/loops-undo
}
# <name> <due>: stop with it, its answers in $TMP/<name>.*; $t the clock after it. DUE is shell code for the turns of
# the wait: $now is the time, "ended" waits for the stand-in's end, a minute at most
stops() {
	: > "$TMP/$1.log"
	echo "$2" > "$TMP/due"
	echo "1000.00 0.00" > /proc/uptime
	mv "$TMP/turn" "$TMP/bin/sleep"
	SYSLOG=$TMP/$1.log ENDS=$TMP/$1 UNDONE=$TMP/$1.undone bridge stop 2> "$TMP/$1.err" ||
		{ echo "FAIL stop, $1: exit code $?"; fail=1; }
	mv "$TMP/bin/sleep" "$TMP/turn"
	read -r t _ < /proc/uptime
	says "stop, $1: it does not wait for the logger" "" "$(ls "$TMP/$1.held" 2>/dev/null)"
	: > "$TMP/$1.over"
}
# <name> <time> <a turn later>: when the stop was over; its last look may have come just before the end
over_at() {
	case "$t" in
	"$2" | "$3") echo "PASS stop, $1: nothing holds it up after that" ;;
	*) echo "FAIL stop, $1: nothing holds it up after that: over at $t, not $2 or $3"; fail=1 ;;
	esac
}
# <file> <lines>: it has them, within a minute
has_lines() {
	i=0
	while [ "$(wc -l < "$1")" -lt "$2" ] && [ "$i" -lt 600 ]; do sleep 0.1; i=$((i + 1)); done
}
# <name>: how and when it ended, within a minute
end_of() {
	i=0
	while [ ! -s "$TMP/$1.end" ] && [ "$i" -lt 600 ]; do sleep 0.1; i=$((i + 1)); done
	cat "$TMP/$1.end" 2>&1
}
after_3s=1003.10        # a turn later
at_kill='! grep -q "SIGKILL sent" "$ENDS.err" || ended'
# <name> <how> <held> <cleared> [due]: a stop that has to end in the SIGKILL, 3 s after the SIGTERM
killed() {
	stands_in "$1" "$2" "$3" "$4"
	stops "$1" "${5:-$at_kill}"
	[ "$3" != held ] || return 0
	says "stop, $1: ended by SIGKILL after 3 s" "signal 9 at 1003.00" "$(end_of "$1")"
	over_at "$1" 1003.00 "$after_3s"
}
sent='still present after 3 s'
gone_late='is still there 1 s after the SIGKILL'
# meanwhile each look at the date finds it 100 s on, as when the time is set: the graces do not go by it
printf '#!/bin/sh\necho >> "%s"\necho $(($(wc -l < "%s") * 100))\n' "$TMP/looks" "$TMP/looks" > "$TMP/bin/date"
chmod +x "$TMP/bin/date"
# <name>: said and logged once, and the record put back after its end
killed_once() {
	has_lines "$TMP/$1.log" 1
	says "stop, $1: an error in the log" "-t milan-bridge -p daemon.err milan-mediad (pid $pid) $sent: SIGKILL sent" "$(cat "$TMP/$1.log")"
	says "stop, $1: said" "milan-bridge: milan-mediad $sent, SIGKILL sent" "$(cat "$TMP/$1.err")"
	says "stop, $1: the record put back once it is gone" "-z after it" "$(cat "$TMP/$1.undone" 2>&1)"
}
killed late deaf held cleared 'case $now in 1003.30) : > "$ENDS.go"; ended ;; esac'
says "stop, late: waited for, 0.3 s" "signal 9 at 1003.30" "$(end_of late)"
over_at late 1003.30 1003.40
killed_once late
killed stuck deaf held cleared :
: > "$TMP/stuck.go"
says "stop, stuck: killed, and not waited for" "signal 9 at 1004.00" "$(end_of stuck)"
has_lines "$TMP/stuck.log" 2
says "stop, stuck: both errors in the log" \
	"-t milan-bridge -p daemon.err milan-mediad (pid $pid) $gone_late
-t milan-bridge -p daemon.err milan-mediad (pid $pid) $sent: SIGKILL sent" "$(sort "$TMP/stuck.log")"
says "stop, stuck: said" "milan-bridge: milan-mediad $sent, SIGKILL sent
milan-bridge: milan-mediad $gone_late" "$(cat "$TMP/stuck.err")"
says "stop, stuck: 3 s and then 1 s" 1004.00 "$t"
rm "$TMP/bin/date"

# its first thread has ended, which shows it in state Z: another may still hold the sound card
killed thread thread free cleared
killed_once thread

# a CPU so full that each turn of the script's wait takes 1 s: the grace is 3 s all the same. And killed, but not
# cleared by its parent: it is gone
export TURN=1
after_3s=1004.00
killed slow deaf free kept
after_3s=1003.10
unset TURN
killed_once slow

# another start writes its own PID during the wait: the one that was asked to end is waited for and killed, the new
# one is left alone, and so is its file
sleep 120 &
other=$!
killed replaced deaf free cleared "case \$now in 1001.00) echo $other > /run/avb/milan-mediad.pid ;; esac; $at_kill"
has_lines "$TMP/replaced.log" 1
says "stop, replaced: one error in the log" "-t milan-bridge -p daemon.err milan-mediad (pid $pid) $sent: SIGKILL sent" "$(cat "$TMP/replaced.log")"
says "stop, replaced: the new one runs, and its file is there" "0 $other" "$(kill -0 "$other" 2>/dev/null; echo $?) $(cat /run/avb/milan-mediad.pid 2>&1)"
kill "$other"
# <name>: a stop that finds it ended: its PID may be another program's by the next stop, so no file keeps it
forgotten() {
	stops "$1" :
	says "stop, $1: it waits for nothing" 1000.00 "$t"
	says "stop, $1: no PID file is left" "" "$(ls /run/avb/milan-mediad.pid 2>/dev/null)"
	says "stop, $1: nobody is asked to end" "" "$(cat "$TMP/$1.err" "$TMP/$1.log")"
}
stands_in "ended before" ends free kept
kill "$pid"
end_of "ended before" > /dev/null
says "ended before the stop, not cleared: still in /proc" 0 "$(kill -0 "$pid" 2>/dev/null; echo $?)"
forgotten "ended before"
stands_in "gone before" ends free cleared
kill "$pid"
while kill -0 "$pid" 2>/dev/null; do sleep 0.1; done
forgotten "gone before"

# it ends at the SIGTERM, but its parent has not cleared it: gone at once, no SIGKILL, no error
stands_in ended ends free kept
stops ended ended
says "stop, ended and not cleared: at the SIGTERM" "signal 15 at 1000.00" "$(end_of ended)"
over_at ended 1000.00 1000.10
says "stop, ended and not cleared: no error" "" "$(cat "$TMP/ended.err" "$TMP/ended.log")"
says "stop, ended and not cleared: the record put back" "-z after it" "$(cat "$TMP/ended.undone" 2>&1)"
umount /proc/uptime         # the computer's own again
# nor does it keep the next one from starting
: > "$TMP/log"
echo "$pid" > /run/avb/milan-mediad.pid
says "ended and not cleared: still in /proc" 0 "$(kill -0 "$pid" 2>/dev/null; echo $?)"
rc_of start > /dev/null
says "start, the last one ended and not cleared: both start" "milan-ctrld milan-mediad " "$(sed 's/ .*//' "$TMP/log" | tr '\n' ' ')"
bridge stop
# a PID file without a PID, as a full disk leaves it
: > "$TMP/log"
: > /run/avb/milan-mediad.pid
rc_of start > /dev/null
says "start, an empty PID file: both start" "milan-ctrld milan-mediad " "$(sed 's/ .*//' "$TMP/log" | tr '\n' ' ')"
bridge stop
exit "$fail"
