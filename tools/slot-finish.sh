#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The last step of a PocketBeagle 2 slot before it is packed, for a bundle
# and for a card alike (build-tdm8-uac2-pb2.sh bundle, abcard).
# Usage: slot-finish.sh SLOT_DIR [OVERLAY_DIR]   (under fakeroot: chown fails otherwise)
#
# 1. OVERLAY_DIR, a board's own identity (hostname, gadget serial and
#    addresses, SSH host keys), is copied over the slot; its files belong to
#    root, whoever built them.
# 2. The slot as it will ship holds no dashboard stack: Grafana (AGPL-3.0),
#    Prometheus and nginx run on the USB host only (tools/check_image_files.py).
set -e
slot="${1:?usage: slot-finish.sh SLOT_DIR [OVERLAY_DIR]}"
overlay="${2:-}"
if [ -n "$overlay" ]; then
	cp -a "$overlay"/. "$slot"/
	(cd "$overlay" && find . -mindepth 1) | while read -r f; do
		chown -h 0:0 "$slot/$f"
	done
fi
exec python3 "$(dirname "$0")/check_image_files.py" tree "$slot"
