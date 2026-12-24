#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The pinned Go toolchain (host/telemetry/go.pin): prints its bin folder, an
# absolute one that holds both its go and its gofmt.
# A go of exactly that version on PATH is taken, with its own GOROOT's bin.
# Otherwise a tool cache entry is taken, or the official archive is fetched
# into the cache once, checked against its pinned sha256 and unpacked there.
# Without either, it fails and says why: a check never runs without Go.
#
# Every go it runs runs with GOTOOLCHAIN=local, no inherited GOROOT and
# GOENV=off: a go of another release would otherwise switch to, or download,
# the one asked for and report it, and a GOROOT from the caller or saved by
# go env -w would take another release's compiler.
#
# usage: tools/go-toolchain.sh
#   KL_GO_CACHE  the tool cache; by default $RUNNER_TOOL_CACHE/kl-bsp-go on a
#                CI runner, which outlives each job's HOME, else
#                ${XDG_CACHE_HOME:-~/.cache}/kl-bsp/go
#   KL_GO_FETCH  0: never fetch; fail when Go is neither on PATH nor cached
#   KL_GO_PIN    another pin file (the tests' own)
# Exit 0 = the folder printed, 1 = no pinned Go.

set -eu
export GOTOOLCHAIN=local GOENV=off
unset GOROOT
pin=${KL_GO_PIN:-$(cd "$(dirname "$0")/.." && pwd)/host/telemetry/go.pin}

# The pin is data, KEY=VALUE, never run: one value, or nothing.
pinned() { sed -n "s/^$1=\([0-9a-f.]*\)\$/\1/p" "$pin"; }
GO_VERSION=$(pinned GO_VERSION)

fail() {
	echo "go-toolchain: $*" >&2
	echo "go-toolchain: the telemetry launcher's checks need Go ${GO_VERSION:-?}: put it on PATH, or let" \
		"tools/go-toolchain.sh fetch it from go.dev (pinned in host/telemetry/go.pin)" >&2
	exit 1
}

[ -n "$GO_VERSION" ] || fail "$pin pins no GO_VERSION"

# True when the bin folder holds a go and a gofmt, and that go is the pinned
# release: a folder with no gofmt would leave a later one on PATH to run.
pinned_in() {
	[ -x "$1/go" ] && [ -x "$1/gofmt" ] && [ "$("$1/go" env GOVERSION 2>/dev/null || :)" = "go$GO_VERSION" ]
}

# A go on PATH, by its own GOROOT: the folder on PATH may be links to it.
on_path=$(command -v go 2>/dev/null || :)
if [ -n "$on_path" ]; then
	root=$("$on_path" env GOROOT 2>/dev/null || :)
	if [ -n "$root" ] && pinned_in "$root/bin"; then
		echo "$root/bin"
		exit 0
	fi
fi

[ "$(uname -s)" = Linux ] || fail "no pinned archive for $(uname -s)"
case $(uname -m) in
x86_64) arch=amd64 sum=$(pinned GO_SHA256_AMD64) ;;
aarch64 | arm64) arch=arm64 sum=$(pinned GO_SHA256_ARM64) ;;
*) fail "no pinned archive for $(uname -m)" ;;
esac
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
dir=$cache/go$GO_VERSION.linux-$arch
if pinned_in "$dir/go/bin"; then
	echo "$dir/go/bin"
	exit 0
fi

url=https://go.dev/dl/go$GO_VERSION.linux-$arch.tar.gz
[ "${KL_GO_FETCH:-1}" != 0 ] || fail "not on PATH, not in $cache, and KL_GO_FETCH=0 forbids fetching $url"
command -v flock >/dev/null || fail "flock (util-linux) is needed to fill the tool cache $cache"
mkdir -p "$cache" || fail "cannot make the tool cache $cache"

# One fetch at a time per cache: the others wait, then find the entry made.
# The lock is a file of its own, never inside an entry that may be replaced;
# only this shell holds it (9>&- for every command it starts), so it goes
# when the shell goes, even if a command lives on.
exec 9>>"$cache/.kl-bsp-go.lock" || fail "cannot write in the tool cache $cache"
flock -w 900 9 || fail "the tool cache $cache stayed locked for 15 minutes"
if pinned_in "$dir/go/bin" 9>&-; then
	echo "$dir/go/bin"
	exit 0
fi
# The stages are this helper's alone, in a folder of their own: what a fetch
# that was killed left there goes, and nothing else of the cache. Under the
# lock no other fetch is running.
stages=$cache/.kl-bsp-go-staging
rm -rf "$stages"
mkdir "$stages" && work=$(mktemp -d "$stages/XXXXXX") || fail "cannot write in the tool cache $cache"
fetching=
trap 'rm -rf "$work"' EXIT
trap '[ -z "$fetching" ] || kill "$fetching" 2>/dev/null; exit 1' HUP INT TERM
echo "go-toolchain: fetching Go $GO_VERSION from $url into $cache (sha256 pinned in host/telemetry/go.pin;" \
	"KL_GO_FETCH=0 forbids it)" >&2
# In the background, so a signal ends the wait at once and the trap ends curl;
# each try is bounded, and all of them end before another job stops waiting.
# Not on the caller's stdout: a curl that outlived this shell would hold it.
curl -fsSL --connect-timeout 30 --max-time 240 --retry 2 -o "$work/go.tar.gz" "$url" >/dev/null 9>&- &
fetching=$!
wait "$fetching" || fail "cannot fetch $url"
fetching=
echo "$sum  $work/go.tar.gz" | sha256sum -c --status - || fail "$url does not match its sha256 in $pin"
mkdir "$work/entry"
tar -C "$work/entry" -xzf "$work/go.tar.gz" 9>&- || fail "cannot unpack $url"
pinned_in "$work/entry/go/bin" 9>&- || fail "$url holds no go $GO_VERSION with its gofmt"
# a broken entry is set aside, removed with the work folder, and the new one
# renamed in: under the lock no other job places one, and no job runs from an
# entry that was not the pinned release
[ ! -e "$dir" ] || mv -T "$dir" "$work/broken"
mv -T "$work/entry" "$dir" || fail "cannot put the toolchain in $dir"
echo "$dir/go/bin"
