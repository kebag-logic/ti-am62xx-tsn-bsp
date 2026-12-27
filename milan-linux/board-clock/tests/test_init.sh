#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# Usage: test_init.sh. S98board-clock on stand-ins for nft, start-stop-daemon and the group helper: when it stays off,
# the order of the table and the service, and what a failed start leaves behind. No root, no network.

HERE=$(cd "$(dirname "$0")" && pwd)
INIT=$HERE/../init/S98board-clock
T=$(mktemp -d) || exit 1
trap 'rm -rf "$T"' EXIT
FAILED=0

result() { # <0 or not> <what>
	if [ "$1" = 0 ]; then echo "PASS $2"; else echo "FAIL $2"; FAILED=$((FAILED + 1)); sed 's/^/     /' "$T/calls" "$T/out"; fi
}

# nft: the table is there between -f and delete
cat > "$T/nft" <<END
#!/bin/sh
echo "nft \$1" >> "$T/calls"
[ "\$1" != -f ] || [ ! -e "$T/nft.fails" ] || exit 1
[ "\$1" != -f ] || touch "$T/table"
[ "\$1" != delete ] || rm -f "$T/table"
END
# start-stop-daemon: the service runs while its file is there
cat > "$T/ssd" <<END
#!/bin/sh
case "\$*" in
*-t*-q*-p*) [ -e "$T/runs" ]; exit ;;
*-t*-q*) # asked for both processes: the reader is seen once more after the setter
	[ ! -e "$T/reader" ] || { rm "$T/reader"; exit 0; }
	[ -e "$T/runs" ]; exit ;;
-S*) echo "start \$*" >> "$T/calls"; [ -e "$T/dies" ] || touch "$T/runs" ;;
-K*) echo "stop" >> "$T/calls"; [ -e "$T/hangs" ] || rm -f "$T/runs" ;;
esac
END
# the group helper and chrt: note their words, run the rest
cat > "$T/cgroup" <<END
#!/bin/sh
echo "group \$1 \$2" >> "$T/calls"; shift 2; exec "\$@"
END
cat > "$T/chrt" <<END
#!/bin/sh
echo "chrt \$1 \$2" >> "$T/calls"; shift 2; exec "\$@"
END
chmod +x "$T/nft" "$T/ssd" "$T/cgroup" "$T/chrt"

fresh() { # <a line of the settings>
	rm -f "$T/runs" "$T/dies" "$T/hangs" "$T/table" "$T/nft.fails"
	: > "$T/calls"
	echo "${1:-}" > "$T/env"
}
init() {
	AVB_ENV=$T/env AVB_CGROUP_HELPER=$T/cgroup BOARD_CLOCK_CHRT=$T/chrt BOARD_CLOCK_NFT=$T/nft BOARD_CLOCK_SSD=$T/ssd \
		BOARD_CLOCK_PIDFILE=$T/pid BOARD_CLOCK_DAEMON=/daemon BOARD_CLOCK_RULES=/rules sh "$INIT" "$1" > "$T/out" 2>&1
}
said() { grep -q "$1" "$T/out"; }
called() { grep -q -- "$1" "$T/calls"; }
line() { grep -n -- "$1" "$T/calls" | tail -n 1 | cut -d : -f 1; }

fresh
init start && said "started on usb0" && [ -e "$T/runs" ] && [ -e "$T/table" ]
result $? "with no setting at all it starts"
[ "$(line 'nft -f')" -lt "$(line '^start')" ]
result $? "the table before the service"
called "group exec-required system" && called "chrt -i 0" && called "-N 19 -x /daemon -- -t /data/etc/avb/telemetry.token"
result $? "in the group system, idle class, nice 19, with the token file"
init start && said "running already" && [ "$(grep -c '^start' "$T/calls")" = 1 ]
result $? "a second start starts nothing"
init stop && [ ! -e "$T/runs" ] && [ ! -e "$T/table" ] && [ "$(line '^stop')" -lt "$(line 'nft delete')" ]
result $? "stop: the service first, then the table"

fresh
init start
touch "$T/reader"
init stop && [ ! -e "$T/reader" ] && [ ! -e "$T/table" ]
result $? "stop waits for the second process too"

fresh 'NTP_SERVERS="192.0.2.1"'
init start && said "NTP_SERVERS" && ! called .
result $? "with NTP_SERVERS set it stays off"
fresh 'AVB_CLOCK_FROM_USB=no'
init start && said "off" && ! called .
result $? "with AVB_CLOCK_FROM_USB=no it stays off"

fresh
touch "$T/nft.fails"
! init start && said "not started" && ! called "^start"
result $? "no table: the service is not started"
fresh
touch "$T/dies"
! init start && said "not started" && [ ! -e "$T/table" ]
result $? "a service that ends at once: start fails, and leaves no table"
fresh
init start
touch "$T/hangs"
! init stop && said "does not stop" && [ -e "$T/table" ]
result $? "a service that does not stop keeps its table"
rm -f "$T/hangs"
init restart && [ -e "$T/runs" ] && [ -e "$T/table" ]
result $? "restart"

echo "test_init: $FAILED failed"
[ "$FAILED" = 0 ]
