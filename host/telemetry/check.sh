#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# The host kit's checks. The launcher: gofmt, go vet, then go test with the
# race detector where cgo is on. Go's caches go to WORKDIR (default: a new
# temporary folder), and the local toolchain is used, never a downloaded one.
# The dashboards: the rules of dashboards/README.md (check_dashboards.py, and its
# own tests), against the families a page of the merged exporter declares:
# exporter_page.py builds it from milan-linux/telemetry with a C compiler.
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
cd "$(dirname "$0")/launcher"
export GOCACHE="$W/cache" GOPATH="$W/path" GOTOOLCHAIN=local GOFLAGS=-mod=readonly
unformatted=$(gofmt -l .)
if [ -n "$unformatted" ]; then
	echo "telemetry launcher: not gofmt-formatted: $unformatted" >&2
	exit 1
fi
go vet ./...
for os in darwin windows; do
	GOOS=$os go vet ./...
done
# the race detector needs cgo; without it the tests run plain
race=
[ "$(go env CGO_ENABLED)" != 1 ] || race=-race
go test $race -count=1 ./...
echo "telemetry launcher: gofmt, vet (linux, darwin, windows) and tests passed${race:+ with the race detector}"
python3 -I ../dashboards/test_check_dashboards.py
python3 -I ../dashboards/exporter_page.py "$W/exporter-page.prom"
python3 -I ../dashboards/check_dashboards.py --page "$W/exporter-page.prom"
