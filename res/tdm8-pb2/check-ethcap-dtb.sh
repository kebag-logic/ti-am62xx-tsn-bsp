#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Check the compiled tree that will ship, not the DTS or a decompilation log:
# its Ethernet nodes are the ones in its table (docs/network/two-phys.md).
# usage: check-ethcap-dtb.sh TREE.dtb [TABLE]
set -eu
command -v python3 >/dev/null || { echo 'ethcap DTB policy: python3 required' >&2; exit 1; }
exec python3 -I "$(dirname "$0")/check-ethcap-dtb.py" "$@"
