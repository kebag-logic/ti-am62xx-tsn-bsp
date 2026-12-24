// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package main

import "syscall"

// diskUsedPercent is the data folder's file system use, as df counts it:
// the blocks reserved for root are not the user's to fill.
func diskUsedPercent(path string) (float64, error) {
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil {
		return 0, err
	}
	used := float64(st.Blocks - st.Bfree)
	usable := used + float64(st.Bavail)
	if usable == 0 {
		return 100, nil
	}
	return 100 * used / usable, nil
}
