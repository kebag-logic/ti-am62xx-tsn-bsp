// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"os/exec"
	"time"
)

// askWait is how long one of the system's own programs may take: one that hangs
// must not hang the launcher. Tests shorten it.
var askWait = 10 * time.Second

// ask runs one of the system's own programs and returns what it prints. The end
// of ctx ends it, or keeps it from starting.
func ask(ctx context.Context, program string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(ctx, askWait)
	defer cancel()
	cmd := exec.CommandContext(ctx, program, args...)
	cmd.WaitDelay = time.Second // a child of its own can hold the pipe open
	out, err := cmd.Output()
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	return out, err
}
