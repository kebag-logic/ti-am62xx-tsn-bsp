#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The last post-build hook of every image: each defconfig lists it after the
# board's own hooks, so it sees the target tree once they have all run.
# Usage: check-image-files.sh TARGET_DIR (called by Buildroot).
#
# No dashboard stack in an image: Grafana (AGPL-3.0), Prometheus and nginx
# run on the USB host only. This check stops a build early; the one that
# decides reads each bundle and card as written (tools/final-check.sh).
set -e
BSP=$(cd "$(dirname "$0")/../../.." && pwd)
exec python3 "$BSP/tools/check_image_files.py" tree "$1"
