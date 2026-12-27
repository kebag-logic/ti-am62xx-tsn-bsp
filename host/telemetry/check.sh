#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# The host kit's checks. The launcher: gofmt, go vet, then go test with the
# race detector where cgo is on. Go's caches go to WORKDIR (default: a new
# temporary folder). The Go is the pinned one, go.pin, that
# tools/go-toolchain.sh finds or fetches: without it this fails, never skips.
# The dashboards: the rules of dashboards/README.md (check_dashboards.py, and its
# own tests), against the families a page of the merged exporter declares:
# exporter_page.py builds it from milan-linux/telemetry with a C compiler.
# The archives of pack.sh: what is in them, and what must not be.
# The trace files: trace/media-trace.py on rings made for it.
#
# usage: host/telemetry/check.sh [WORKDIR]      (tools/local-ci.sh runs it)
# Exit 0 = pass, 1 = fail.

set -eu
if [ -n "${1:-}" ]; then
	# the caller's folder, as the caller named it: resolved before the cd below
	mkdir -p "$1"
	W=$(cd "$1" && pwd)
else
	W=$(mktemp -d "${TMPDIR:-/tmp}/telemetry-launcher.XXXXXX")
	# Go marks its module cache read-only; only this script's own folder goes
	trap 'chmod -R u+w "$W" 2>/dev/null; rm -rf "$W"' EXIT
fi
# before the cd: the helper's path is the caller's, and so is a relative KL_GO_CACHE, for pack.sh too
caller=$(pwd)
kit=$(cd "$(dirname "$0")" && pwd)
root=$(sh "$(dirname "$0")/../../tools/go-toolchain.sh") || exit 1
go=$root/bin/go
cd "$kit/launcher"

# The pinned tools run by path in an environment of their own, so no Go
# setting of the caller's (GOROOT, GOTOOLCHAIN, GOFLAGS, CGO_*, or one saved by
# go env -w) takes part: PATH stays for the C compiler that cgo runs.
# The one dependency, x/crypto's bcrypt, is in vendor/: -mod=vendor builds
# from it and checks it against go.mod, and GOPROXY=off keeps the network out.
pinned() {
	env -i PATH="$PATH" TMPDIR="${TMPDIR:-/tmp}" GOROOT="$root" GOTOOLCHAIN=local GOENV=off \
		GOFLAGS=-mod=vendor GOPROXY=off GOCACHE="$W/cache" GOPATH="$W/path" "$@"
}

# vendor/ is x/crypto's code as published: only the launcher's own is checked
# (the launcher's file names hold no spaces)
unformatted=$(pinned "$root/bin/gofmt" -l $(find . -path ./vendor -prune -o -name '*.go' -print))
if [ -n "$unformatted" ]; then
	echo "telemetry launcher: not gofmt-formatted: $unformatted" >&2
	exit 1
fi
pinned "$go" vet ./...
for os in darwin windows; do
	pinned GOOS=$os "$go" vet ./...
done
# the race detector needs cgo; without it the tests run plain
race=
[ "$(pinned "$go" env CGO_ENABLED)" != 1 ] || race=-race
pinned "$go" test $race -count=1 ./...
echo "telemetry launcher: gofmt, vet (linux, darwin, windows) and tests passed${race:+ with the race detector}"
# the archives for a trial: the launcher and the kit's files, and never
# Prometheus or Grafana, which only the user's own download may bring
(cd "$caller" && sh "$kit/pack.sh" check "$W/kits" windows/amd64 darwin/arm64) > "$W/kits.sums"
(cd "$W/kits" && sha256sum --quiet -c "$W/kits.sums")
for archive in "$W"/kits/*.zip; do
	python3 -I - "$archive" <<'EOF'
import re, sys, zipfile
names = [n.split("/", 1)[1] for n in zipfile.ZipFile(sys.argv[1]).namelist()]
missing = {"TRIAL.md", "LICENSE", "LICENSE.x-crypto", "versions.txt", "grafana.ini", "prometheus.yml",
           "dashboards/overview.json", "provisioning/datasources/milan.yaml"} - set(names)
programs = [n for n in names if re.fullmatch(r"(.*/)?(prometheus|promtool|grafana|grafana-server)(\.exe)?", n)]
launchers = [n for n in names if n in ("milan-telemetry", "milan-telemetry.exe")]
if missing or programs or len(launchers) != 1:
    sys.exit(f"{sys.argv[1]}: missing {sorted(missing)}, programs of others {programs}, launchers {launchers}")
EOF
done
echo "telemetry kits: a launcher and the kit's files, neither Prometheus nor Grafana"
python3 -I ../dashboards/test_check_dashboards.py
python3 -I ../dashboards/exporter_page.py "$W/exporter-page.prom"
python3 -I ../dashboards/check_dashboards.py --page "$W/exporter-page.prom"
python3 -I ../trace/test-media-trace.py
