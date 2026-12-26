#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# The kit end to end without a board, as an unprivileged user: optional, not
# in CI, since it needs the pinned Prometheus and Grafana.
#
# Two network namespaces joined by a veth pair: the board's runs the
# exporter's host build on fixtures, with a token, on usbx; the computer's
# runs the launcher on a fake sysfs that gives its end the board's USB IDs.
# It needs ip, unshare, nsenter, curl, GNU date and python3 (an older exporter's page, Prometheus's answers).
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
	# pw and old exported, as a caller's shell may have them: a variable of
	# the test that took a password would then hand it to every child, and
	# no_password's look at a child's environment shows it
	pw=caller old=caller TELEMETRY_NETNS_INSIDE=1 BUILD=$BUILD W=$W unshare -rnm --propagation private sh "$0"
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

# Each curl and nsenter run from here goes through a stand-in that first
# logs its arguments, for no_password to read
ARGS=$W/args.log
mkdir "$W/args"
for cmd in curl nsenter; do
	real=$(command -v $cmd) || { say "skipped: no $cmd"; exit 2; }
	printf '#!/bin/sh\nprintf "%%s\\n" "$*" >> "%s"\nexec "%s" "$@"\n' "$ARGS" "$real" > "$W/args/$cmd"
	chmod +x "$W/args/$cmd"
done
: > "$ARGS"
PATH=$W/args:$PATH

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
# own; nsenter, unshare and sh exec, so $! is the launcher itself. The last
# start's password is looked for first, before its log is emptied.
# start_launcher ADAPTER [-trial]
start_launcher() {
	if [ -e "$W/state/prometheus.password" ]; then
		no_password "$(password)"
		cat "$W/state/prometheus.password" >> "$W/passwords"
	fi
	: > "$LOG"
	entry=$(sysfs_entry "$1")
	nsenter --net=/proc/$KEEP/ns/net unshare -m --propagation private sh -c \
		"mount -t tmpfs none /sys/class/net && $entry && exec $W/milan-telemetry -kit $KIT -data $W/state ${2:-}" \
		>> "$LOG" 2>&1 &
	LAUNCHER=$!
}

# replug NAME: the adapter remade as NAME, the launcher's sysfs with it
replug() {
	ip link del usbx
	plug "$1"
	nsenter --mount=/proc/$LAUNCHER/ns/mnt sh -c "$(sysfs_entry "$1")"
}

# stop_launcher [SIGNAL]: every start that ran is checked first, while its
# stack runs
stop_launcher() {
	no_password_in_children
	kill "-${1:-TERM}" "$LAUNCHER"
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

# as_milan PASSWORD: curl's config for Prometheus's user, for curl -K - to
# read on its input. printf is the shell's own, so the password is in no
# process's arguments, where any user of the computer can read it.
password() { cat "$W/state/prometheus.password"; }
as_milan() { printf 'user = "milan:%s"\n' "$1"; }

# query PROMQL: through Prometheus's API, with this start's password
query() {
	as_milan "$(password)" |
		host curl -sSf -K - -G --data-urlencode "query=$1" http://127.0.0.1:9090/api/v1/query
}
code() { host curl -s -o /dev/null -w '%{http_code}' "$@"; }

# answer gone|fresh [ALIAS]: whether the Prometheus answer on the input is a
# vector of no series (gone), or of exactly one, ALIAS's by both its board and
# instance labels (fresh). An error, a page that is no JSON or no answer at
# all (a refused password, a stopped Prometheus) is neither; so is a result
# that is no list, though no series is in it.
answer() {
	python3 -c '
import json, sys
mode, alias = sys.argv[1], sys.argv[2]
try:
    a = json.load(sys.stdin)
    result = a["data"]["result"]
    vector = a["status"] == "success" and a["data"]["resultType"] == "vector" and isinstance(result, list)
    series = [s["metric"] for s in result] if vector else []
except (ValueError, KeyError, TypeError):
    sys.exit(1)
if mode == "gone":
    sys.exit(0 if vector and series == [] else 1)
one = len(series) == 1 and series[0].get("board") == alias and series[0].get("instance") == alias
sys.exit(0 if vector and one else 1)
' "$1" "${2:-}"
}

# polled gone|fresh ALIAS PROMQL: answer on the query's one answer, only if
# curl took all of it. In a pipe the shell keeps the last status only, so a
# cut answer (curl's exit 18) that parsed would pass.
polled() {
	out=$(query "$3") || return 1
	printf '%s' "$out" | answer "$1" "$2"
}

# now: the time in seconds to the nanosecond; a sample's timestamp is to the
# millisecond, so a cutoff in whole seconds let a sample up to 1 s old pass
now() {
	t=$(date +%s.%N)
	case $t in *.[0-9][0-9][0-9]*) echo "$t" ;; *) fail "date gives no fraction of a second: $t" ;; esac
}

