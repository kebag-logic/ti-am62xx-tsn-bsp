// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import "errors"

// lockData comes with the Windows adapter search; until then the launcher
// refuses to run there.
func lockData(string) (func(), error) {
	return nil, errors.New("no data folder lock on this OS yet")
}
