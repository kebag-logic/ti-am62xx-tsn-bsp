// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"errors"
	"fmt"
	"path/filepath"
	"syscall"
)

// errSharingViolation: the file is open in a way that excludes this one.
const errSharingViolation = syscall.Errno(32)

// lockData takes the data folder for this process alone, before anything in
// it is written, by a file no other process may open meanwhile. Windows
// closes it with the process, however that ends.
func lockData(data string) (release func(), err error) {
	name, err := syscall.UTF16PtrFromString(filepath.Join(data, ".lock"))
	if err != nil {
		return nil, err
	}
	h, err := syscall.CreateFile(name, syscall.GENERIC_READ|syscall.GENERIC_WRITE, 0, nil,
		syscall.OPEN_ALWAYS, syscall.FILE_ATTRIBUTE_NORMAL, 0)
	if errors.Is(err, errSharingViolation) {
		return nil, fmt.Errorf("another milan-telemetry uses %s: stop it first", data)
	}
	if err != nil {
		return nil, err
	}
	return func() { syscall.CloseHandle(h) }, nil
}