# fresh_expr CUTOFF: the board's scrapes with up 1 taken after CUTOFF. The
# time is the sample's own: timestamp() of a comparison is the query's time,
# so timestamp(up == 1) passed on an old sample.
fresh_expr() { echo "(timestamp(up) > $1) and (up == 1)"; }

# fresh_up SECONDS [ALIAS]: one scrape of ALIAS's, up 1, taken after now
fresh_up() {
	since=$(now)
	alias=${2:-pocketbeagle2-1}
	i=0
	until polled fresh "$alias" "$(fresh_expr "$since")"; do
		i=$((i + 1))
		[ $i -le "$1" ] || { query up; fail "no fresh scrape of $alias within $1 s"; }
		sleep 1
	done
}

# no_password PASSWORD: in no argument of a curl or an nsenter, nor in any
# log (the launcher's, the exporter's, and every file in the stack's logs
# folder, which each start appends to and Grafana may rotate), nor in the
# environment a child gets. The password stays in $1: a variable of ours
# may be one the caller exported, and every later child would inherit it.
no_password() {
	[ -n "$1" ] || fail "no password to look for"
	for f in prometheus grafana; do [ -r "$W/state/logs/$f.log" ] || fail "no $f.log in $W/state/logs"; done
	for f in "$ARGS" "$LOG" "$W/exporter.log" "$W"/state/logs/*; do [ -r "$f" ] || fail "no $f to read"; done
	env > "$W/env"
	if printf '%s\n' "$1" | grep -qFf - "$ARGS" "$LOG" "$W/exporter.log" "$W"/state/logs/* "$W/env"; then
		fail "a password reached a command's arguments, a log or a child's environment"
	fi
}

# descendants PID: PID and every process under it
descendants() {
	echo "$1"
	for child in $(pgrep -P "$1"); do descendants "$child"; done
}

# no_password_in_children: no password of any start so far in the
# environment of the launcher or of any process under it, but its one
# Grafana server's: its datasource takes the password from there (stack.go).
# Each look is counted in $W/checked: one that read none fails.
no_password_in_children() {
	cat "$W/state/prometheus.password" >> "$W/passwords"
	grafana=$(readlink -f "$W"/state/opt/grafana-*/bin/grafana)   # as /proc/PID/exe names it
	prometheus=$(readlink -f "$W"/state/opt/prometheus-*/prometheus)
	server=
	for pid in $(pgrep -P "$LAUNCHER"); do
		if [ "$(readlink "/proc/$pid/exe")" = "$grafana" ]; then server="$server $pid"; fi
	done
	set -- $server
	[ $# -eq 1 ] || fail "not one Grafana server under the launcher:$server"
	server=$1 checked=0 saw=
	for pid in $(descendants "$LAUNCHER"); do
		[ "$pid" != "$server" ] || continue
		if ! exe=$(readlink "/proc/$pid/exe"); then
			[ ! -e "/proc/$pid" ] || fail "cannot read the executable of pid $pid"
			continue                            # gone since the list
		fi
		rc=0
		grep -qaFf "$W/passwords" "/proc/$pid/environ" 2> /dev/null || rc=$?
		case $rc in
		0) fail "a password in the environment of $(basename "$exe") (pid $pid)" ;;
		1) checked=$((checked + 1)) saw="$saw $exe" ;;
		*) [ ! -e "/proc/$pid" ] || fail "cannot read the environment of $(basename "$exe") (pid $pid)" ;;
		esac
	done
	[ "$checked" -gt 0 ] || fail "no environment read under the launcher"
	case "$saw " in *" $prometheus "*) ;; *) fail "no Prometheus read under the launcher:$saw" ;; esac
	echo "$checked" >> "$W/checked"
}

