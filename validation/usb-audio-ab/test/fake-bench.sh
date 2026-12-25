#!/bin/bash
# SPDX-License-Identifier: MIT
# A fake bench for test/restore.sh: usb-audio-ab.sh, board.sh and grade.py copied into W/h, fake ssh, sudo,
# systemd-run, systemctl, sleep (FAKE_SPEED times faster, default 20), ALSA and iperf3 tools in W/bin, a fake
# sysfs and usbmon node, a bench file, the fake boards of fake-board.py and the fake capture of
# fake-capture.py. HARNESS names the real harness directory.
# usage: HARNESS=DIR fake-bench.sh setup W
set -eu

if [ "$#" -lt 2 ] || [ "$#" -gt 3 ] || [ "${1:-}" != setup ]; then
    echo "usage: fake-bench.sh setup W [fake-board.py]" >&2
    exit 2
fi
: "${HARNESS:?HARNESS must name the directory containing the real harness files}"

W=$2
case $W in
    /*) ;;
    *) W=$PWD/$W ;;
esac
mkdir -p "$W"
W=$(CDPATH='' cd -- "$W" && pwd)
if [ "$#" -eq 3 ]; then
    BOARD=$3
elif [ -f fake-board.py ]; then
    BOARD=fake-board.py
else
    SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
    BOARD=$SCRIPT_DIR/fake-board.py
fi

for f in usb-audio-ab.sh board.sh grade.py; do
    [ -f "$HARNESS/$f" ] || { echo "missing $HARNESS/$f" >&2; exit 2; }
done
[ -f "$BOARD" ] || { echo "missing $BOARD" >&2; exit 2; }
CAPTURE=$(dirname -- "$BOARD")/fake-capture.py
[ -f "$CAPTURE" ] || { echo "missing $CAPTURE" >&2; exit 2; }

mkdir -p "$W/h/build" "$W/bin" "$W/units" "$W/dev" \
    "$W/sys/bus/usb/devices/3-1/3-1:1.0" "$W/sys/class/sound/card9"
cp "$HARNESS/usb-audio-ab.sh" "$HARNESS/board.sh" "$HARNESS/grade.py" "$W/h/"
cp "$BOARD" "$W/h/aecp-ctl.py"
cp "$BOARD" "$W/fake-board.py"
cp "$CAPTURE" "$W/h/build/usbiso-ramp"
printf 'fake\n' > "$W/h/build/fifo-burst-arm64"
chmod 755 "$W/h/build/usbiso-ramp" "$W/h/build/fifo-burst-arm64"

cat > "$W/bin/ssh" <<'EOF'
#!/bin/bash
W=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
while [ "$#" -gt 0 ]; do
    case $1 in
        -n|-T) shift ;;
        -o) shift 2 ;;
        --) shift; break ;;
        *) break ;;
    esac
done
[ "$#" -gt 0 ] || exit 1
host=$1
shift
cmd=$*
printf '%s %s\n' "$host" "$cmd" >> "$W/calls.log"
if [[ $cmd == "sh -s -- "* ]]; then
    rest=${cmd#"sh -s -- "}
    read -r -a av <<< "$rest"
    if [ "${#av[@]}" -eq 0 ]; then
        printf 'UNKNOWN %s %s\n' "$host" "$cmd" >> "$W/calls.log"
        exit 1
    fi
    cat > /dev/null
    exec python3 "$W/fake-board.py" board "$host" "${av[@]}"
fi
if [[ $cmd == "cat > "* ]]; then
    read -r -a av <<< "$cmd"
    if [ "${#av[@]}" -eq 10 ] &&
       [ "${av[0]}" = cat ] && [ "${av[1]}" = '>' ] &&
       [ "${av[3]}" = '&&' ] && [ "${av[4]}" = chmod ] &&
       [ "${av[5]}" = 755 ] && [ "${av[7]}" = '&&' ] &&
       [ "${av[8]}" = sha256sum ] &&
       [ "${av[2]}" = "${av[6]}" ] && [ "${av[2]}" = "${av[9]}" ]; then
        p=${av[2]}
        h=$(sha256sum | cut -c1-64)
        printf '%s  %s\n' "$h" "$p"
        exit 0
    fi
fi
if [ "$cmd" = "cat /proc/loadavg" ]; then
    printf '0.10 0.10 0.10 1/100 1\n'
    exit 0
fi
printf 'UNKNOWN %s %s\n' "$host" "$cmd" >> "$W/calls.log"
exit 1
EOF
chmod 755 "$W/bin/ssh"

cat > "$W/bin/sudo" <<'EOF'
#!/bin/bash
[ "${1:-}" = -n ] && shift
exec "$@"
EOF
chmod 755 "$W/bin/sudo"

cat > "$W/bin/systemd-run" <<'EOF'
#!/bin/bash
W=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
name=
envs=()
while [ "$#" -gt 0 ]; do
    case $1 in
        --user|-q|--collect) shift ;;
        --unit) name=$2; shift 2 ;;
        -p) shift 2 ;;
        -E) envs+=("$2"); shift 2 ;;
        *) break ;;
    esac
done
[ -n "$name" ] || exit 1
for e in "${envs[@]}"; do
    export "$e"
done
mkdir -p "$W/units"
: > "$W/units/$name.log"
setsid "$@" </dev/null > "$W/units/$name.log" 2>&1 &
pid=$!
printf '%s\n' "$pid" > "$W/units/$name.pid"
printf 'unit %s\n' "$name" >> "$W/calls.log"
exit 0
EOF
chmod 755 "$W/bin/systemd-run"

cat > "$W/bin/systemctl" <<'EOF'
#!/bin/bash
W=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
av=()
for a in "$@"; do
    case $a in
        -q|--user) ;;
        *) av+=("$a") ;;
    esac
done
[ "${#av[@]}" -gt 0 ] || exit 1
cmd=${av[0]}
alive() {
    local pf=$1 pid stat
    [ -f "$pf" ] || return 1
    pid=$(cat "$pf")
    if [ -r "/proc/$pid/stat" ]; then
        stat=$(cat "/proc/$pid/stat" 2>/dev/null) || return 1
        stat=${stat##*) }
        [ "${stat%% *}" != Z ] || return 1
    fi
    kill -0 "$pid" 2>/dev/null
}
if [ "$cmd" = stop ]; then
    patterns=("${av[@]:1}")
    for pf in "$W"/units/*.pid; do
        [ -e "$pf" ] || continue
        name=${pf##*/}
        name=${name%.pid}
        for pat in "${patterns[@]}"; do
            if [[ $name == $pat ]]; then
                pid=$(cat "$pf")
                kill -- "-$pid" 2>/dev/null || true
                rm -f "$pf"
                break
            fi
        done
    done
    exit 0
