// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// Prometheus scrapes a loopback port; the relay turns each scrape into a
// new GET of the board's /metrics, over the board's adapter, with the
// board's token. That hides the zone, which each OS writes in its own way,
// keeps every listener on 127.0.0.1, and lets nothing but that one request
// reach the board: no other path, method, body or client header.

import (
	"context"
	"io"
	"net"
	"net/http"
	"net/netip"
	"strconv"
	"sync"
	"time"
)

const (
	// relayTimeout bounds one scrape: Prometheus gives up at 4 s
	relayTimeout = 5 * time.Second
	// a page is about 30 kB, at most 2 MB (the exporter's cap)
	relayMaxBytes = 4 << 20
)

// relay serves one board on one loopback port, one scrape at a time: the
// exporter answers one client at a time anyway.
type relay struct {
	listener net.Listener
	server   *http.Server
	board    boardAt
	busy     sync.Mutex
	done     chan struct{}
}

// startRelay listens on 127.0.0.1:port and relays scrapes to b.
func startRelay(port int, b boardAt) (*relay, error) {
	l, err := net.Listen("tcp", netip.AddrPortFrom(netip.MustParseAddr("127.0.0.1"), uint16(port)).String())
	if err != nil {
		return nil, err
	}
	r := &relay{listener: l, board: b, done: make(chan struct{})}
	r.server = &http.Server{
		Handler:           http.HandlerFunc(r.scrape),
		ReadHeaderTimeout: 2 * time.Second,
		WriteTimeout:      relayTimeout,
		MaxHeaderBytes:    8 << 10,
	}
	go func() {
		defer close(r.done)
		r.server.Serve(l)
	}()
	return r, nil
}

// Port is the loopback port the relay listens on.
func (r *relay) Port() int {
	return r.listener.Addr().(*net.TCPAddr).Port
}

// Board is where the relay sends its scrapes.
func (r *relay) Board() boardAt {
	return r.board
}

// Close stops the relay and any scrape in flight.
func (r *relay) Close() {
	r.server.Close()
	<-r.done
}

// scrape answers a bodyless GET /metrics, with no query, sent to
// 127.0.0.1:<its port>, with the board's page; anything else is refused
// here and never reaches the board.
func (r *relay) scrape(w http.ResponseWriter, req *http.Request) {
	switch {
	case req.URL.Path != "/metrics":
		http.NotFound(w, req)
		return
	case req.Method != http.MethodGet:
		w.Header().Set("Allow", "GET")
		http.Error(w, "GET only", http.StatusMethodNotAllowed)
		return
	case req.ContentLength != 0 || len(req.TransferEncoding) > 0:
		http.Error(w, "no body", http.StatusBadRequest)
		return
	case req.Host != r.listener.Addr().String():
		// a web page reaching here by DNS rebinding names its own host
		http.Error(w, "this relay answers 127.0.0.1 only", http.StatusMisdirectedRequest)
		return
	case req.URL.RawQuery != "" || req.Header.Get("Upgrade") != "":
		// the exporter takes neither: refused, not quietly dropped
		http.Error(w, "no query, no upgrade", http.StatusBadRequest)
		return
	}
	if !r.busy.TryLock() {
		// refused at once: Prometheus counts a failed scrape, never a slow one
		http.Error(w, "a scrape is in flight", http.StatusServiceUnavailable)
		return
	}
	defer r.busy.Unlock()
	ctx, cancel := context.WithTimeout(req.Context(), relayTimeout)
	defer cancel()
	out, err := boardRequest(ctx, r.board)
	if err != nil {
		http.Error(w, err.Error(), http.StatusInternalServerError)
		return
	}
	resp, err := boardClient(r.board, relayTimeout).Do(out)
	if err != nil {
		http.Error(w, "the board did not answer", http.StatusBadGateway)
		return
	}
	defer resp.Body.Close()
	copyAnswer(w, resp)
}

// copyAnswer gives Prometheus the board's status, page and content type.
// The page is read whole first: one over relayMaxBytes, or cut short, is a
// 502, which Prometheus counts as a failed scrape. A cut page could parse.
func copyAnswer(w http.ResponseWriter, resp *http.Response) {
	if resp.ContentLength > relayMaxBytes {
		http.Error(w, "the board's page is over the relay's limit", http.StatusBadGateway)
		return
	}
	page, err := io.ReadAll(io.LimitReader(resp.Body, relayMaxBytes+1))
	switch {
	case err != nil:
		http.Error(w, "the board's page was cut short", http.StatusBadGateway)
		return
	case len(page) > relayMaxBytes:
		http.Error(w, "the board's page is over the relay's limit", http.StatusBadGateway)
		return
	}
	if v := resp.Header.Get("Content-Type"); v != "" {
		w.Header().Set("Content-Type", v)
	}
	w.Header().Set("Content-Length", strconv.Itoa(len(page)))
	w.WriteHeader(resp.StatusCode)
	w.Write(page)
}
