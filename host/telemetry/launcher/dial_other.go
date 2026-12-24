// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

//go:build !linux

package main

import (
	"context"
	"errors"
	"net"
	"net/netip"
)

// dialAdapter needs a way to bind a socket to one adapter: it comes with the
// Windows and macOS adapter search. Until then the launcher refuses to run.
func dialAdapter(context.Context, string, netip.AddrPort) (net.Conn, error) {
	return nil, errors.New("no adapter-bound connection on this OS yet")
}
