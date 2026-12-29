// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// Every connection to a board leaves by its USB adapter and no other: the
// socket is bound to the adapter's index (IP_BOUND_IF, IPV6_BOUND_IF, open to
// any user), so no route or other adapter can carry it.

import (
	"context"
	"net"
	"net/netip"
	"syscall"
)

const (
	ipBoundIF   = 25
	ipv6BoundIF = 125
)

// bindToAdapter binds a socket, before its connect, to the adapter.
func bindToAdapter(fd uintptr, index int, v6 bool) error {
	if v6 {
		return syscall.SetsockoptInt(int(fd), syscall.IPPROTO_IPV6, ipv6BoundIF, index)
	}
	return syscall.SetsockoptInt(int(fd), syscall.IPPROTO_IP, ipBoundIF, index)
}

// dialAdapter connects to addr through the adapter named ifname only.
func dialAdapter(ctx context.Context, ifname string, addr netip.AddrPort) (net.Conn, error) {
	return dialByIndex(ctx, ifname, addr, bindToAdapter)
}
