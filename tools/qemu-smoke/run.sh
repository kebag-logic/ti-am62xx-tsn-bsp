#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The QEMU smoke test's job (.github/workflows/qemu-smoke.yml,
# docs/developer/qemu-smoke.md): the gate, the pinned QEMU, the kernel, the
# check disk, then smoke.py's two boots of the pinned card.
#
# The gate. The owner's rule (2026-12-24): this job runs in the signed local
# CI and never on GitHub. The workflow asks for a self-hosted runner labelled
# kl-local-ci-only, which no GitHub-hosted runner is. Here, ACT=true must be
# set (act sets it; the signed local runner is given --env ACT=true), and a
# GitHub-hosted runner fails even with it. Nothing skips: a run without ACT
# fails. The gate is in this script because the local runner refuses if:.
#
# usage: tools/qemu-smoke/run.sh, from the repository root
#   RUNNER_TOOL_CACHE  holds kl-bsp-card/<sha256>.img.xz, the pinned card
#   RUNNER_TEMP        the kernel's configuration parts, the boots' logs
#   JOBS               the kernel's make -j (nproc)
# It configures and builds ./linux in place, as the release build does.
# Exit 0 = every check passed, 1 = anything else.
set -euo pipefail

say() { echo "qemu-smoke: $*"; }
die() {
	say "FAIL $*" >&2
	exit 1
}

[ "${RUNNER_ENVIRONMENT:-}" != github-hosted ] ||
	die "a GitHub-hosted runner: this job runs in the signed local CI only (docs/developer/qemu-smoke.md)"
[ "${ACT:-}" = true ] ||
	die "ACT='${ACT:-}', not true: run it with act, or the signed local runner with --env ACT=true"
say "running: ACT=true, RUNNER_ENVIRONMENT='${RUNNER_ENVIRONMENT:-}'"

HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
cd "$ROOT"
: "${RUNNER_TEMP:?RUNNER_TEMP is not set}"
: "${RUNNER_TOOL_CACHE:?RUNNER_TOOL_CACHE is not set: the pinned card lives there}"
WORK=$RUNNER_TEMP/qemu-smoke
rm -rf "$WORK"
mkdir -p "$WORK"
start=$SECONDS

# A pin is data, KEY=VALUE, never run: one value, or nothing.
pinned() { sed -n "s/^$1=\([0-9A-Za-z.:/_-]*\)\$/\1/p" "$2"; }

# ---- QEMU, at its pin
QPIN=$HERE/qemu.pin
qemu=$(command -v qemu-system-aarch64) || die "no qemu-system-aarch64 on PATH (qemu.pin)"
qimg=$(command -v qemu-img) || die "no qemu-img on PATH (qemu.pin)"
for pair in "$qemu:QEMU_SYSTEM_SHA256" "$qimg:QEMU_IMG_SHA256"; do
	have=$(sha256sum "${pair%%:*}" | cut -d' ' -f1)
	[ "$have" = "$(pinned "${pair#*:}" "$QPIN")" ] ||
		die "${pair%%:*} has sha256 $have, not qemu.pin's ${pair#*:}: install the pinned QEMU, or move the pin in a reviewed change"
done
"$qemu" --version | head -n 1 | grep -q "version $(pinned QEMU_VERSION "$QPIN")\b" ||
	die "$("$qemu" --version | head -n 1), not qemu.pin's $(pinned QEMU_VERSION "$QPIN")"
say "QEMU $(pinned QEMU_VERSION "$QPIN") at its pin: $qemu"

# ---- the kernel: the release's tree, patches and configuration, with qemu-virt.config's devices
CROSS_COMPILE=${CROSS_COMPILE:-aarch64-linux-gnu-}
export CROSS_COMPILE
./build-tdm8-uac2-pb2.sh shim > "$WORK/shim.log" 2>&1 || {
	tail -n 20 "$WORK/shim.log" >&2
	die "./build-tdm8-uac2-pb2.sh shim"
}
KSRC=$ROOT/linux
M() { make -s -C "$KSRC" ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" "$@"; }
# scripts/lib/board-build.sh's config_merge and config_holds, with the KSRC above
# shellcheck source=../../scripts/lib/board-build.sh
. "$ROOT/scripts/lib/board-build.sh"
FRAG=$HERE/qemu-virt.config
# the release's parts, refused and required symbols, read from its config();
# smoke.py fails here when the fragment sets a symbol it may not
python3 -I "$HERE/smoke.py" kernel-rules --release-script "$ROOT/build-tdm8-uac2-pb2.sh" \
	--fragment "$FRAG" > "$WORK/rules" || die "qemu-virt.config sets what it may not"
read -ra PARTS <<< "$(sed -n 's/^PARTS //p' "$WORK/rules")"
read -ra REFUSE <<< "$(sed -n 's/^REFUSE //p' "$WORK/rules")"
read -ra REQUIRE <<< "$(sed -n 's/^REQUIRE //p' "$WORK/rules")"
[ ${#PARTS[@]} -gt 0 ] && [ ${#REFUSE[@]} -gt 0 ] && [ ${#REQUIRE[@]} -gt 0 ] || die "no release rules"
: > "$KSRC/.config"
config_merge "${PARTS[@]/#/$ROOT/}" "$FRAG" > "$WORK/config.log"
M olddefconfig
# every release line holds, but those of the symbols the fragment sets
HOLDS=()
for part in "${PARTS[@]}"; do
	HOLDS+=("$WORK/${part##*/}")
	awk 'NR == FNR { if (match($0, /^CONFIG_[A-Z0-9_]+/)) set[substr($0, 1, RLENGTH)]; next }
		{ s = ""; if (match($0, /^CONFIG_[A-Z0-9_]+/)) s = substr($0, 1, RLENGTH)
		  else if ($0 ~ /^# CONFIG_[A-Z0-9_]+ is not set$/) s = $2
		  if (!(s in set)) print }' "$FRAG" "$part" > "$WORK/${part##*/}"
done
config_holds "${HOLDS[@]}" "$FRAG"
# the release's own refusals, and its real-time bridge: the kernel under test is the release's
config_refuse "${REFUSE[@]}"
config_require y 'must be =y (real-time bridge)' "${REQUIRE[@]}"
say "kernel: $(M -s kernelrelease), the release configuration and patches with qemu-virt.config"
M -j"${JOBS:-$(nproc)}" Image > "$WORK/kernel.log" 2>&1 || {
	tail -n 30 "$WORK/kernel.log" >&2
	die "the kernel did not build"
}
say "kernel built in $((SECONDS - start)) s"

# ---- the check disk, read-only in the guest: check.sh and b2's expected table
mkdir -p "$WORK/qs"
cp "$HERE/check.sh" "$HERE/telemetry-expected.nft" "$WORK/qs/"
mke2fs -q -t ext4 -L qemu-smoke -d "$WORK/qs" "$WORK/qs.ext4" 8M

# the card: smoke.py takes it from the tool cache at card.pin's sha256
python3 -I "$HERE/smoke.py" boot --kernel "$KSRC/arch/arm64/boot/Image" --card-pin "$HERE/card.pin" \
	--cache "$RUNNER_TOOL_CACHE" --check-disk "$WORK/qs.ext4" --release-script "$ROOT/build-tdm8-uac2-pb2.sh" \
	--work "$WORK" --qemu "$qemu" --qemu-img "$qimg"
say "done in $((SECONDS - start)) s"
