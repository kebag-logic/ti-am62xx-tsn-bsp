// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !windows

package main

import (
	"os"
	"os/signal"
	"syscall"
)

// stopSignals end the launcher cleanly: Ctrl-C, a kill, and the terminal's
// window closed. Under nohup the last one stays without effect.
func stopSignals() []os.Signal {
	stops := []os.Signal{os.Interrupt, syscall.SIGTERM}
	if !signal.Ignored(syscall.SIGHUP) {
		stops = append(stops, syscall.SIGHUP)
	}
	return stops
}

// askToStop sends SIGTERM: both programs then shut down cleanly.
func askToStop(p *os.Process) {
	p.Signal(syscall.SIGTERM)
}
