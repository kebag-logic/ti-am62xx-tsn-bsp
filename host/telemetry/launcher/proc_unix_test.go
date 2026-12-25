// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package main

import (
	"os"
	"os/signal"
	"slices"
	"syscall"
	"testing"
)

// A terminal's window closed sends SIGHUP. Unless it is caught, the launcher
// ends at once and, on macOS, leaves both programs running. Under nohup the
// user asked for the opposite.
func TestClosingTheTerminalStopsTheKitUnlessItIsIgnored(t *testing.T) {
	signal.Reset(syscall.SIGHUP)
	if !slices.Contains(stopSignals(), os.Signal(syscall.SIGHUP)) {
		t.Error("SIGHUP does not stop the kit")
	}
	signal.Ignore(syscall.SIGHUP)
	defer signal.Reset(syscall.SIGHUP)
	if slices.Contains(stopSignals(), os.Signal(syscall.SIGHUP)) {
		t.Error("SIGHUP stops the kit under nohup")
	}
}
