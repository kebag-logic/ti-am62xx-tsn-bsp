#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# in-turn.sh COMMAND ARGS: runs COMMAND, one at a time for each user of this machine. For the tests with AF_XDP
# sockets: these lock memory, and the limit (ulimit -l) counts all of a user's processes together. Two such tests at a
# time can pass it, and then one fails for no fault of its own: in two CI jobs, or in two work trees.
# The lock is a file of a fixed name, so every job finds the same one. It is let go when COMMAND ends (-o: a daemon that
# COMMAND leaves behind does not keep it).
set -eu
LOCK=/tmp/milan-af-xdp-$(id -u).lock
WAIT_S=900
flock -n -o "$LOCK" true || echo "in-turn.sh: another AF_XDP test runs, waiting for its end" >&2
r=0
flock -w "$WAIT_S" -E 75 -o "$LOCK" "$@" || r=$?
[ "$r" != 75 ] || echo "in-turn.sh: no turn within $WAIT_S s" >&2
exit "$r"
