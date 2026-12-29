#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The pinned Go toolchain (host/telemetry/go.pin): prints its GOROOT, an
# absolute folder of the tool cache that holds the official release, fetched
# once from go.dev and checked against its pinned sha256.
# No other Go is ever taken, not even one of that version on PATH: what runs
# is the archive the pin names. Without it, it fails and says why.
#
# Callers run its bin/go and bin/gofmt by path, in an environment of their own
# (env -i): GOROOT=<that folder>, GOTOOLCHAIN=local, GOENV=off and their own
# GOFLAGS. No Go setting of the caller's, exported or saved by go env -w, can
# then choose another release's compiler or switch to one.
#
# usage: tools/go-toolchain.sh
#   KL_GO_CACHE  the tool cache; by default $RUNNER_TOOL_CACHE/kl-bsp-go on a
#                CI runner, which outlives each job's HOME, else
#                ${XDG_CACHE_HOME:-~/.cache}/kl-bsp/go
#   KL_GO_FETCH  0: never fetch; fail when Go is not in the cache
#   KL_GO_PIN    another pin file (the tests' own)
# Exit 0 = the folder printed, 1 = no pinned Go.

set -eu
pin=${KL_GO_PIN:-$(cd "$(dirname "$0")/.." && pwd)/host/telemetry/go.pin}

# The pin is data, KEY=VALUE, never run: one value, or nothing.
pinned() { sed -n "s/^$1=\([0-9a-f.]*\)\$/\1/p" "$pin"; }
GO_VERSION=$(pinned GO_VERSION)

fail() {
	echo "go-toolchain: $*" >&2
	echo "go-toolchain: the telemetry launcher's checks need Go ${GO_VERSION:-?}, pinned in host/telemetry/go.pin:" \
		"let tools/go-toolchain.sh fetch it from go.dev, or fill its cache (host/telemetry/README.md)" >&2
	exit 1
}

[ -n "$GO_VERSION" ] || fail "$pin pins no GO_VERSION"
[ "$(uname -s)" = Linux ] || fail "no pinned archive for $(uname -s)"
case $(uname -m) in
x86_64) arch=amd64 sum=$(pinned GO_SHA256_AMD64) ;;
aarch64 | arm64) arch=arm64 sum=$(pinned GO_SHA256_ARM64) ;;
*) fail "no pinned archive for $(uname -m)" ;;
esac
[ -n "$sum" ] || fail "$pin pins no sha256 for linux-$arch"

if [ -n "${KL_GO_CACHE:-}" ]; then
	cache=$KL_GO_CACHE
elif [ -n "${RUNNER_TOOL_CACHE:-}" ]; then
	cache=$RUNNER_TOOL_CACHE/kl-bsp-go
elif [ -n "${XDG_CACHE_HOME:-}${HOME:-}" ]; then
	cache=${XDG_CACHE_HOME:-$HOME/.cache}/kl-bsp/go
else
	fail "no tool cache: set KL_GO_CACHE, RUNNER_TOOL_CACHE, XDG_CACHE_HOME or HOME"
fi
# absolute: the caller may change folders before it runs what this prints
case $cache in
/*) ;;
*) cache=$PWD/$cache ;;
esac
entry=$cache/go$GO_VERSION.linux-$arch
root=$entry/go

# True when the GOROOT holds a go and a gofmt, and that go, run as the callers
# run it, is the pinned release: a folder with no gofmt is not a toolchain.
pinned_in() {
	[ -x "$1/bin/go" ] && [ -x "$1/bin/gofmt" ] &&
		[ "$(env -i PATH="$PATH" GOROOT="$1" GOTOOLCHAIN=local GOENV=off GOFLAGS= \
			"$1/bin/go" env GOVERSION 2>/dev/null || :)" = "go$GO_VERSION" ]
}

if pinned_in "$root"; then
	echo "$root"
	exit 0
fi

url=https://go.dev/dl/go$GO_VERSION.linux-$arch.tar.gz
[ "${KL_GO_FETCH:-1}" != 0 ] || fail "not in $cache, and KL_GO_FETCH=0 forbids fetching $url"
command -v flock >/dev/null || fail "flock (util-linux) is needed to fill the tool cache $cache"

# Each fetch works in a folder of its own, fetch.PID.*, in the helper's own
# .kl-go-tmp: nothing else of the cache is written, and no lock is held, so a
# stalled transfer holds up no other job.
tmp=$cache/.kl-go-tmp
mkdir -p "$tmp" || fail "cannot write in the tool cache $cache"
# What a killed fetch left: only those folders, and only an hour old, far
# beyond the longest a live one takes (curl's --max-time, then unpacking).
find "$tmp" -mindepth 1 -maxdepth 1 -type d -name 'fetch.*' -mmin +60 -exec rm -rf {} + || :
work=$(mktemp -d "$tmp/fetch.$$.XXXXXX") || fail "cannot write in the tool cache $cache"
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM

echo "go-toolchain: fetching Go $GO_VERSION from $url into $cache (sha256 pinned in host/telemetry/go.pin;" \
	"KL_GO_FETCH=0 forbids it)" >&2
# Bounded: 20 s to connect, 5 minutes in all, and below 1 KB/s for 30 s is a
# stall. Not on the caller's stdout: a curl that outlived this shell would
# hold it, and the caller would wait for it.
curl --fail --silent --show-error --location --connect-timeout 20 --max-time 300 \
	--speed-limit 1024 --speed-time 30 -o "$work/go.tar.gz" "$url" >/dev/null || fail "cannot fetch $url"
echo "$sum  $work/go.tar.gz" | sha256sum -c --status - || fail "$url does not match its sha256 in $pin"
mkdir "$work/entry"
tar -C "$work/entry" -xzf "$work/go.tar.gz" || fail "cannot unpack $url"
pinned_in "$work/entry/go" || fail "$url holds no go $GO_VERSION with its gofmt"

# Only the rename is under the lock, a file of the helper's own. Another job
# may have placed the entry meanwhile: it is kept, and this copy goes with the
# work folder. A broken entry is set aside into the work folder first.
exec 9>>"$tmp/lock" || fail "cannot write in the tool cache $cache"
flock -w 60 9 || fail "the tool cache $cache stayed locked for a minute"
if ! pinned_in "$root" 9>&-; then
	[ ! -e "$entry" ] || mv -T "$entry" "$work/broken"
	mv -T "$work/entry" "$entry" || fail "cannot put the toolchain in $entry"
fi
echo "$root"
