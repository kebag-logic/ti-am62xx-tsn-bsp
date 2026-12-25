// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"syscall"
)

// errNoAdapter is a connection that never left: its adapter is gone, or was
// remade under the dial.
var errNoAdapter = errors.New("the adapter is not there")

// dialByIndex connects to addr through the adapter named ifname, on a system
// that binds a socket to an adapter's index. The index is looked up at each
// connection: a replug gives the adapter a new one. A socket that cannot be
// bound does not connect. Both failures are errNoAdapter: what each system
// calls them differs.
func dialByIndex(ctx context.Context, ifname string, addr netip.AddrPort, bind func(fd uintptr, index int, v6 bool) error) (net.Conn, error) {
	nic, err := net.InterfaceByName(ifname)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", errNoAdapter, err)
	}
	var bindErr error
	d := net.Dialer{Control: func(_, _ string, raw syscall.RawConn) error {
		if err := raw.Control(func(fd uintptr) {
			if err := bind(fd, nic.Index, addr.Addr().Is6()); err != nil {
				bindErr = fmt.Errorf("%w: %w", errNoAdapter, err)
			}
		}); err != nil {
			return err
		}
		return bindErr
	}}
	return d.DialContext(ctx, "tcp", addr.String())
}
