# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic

# Sourced by the tests that wait for a background process's work.
#
# await <command...>: returns 0 as soon as the command succeeds, 1 if it has
# not within EVENT_LIMIT_S. The limit is only for an event that never comes: a
# full host may be ten times slower than an idle one, and is not a failure.
# A miss is: each caller reports it (await ... || bad ...). The waits after a
# first one are short, so that a broken script does not hold the suite for the
# limit at every step. TEST_EVENT_LIMIT_S sets another limit by hand.
EVENT_LIMIT_S=${TEST_EVENT_LIMIT_S:-120}
EVENT_LIMIT_AFTER_MISS_S=5

await() {
	await_end=$(($(date +%s) + EVENT_LIMIT_S))
	until "$@"; do
		if [ "$(date +%s)" -ge "$await_end" ]; then
			EVENT_LIMIT_S=$EVENT_LIMIT_AFTER_MISS_S
			return 1
		fi
		/bin/sleep 0.1
	done
}
