// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// Whether a child listens on loopback only, on every system: listeners, the
// system's own table of listening sockets, is per OS.

import (
	"context"
	"fmt"
)

// onlyLoopback says whether pid listens somewhere, and only on loopback. A
// listener elsewhere is errNotLoopback; other errors may pass (a socket
// closing while it is read).
func onlyLoopback(ctx context.Context, pid int) (bool, error) {
	list, err := listeners(ctx, pid)
	if err != nil || len(list) == 0 {
		return false, err
	}
	for _, a := range list {
		if !a.Addr().IsLoopback() {
			return false, fmt.Errorf("pid %d %w: %s", pid, errNotLoopback, a)
		}
	}
	return true, nil
}
