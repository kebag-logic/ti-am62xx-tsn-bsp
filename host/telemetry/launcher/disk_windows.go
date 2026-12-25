// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"fmt"
	"syscall"
	"unsafe"
)

var getDiskFreeSpaceEx = kernel32.NewProc("GetDiskFreeSpaceExW")

// diskUsedPercent is the data folder's volume use, for this user: a quota
// counts as the volume's size.
func diskUsedPercent(path string) (float64, error) {
	p, err := syscall.UTF16PtrFromString(path)
	if err != nil {
		return 0, err
	}
	var free, total uint64
	ok, _, err := getDiskFreeSpaceEx.Call(uintptr(unsafe.Pointer(p)), uintptr(unsafe.Pointer(&free)), uintptr(unsafe.Pointer(&total)), 0)
	if ok == 0 {
		return 0, fmt.Errorf("GetDiskFreeSpaceEx: %w", err)
	}
	if total == 0 {
		return 0, fmt.Errorf("the volume of %s has no size", path)
	}
	return 100 * float64(total-free) / float64(total), nil
}
