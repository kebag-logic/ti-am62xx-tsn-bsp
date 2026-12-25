// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"net/netip"
	"strconv"
)

// listeners returns the addresses pid listens on over TCP, as the system's
// own lsof tells them: the call behind it needs cgo.
func listeners(pid int) ([]netip.AddrPort, error) {
	return lsofResult(ask("/usr/sbin/lsof", "-nP", "-a", "-p", strconv.Itoa(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"))
}
