#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# The host Python options a resolved Buildroot configuration must have.
# usage: check-host-python.sh CONFIG...    (the .config Buildroot wrote, never a defconfig)
#
# Buildroot's host Python runs the post-build hooks, and check-image-files.sh
# reads bzip2 and xz streams with it: its bz2 and lzma modules exist only with
# these options. The .config is read, not the defconfig, because Kconfig has
# already applied every rule there: an option whose parent is unset, or with a
# value a bool cannot take, is not "=y" in it.
set -u
OPTIONS='BR2_PACKAGE_HOST_PYTHON3 BR2_PACKAGE_HOST_PYTHON3_BZIP2 BR2_PACKAGE_HOST_PYTHON3_XZ'
[ $# -gt 0 ] || { echo "usage: $0 CONFIG..." >&2; exit 2; }
status=0
for config in "$@"; do
	[ -f "$config" ] || { echo "$config: no such configuration" >&2; status=1; continue; }
	for option in $OPTIONS; do
		grep -qx "$option=y" "$config" ||
			{ echo "$config: $option is not y: set it in the defconfig" >&2; status=1; }
	done
done
[ "$status" -eq 0 ] && echo "host python: OK ($# configurations)"
exit "$status"
