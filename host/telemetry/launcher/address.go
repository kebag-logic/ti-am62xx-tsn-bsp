// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// The board's address is computed, never discovered: a multicast probe would
// be copied to the Milan Ethernet by the board's control relay.

import (
	"fmt"
	"net"
	"net/netip"
)

// boardMAC returns the board's USB MAC from the computer's: the same with the
// last byte 00 instead of 01 (docs/linux-hosts.md, "The board's USB MAC").
func boardMAC(hostMAC net.HardwareAddr) (net.HardwareAddr, error) {
	if len(hostMAC) != 6 {
		return nil, fmt.Errorf("MAC %v is not 6 bytes", hostMAC)
	}
	if hostMAC[5] != 0x01 {
		return nil, fmt.Errorf("MAC %v does not end in :01, not the board's default pair", hostMAC)
	}
	board := append(net.HardwareAddr(nil), hostMAC...)
	board[5] = 0x00
	return board, nil
}

// linkLocal returns the modified EUI-64 link-local address of a MAC
// (RFC 4291 appendix A), scoped to the adapter named zone.
func linkLocal(mac net.HardwareAddr, zone string) netip.Addr {
	var a [16]byte
	a[0], a[1] = 0xfe, 0x80
	a[8] = mac[0] ^ 0x02
	a[9], a[10] = mac[1], mac[2]
	a[11], a[12] = 0xff, 0xfe
	a[13], a[14], a[15] = mac[3], mac[4], mac[5]
	return netip.AddrFrom16(a).WithZone(zone)
}
