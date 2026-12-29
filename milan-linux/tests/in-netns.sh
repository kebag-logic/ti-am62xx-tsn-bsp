#!/bin/sh
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
# in-netns.sh COMMAND ARGS: runs COMMAND in a user, network and mount namespace of its own (unshare -rnm), with an empty
# /dev/shm of its own. The daemons' shared memory has fixed names: without this, two tests at a time read each other's.
exec unshare -rnm sh -c 'mount -t tmpfs none /dev/shm && exec "$@"' _ "$@"
