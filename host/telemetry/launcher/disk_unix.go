// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package main

import "syscall"

// diskSpace is the free space and the size of the data folder's file system in
// bytes, as df counts them: the blocks reserved for root are not the user's.
func diskSpace(path string) (free, size uint64, err error) {
	var st syscall.Statfs_t
	if err := syscall.Statfs(path, &st); err != nil {
		return 0, 0, err
	}
	block := uint64(st.Bsize)
	free = uint64(st.Bavail) * block
	return free, uint64(st.Blocks-st.Bfree)*block + free, nil
}
