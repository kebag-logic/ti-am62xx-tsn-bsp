// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// Windows's table of listening TCP sockets, GetExtendedTcpTable with
// TCP_TABLE_OWNER_PID_LISTENER, as bytes. Parsed on every system, so that its
// tests run where the kit is built.

import (
	"encoding/binary"
	"fmt"
	"net/netip"
)

// The rows after the table's 4-byte count: MIB_TCPROW_OWNER_PID and
// MIB_TCP6ROW_OWNER_PID, all in 4-byte fields. An address is in network
// order; a port too, in the first two bytes of its field.
type tcpRow struct {
	size, addrLen, addr, port, pid int
}

var (
	tcpRow4 = tcpRow{size: 24, addrLen: 4, addr: 4, port: 8, pid: 20}
	tcpRow6 = tcpRow{size: 56, addrLen: 16, addr: 0, port: 20, pid: 52}
)

// ownedBy returns the addresses the table's rows give for pid.
func (r tcpRow) ownedBy(pid uint32, table []byte) ([]netip.AddrPort, error) {
	if len(table) < 4 {
		return nil, fmt.Errorf("a socket table of %d bytes", len(table))
	}
	count, rows := int(binary.LittleEndian.Uint32(table)), table[4:]
	if count > len(rows)/r.size {
		return nil, fmt.Errorf("a socket table of %d rows in %d bytes", count, len(table))
	}
	var found []netip.AddrPort
	for ; count > 0; count, rows = count-1, rows[r.size:] {
		if binary.LittleEndian.Uint32(rows[r.pid:]) != pid {
			continue
		}
		addr, _ := netip.AddrFromSlice(rows[r.addr : r.addr+r.addrLen])
		found = append(found, netip.AddrPortFrom(addr.Unmap(), binary.BigEndian.Uint16(rows[r.port:])))
	}
	return found, nil
}
