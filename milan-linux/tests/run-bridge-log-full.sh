#!/bin/sh

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# milan-bridge.sh stop while the log's queue is full: nobody reads /dev/log, so
# that whoever writes to it blocks. A milan-mediad that ignores SIGTERM ends by
# SIGKILL all the same, the real milan-mediad -z puts back what its record says
# (here a thread's policy), and the stop ends. Once the log is read again, it has
# the lines.
# Private user and mount namespaces give the script a /run and a /dev of its own,
# a network namespace the kernel's own limit of 10 messages a queue.
#
# usage: run-bridge-log-full.sh <build dir> [SHELL]   (sh; the board's is busybox ash)

set -e
HERE=$(cd "$(dirname "$0")" && pwd)
if [ "$1" != --inside ]; then
	B=$(realpath "${1:?usage: run-bridge-log-full.sh <build dir> [SHELL]}")
	exec timeout --kill-after=5s 60s unshare -rmn sh "$0" --inside "$B" "${2:-sh}"
fi
B=$2 RUNSH=$3
P=
trap 'kill $P 2>/dev/null || true' EXIT
mount -t tmpfs none /run
TMP=/run/test
mkdir -p "$TMP/dev" "$TMP/bin" /run/avb
: > "$TMP/dev/null"
mount --bind /dev/null "$TMP/dev/null"
mount --rbind "$TMP/dev" /dev

fail=0
check() { if [ "$2" = "$3" ]; then echo "PASS $1"; else echo "FAIL $1: '$3', want '$2'"; fail=1; fi; }
# <file>: there within 10 s
wait_for() { i=0; while [ ! -e "$1" ] && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i + 1)); done; }
policy() { sed 's/.*) //' "/proc/$1/stat" | cut -d' ' -f39; }

# the log: its queue is filled, and read only once $TMP/read is there
cat > "$TMP/log.py" <<'EOF'
import os, socket, sys, time
tmp = sys.argv[1]
log = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
log.bind("/dev/log")
# each message from a socket of its own: full is when a new sender cannot send its first
fillers = []
try:
    while len(fillers) < 200:
        fillers.append(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
        fillers[-1].setblocking(False)
        fillers[-1].sendto(b"filler", "/dev/log")
    sys.exit("the log's queue is not full after 200 messages")
except BlockingIOError:
    open(tmp + "/full", "w").close()
while not os.path.exists(tmp + "/read"):
    time.sleep(0.05)
log.settimeout(2)
with open(tmp + "/lines.new", "wb") as f:
    try:
        while True:
            f.write(log.recv(4096).rstrip(b"\n\0") + b"\n")
    except TimeoutError:
        pass
os.rename(tmp + "/lines.new", tmp + "/lines")
EOF
python3 "$TMP/log.py" "$TMP" &
P="$P $!"
wait_for "$TMP/full"
check "the log's queue is full" yes "$([ -e "$TMP/full" ] && echo yes || echo no)"

# a milan-mediad that ignores SIGTERM, and its record: this sleep's policy was SCHED_BATCH (3)
printf '#!/bin/sh\nkill "$(cat /run/avb/milan-mediad.pid)"\n' > "$TMP/bin/start-stop-daemon"
chmod +x "$TMP/bin/start-stop-daemon"
python3 -c 'import signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
open(sys.argv[1], "w").close()
time.sleep(50)' "$TMP/deaf" &
deaf=$!
P="$P $deaf"
sleep 50 &
thread=$!
P="$P $thread"
wait_for "$TMP/deaf"
echo "$deaf" > /run/avb/milan-mediad.pid
printf 'owner %s\ninterface lo\nthread %s 3 0 sleep\n' "$deaf" "$thread" > /run/avb/loops-undo
check "before: the thread's policy" 0 "$(policy "$thread")"

rc=0
# read through a pipe, which ends when the stop and all that holds its output have ended
PATH=$TMP/bin:$B:$PATH AVB_ENV=/dev/null timeout 15 "$RUNSH" -c '
	{ "$0" "$1" stop 2>&1; echo "exit $?"; } | cat' "$RUNSH" "$HERE/../scripts/milan-bridge.sh" > "$TMP/out" || rc=$?
check "the stop and its output end while the log's queue is full" 0 "$rc"
check "the stop's exit status" "exit 0" "$(tail -n 1 "$TMP/out")"
rc=0
wait "$deaf" || rc=$?
check "the milan-mediad ended by SIGKILL" 137 "$rc"
check "its record: the thread's policy is back" 3 "$(policy "$thread")"
check "its record is gone" no "$([ -e /run/avb/loops-undo ] && echo yes || echo no)"
check "nobody has read the log yet" no "$([ -e "$TMP/lines" ] && echo yes || echo no)"

: > "$TMP/read"
wait_for "$TMP/lines"
said() { grep -c -- "$1" "$TMP/lines" || true; }
check "in the log: the kill" 1 "$(said "milan-bridge: milan-mediad (pid $deaf) still present after 3 s: SIGKILL sent")"
check "in the log: what was put back" 1 "$(said "milan-mediad: rtc-poll: the last milan-mediad left its loops' changes")"
[ "$fail" = 0 ] || sed 's/^/    /' "$TMP/lines" "$TMP/out"
exit "$fail"
