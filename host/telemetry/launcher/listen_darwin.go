// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"errors"
	"fmt"
	"net/netip"
	"os/exec"
	"strconv"
)

// listeners returns the addresses pid listens on over TCP, as the system's
// own lsof tells them: the call behind it needs cgo.
func listeners(pid int) ([]netip.AddrPort, error) {
	out, err := exec.Command("/usr/sbin/lsof", "-nP", "-a", "-p", strconv.Itoa(pid), "-iTCP", "-sTCP:LISTEN", "-Fn").Output()
	var exit *exec.ExitError
	if errors.As(err, &exit) && len(out) == 0 && len(exit.Stderr) == 0 {
		return nil, nil // lsof's way to say that there is none
	}
	if err != nil {
		return nil, fmt.Errorf("lsof: %w", err)
	}
	return lsofAddrs(out)
}
