// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package main

import (
	"os"
	"os/exec"
	"slices"
	"strconv"
	"syscall"
	"testing"
)

// A terminal's window closed sends SIGHUP. Unless it is caught, the launcher
// ends at once and, on macOS, leaves both programs running. Under nohup the
// user asked for the opposite. Both are looked at in a process of their own,
// started as a shell would.
func TestClosingTheTerminalStopsTheKitUnlessItIsIgnored(t *testing.T) {
	if want := os.Getenv("MILAN_HUP_STOPS"); want != "" {
		if got := slices.Contains(stopSignals(), os.Signal(syscall.SIGHUP)); strconv.FormatBool(got) != want {
			t.Errorf("SIGHUP stops the kit: %t", got)
		}
		return
	}
	for stops, trap := range map[string]string{"true": "trap - HUP", "false": "trap '' HUP"} {
		c := exec.Command("sh", "-c", trap+`; exec "$0" "-test.run=^TestClosingTheTerminalStopsTheKitUnlessItIsIgnored$"`, os.Args[0])
		c.Env = append(os.Environ(), "MILAN_HUP_STOPS="+stops)
		if out, err := c.CombinedOutput(); err != nil {
			t.Errorf("%s: %v\n%s", trap, err, out)
		}
	}
}
