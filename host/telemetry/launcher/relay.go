// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// Prometheus scrapes a loopback port; the relay carries each scrape to the
// board's scoped address. That hides the zone, which each OS writes in its
// own way and not every tool parses, and keeps every listener on 127.0.0.1.

import (
	"io"
	"net"
	"net/netip"
	"sync"
	"time"
)

// relayTimeout bounds one relayed connection: Prometheus gives up at 4 s.
const relayTimeout = 5 * time.Second

// relay forwards connections from a loopback listener to one board, one at
// a time: the exporter answers one client at a time anyway, and a second
// scrape in flight would only wait there.
type relay struct {
	listener net.Listener
	target   netip.AddrPort
	busy     sync.Mutex
	done     chan struct{}
}

// startRelay listens on 127.0.0.1:port and forwards to target.
func startRelay(port int, target netip.AddrPort) (*relay, error) {
	l, err := net.Listen("tcp", netip.AddrPortFrom(netip.MustParseAddr("127.0.0.1"), uint16(port)).String())
	if err != nil {
		return nil, err
	}
	r := &relay{listener: l, target: target, done: make(chan struct{})}
	go r.serve()
	return r, nil
}

// Port is the loopback port the relay listens on.
func (r *relay) Port() int {
	return r.listener.Addr().(*net.TCPAddr).Port
}

// Close stops the listener; a connection in flight ends at its deadline.
func (r *relay) Close() {
	r.listener.Close()
	<-r.done
}

func (r *relay) serve() {
	defer close(r.done)
	for {
		conn, err := r.listener.Accept()
		if err != nil {
			return
		}
		if !r.busy.TryLock() {
			// refused at once: Prometheus counts a failed scrape, never a slow one
			conn.Close()
			continue
		}
		go func() {
			defer r.busy.Unlock()
			r.forward(conn)
		}()
	}
}

// forward copies both ways until either side closes or the deadline passes.
func (r *relay) forward(client net.Conn) {
	defer client.Close()
	deadline := time.Now().Add(relayTimeout)
	board, err := net.DialTimeout("tcp", r.target.String(), relayTimeout)
	if err != nil {
		return
	}
	defer board.Close()
	client.SetDeadline(deadline)
	board.SetDeadline(deadline)
	sent := make(chan struct{})
	go func() {
		io.Copy(board, client)
		// the request is whole: the exporter may now answer and close
		if tcp, ok := board.(*net.TCPConn); ok {
			tcp.CloseWrite()
		}
		close(sent)
	}()
	io.Copy(client, board)
	client.Close()
	<-sent
}
