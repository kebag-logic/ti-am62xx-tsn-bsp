// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !linux

package main

import (
	"errors"
	"runtime"
)

// listAdapters on Windows and macOS comes with their adapter search (the
// PnP device ID, the I/O registry). Until then the launcher reaches only
// the boards its settings name.
func listAdapters() ([]adapter, error) {
	return nil, errors.New("no USB adapter search on " + runtime.GOOS + " yet: name the board in settings.json")
}
