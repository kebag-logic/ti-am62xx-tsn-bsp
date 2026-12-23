#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# The telemetry launcher's checks: gofmt, go vet, then go test with the race
# detector where cgo is on. Go's caches go to WORKDIR (default: a new
# temporary folder), and the local toolchain is used, never a downloaded one.
#
# usage: host/telemetry/check.sh [WORKDIR]      (tools/local-ci.sh runs it)
# Exit 0 = pass, 1 = fail.

set -eu
cd "$(dirname "$0")/launcher"
W=${1:-$(mktemp -d "${TMPDIR:-/tmp}/telemetry-launcher.XXXXXX")}
mkdir -p "$W"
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
