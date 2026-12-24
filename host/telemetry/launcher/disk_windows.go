// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import "errors"

// diskUsedPercent comes with the Windows adapter search (GetDiskFreeSpaceEx).
func diskUsedPercent(path string) (float64, error) {
	return 0, errors.New("no disk check on Windows yet")
}
