#!/bin/bash
# One build of a proof (docs/developer/image-proofs.md), from fresh clones, in the release container.
#
# Usage: tools/proof/build.sh MODE COMMIT DIR
#   MODE    fixture  proof 1: the identity fixture applied (fixture.py), then release-steps.sh
#           release  proof 2: the unmodified make release
#   COMMIT  a commit of this checkout
#   DIR     a new folder: the clones, the build, and DIR/artifacts, which collect.py fills
#
# Environment, every path absolute:
#   KL_PROOF_LOADERS, KL_PROOF_SK_LOADERS  the pinned PB2 and SK loader sets
#   KL_PROOF_BUILDROOT  a Buildroot clone that holds buildroot.pin's commit
#   KL_PROOF_LINUX      a kernel clone that holds linux.pin's commit
#   KL_PROOF_KEY        the bundle's signing key; in fixture mode KL_PROOF_CERT is its certificate
#   BR2_DL_DIR          the download cache; an empty folder proves a build from an empty cache
#   KL_PROOF_MAIN       optional: a commit origin/main is moved to, ahead of COMMIT
#   KL_PROOF_REPO       the repository cloned first (default: the public one)
#   BR_JOBS             optional, as for make release
# The time zone is fixed: TZ=UTC for every proof build (mtools dates the boot partition in local time).
#
# DIR/artifacts keeps the hashes of every artifact (hashes.json) and the small ones. The caller may then
# remove the large outputs: DIR/release, DIR/buildroot, DIR/bsp/linux and DIR/bsp/images.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
set -euo pipefail
HARNESS=$(cd "$(dirname "$0")" && pwd)
SELF=$(cd "$HARNESS/../.." && pwd)
mode=${1:?usage: build.sh fixture|release COMMIT DIR} rev=${2:?} dir=${3:?}
case $mode in fixture|release) ;; *) echo "build.sh: MODE is fixture or release, not $mode" >&2; exit 2 ;; esac
[[ $dir == /* ]] || { echo "build.sh: DIR must be absolute" >&2; exit 2; }
[ ! -e "$dir" ] || { echo "build.sh: $dir exists: each build takes a new folder" >&2; exit 2; }
: "${KL_PROOF_LOADERS:?}" "${KL_PROOF_SK_LOADERS:?}" "${KL_PROOF_BUILDROOT:?}" "${KL_PROOF_LINUX:?}"
: "${KL_PROOF_KEY:?}" "${BR2_DL_DIR:?}"
[ "$mode" = release ] || : "${KL_PROOF_CERT:?fixture mode signs with a test key: give its certificate}"
commit=$(git -C "$SELF" rev-parse --verify "$rev^{commit}")
say() { echo "== $(date -u +%FT%TZ) $*"; }

# pin FILE KEY: a value of a KEY=VALUE pin file of the tree under test
pin() { sed -n "s/^$2=//p" "$dir/bsp/$1"; }

clone_bsp() {
	say "clone $commit"
	git clone -q "${KL_PROOF_REPO:-https://github.com/kebag-logic/ti-am62xx-tsn-bsp.git}" "$dir/bsp"
	git -C "$dir/bsp" fetch -q "$SELF" "$commit"
	git -C "$dir/bsp" checkout -q --detach "$commit"
	if [ -n "${KL_PROOF_MAIN:-}" ]; then
		# a main ahead of the tag: a release checks its identity against its own commit, never a branch
		main=$(git -C "$SELF" rev-parse --verify "$KL_PROOF_MAIN^{commit}")
		git -C "$dir/bsp" fetch -q "$SELF" "$main"
		git -C "$dir/bsp" update-ref refs/remotes/origin/main "$main"
	fi
}

# Buildroot and the kernel from local clones at their pins: git.kernel.org has stalled a build.
clone_inputs() {
	say "clone Buildroot and the kernel at their pins"
	git clone -q --no-hardlinks "$KL_PROOF_BUILDROOT" "$dir/buildroot"
	git -C "$dir/buildroot" checkout -q --detach "$(pin buildroot.pin BUILDROOT_REV)"
	rmdir "$dir/bsp/linux"
	git clone -q --no-hardlinks "$KL_PROOF_LINUX" "$dir/bsp/linux"
	git -C "$dir/bsp/linux" checkout -q --detach "$(pin linux.pin KERNEL_REV)"
}

# in_container COMMAND...: the tree's own release container, every input mounted at its path
in_container() {
	(cd "$dir/bsp" && BR_SRC="$dir/buildroot" BR_OUT="$dir/release" KL_RELEASE_ROOT="$dir/release" \
		RAUC_KEY="$KL_PROOF_KEY" BR2_DL_DIR="$BR2_DL_DIR" TZ=UTC \
		CONTAINER_MOUNTS="$HARNESS $KL_PROOF_LOADERS $KL_PROOF_SK_LOADERS $(dirname "$KL_PROOF_KEY") $dir" \
		tools/in-container.sh "$@")
}

build() {
	local inputs=(LOADERS="$KL_PROOF_LOADERS" SK_LOADERS="$KL_PROOF_SK_LOADERS" BR_SRC="$dir/buildroot"
		BR2_DL_DIR="$BR2_DL_DIR" KL_RELEASE_ROOT="$dir/release" RAUC_KEY="$KL_PROOF_KEY" TZ=UTC
		${BR_JOBS:+BR_JOBS="$BR_JOBS"})
	if [ "$mode" = release ]; then
		say "make release"
		in_container make release "${inputs[@]}"
	else
		python3 "$HARNESS/fixture.py" apply "$dir/bsp"
		say "make release's steps on the fixture tree"
		# under env -i as make release runs its steps; BUILD_CONTAINER is the container's own
		in_container bash -c 'exec env -i HOME=/tmp BUILD_CONTAINER="$BUILD_CONTAINER" "$@"' - "${inputs[@]}" \
			RAUC_CERT="$KL_PROOF_CERT" bash "$HARNESS/release-steps.sh"
	fi
}

collect() {
	local out
	out=$(ls -d "$dir"/release/buildroot-*/)
	say "collect the artifacts"
	in_container python3 "$HARNESS/collect.py" --mode "$mode" --bsp "$dir/bsp" --br-out "${out%/}" \
		--loaders "$KL_PROOF_LOADERS" --sk-loaders "$KL_PROOF_SK_LOADERS" --out "$dir/artifacts"
}

mkdir -p "$dir"
clone_bsp
clone_inputs
build
collect
say "done: $dir/artifacts/hashes.json"
