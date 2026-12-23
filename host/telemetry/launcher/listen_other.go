// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !linux

package main

import "errors"

// onlyLoopback needs the OS's socket table: it comes with the Windows and
// macOS adapter search. Until then the launcher refuses to run there.
func onlyLoopback(pid int) (bool, error) {
	return false, errors.New("no listener check on this OS yet")
}