# answer_case pass|fail MODE ALIAS TEXT WHAT: answer's verdict on TEXT
answer_case() {
	if printf '%s' "$4" | answer "$2" "$3"; then got=pass; else got=fail; fi
	[ "$got" = "$1" ] || fail "answer $2 on $5: $got, not $1"
}

# series BOARD INSTANCE: one series of up, as Prometheus's API gives it
series() { printf '{"metric":{"__name__":"up","board":"%s","instance":"%s","job":"milan"},"value":[14,"1"]}' "$1" "$2"; }

# check_answer: answer on canned answers, each way a poll can mislead
check_answer() {
	a=pocketbeagle2-1
	vector='{"status":"success","data":{"resultType":"vector","result":['
	answer_case pass gone $a "$vector]}}" "no series"
	answer_case fail gone $a "$vector$(series $a $a)]}}" "one series"
	answer_case fail gone $a 'Unauthorized' "a refused password's page"
	answer_case fail gone $a '' "no answer (curl could not connect)"
	answer_case fail gone $a '{"status":"error","errorType":"bad_data","error":"parse error"}' "an error"
	answer_case fail gone $a '{"status":"success","data":{"resultType":"matrix","result":[]}}' "a matrix"
	answer_case fail gone $a '{"status":"success","data":{"resultType":"vector","result":{}}}' "a result that is no list"
	answer_case pass fresh $a "$vector$(series $a $a)]}}" "the board's one series"
	answer_case fail fresh $a "$vector]}}" "no series"
	answer_case fail fresh $a "$vector$(series board-1 board-1)]}}" "another board's"
	answer_case fail fresh $a "$vector$(series $a board-1),$(series board-1 $a)]}}" "the labels split over two"
	answer_case fail fresh $a "$vector$(series $a $a),$(series $a $a)]}}" "two series"
	answer_case fail fresh $a 'Unauthorized' "a refused password's page"
	answer_case fail fresh $a '' "no answer"
	polled_case gone "$vector]}}"
	polled_case fresh "$vector$(series $a $a)]}}"
}

# polled_case MODE TEXT: a query that printed TEXT, an answer MODE passes, but
# whose curl failed (exit 18: fewer bytes than its Content-Length) is no answer
polled_case() {
	text=$2   # in the stand-ins below, $2 is their own argument's
	(query() { printf '%s' "$text"; }; polled "$1" pocketbeagle2-1 up) || fail "polled $1 refused a whole answer"
	if (query() { printf '%s' "$text"; return 18; }; polled "$1" pocketbeagle2-1 up); then
		fail "polled $1 passed a query whose curl failed"
	fi
}

# first_fresh_query: the first query fresh_up sends with the clock at
# 12.734 s. date reads that one time in any format, so a cutoff cut to whole
# seconds gives 12.
first_fresh_query() {
	(
		date() { command date -d @12.734 "$@"; }
		polled() { printf '%s\n' "$3"; }
		fresh_up 1
	)
}

