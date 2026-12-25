#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0

# Packs the host kit for a computer with no Go: one archive per system and
# CPU, with the launcher built by the pinned Go and the kit's files beside it.
# Neither Prometheus nor Grafana is in it: the launcher downloads them on the
# user's computer (README.md, "Start on Linux").
#
# usage: host/telemetry/pack.sh VERSION OUTDIR SYSTEM/CPU...
#        host/telemetry/pack.sh 4.1.0 /tmp/kits windows/amd64 darwin/arm64
# The archives: OUTDIR/milan-telemetry-VERSION-SYSTEM-CPU.zip. It prints the
# sha256 of each, to send with the link: the reader compares it (TRIAL.md).

set -eu
if [ $# -lt 3 ]; then
	sed -n 's/^# usage: /usage: /p' "$0" >&2
	exit 2
fi
version=$1
mkdir -p "$2"
out=$(cd "$2" && pwd)
shift 2
here=$(cd "$(dirname "$0")" && pwd)
root=$(sh "$here/../../tools/go-toolchain.sh")
work=$(mktemp -d "${TMPDIR:-/tmp}/telemetry-pack.XXXXXX")
trap 'rm -rf "$work"' EXIT

# build SYSTEM CPU FILE: the launcher, in an environment of its own, as
# check.sh does. On macOS a program needs the UUID that -B gives it: without
# one, newer versions cannot remember which program may use the local network.
build() {
	flags="-X main.version=$version"
	[ "$1" != darwin ] || flags="$flags -B gobuildid"
	(cd "$here/launcher" && env -i PATH="$PATH" GOROOT="$root" GOTOOLCHAIN=local GOENV=off GOFLAGS=-mod=vendor \
		GOPROXY=off CGO_ENABLED=0 GOCACHE="$work/cache" GOPATH="$work/path" GOOS="$1" GOARCH="$2" \
		"$root/bin/go" build -trimpath -ldflags "$flags" -o "$3" .)
}

for target in "$@"; do
	system=${target%/*} cpu=${target#*/}
	name=milan-telemetry-$version-$system-$cpu
	kit=$work/$name
	mkdir "$kit"
	program=milan-telemetry
	[ "$system" != windows ] || program=milan-telemetry.exe
	build "$system" "$cpu" "$kit/$program"
	cp -R "$here/versions.txt" "$here/prometheus.yml" "$here/grafana.ini" "$here/provisioning" "$here/TRIAL.md" \
		"$here/../../LICENSE" "$kit/"
	mkdir "$kit/dashboards"
	cp "$here"/dashboards/*.json "$kit/dashboards/"
	# x/crypto's licence goes with the program built from it
	cp "$here/launcher/vendor/golang.org/x/crypto/LICENSE" "$kit/LICENSE.x-crypto"
	rm -f "$out/$name.zip"
	(cd "$work" && python3 -I -m zipfile -c "$out/$name.zip" "$name")
	(cd "$out" && sha256sum "$name.zip")
done
