// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"net"
	"net/netip"
	"testing"
)

// loopbackName is the loopback adapter's name: "lo", "lo0", or Windows's own.
func loopbackName(t *testing.T) string {
	t.Helper()
	all, err := net.Interfaces()
	if err != nil {
		t.Fatal(err)
	}
	for _, i := range all {
		if i.Flags&net.FlagLoopback != 0 && i.Flags&net.FlagUp != 0 {
			return i.Name
		}
	}
	t.Skip("no loopback adapter here")
	return ""
}

// The bind keeps a board's token on its own adapter: without it the system
// would choose the way. It is tested here with a bind that fails, since the
// real ones exist on Windows and macOS only.
func TestAConnectionThatCannotBeBoundIsNotMade(t *testing.T) {
	lo := loopbackName(t)
	l, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	reachable := l.Addr().(*net.TCPAddr).AddrPort()
	refused := errors.New("bind refused")
	for _, addr := range []netip.AddrPort{reachable, netip.MustParseAddrPort("[::1]:9")} {
		asked := 0
		conn, err := dialByIndex(context.Background(), lo, addr, func(_ uintptr, index int, v6 bool) error {
			asked++
			if index <= 0 || v6 != addr.Addr().Is6() {
				t.Errorf("%s: bound to index %d, v6 %t", addr, index, v6)
			}
			return refused
		})
		if conn != nil || !errors.Is(err, refused) || asked != 1 {
			t.Errorf("%s: dialByIndex = %v, %v after %d binds", addr, conn, err, asked)
		}
		if dialFailure(err) != adapterChanged {
			t.Errorf("%s: %v reads as a board that does not answer", addr, err)
		}
	}
	conn, err := dialByIndex(context.Background(), lo, reachable, func(uintptr, int, bool) error { return nil })
	if err != nil {
		t.Fatalf("a bind that works: %v", err)
	}
	conn.Close()
}

// An adapter unplugged during a probe says nothing about the board's
// diagnostics switch.
func TestAnAdapterThatIsGoneIsNoSilentBoard(t *testing.T) {
	_, err := dialByIndex(context.Background(), "milan-none0", netip.MustParseAddrPort("192.0.2.7:9101"),
		func(uintptr, int, bool) error { t.Error("bound to an adapter that is gone"); return nil })
	if dialFailure(err) != adapterChanged {
		t.Fatalf("dialByIndex = %v", err)
	}
}
