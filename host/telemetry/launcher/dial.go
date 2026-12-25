// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"net"
	"net/netip"
	"syscall"
)

// dialByIndex connects to addr through the adapter named ifname, on a system
// that binds a socket to an adapter's index. The index is looked up at each
// connection: a replug gives the adapter a new one. A socket that cannot be
// bound does not connect.
func dialByIndex(ctx context.Context, ifname string, addr netip.AddrPort, bind func(fd uintptr, index int, v6 bool) error) (net.Conn, error) {
	nic, err := net.InterfaceByName(ifname)
	if err != nil {
		return nil, err
	}
	var bindErr error
	d := net.Dialer{Control: func(_, _ string, raw syscall.RawConn) error {
		if err := raw.Control(func(fd uintptr) {
			bindErr = bind(fd, nic.Index, addr.Addr().Is6())
		}); err != nil {
			return err
		}
		return bindErr
	}}
	return d.DialContext(ctx, "tcp", addr.String())
}
