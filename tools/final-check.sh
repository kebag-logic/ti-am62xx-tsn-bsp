#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The last step of every producer, after its last write: the files it made,
# as they ship, hold no dashboard stack (tools/check_image_files.py final).
# On a finding, or anything it could not read, they are removed: nothing
# that failed is left to be shipped by mistake.
# Usage: final-check.sh FILE...   (BR_HOST/bin, when set, holds the readers)
set -u
here=$(dirname "$0")
if python3 "$here/check_image_files.py" final ${BR_HOST:+--tools "$BR_HOST/bin"} "$@"; then
	exit 0
fi
rm -f -- "$@"
echo "final-check: removed $*" >&2
exit 1