# check_fresh_expr: fresh_up's cutoff on a fixed clock, in the pinned
# promtool. A scrape at 12.2 s and a cutoff at 12.734 s, in the same second:
# the scrape is old. One at 13.0 s is fresh. Without evaluation_interval,
# promtool loads the samples only up to its 1 min steps.
check_fresh_expr() {
	set -- "$W"/state/opt/prometheus-*/promtool
	[ $# -eq 1 ] && [ -x "$1" ] || fail "not one pinned promtool in $W/state/opt"
	expr=$(first_fresh_query)
	[ -n "$expr" ] || fail "fresh_up sent no query"
	cat > "$W/fresh.yml" << EOF
rule_files: []
evaluation_interval: 1s
tests:
  - interval: 100ms
    input_series:
      - series: 'up{job="milan",board="pocketbeagle2-1",instance="pocketbeagle2-1"}'
        values: '_x122 1'
    promql_expr_test:
      - expr: '$expr'
        eval_time: 14s
        exp_samples: []
  - interval: 100ms
    input_series:
      - series: 'up{job="milan",board="pocketbeagle2-1",instance="pocketbeagle2-1"}'
        values: '_x122 1 _x7 1'
    promql_expr_test:
      - expr: '$expr'
        eval_time: 14s
        exp_samples:
          - labels: '{board="pocketbeagle2-1",instance="pocketbeagle2-1",job="milan"}'
            value: 13
EOF
	"$1" test rules "$W/fresh.yml" > "$W/promtool.log" 2>&1 || { cat "$W/promtool.log"; fail "fresh_expr on a fixed clock"; }
}

# 0. the checks' own checks, before they judge the kit
check_answer
check_fresh_expr
say "ok  the checks: a failed or cut query is no answer, a fresh scrape is one series with both labels, fresh_up's same-second cutoff is old"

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
[ "$(code -H 'Host: rebind.example:9090' $api)" = 401 ] || fail "Prometheus answered another host without its password"
[ "$(as_milan wrong | code -K - $api)" = 401 ] || fail "Prometheus took a wrong password"
[ "$(as_milan "$(password)" | code -K - $api)" = 200 ] || fail "Prometheus refused its password"
grep -q -- '-K -' "$ARGS" || fail "the argument log saw no curl with its config on its input"
no_password "$(password)"
say "ok  a late start, scraped with the token, refusals at the relay, Grafana on 127.0.0.1 only, Prometheus behind its password"

# 4. the exporter stopped, then back: up 0 and the board's series gone, then
# a fresh scrape
stop_exporter
i=0
until query 'up == 0' | grep -q pocketbeagle2-1; do
	i=$((i + 1)); [ $i -le 20 ] || fail "up did not fall to 0"; sleep 1
done
polled gone "" milan_exporter_build_info || fail "the build series outlived the failed scrape"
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
cp "$W/state/prometheus.password" "$W/old.password"   # a file, not a variable: see no_password
stop_exporter
rm "$W/state/aliases.json"
printf '{"tokens": {"%s": "netnsToken-1"}}\n' $HOST_MAC > "$W/state/settings.json"
start_legacy
start_launcher usbh2
wait_log "board board-1: found on" 60
fresh_up 30 board-1
query board_build_info | grep '"board":"board-1"' | grep -q '"exported_board":"sk-am62b"' ||
	{ query board_build_info; fail "the old page's board label was not kept apart"; }
[ "$(as_milan "$(cat "$W/old.password")" | code -K - $api)" = 401 ] || fail "the previous start's password still opens Prometheus"
stop_launcher
stop_exporter
start_exporter
: > "$W/state/made-by-the-trial"   # a trial takes its own folder only: this one is now
start_launcher usbh2 -trial
wait_log "board pocketbeagle2-1: found on" 60
fresh_up 30
say "ok  an old exporter's page: alias board-1, its label as exported_board; today's exporter: its model's alias"

# 8. the end leaves nothing running, here by SIGHUP, as when a terminal's
# window is closed. That last start was a trial: its report tells the whole
# run, and names no adapter, address, folder or computer
stop_launcher HUP
sleep 1
set -- "$W"/state/trial-report-*.txt
[ $# -eq 1 ] && [ -f "$1" ] || fail "not one report: $*"
report=$1
grep -qxF "The trial's report, the one file to send: $report" "$LOG" || fail "the last start does not name its report"
for want in "programs: installed" "programs: running" "adapter 1: USB 1d6b:0104" "board 1: found on adapter 1" "board 1: left, [1-9][0-9]* pages served" "end: stopped as asked"; do
	grep -q "$want" "$report" || { cat "$report"; fail "the trial's report lacks '$want'"; }
done
for private in "$HOST_MAC" "$BOARD_MAC" "$BOARD_V4" "fe80" "$W" "$KIT" "$(uname -n)" usbh2 pocketbeagle2; do
	grep -qiF -- "$private" "$report" && { cat "$report"; fail "the trial's report names '$private'"; }
done
grep -qF -f "$W/state/prometheus.password" "$report" && fail "the trial's report holds the password"
say "ok  a trial's report: the board, its pages and the end, no MAC, address, folder, computer, adapter or model name, nor the password"
pgrep -f "$W/state/opt/" > /dev/null && fail "a child outlived the launcher"
no_password "$(cat "$W/old.password")"
no_password "$(password)"
set -- $(cat "$W/checked")
[ $# -eq 5 ] || fail "not the 5 starts that ran checked:$*"
say "    environments read under each start's launcher: $*"
say "ok  SIGTERM and SIGHUP stop everything; at each start's end no password in a curl's or an nsenter's arguments, nor in any log, nor in the environment of a process under its launcher but its Grafana server"
say PASS