fi
if [ "$cmd" = is-active ]; then
    [ "${#av[@]}" -ge 2 ] || exit 3
    pf=$W/units/${av[1]}.pid
    if alive "$pf"; then
        exit 0
    else
        exit 3
    fi
fi
if [ "$cmd" = list-units ]; then
    [ "${#av[@]}" -ge 2 ] || exit 0
    pat=${av[$((${#av[@]} - 1))]}
    for pf in "$W"/units/*.pid; do
        [ -e "$pf" ] || continue
        name=${pf##*/}
        name=${name%.pid}
        [[ $name == $pat ]] || continue
        if alive "$pf"; then
            printf '%s.service loaded active running\n' "$name"
        fi
    done
    exit 0
fi
exit 1
EOF
chmod 755 "$W/bin/systemctl"

cat > "$W/bin/sleep" <<'EOF'
#!/bin/bash
real=/usr/bin/sleep
[ -x "$real" ] || real=/bin/sleep
"$real" "$(awk -v n="${1:-0}" -v k="${FAKE_SPEED:-20}" 'BEGIN { printf "%.12f", n / k }')"
EOF
chmod 755 "$W/bin/sleep"

for c in aplay arecord; do
    cat > "$W/bin/$c" <<'EOF'
#!/bin/bash
real=/usr/bin/sleep
[ -x "$real" ] || real=/bin/sleep
W=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
prev=
for a in "$@"; do
    if [ "$prev" = -d ]; then
        [ ! -e "$W/boards/aplay-fails" ] || { echo "aplay: fake failure" >&2; exit 1; }
        "$real" "$(awk -v n="$a" -v k="${FAKE_SPEED:-20}" 'BEGIN { printf "%.6f", n / k }')"
        exit 0
    fi
    prev=$a
done
"$real" 600
EOF
    chmod 755 "$W/bin/$c"
done

cat > "$W/bin/iperf3" <<'EOF'
#!/bin/bash
real=/usr/bin/sleep
[ -x "$real" ] || real=/bin/sleep
for a in "$@"; do
    if [ "$a" = -s ]; then
        "$real" 600
        exit 0
    fi
done
bidir=0
logfile=
while [ "$#" -gt 0 ]; do
    case $1 in
        --bidir) bidir=1; shift ;;
        --logfile) logfile=$2; shift 2 ;;
        *) shift ;;
    esac
done
[ -n "$logfile" ] || exit 1
while :; do
    t=$(date +%s)
    if [ "$bidir" = 1 ]; then
        printf '%s [  5][TX-C]   0.00-10.00  sec  47.7 MBytes  40.0 Mbits/sec\n' "$t" >> "$logfile"
        printf '%s [  7][RX-C]   0.00-10.00  sec  47.7 MBytes  40.0 Mbits/sec\n' "$t" >> "$logfile"
    else
        printf '%s [  5]   0.00-10.00  sec  5.96 MBytes  5.00 Mbits/sec\n' "$t" >> "$logfile"
    fi
    "$real" 0.5
done
EOF
chmod 755 "$W/bin/iperf3"

cat > "$W/bin/chrt" <<'EOF'
#!/bin/bash
while [ "$#" -gt 0 ]; do
    case $1 in
        -f) shift 2 ;;
        *) break ;;
    esac
