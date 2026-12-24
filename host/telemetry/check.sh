#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# The telemetry launcher's checks: gofmt, go vet, then go test with the race
# detector where cgo is on. Go's caches go to WORKDIR (default: a new
# temporary folder). The Go is the pinned one, go.pin, that
# tools/go-toolchain.sh finds or fetches: without it this fails, never skips.
# Its go and gofmt are run by their absolute paths, with GOTOOLCHAIN=local, no
# inherited GOROOT and GOENV=off, so no other release's tools take part.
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
# before the cd: the helper's path is the caller's
gobin=$(sh "$(dirname "$0")/../../tools/go-toolchain.sh") || exit 1
go=$gobin/go
cd "$(dirname "$0")/launcher"
unset GOROOT
export GOCACHE="$W/cache" GOPATH="$W/path" GOTOOLCHAIN=local GOENV=off GOFLAGS=-mod=readonly
unformatted=$("$gobin/gofmt" -l .)
if [ -n "$unformatted" ]; then
	echo "telemetry launcher: not gofmt-formatted: $unformatted" >&2
	exit 1
fi
"$go" vet ./...
for os in darwin windows; do
	GOOS=$os "$go" vet ./...
done
# the race detector needs cgo; without it the tests run plain
race=
[ "$("$go" env CGO_ENABLED)" != 1 ] || race=-race
"$go" test $race -count=1 ./...
echo "telemetry launcher: gofmt, vet (linux, darwin, windows) and tests passed${race:+ with the race detector}"
