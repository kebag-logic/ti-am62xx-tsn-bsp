#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Check every Ethernet Cap tree in a folder with check-ethcap-dtb.sh
# (ETHCAP_TREES in boards/pb2.conf). A card carries them all, so a missing one
# is an error.
set -eu
folder=${1:?usage: check-ethcap-trees.sh FOLDER}
here=$(cd "$(dirname "$0")" && pwd)
trees=$(sh "$here/../../tools/board-conf.sh" pb2 ETHCAP_TREES)
for tree in $trees; do
	sh "$here/check-ethcap-dtb.sh" "$folder/$tree.dtb"
done
