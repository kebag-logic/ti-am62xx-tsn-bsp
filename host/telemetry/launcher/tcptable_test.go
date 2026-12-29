// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"encoding/binary"
	"net/netip"
	"slices"
	"testing"
)

func tcpTable(count int, rows ...[]byte) []byte {
	table := make([]byte, 4)
	binary.LittleEndian.PutUint32(table, uint32(count))
	for _, row := range rows {
		table = append(table, row...)
	}
	return table
}

func tcpTestRow4(ip [4]byte, port uint16, pid uint32) []byte {
	row := make([]byte, 24)
	binary.LittleEndian.PutUint32(row[0:4], 2)
	copy(row[4:8], ip[:])
	binary.BigEndian.PutUint16(row[8:10], port)
	binary.LittleEndian.PutUint32(row[20:24], pid)
	return row
}

func tcpTestRow6(ip [16]byte, port uint16, pid uint32) []byte {
	row := make([]byte, 56)
	copy(row[0:16], ip[:])
	binary.LittleEndian.PutUint32(row[16:20], 0)
	binary.BigEndian.PutUint16(row[20:22], port)
	binary.LittleEndian.PutUint32(row[48:52], 2)
	binary.LittleEndian.PutUint32(row[52:56], pid)
	return row
}

// A listener beyond loopback that this misses, or gives to another process,
// would leave the computer open to the Milan Ethernet.
func TestTCPRowOwnedBy(t *testing.T) {
	ipv4Loopback := [4]byte{127, 0, 0, 1}
	ipv4Any := [4]byte{}
	ipv6Loopback := [16]byte{15: 1}
	ipv6Any := [16]byte{}
	ipv4Mapped := [16]byte{10: 0xff, 11: 0xff, 12: 127, 13: 0, 14: 0, 15: 1}
	loopback42 := tcpTestRow4(ipv4Loopback, 9090, 42)
	loopback43 := tcpTestRow4(ipv4Loopback, 9091, 43)
	trailing := tcpTable(1, loopback42)
	trailing = append(trailing, tcpTestRow4(ipv4Any, 3000, 42)...)
	tests := []struct {
		name    string
		row     tcpRow
		pid     uint32
		table   []byte
		want    []netip.AddrPort
		wantErr bool
	}{
		{
			name:  "IPv4 loopback listener",
			row:   tcpRow4,
			pid:   42,
			table: tcpTable(2, loopback42, loopback43),
			want:  []netip.AddrPort{netip.MustParseAddrPort("127.0.0.1:9090")},
		},
		{
			name:  "different PID",
			row:   tcpRow4,
			pid:   42,
			table: tcpTable(1, loopback43),
		},
		{
			name:  "IPv4 any address",
			row:   tcpRow4,
			pid:   42,
			table: tcpTable(1, tcpTestRow4(ipv4Any, 3000, 42)),
			want:  []netip.AddrPort{netip.MustParseAddrPort("0.0.0.0:3000")},
		},
		{
			name: "IPv6 loopback and any addresses",
			row:  tcpRow6,
			pid:  42,
			table: tcpTable(2,
				tcpTestRow6(ipv6Loopback, 3000, 42),
				tcpTestRow6(ipv6Any, 3000, 42),
			),
			want: []netip.AddrPort{
				netip.MustParseAddrPort("[::1]:3000"),
				netip.MustParseAddrPort("[::]:3000"),
			},
		},
		{
			name:  "IPv4 mapped address",
			row:   tcpRow6,
			pid:   42,
			table: tcpTable(1, tcpTestRow6(ipv4Mapped, 3000, 42)),
			want:  []netip.AddrPort{netip.MustParseAddrPort("127.0.0.1:3000")},
		},
		{
			name:  "empty table",
			row:   tcpRow4,
			pid:   42,
			table: tcpTable(0),
		},
		{
			name:  "bytes after counted rows",
			row:   tcpRow4,
			pid:   42,
			table: trailing,
			want:  []netip.AddrPort{netip.MustParseAddrPort("127.0.0.1:9090")},
		},
		{
			name:    "nil table",
			row:     tcpRow4,
			pid:     42,
			table:   nil,
			wantErr: true,
		},
		{
			name:    "three byte table",
			row:     tcpRow4,
			pid:     42,
			table:   []byte{1, 2, 3},
			wantErr: true,
		},
		{
			name:    "count exceeds rows",
			row:     tcpRow4,
			pid:     42,
			table:   tcpTable(2, loopback42),
			wantErr: true,
		},
		{
			name:    "maximum count",
			row:     tcpRow4,
			pid:     42,
			table:   tcpTable(0xffffffff, loopback42),
			wantErr: true,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := tt.row.ownedBy(tt.pid, tt.table)
			if (err != nil) != tt.wantErr {
				t.Fatalf("ownedBy() error = %v, wantErr %v", err, tt.wantErr)
			}
			if tt.wantErr {
				return
			}
			if !slices.Equal(got, tt.want) {
				t.Errorf("ownedBy() = %v, want %v", got, tt.want)
			}
		})
	}
}
