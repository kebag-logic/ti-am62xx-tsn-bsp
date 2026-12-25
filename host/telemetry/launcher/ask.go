// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"os/exec"
	"time"
)

// askWait is how long one of the system's own programs may take. The launcher
// waits for it, a Ctrl-C too: one that hangs must not hang the launcher. Tests
// shorten it.
var askWait = 10 * time.Second

// ask runs one of the system's own programs and returns what it prints.
func ask(program string, args ...string) ([]byte, error) {
	ctx, cancel := context.WithTimeout(context.Background(), askWait)
	defer cancel()
	cmd := exec.CommandContext(ctx, program, args...)
	cmd.WaitDelay = time.Second // a child of its own can hold the pipe open
	out, err := cmd.Output()
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	return out, err
}
