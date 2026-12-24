#!/bin/bash
# make release's recipe (docs/build/reproducible-build.md). make release starts it under env -i, with only the
# release's inputs: LOADERS, SK_LOADERS, RAUC_KEY, BR_SRC, BR2_DL_DIR, BR_JOBS, KL_RELEASE_ROOT, TZ, HOME and
# BUILD_CONTAINER. Nothing else of the caller's environment reaches the build.
#
# 1. the environment holds nothing else, and PATH is the fixed one below;
# 2. the BSP, Buildroot (buildroot.pin) and kernel (linux.pin) checkouts are clean, ignored files included;
# 3. both boards' loaders are the ones res/sdcard/*-loaders.sha256 pin; the receipt reads them by name again;
# 4. the Buildroot output folder is a new one this run makes (mktemp), recorded in the receipt;
# 5. kernel, root file system, then what it holds by package (tools/release-packages.txt) and the Buildroot
#    tools packaging runs must be this run's (BR_OUT/host/bin);
# 6. bundle, both cards, receipt, then the upload (make publication): a release publishes the SK card too
#    (docs/start-here.md), so it needs SK_LOADERS.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
set -euo pipefail
export PATH=/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin LANG=C CCACHE_DISABLE=1
cd "$(dirname "$0")/.."

python3 tools/release_guard.py env
: "${LOADERS:?}" "${SK_LOADERS:?a release publishes the SK card: make release LOADERS=DIR SK_LOADERS=DIR}"
: "${BR_SRC:?}" "${KL_RELEASE_ROOT:?}"
state=$(python3 tools/release_guard.py pristine "$BR_SRC" "$KL_RELEASE_ROOT")
loaders=$(python3 tools/release_guard.py loaders "$LOADERS" "$SK_LOADERS")
mkdir -p "$KL_RELEASE_ROOT"
# its path as Buildroot sees it (realpath), symbolic links followed, for every step and the receipt
BR_OUT=$(realpath -e "$(mktemp -d "$KL_RELEASE_ROOT/buildroot-XXXXXXXX")")
BR_SRC=$(realpath -e "$BR_SRC")
printf '%s\n' "$state" > "$BR_OUT/kl-release-checkouts.json"
printf '%s\n' "$loaders" > "$BR_OUT/kl-release-loaders.json"
echo "make release: output folder $BR_OUT"

out=(BR_SRC="$BR_SRC" BR_OUT="$BR_OUT" BR_HOST="$BR_OUT/host")
make --no-print-directory kernel
python3 tools/release_guard.py kernel
make --no-print-directory rootfs "${out[@]}" ${BR_JOBS:+BR_JOBS="$BR_JOBS"}
python3 tools/release_packages.py "$BR_OUT"
python3 tools/release_guard.py tools "$BR_OUT"
make --no-print-directory bundle sd LOADERS="$LOADERS" "${out[@]}"
make --no-print-directory sd-sk LOADERS="$SK_LOADERS" "${out[@]}"
make --no-print-directory receipt LOADERS="$LOADERS $SK_LOADERS" KL_RELEASE_OUT="$BR_OUT" "${out[@]}"
make --no-print-directory publication
