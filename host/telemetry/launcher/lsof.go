// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"errors"
	"fmt"
	"net/netip"
	"os/exec"
	"strings"
)

// lsofResult reads one run of lsof. It exits with 1, without a word, when no
// socket matches; any other failure, one that was killed too, says nothing
// about the sockets.
func lsofResult(out []byte, err error) ([]netip.AddrPort, error) {
	var exit *exec.ExitError
	if errors.As(err, &exit) && exit.ExitCode() == 1 && len(out) == 0 && len(exit.Stderr) == 0 {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("lsof: %w", err)
	}
	return lsofAddrs(out)
}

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