done
exec "$@"
EOF
chmod 755 "$W/bin/chrt"

cat > "$W/bin/taskset" <<'EOF'
#!/bin/bash
while [ "$#" -gt 0 ]; do
    case $1 in
        -c) shift 2 ;;
        *) break ;;
    esac
done
exec "$@"
EOF
chmod 755 "$W/bin/taskset"

for c in ip nmcli; do
    cat > "$W/bin/$c" <<'EOF'
#!/bin/bash
exit 0
EOF
    chmod 755 "$W/bin/$c"
done

cat > "$W/bench.env" <<EOF
HOST_IF=fake0
BRIDGE_LL=fe80::2
HOST_LL=
PARTNER_LL=fe80::3
BRIDGE_USB_SERIAL=fake-serial
BRIDGE_EID=020000fffe000002
PARTNER_EID=020000fffe000003
FMT=0205022002006000
BRIDGE_SSH=bridge
PARTNER_SSH=partner
CPU_CAP=2
CPU_JIT=3
CPUS_AUDIO=4-5
CPUS_GEN=6-7
CHANGE_LOG=
STATUS_FILE=$W/status.txt
LOCK_CHECK="test ! -e $W/boards/unreserved"
IPERF3=iperf3
SYSFS=$W/sys
USBMON=$W/dev/usbmon
EOF

printf '%s\n' fake-serial > "$W/sys/bus/usb/devices/3-1/serial"
printf '%s\n' 3 > "$W/sys/bus/usb/devices/3-1/busnum"
printf '%s\n' 14 > "$W/sys/bus/usb/devices/3-1/devnum"
printf '%s\n' 'Fake bridge' > "$W/sys/bus/usb/devices/3-1/product"
printf '%s\n' FakeCard > "$W/sys/class/sound/card9/id"
ln -sfn "$W/sys/bus/usb/devices/3-1/3-1:1.0" "$W/sys/class/sound/card9/device"
ln -sfn /dev/null "$W/dev/usbmon3"
: > "$W/calls.log"
chmod 755 "$W/fake-board.py" "$W/h/aecp-ctl.py"
python3 "$W/fake-board.py" init "$W/boards"
