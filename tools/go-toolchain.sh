#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The pinned Go toolchain (host/telemetry/go.pin): prints its bin folder.
# A go of exactly that version on PATH is taken as it is. Otherwise the
# official archive is fetched once into a tool cache, checked against its
# pinned sha256 and unpacked there; later runs take it from the cache.
# Without either, it fails and says why: a check never runs without Go.
#
# usage: tools/go-toolchain.sh
#   KL_GO_CACHE  the tool cache; by default $RUNNER_TOOL_CACHE/kl-bsp-go on a
#                CI runner, which outlives each job's HOME, else
#                ${XDG_CACHE_HOME:-~/.cache}/kl-bsp/go
#   KL_GO_PIN    another pin file (the tests' own)
# Exit 0 = the folder printed, 1 = no pinned Go.

set -eu
pin=${KL_GO_PIN:-$(cd "$(dirname "$0")/.." && pwd)/host/telemetry/go.pin}
. "$pin"

fail() {
	echo "go-toolchain: $*" >&2
	echo "go-toolchain: the telemetry launcher's checks need Go $GO_VERSION: put it on PATH, or let" \
		"tools/go-toolchain.sh fetch it from go.dev (pinned in host/telemetry/go.pin)" >&2
	exit 1
}

# the version a go binary reports, or nothing
version_of() { "$1" env GOVERSION 2>/dev/null || :; }

on_path=$(command -v go 2>/dev/null || :)
if [ -n "$on_path" ] && [ "$(version_of "$on_path")" = "go$GO_VERSION" ]; then
	dirname "$on_path"
	exit 0
fi

[ "$(uname -s)" = Linux ] || fail "no pinned archive for $(uname -s)"
case $(uname -m) in
x86_64) arch=amd64 sum=$GO_SHA256_AMD64 ;;
aarch64 | arm64) arch=arm64 sum=$GO_SHA256_ARM64 ;;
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
dir=$cache/go$GO_VERSION.linux-$arch
if [ "$(version_of "$dir/go/bin/go")" = "go$GO_VERSION" ]; then
	echo "$dir/go/bin"
	exit 0
fi

# fetched and unpacked beside the cache entry, then renamed into place: two
# checks started at once never see half a toolchain
mkdir -p "$cache" || fail "cannot make the tool cache $cache"
work=$(mktemp -d "$cache/.fetch.XXXXXX") || fail "cannot write in the tool cache $cache"
trap 'rm -rf "$work"' EXIT
url=https://go.dev/dl/go$GO_VERSION.linux-$arch.tar.gz
curl -fsSL --retry 3 -o "$work/go.tar.gz" "$url" || fail "cannot fetch $url"
echo "$sum  $work/go.tar.gz" | sha256sum -c --status - || fail "$url does not match its sha256 in $pin"
mkdir "$work/entry"
tar -C "$work/entry" -xzf "$work/go.tar.gz" || fail "cannot unpack $url"
[ "$(version_of "$work/entry/go/bin/go")" = "go$GO_VERSION" ] || fail "$url holds no go $GO_VERSION"
# an entry another check put there meanwhile is kept: it may be running from it
if ! mv -T "$work/entry" "$dir" 2>/dev/null && [ "$(version_of "$dir/go/bin/go")" != "go$GO_VERSION" ]; then
	rm -rf "$dir"                   # a broken entry, from a run that was stopped
	mv -T "$work/entry" "$dir" || fail "cannot put the toolchain in $dir"
fi
echo "$dir/go/bin"
