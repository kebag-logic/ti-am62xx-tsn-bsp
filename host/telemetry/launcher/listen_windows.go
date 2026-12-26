// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"fmt"
	"net/netip"
	"syscall"
	"unsafe"
)

const (
	tcpTableOwnerPIDListener = 3
	errInsufficientBuffer    = syscall.Errno(122)
	afINET6                  = 23
)

var (
	iphlpapi            = syscall.NewLazyDLL("iphlpapi.dll")
	getExtendedTCPTable = iphlpapi.NewProc("GetExtendedTcpTable")
)

// listeners returns the addresses pid listens on over TCP.
func listeners(_ context.Context, pid int) ([]netip.AddrPort, error) {
	var found []netip.AddrPort
	for _, t := range []struct {
		family uint32
		row    tcpRow
	}{{syscall.AF_INET, tcpRow4}, {afINET6, tcpRow6}} {
		table, err := listenerTable(t.family)
		if err != nil {
			return nil, err
		}
		list, err := t.row.ownedBy(uint32(pid), table)
		if err != nil {
			return nil, err
		}
		found = append(found, list...)
	}
	return found, nil
}

// listenerTable reads one family's table. It can grow between the call that
// gives its size and the one that fills it: a few tries, then an error.
func listenerTable(family uint32) ([]byte, error) {
	size := uint32(16 << 10)
	for try := 0; try < 5; try++ {
		table := make([]byte, size)
		rc, _, _ := getExtendedTCPTable.Call(uintptr(unsafe.Pointer(&table[0])), uintptr(unsafe.Pointer(&size)),
			0, uintptr(family), tcpTableOwnerPIDListener, 0)
		switch syscall.Errno(rc) {
		case 0:
			return table, nil
		case errInsufficientBuffer:
		default:
			return nil, fmt.Errorf("GetExtendedTcpTable: %w", syscall.Errno(rc))
		}
	}
	return nil, fmt.Errorf("GetExtendedTcpTable: the table grows at each try")
}
