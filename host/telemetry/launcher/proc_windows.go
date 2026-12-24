// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import "os"

// askToStop kills the process: Windows has no SIGTERM to send to another
// console program.
func askToStop(p *os.Process) {
	p.Kill()
}
