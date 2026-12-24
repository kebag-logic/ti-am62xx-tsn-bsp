#!/bin/bash
# The build steps of make release (tools/release.sh) for a tree the identity fixture has patched (proof 1,
# docs/developer/image-proofs.md). make release refuses such a tree, as it must: it is not clean. So proof 1
# runs the same make targets, in the same order, with the same fixed PATH, in a new output folder.
#
# Run from the tree's root under env -i, with the inputs of make release and RAUC_CERT, the certificate of the
# test key the bundle is signed with. tools/test_proof.py holds these steps to tools/release.sh's.

# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: MIT
set -euo pipefail
export PATH=/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin LANG=C CCACHE_DISABLE=1

: "${LOADERS:?}" "${SK_LOADERS:?}" "${BR_SRC:?}" "${KL_RELEASE_ROOT:?}" "${RAUC_KEY:?}" "${RAUC_CERT:?}"
# the harness's own fixture: the tree under test may predate it
python3 "$(dirname "$0")/fixture.py" check .
mkdir -p "$KL_RELEASE_ROOT"
BR_OUT=$(realpath -e "$(mktemp -d "$KL_RELEASE_ROOT/buildroot-XXXXXXXX")")
BR_SRC=$(realpath -e "$BR_SRC")
echo "proof 1 steps: output folder $BR_OUT"

out=(BR_SRC="$BR_SRC" BR_OUT="$BR_OUT" BR_HOST="$BR_OUT/host")
make --no-print-directory kernel
python3 tools/release_guard.py kernel
make --no-print-directory rootfs "${out[@]}" ${BR_JOBS:+BR_JOBS="$BR_JOBS"}
python3 tools/release_guard.py tools "$BR_OUT"
make --no-print-directory bundle sd LOADERS="$LOADERS" "${out[@]}"
make --no-print-directory sd-sk LOADERS="$SK_LOADERS" "${out[@]}"
make --no-print-directory receipt LOADERS="$LOADERS $SK_LOADERS" "${out[@]}"
