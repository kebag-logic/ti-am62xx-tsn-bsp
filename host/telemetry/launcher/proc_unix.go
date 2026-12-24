// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package main

import (
	"os"
	"syscall"
)

// askToStop sends SIGTERM: both programs then shut down cleanly.
func askToStop(p *os.Process) {
	p.Signal(syscall.SIGTERM)
}
