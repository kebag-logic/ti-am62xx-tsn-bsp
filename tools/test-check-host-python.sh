#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Every defconfig, as Buildroot resolves it, has the host Python options
# (tools/check-host-python.sh); and three wrong defconfigs are refused.
# usage: test-check-host-python.sh BR_SRC SCRATCH   (a Buildroot checkout; a new folder)
#
# Only Kconfig runs (make <defconfig> olddefconfig): no package is built, so
# each configuration takes a few seconds.
set -eu
cd "$(dirname "$0")/.."
BR_SRC=$1 SCRATCH=$2
mkdir "$SCRATCH"
SCRATCH=$(cd "$SCRATCH" && pwd)
PB2=br2-external/configs/bb_pocketbeagle2_avb_defconfig

# resolve DEFCONFIG NAME: Buildroot's .config for DEFCONFIG, under SCRATCH/NAME
resolve() {
	out=$SCRATCH/$2 defconfig=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
	mkdir "$out"
	make -s -C "$BR_SRC" O="$out" BR2_EXTERNAL="$PWD/br2-external" BR2_DEFCONFIG="$defconfig" \
		defconfig olddefconfig > "$out/make.log" 2>&1 || { cat "$out/make.log" >&2; exit 1; }
	echo "$out/.config"
}

# refused NAME OPTION: the check fails on SCRATCH/NAME's configuration, naming OPTION
refused() {
	if sh tools/check-host-python.sh "$SCRATCH/$1/.config" 2> "$SCRATCH/$1/check.log"; then
		echo "FAIL $1: the check passed" >&2; exit 1
	fi
	grep -q " $2 is not y" "$SCRATCH/$1/check.log" ||
		{ echo "FAIL $1: the check did not name $2" >&2; cat "$SCRATCH/$1/check.log" >&2; exit 1; }
	echo "ok $1: refused, $2 named"
}

configs=
for defconfig in br2-external/configs/*_defconfig; do
	configs="$configs $(resolve "$defconfig" "$(basename "$defconfig")")"
done
# shellcheck disable=SC2086  # the paths are the test's own, without spaces
sh tools/check-host-python.sh $configs

# mutate NAME SED: the PB2 defconfig, changed by SED, resolved under SCRATCH/NAME
mutate() {
	sed "$2" "$PB2" > "$SCRATCH/$1_defconfig"
	resolve "$SCRATCH/$1_defconfig" "$1" > /dev/null
}
# Kconfig takes the last line, so a later unset wins; and it drops the
# children with their parent
mutate unset-parent '$a\
# BR2_PACKAGE_HOST_PYTHON3 is not set'
refused unset-parent BR2_PACKAGE_HOST_PYTHON3
refused unset-parent BR2_PACKAGE_HOST_PYTHON3_XZ
mutate unset-xz '$a\
# BR2_PACKAGE_HOST_PYTHON3_XZ is not set'
refused unset-xz BR2_PACKAGE_HOST_PYTHON3_XZ
# a bool is y or n: Kconfig ignores "y" and takes the default, n
mutate quoted-bz2 's/^BR2_PACKAGE_HOST_PYTHON3_BZIP2=y$/BR2_PACKAGE_HOST_PYTHON3_BZIP2="y"/'
refused quoted-bz2 BR2_PACKAGE_HOST_PYTHON3_BZIP2
echo "test-check-host-python: OK"
