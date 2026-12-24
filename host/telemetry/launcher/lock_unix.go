// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package main

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
)

// lockData takes the data folder for this process alone, before anything in
// it is written: a second launcher, or a setup while one runs, stops there
// and leaves the first one's files alone. The kernel drops the lock when the
// process ends, however it ends.
func lockData(data string) (release func(), err error) {
	f, err := os.OpenFile(filepath.Join(data, ".lock"), os.O_RDWR|os.O_CREATE, 0o600)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		f.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, fmt.Errorf("another milan-telemetry uses %s: stop it first", data)
		}
		return nil, err
	}
	return func() { f.Close() }, nil
}
