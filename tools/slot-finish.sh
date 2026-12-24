#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# A board's own identity over a PocketBeagle 2 slot, for a bundle and for a
# card alike (build-tdm8-uac2-pb2.sh bundle, abcard).
# Usage: slot-finish.sh SLOT_DIR [OVERLAY_DIR]   (under fakeroot: chown fails otherwise)
#
# OVERLAY_DIR (hostname, gadget serial and addresses, SSH host keys) is
# copied over the slot; its files belong to root, whoever built them. The
# dashboard check comes after the bundle or the card is written
# (tools/final-check.sh), on the bytes that ship.
set -e
slot="${1:?usage: slot-finish.sh SLOT_DIR [OVERLAY_DIR]}"
overlay="${2:-}"
if [ -n "$overlay" ]; then
	cp -a "$overlay"/. "$slot"/
	(cd "$overlay" && find . -mindepth 1) | while read -r f; do
		chown -h 0:0 "$slot/$f"
	done
fi
