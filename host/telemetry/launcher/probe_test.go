// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"net/url"
	"os"
	"strings"
	"sync/atomic"
	"syscall"
	"testing"
)

const page = `# TYPE board_build_info gauge
board_build_info{version="4.1.0",build="b",model="sk-am62b",kernel="7.3"} 1
# TYPE milan_exporter_build_info gauge
milan_exporter_build_info{version="4.1.0",model="sk-am62b"} 1
`

// onLoopback is a test board's place: the server's address, behind lo.
func onLoopback(t *testing.T, srv *httptest.Server, token string) boardAt {
	t.Helper()
	return boardAt{Adapter: "lo", Addr: netip.MustParseAddrPort(strings.TrimPrefix(srv.URL, "http://")), Token: token}
}

func kindOf(err error) failure {
	var p *probeError
	if errors.As(err, &p) {
		return p.kind
	}
	return 0
}

func TestReadPageFindsTheExporterAndTheModel(t *testing.T) {
	r := readPage(strings.NewReader(page))
	if !r.Exporter || r.Model != "sk-am62b" {
		t.Fatalf("readPage = %+v", r)
	}
}

func TestTheModelComesFromTheExportersOwnLine(t *testing.T) {
	// "board" is the alias the launcher adds; a page that calls the model so is not read for it
	r := readPage(strings.NewReader("board_build_info{board=\"sk-am62b\"} 1\nmilan_exporter_build_info{version=\"4.1.0\"} 1\n"))
	if !r.Exporter || r.Model != "" {
		t.Fatalf("readPage = %+v", r)
	}
}

func TestAnotherGadgetsPageIsNoBoard(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte("# TYPE up gauge\nup 1\nnode_build_info{board=\"x\"} 1\n"))
	}))
	defer srv.Close()
	if _, err := probe(context.Background(), onLoopback(t, srv, "")); kindOf(err) != notABoard {
		t.Fatalf("probe = %v, want not a board", err)
	}
}

func TestMetricsURLEscapesTheZone(t *testing.T) {
	cases := map[string]string{
		"[fe80::1%usb1]:9101": "http://[fe80::1%25usb1]:9101/metrics",
		"192.0.2.7:9101":      "http://192.0.2.7:9101/metrics",
	}
	for in, want := range cases {
		if got := metricsURL(netip.MustParseAddrPort(in)); got != want {
			t.Errorf("metricsURL(%s) = %s, want %s", in, got, want)
		}
	}
}

func TestProbeSendsTheTokenAndReadsThePage(t *testing.T) {
	var auth string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		auth = r.Header.Get("Authorization")
		if r.URL.Path != "/metrics" {
			http.NotFound(w, r)
			return
		}
		w.Write([]byte(page))
	}))
	defer srv.Close()
	r, err := probe(context.Background(), onLoopback(t, srv, "s3cret"))
	if err != nil || !r.Exporter || r.Model != "sk-am62b" {
		t.Fatalf("probe = %+v, %v", r, err)
	}
	if auth != "Bearer s3cret" {
		t.Fatalf("Authorization = %q", auth)
	}
}

func TestProbeTellsARefusedToken(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusUnauthorized)
	}))
	defer srv.Close()
	if _, err := probe(context.Background(), onLoopback(t, srv, "")); kindOf(err) != tokenRefused {
		t.Fatalf("probe = %v, want a refused token", err)
	}
}

// Round 1's probe used Go's default client: a proxy from the environment
// received the token, and a redirect was followed.
func TestTheBoardClientHasNoProxyAndFollowsNoRedirect(t *testing.T) {
	transport := boardClient(boardAt{Adapter: "lo"}, probeTimeout).Transport.(*http.Transport)
	if transport.Proxy != nil {
		t.Fatal("the board client takes a proxy")
	}
	var elsewhere atomic.Int32
	other := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		elsewhere.Add(1)
		w.Write([]byte(page))
	}))
	defer other.Close()
	var asked atomic.Int32
	board := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		asked.Add(1)
		http.Redirect(w, r, other.URL+"/metrics", http.StatusFound)
	}))
	defer board.Close()
	_, err := probe(context.Background(), onLoopback(t, board, "s3cret"))
	if kindOf(err) != otherStatus || asked.Load() != 1 || elsewhere.Load() != 0 {
		t.Fatalf("probe = %v, board asked %d times, the redirect's target %d", err, asked.Load(), elsewhere.Load())
	}
}

func TestEveryConnectionIsBoundToTheBoardsAdapter(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.Write([]byte(page)) }))
	defer srv.Close()
	b := onLoopback(t, srv, "")
	if _, err := probe(context.Background(), b); err != nil {
		t.Fatalf("through lo: %v", err)
	}
	// the server is on loopback: bound to any other adapter, nothing reaches it
	others := []string{"milan-none0"}
	if ifaces, err := net.Interfaces(); err == nil {
		for _, i := range ifaces {
			if i.Flags&net.FlagLoopback == 0 && i.Flags&net.FlagUp != 0 {
				others = append(others, i.Name)
				break
			}
		}
	}
	for _, name := range others {
		b.Adapter = name
		if _, err := probe(context.Background(), b); kindOf(err) != noAnswer && kindOf(err) != adapterChanged {
			t.Errorf("bound to %s: probe = %v, want no answer", name, err)
		}
	}
}

// Round 2 took a remade adapter's dial error for a board with DIAG off.
func TestAnAdapterRemadeUnderTheProbeIsToldApart(t *testing.T) {
	for errno, want := range map[syscall.Errno]failure{
		syscall.EINVAL: adapterChanged, syscall.ENODEV: adapterChanged, syscall.ECONNREFUSED: noAnswer,
	} {
		// as the client returns it: the URL's error around the dial's
		err := &url.Error{Op: "Get", URL: "http://[fe80::1%257]:9101/metrics",
			Err: &net.OpError{Op: "dial", Net: "tcp", Err: os.NewSyscallError("connect", errno)}}
		if got := dialFailure(err); got != want {
			t.Errorf("%v: kind %d, want %d", errno, got, want)
		}
	}
}
