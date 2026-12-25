// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"fmt"
	"net/netip"
	"strings"
)

// lsofAddrs parses lsof -Fn for listening sockets: a line for each field, the
// address on those that start with n ("n127.0.0.1:9090", "n[::1]:3000", and
// "n*:3000" for every address). Parsed on every system, for the tests.
func lsofAddrs(out []byte) ([]netip.AddrPort, error) {
	var found []netip.AddrPort
	for _, line := range strings.Split(string(out), "\n") {
		text, ok := strings.CutPrefix(line, "n")
		if !ok {
			continue
		}
		if port, all := strings.CutPrefix(text, "*:"); all {
			text = "[::]:" + port
		}
		addr, err := netip.ParseAddrPort(text)
		if err != nil {
			return nil, fmt.Errorf("lsof: %w", err)
		}
		found = append(found, addr)
	}
	return found, nil
}
