#!/bin/bash
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The QEMU smoke test's job (.github/workflows/qemu-smoke.yml,
# docs/developer/qemu-smoke.md): the gate, the pinned QEMU, the kernel, the
# pinned card and the check disk, then smoke.py's two boots.
#
# The gate. The owner's rule (2026-12-24): this job runs in the signed local
# CI and never on GitHub. ACT=true (set by act, and by the signed local
# runner with --env ACT=true): it runs. RUNNER_ENVIRONMENT=github-hosted
# without ACT: it says so and exits 0. Anything else fails, so the local run
# can never skip. It is here, not in an if: of the workflow, because the
# local runner refuses if: conditions.
#
# usage: tools/qemu-smoke/run.sh, from the repository root
#   RUNNER_TOOL_CACHE  holds kl-bsp-card/<sha256>.img.xz, the pinned card
#   RUNNER_TEMP        the kernel's build, the card's copy, the boots' logs
#   JOBS               the kernel's make -j (nproc)
# Exit 0 = every check passed (or a GitHub-hosted runner), 1 = anything else.
set -euo pipefail

say() { echo "qemu-smoke: $*"; }
die() {
	say "FAIL $*" >&2
	exit 1
}

if [ "${ACT:-}" = true ]; then
	say "running: ACT=true"
elif [ -z "${ACT:-}" ] && [ "${RUNNER_ENVIRONMENT:-}" = github-hosted ]; then
	say "skipped: GitHub-hosted runner, the job runs in the signed local CI only"
	exit 0
else
	die "neither act (ACT='${ACT:-}') nor a GitHub-hosted runner (RUNNER_ENVIRONMENT='${RUNNER_ENVIRONMENT:-}'): not skipped"
fi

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
PARTS=(res/kernel/bosphorus_am62x_defconfig res/kernel/board-pb2-sk.config)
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
say "kernel: $(M -s kernelrelease), the release configuration and patches with qemu-virt.config"
M -j"${JOBS:-$(nproc)}" Image > "$WORK/kernel.log" 2>&1 || {
	tail -n 30 "$WORK/kernel.log" >&2
	die "the kernel did not build"
}
say "kernel built in $((SECONDS - start)) s"

# ---- the card, at its pin, from the runner's tool cache
CPIN=$HERE/card.pin
name=$(pinned CARD_NAME "$CPIN")
sum=$(pinned CARD_SHA256 "$CPIN")
url=$(pinned CARD_URL "$CPIN")
[ -n "$name" ] && [ ${#sum} = 64 ] || die "card.pin names no CARD_NAME and CARD_SHA256"
cache=$RUNNER_TOOL_CACHE/kl-bsp-card
card_xz=$cache/$sum.img.xz
if [ ! -e "$card_xz" ]; then
	[ -n "$url" ] || die "$card_xz is not in the tool cache, and card.pin has no CARD_URL: the candidate card goes there by hand (docs/developer/qemu-smoke.md)"
	mkdir -p "$cache"
	curl -fsSL --retry 3 -o "$card_xz.part" "$url" || die "cannot fetch $url"
	mv "$card_xz.part" "$card_xz"
fi
have=$(sha256sum "$card_xz" | cut -d' ' -f1)
[ "$have" = "$sum" ] || die "$card_xz has sha256 $have, not card.pin's $sum"
# sparse: the card is mostly empty partitions
xz -T0 -dc "$card_xz" | dd of="$WORK/card.img" bs=1M iflag=fullblock conv=sparse status=none
say "card $name $(pinned CARD_VERSION "$CPIN"), sha256 $sum"

# ---- the check disk: check.sh alone, read-only in the guest
mkdir -p "$WORK/qs"
cp "$HERE/check.sh" "$WORK/qs/check.sh"
mke2fs -q -t ext4 -L qemu-smoke -d "$WORK/qs" "$WORK/qs.ext4" 8M

python3 -I "$HERE/smoke.py" --kernel "$KSRC/arch/arm64/boot/Image" --card "$WORK/card.img" \
	--check-disk "$WORK/qs.ext4" --release-script "$ROOT/build-tdm8-uac2-pb2.sh" --work "$WORK" \
	--qemu "$qemu" --qemu-img "$qimg"
say "done in $((SECONDS - start)) s"
