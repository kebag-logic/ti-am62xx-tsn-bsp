// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"net"
	"net/netip"
	"testing"
)

func TestBoardMACIsTheHostsWithLastByteZero(t *testing.T) {
	host, _ := net.ParseMAC("02:12:34:56:78:01")
	board, err := boardMAC(host)
	if err != nil || board.String() != "02:12:34:56:78:00" {
		t.Fatalf("boardMAC = %v, %v", board, err)
	}
	if host.String() != "02:12:34:56:78:01" {
		t.Fatal("boardMAC changed its argument")
	}
}

func TestBoardMACRefusesAnOwnersOwnPair(t *testing.T) {
	for _, s := range []string{"02:12:34:56:78:02", "02:12:34:56:78:00"} {
		mac, _ := net.ParseMAC(s)
		if _, err := boardMAC(mac); err == nil {
			t.Errorf("boardMAC(%s) took a MAC that is not the default pair's", s)
		}
	}
}

// RFC 4291 appendix A: the universal/local bit flips, ff fe goes in the
// middle. The bytes stand in for the text, which the privacy check refuses.
func TestLinkLocalIsTheModifiedEUI64(t *testing.T) {
	mac, _ := net.ParseMAC("02:12:34:56:78:00")
	want := netip.AddrFrom16([16]byte{0xfe, 0x80, 8: 0x00, 0x12, 0x34, 0xff, 0xfe, 0x56, 0x78, 0x00}).WithZone("usb1")
	if got := linkLocal(mac, "usb1"); got != want {
		t.Fatalf("linkLocal = %s, want %s", got, want)
	}
}
