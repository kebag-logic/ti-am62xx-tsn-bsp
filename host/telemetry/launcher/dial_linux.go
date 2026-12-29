// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// Every connection to a board leaves by its USB adapter and no other: the
// socket is bound to the adapter (SO_BINDTODEVICE, open to any user since
// Linux 5.7), so no route, proxy or other interface can carry it.

import (
	"context"
	"net"
	"net/netip"
	"syscall"
)

// dialAdapter connects to addr through the adapter named ifname only.
func dialAdapter(ctx context.Context, ifname string, addr netip.AddrPort) (net.Conn, error) {
	var bindErr error
	d := net.Dialer{Control: func(_, _ string, raw syscall.RawConn) error {
		if err := raw.Control(func(fd uintptr) {
			bindErr = syscall.SetsockoptString(int(fd), syscall.SOL_SOCKET, syscall.SO_BINDTODEVICE, ifname)
		}); err != nil {
			return err
		}
		return bindErr
	}}
	return d.DialContext(ctx, "tcp", addr.String())
}
