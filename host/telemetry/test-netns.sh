#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# The kit end to end without a board, as an unprivileged user: optional, not
# in CI, since it needs the pinned Prometheus and Grafana.
#
# Two network namespaces joined by a veth pair: the board's runs the
# exporter's host build on fixtures, with a token, on usbx; the computer's
# runs the launcher on a fake sysfs that gives its end the board's USB IDs.
# It needs ip, unshare, nsenter, curl and python3 (an older exporter's page).
#
# usage: host/telemetry/test-netns.sh EXPORTER_BUILD DATA
#   EXPORTER_BUILD  holds milan-telemetryd-test and fixture-blocks:
#                   make -C milan-linux/telemetry O=DIR DIR/milan-telemetryd-test DIR/fixture-blocks
#   DATA            a data folder where setup installed the pins; only its opt/ is used
# Exit 0 = pass, 1 = fail, 2 = cannot run here.

set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
say() { echo "test-netns: $*"; }
fail() { say "FAIL: $*"; exit 1; }

if [ "${TELEMETRY_NETNS_INSIDE:-}" != 1 ]; then
	[ $# -eq 2 ] || { sed -n '12,16p' "$0" >&2; exit 2; }
	BUILD=$(cd "$1" && pwd) OPT=$(cd "$2/opt" && pwd)
	for need in "$BUILD/milan-telemetryd-test" "$BUILD/fixture-blocks"; do
		[ -x "$need" ] || { say "no $need: build it as the usage says"; exit 2; }
	done
	unshare -rnm true 2> /dev/null || { say "skipped: no unprivileged user namespaces"; exit 2; }
	W=$(mktemp -d "${TMPDIR:-/tmp}/telemetry-netns.XXXXXX")
	trap 'chmod -R u+w "$W" 2> /dev/null; rm -rf "$W"' EXIT
	go build -C "$HERE/launcher" -o "$W/milan-telemetry" .
	mkdir -m 0700 "$W/state" && ln -s "$OPT" "$W/state/opt"
	TELEMETRY_NETNS_INSIDE=1 BUILD=$BUILD W=$W unshare -rnm --propagation private sh "$0"
	exit $?
fi

# ---- inside: this namespace is the board's ----
KIT=$HERE
LOG=$W/launcher.log
SHM=/tmnetns$$-
# documentation addresses: the board's provisioned IPv4 and the computer's
BOARD_V4=198.51.100.2
HOST_V4=198.51.100.1
HOST_MAC=02:12:34:56:78:01
BOARD_MAC=02:12:34:56:78:00

ip link set lo up
unshare -n sleep 900 &
KEEP=$!
sleep 0.3
host() { nsenter --net=/proc/$KEEP/ns/net "$@"; }
host ip link set lo up
cleanup() {
	kill "${LAUNCHER:-}" "${EXPORTER:-}" "$KEEP" 2> /dev/null || true
	rm -f /dev/shm/${SHM#/}*
}
trap cleanup EXIT

# plug NAME: a new veth pair, the board's end usbx, the computer's NAME
plug() {
	ip link add usbx address $BOARD_MAC type veth peer name "$1" address $HOST_MAC netns $KEEP
	ip addr add $BOARD_V4/24 dev usbx
	ip link set usbx up
	host ip addr add $HOST_V4/24 dev "$1"
	host ip link set "$1" up
}

# sysfs_entry NAME: the shell that lays NAME in a fake /sys/class/net
sysfs_entry() {
	index=$(host ip -o link show "$1" | cut -d: -f1)
	mkdir -p "$W/dev/$1-$index/1-1:1.0"
	echo 1d6b > "$W/dev/$1-$index/idVendor"
	echo 0104 > "$W/dev/$1-$index/idProduct"
	echo "rm -rf /sys/class/net/* && mkdir /sys/class/net/$1 && echo $HOST_MAC > /sys/class/net/$1/address &&" \
		"echo $index > /sys/class/net/$1/ifindex && ln -s $W/dev/$1-$index/1-1:1.0 /sys/class/net/$1/device"
}

# start_exporter: on usbx's link-local address and on BOARD_V4, with the token
start_exporter() {
	"$BUILD/milan-telemetryd-test" -i usbx -a $BOARD_V4 -r "$W/root" -s $SHM -t "$W/token" 2>> "$W/exporter.log" &
	EXPORTER=$!
}

# start_legacy: an exporter of before 4.1.0 on port 9101, as a page. Its build
# line names no model; its board_build_info calls the model "board", the label
# that holds the launcher's alias. It checks no token.
start_legacy() {
	python3 -c '
import http.server, socket
page = (b"# TYPE board_build_info gauge\n"
        b"board_build_info{version=\"4.0.0\",build=\"0\",board=\"sk-am62b\",kernel=\"7.3.0\"} 1\n"
        b"# TYPE milan_exporter_build_info gauge\nmilan_exporter_build_info{version=\"4.0.0\"} 1\n")
class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)
    def log_message(self, *args):
        pass
class Server(http.server.HTTPServer):
    address_family = socket.AF_INET6
Server(("::", 9101), Page).serve_forever()
' 2>> "$W/exporter.log" &
	EXPORTER=$!
}

stop_exporter() {
	kill "$EXPORTER"
	wait "$EXPORTER" || true
}

# start_launcher: in the computer's namespace and a mount namespace of its
# own; nsenter, unshare and sh exec, so $! is the launcher itself
start_launcher() {
	: > "$LOG"
	entry=$(sysfs_entry "$1")
	nsenter --net=/proc/$KEEP/ns/net unshare -m --propagation private sh -c \
		"mount -t tmpfs none /sys/class/net && $entry && exec $W/milan-telemetry -kit $KIT -data $W/state" \
		>> "$LOG" 2>&1 &
	LAUNCHER=$!
}

# replug NAME: the adapter remade as NAME, the launcher's sysfs with it
replug() {
	ip link del usbx
	plug "$1"
	nsenter --mount=/proc/$LAUNCHER/ns/mnt sh -c "$(sysfs_entry "$1")"
}

stop_launcher() {
	kill -TERM "$LAUNCHER"
	wait "$LAUNCHER" || true
}

# wait_log TEXT SECONDS [COUNT]: until the launcher logged TEXT COUNT times
wait_log() {
	i=0
	until [ "$(grep -c "$1" "$LOG")" -ge "${3:-1}" ]; do
		i=$((i + 1))
		[ $i -le $(($2 * 5)) ] || { cat "$LOG"; fail "no '$1' in the launcher's log"; }
		sleep 0.2
	done
}

# query PROMQL: through Prometheus's API, with this start's password
password() { cat "$W/state/prometheus.password"; }
query() {
	host curl -s -u "milan:$(password)" -G --data-urlencode "query=$1" http://127.0.0.1:9090/api/v1/query
}
code() { host curl -s -o /dev/null -w '%{http_code}' "$@"; }
results() { grep -o '"metric"' | wc -l; }

# fresh_up SECONDS [ALIAS]: one scrape of the board, up 1, taken after now.
# The cutoff is a number and the time the sample's own: timestamp() of a
# comparison is the query's time, so timestamp(up == 1) passed on an old sample.
fresh_up() {
	since=$(date +%s)
	alias=${2:-pocketbeagle2-1}
	i=0
	until [ "$(query "(timestamp(up) > $since) and (up == 1)" | results)" = 1 ]; do
		i=$((i + 1))
		[ $i -le "$1" ] || { query up; fail "no fresh scrape within $1 s"; }
		sleep 1
	done
	query "(timestamp(up) > $since) and (up == 1)" | grep "\"board\":\"$alias\"" |
		grep -q "\"instance\":\"$alias\"" || { query up; fail "the fresh scrape is not $alias's"; }
}

sh "$ROOT/milan-linux/telemetry/tests/make-fixture-root.sh" "$W/root" > /dev/null
"$BUILD/fixture-blocks" $SHM fresh
printf 'netnsToken-1\n' > "$W/token"
chmod 600 "$W/token"
plug usbh
start_exporter

# 1. no token in the settings: the launcher names the adapter's MAC to set
start_launcher usbh
wait_log "wants a token" 240
grep -q "\"$HOST_MAC\"" "$LOG" || fail "the token hint does not name the adapter's MAC"
say "ok  no token: the hint names the adapter"
stop_launcher

# 2. a token in a file others may read is refused
printf '{"tokens": {"%s": "netnsToken-1"}}\n' $HOST_MAC > "$W/state/settings.json"
chmod 644 "$W/state/settings.json"
start_launcher usbh
wait "$LAUNCHER" && fail "started with a 0644 token file"
grep -q "chmod 600" "$LOG" || fail "no chmod hint"
say "ok  a 0644 token file is refused"
chmod 600 "$W/state/settings.json"

# 3. a late start: the launcher first, the exporter later; then scraped
# through the relay, read through Grafana
stop_exporter
start_launcher usbh
wait_log "is the board's diagnostics switch on" 240
start_exporter
wait_log "served on 127.0.0.1" 30
fresh_up 30
query milan_exporter_build_info | grep -q '"board":"pocketbeagle2-1"' || fail "no build info with the alias"
port=$(sed -n 's/.*served on 127.0.0.1:\([0-9]*\).*/\1/p' "$LOG" | tail -1)
relay=http://127.0.0.1:$port
[ "$(code -X POST $relay/metrics)" = 405 ] || fail "the relay took a POST"
[ "$(code "$relay/metrics?x=1")" = 400 ] || fail "the relay took a query"
[ "$(code $relay/)" = 404 ] || fail "the relay took another path"
[ "$(code -H "Host: rebind.example:$port" $relay/metrics)" = 421 ] || fail "the relay took another host"
host curl -s 'http://127.0.0.1:3000/api/datasources/proxy/uid/milan-prometheus/api/v1/query?query=up' |
	grep -q '"pocketbeagle2-1"' || fail "Grafana's datasource does not see the board"
[ "$(code -H 'Host: rebind.example:3000' http://127.0.0.1:3000/api/search)" = 301 ] || fail "Grafana took another host"
api='http://127.0.0.1:9090/api/v1/query?query=up'
[ "$(code $api)" = 401 ] || fail "Prometheus answered without its password"
[ "$(code -u milan:wrong $api)" = 401 ] || fail "Prometheus took a wrong password"
say "ok  a late start, scraped with the token, refusals at the relay, Grafana on 127.0.0.1 only, Prometheus behind its password"

# 4. the exporter stopped, then back: up 0 and the board's series gone, then
# a fresh scrape
stop_exporter
i=0
until query 'up == 0' | grep -q pocketbeagle2-1; do
	i=$((i + 1)); [ $i -le 20 ] || fail "up did not fall to 0"; sleep 1
done
[ "$(query milan_exporter_build_info | results)" = 0 ] || fail "the build series outlived the failed scrape"
start_exporter
fresh_up 30
say "ok  the exporter stopped: up 0, its series gone; back: up 1"

# 5. a fast replug under a new name, then under the same name (a board's
# reboot): each seen, then found again on the new adapter, and scraped
replug usbh2
wait_log "came back as adapter usbh2" 30
wait_log "found on adapter usbh2" 60
fresh_up 30
replug usbh2
wait_log "came back as adapter usbh2" 30 2
wait_log "found on adapter usbh2" 30 2
fresh_up 30
grep -q "invalid argument" "$LOG" && fail "a dial went to the old adapter"
say "ok  replugs, under a new name and the same one: a fresh scrape each"

# 6. the board's IPv4 address in the settings: still one target, one alias
stop_launcher
printf '{"tokens": {"%s": "netnsToken-1"}, "boards": [{"adapter": "%s", "address": "%s"}]}\n' \
	$HOST_MAC $HOST_MAC $BOARD_V4 > "$W/state/settings.json"
start_launcher usbh2
wait_log "served on 127.0.0.1" 60
fresh_up 30
[ "$(grep -c 'served on' "$LOG")" = 1 ] || fail "two relays for one board"
query 'count(up)' | grep -q '"value":\[[0-9.]*,"1"\]' || { query up; fail "not one target"; }
host curl -s 'http://127.0.0.1:3000/api/datasources/proxy/uid/milan-prometheus/api/v1/query?query=up' |
	grep -q '"pocketbeagle2-1"' || fail "Grafana's datasource lost Prometheus at the new start's password"
say "ok  a settings address replaces the computed one: one target, one alias; Grafana has the new password"

# 7. an exporter of before 4.1.0, on a board never seen: its page's "board"
# label is no model, so the alias is board-1, and Prometheus keeps the page's
# label as exported_board; today's exporter then gives the model's alias
stop_launcher
old=$(password)
stop_exporter
rm "$W/state/aliases.json"
printf '{"tokens": {"%s": "netnsToken-1"}}\n' $HOST_MAC > "$W/state/settings.json"
start_legacy
start_launcher usbh2
wait_log "board board-1: found on" 60
fresh_up 30 board-1
query board_build_info | grep '"board":"board-1"' | grep -q '"exported_board":"sk-am62b"' ||
	{ query board_build_info; fail "the old page's board label was not kept apart"; }
[ "$(code -u "milan:$old" $api)" = 401 ] || fail "the previous start's password still opens Prometheus"
stop_launcher
stop_exporter
start_exporter
start_launcher usbh2
wait_log "board pocketbeagle2-1: found on" 60
fresh_up 30
say "ok  an old exporter's page: alias board-1, its label as exported_board; today's exporter: its model's alias"

# 8. SIGTERM leaves nothing running
stop_launcher
sleep 1
pgrep -f "$W/state/opt/" > /dev/null && fail "a child outlived the launcher"
say "ok  SIGTERM stops everything"
say PASS
