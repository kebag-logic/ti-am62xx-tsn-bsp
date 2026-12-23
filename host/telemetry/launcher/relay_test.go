// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"io"
	"net"
	"net/netip"
	"testing"
	"time"
)

// fakeBoard listens like the exporter: it reads a request, answers, closes.
// hold, when not nil, keeps each connection open until it is closed.
func fakeBoard(t *testing.T, hold chan struct{}) netip.AddrPort {
	t.Helper()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { l.Close() })
	go func() {
		for {
			c, err := l.Accept()
			if err != nil {
				return
			}
			go func() {
				defer c.Close()
				buf := make([]byte, 64)
				c.Read(buf)
				if hold != nil {
					<-hold
				}
				c.Write([]byte("HTTP/1.1 200 OK\r\n\r\npage"))
			}()
		}
	}()
	return netip.MustParseAddrPort(l.Addr().String())
}

func ask(t *testing.T, port int) (string, error) {
	t.Helper()
	c, err := net.Dial("tcp", netip.AddrPortFrom(netip.MustParseAddr("127.0.0.1"), uint16(port)).String())
	if err != nil {
		return "", err
	}
	defer c.Close()
	c.SetDeadline(time.Now().Add(2 * time.Second))
	c.Write([]byte("GET /metrics HTTP/1.1\r\n\r\n"))
	got, err := io.ReadAll(c)
	return string(got), err
}

func TestRelayCarriesAScrapeBothWays(t *testing.T) {
	r, err := startRelay(0, fakeBoard(t, nil))
	if err != nil {
		t.Fatal(err)
	}
	defer r.Close()
	got, err := ask(t, r.Port())
	if err != nil || got != "HTTP/1.1 200 OK\r\n\r\npage" {
		t.Fatalf("relayed answer %q, %v", got, err)
	}
}

func TestRelayListensOnLoopbackOnly(t *testing.T) {
	r, err := startRelay(0, fakeBoard(t, nil))
	if err != nil {
		t.Fatal(err)
	}
	defer r.Close()
	if a := r.listener.Addr().(*net.TCPAddr); !a.IP.IsLoopback() {
		t.Fatalf("relay listens on %s", a)
	}
}

func TestRelayRefusesASecondScrapeInFlight(t *testing.T) {
	hold := make(chan struct{})
	r, err := startRelay(0, fakeBoard(t, hold))
	if err != nil {
		t.Fatal(err)
	}
	defer r.Close()
	first := make(chan string)
	go func() {
		got, _ := ask(t, r.Port())
		first <- got
	}()
	time.Sleep(100 * time.Millisecond)
	if got, _ := ask(t, r.Port()); got != "" {
		t.Fatalf("second scrape got %q while the first was in flight", got)
	}
	close(hold)
	if got := <-first; got != "HTTP/1.1 200 OK\r\n\r\npage" {
		t.Fatalf("first scrape got %q", got)
	}
}
