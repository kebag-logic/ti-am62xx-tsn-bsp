// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// Every connection to a board leaves by its USB adapter and no other: the
// socket is bound to the adapter's index (IP_UNICAST_IF, IPV6_UNICAST_IF), so
// no route or other adapter can carry it.

import (
	"context"
	"math/bits"
	"net"
	"net/netip"
	"syscall"
)

const (
	ipUnicastIF   = 31
	ipv6UnicastIF = 31
)

// bindToAdapter binds a socket, before its connect, to the adapter.
func bindToAdapter(fd uintptr, index int, v6 bool) error {
	if v6 {
		return syscall.SetsockoptInt(syscall.Handle(fd), syscall.IPPROTO_IPV6, ipv6UnicastIF, index)
	}
	// the IPv4 option alone takes the index in network order
	return syscall.SetsockoptInt(syscall.Handle(fd), syscall.IPPROTO_IP, ipUnicastIF, int(int32(bits.ReverseBytes32(uint32(index)))))
}

// dialAdapter connects to addr through the adapter named ifname only.
func dialAdapter(ctx context.Context, ifname string, addr netip.AddrPort) (net.Conn, error) {
	return dialByIndex(ctx, ifname, addr, bindToAdapter)
}
