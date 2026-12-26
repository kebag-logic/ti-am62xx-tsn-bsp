// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
)

// fakeBoard is an exporter on loopback: it counts the requests that reach
// it, keeps the last one, and serve answers them.
type fakeBoard struct {
	asked atomic.Int32
	last  atomic.Pointer[http.Request]
	serve func(http.ResponseWriter, *http.Request)
}

func newFakeBoard(t *testing.T, serve func(http.ResponseWriter, *http.Request)) (*fakeBoard, *httptest.Server) {
	t.Helper()
	b := &fakeBoard{serve: serve}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b.asked.Add(1)
		b.last.Store(r.Clone(r.Context()))
		b.serve(w, r)
	}))
	t.Cleanup(srv.Close)
	return b, srv
}

func servePage(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "text/plain; version=0.0.4")
	w.Write([]byte(page))
}

func relayFor(t *testing.T, b boardAt) *relay {
	t.Helper()
	r, err := startRelay(0, b)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(r.Close)
	return r
}

func relayURL(r *relay, path string) string {
	return "http://127.0.0.1:" + strconv.Itoa(r.Port()) + path
}

// status sends one request to the relay and gives the answer's status.
func status(t *testing.T, method, url string, body io.Reader, header http.Header) int {
	t.Helper()
	req, _ := http.NewRequest(method, url, body)
	for k, v := range header {
		req.Header[k] = v
	}
	if h := header.Get("Host"); h != "" {
		req.Host = h // Go's client sends req.Host, not the header
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	return resp.StatusCode
}

func TestRelayGivesTheBoardsPageWithItsType(t *testing.T) {
	_, srv := newFakeBoard(t, servePage)
	r := relayFor(t, onLoopback(t, srv, ""))
	resp, err := http.Get(relayURL(r, "/metrics"))
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	got, _ := io.ReadAll(resp.Body)
	if resp.StatusCode != 200 || string(got) != page || !strings.HasPrefix(resp.Header.Get("Content-Type"), "text/plain") {
		t.Fatalf("relayed %d %q %q", resp.StatusCode, resp.Header.Get("Content-Type"), got)
	}
}

// Round 1's relay copied bytes both ways: whatever the client sent, the
// board got, and the token had to stay with Prometheus.
func TestTheRelaySendsItsOwnRequestWithTheBoardsToken(t *testing.T) {
	board, srv := newFakeBoard(t, servePage)
	r := relayFor(t, onLoopback(t, srv, "s3cret"))
	status(t, http.MethodGet, relayURL(r, "/metrics"), nil, http.Header{
		"Authorization":   {"Bearer someone-elses"},
		"X-Forwarded-For": {"198.51.100.9"},
	})
	got := board.last.Load()
	if got == nil || got.Header.Get("Authorization") != "Bearer s3cret" || got.Header.Get("X-Forwarded-For") != "" {
		t.Fatalf("the board got %+v", got)
	}
}

func TestARefusedTokenReachesPrometheus(t *testing.T) {
	_, srv := newFakeBoard(t, func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusUnauthorized) })
	r := relayFor(t, onLoopback(t, srv, "wrong"))
	if got := status(t, http.MethodGet, relayURL(r, "/metrics"), nil, nil); got != http.StatusUnauthorized {
		t.Fatalf("status %d", got)
	}
}

func TestAnythingButABodylessGetOfMetricsStaysHere(t *testing.T) {
	board, srv := newFakeBoard(t, servePage)
	r := relayFor(t, onLoopback(t, srv, "s3cret"))
	upgrade := http.Header{"Connection": {"Upgrade"}, "Upgrade": {"websocket"}}
	cases := []struct {
		method, path, body string
		header             http.Header
		want               int
	}{
		{"GET", "/", "", nil, http.StatusNotFound},
		{"GET", "/debug/pprof/", "", nil, http.StatusNotFound},
		{"POST", "/metrics", "", nil, http.StatusMethodNotAllowed},
		{"PUT", "/metrics", "x", nil, http.StatusMethodNotAllowed},
		{"GET", "/metrics", "x", nil, http.StatusBadRequest},
		{"GET", "/metrics?name[]=up", "", nil, http.StatusBadRequest},
		{"GET", "/metrics", "", upgrade, http.StatusBadRequest},
		// DNS rebinding: a web page's request names the page's host
		{"GET", "/metrics", "", http.Header{"Host": {"rebind.example:" + strconv.Itoa(r.Port())}}, http.StatusMisdirectedRequest},
		{"GET", "/metrics", "", http.Header{"Host": {"localhost:" + strconv.Itoa(r.Port())}}, http.StatusMisdirectedRequest},
	}
	for _, c := range cases {
		var body io.Reader
		if c.body != "" {
			body = strings.NewReader(c.body)
		}
		if got := status(t, c.method, relayURL(r, c.path), body, c.header); got != c.want {
			t.Errorf("%s %s with %q %v: %d, want %d", c.method, c.path, c.body, c.header, got, c.want)
		}
	}
	if n := board.asked.Load(); n != 0 {
		t.Fatalf("%d refused requests reached the board", n)
	}
}

func TestRelayRefusesASecondScrapeInFlight(t *testing.T) {
	entered, hold := make(chan struct{}), make(chan struct{})
	_, srv := newFakeBoard(t, func(w http.ResponseWriter, r *http.Request) {
		entered <- struct{}{}
		<-hold
		servePage(w, r)
	})
	r := relayFor(t, onLoopback(t, srv, ""))
	first := make(chan int)
	go func() {
		resp, err := http.Get(relayURL(r, "/metrics"))
		if err != nil {
			first <- 0
			return
		}
		resp.Body.Close()
		first <- resp.StatusCode
	}()
	<-entered // the first scrape is at the board
	second := status(t, http.MethodGet, relayURL(r, "/metrics"), nil, nil)
	close(hold)
	if second != http.StatusServiceUnavailable {
		t.Fatalf("second scrape in flight: %d", second)
	}
	if got := <-first; got != 200 {
		t.Fatalf("first scrape: %d", got)
	}
}

// silentBoard takes each connection and closes it unanswered. It keeps its
// port until the test ends: a fake board's port closed and left free can be
// the next one the kernel gives the relay, which then scrapes itself and
// answers 503, its own scrape in flight (#170).
func silentBoard(t *testing.T) boardAt {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			c.Close()
		}
	}()
	return boardAt{Adapter: "lo", Addr: netip.MustParseAddrPort(ln.Addr().String())}
}

func TestABoardThatDoesNotAnswerIsABadGateway(t *testing.T) {
	r := relayFor(t, silentBoard(t))
	if got := status(t, http.MethodGet, relayURL(r, "/metrics"), nil, nil); got != http.StatusBadGateway {
		t.Fatalf("status %d", got)
	}
}

// pageLimit is the README's 4 MiB, written out: a fixture made from
// relayMaxBytes would move with it and pass any limit.
const pageLimit = 4 << 20

// Round 2 cut an oversized page at the limit: a cut on a line's end still
// parses, and Prometheus took half a page for a whole one. So the limit is
// tested on its byte: a valid page of exactly 4 MiB passes whole, and one byte
// more fails, as does one more whole sample, without and with a declared
// length.
func TestAPageOverTheLimitFailsTheScrapeOnItsByte(t *testing.T) {
	sample := "milan_x 1\n"
	full := sample + strings.Repeat("\n", pageLimit-len(sample)) // blank lines parse as nothing
	for _, c := range []struct {
		name string
		page string
		want int
	}{
		{"at the limit", full, http.StatusOK},
		{"one byte over it", full + "\n", http.StatusBadGateway},
		{"one sample over it", full + "milan_y 1\n", http.StatusBadGateway},
	} {
		for name, withLength := range map[string]bool{"streamed": false, "with its length": true} {
			_, srv := newFakeBoard(t, func(w http.ResponseWriter, _ *http.Request) {
				if withLength {
					w.Header().Set("Content-Length", strconv.Itoa(len(c.page)))
				}
				w.Write([]byte(c.page))
			})
			r := relayFor(t, onLoopback(t, srv, ""))
			resp, err := http.Get(relayURL(r, "/metrics"))
			if err != nil {
				t.Fatal(err)
			}
			body, err := io.ReadAll(resp.Body)
			resp.Body.Close()
			switch {
			case err != nil:
				t.Fatalf("%s, %s: %v", c.name, name, err)
			case resp.StatusCode != c.want:
				t.Errorf("%s, %s: status %d, not %d", c.name, name, resp.StatusCode, c.want)
			case c.want == http.StatusOK && string(body) != c.page:
				t.Errorf("%s, %s: %d bytes relayed of %d", c.name, name, len(body), len(c.page))
			}
		}
	}
}

func TestAPageCutShortFailsTheScrape(t *testing.T) {
	_, srv := newFakeBoard(t, func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Length", "100000")
		w.Write([]byte("milan_x 1\n"))
	})
	r := relayFor(t, onLoopback(t, srv, ""))
	if got := status(t, http.MethodGet, relayURL(r, "/metrics"), nil, nil); got != http.StatusBadGateway {
		t.Fatalf("status %d", got)
	}
}

func TestRelayListensOnLoopbackOnly(t *testing.T) {
	_, srv := newFakeBoard(t, servePage)
	r := relayFor(t, onLoopback(t, srv, ""))
	if a := r.listener.Addr().(*net.TCPAddr); !a.IP.Equal(net.IPv4(127, 0, 0, 1)) {
		t.Fatalf("relay listens on %s", a)
	}
}

// A trial's report counts on these: a page that Prometheus did not get whole,
// or an answer that was no page, must not read as served.
func TestTheRelayCountsPagesAndFailedScrapes(t *testing.T) {
	answer := servePage
	_, srv := newFakeBoard(t, func(w http.ResponseWriter, r *http.Request) { answer(w, r) })
	r := relayFor(t, onLoopback(t, srv, ""))
	scrape := func() { status(t, "GET", relayURL(r, "/metrics"), nil, nil) }
	scrape()
	scrape()
	answer = func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusUnauthorized) }
	scrape()
	srv.Close()
	scrape()
	status(t, "GET", relayURL(r, "/other"), nil, nil) // refused here: no scrape of the board
	if r.pages.Load() != 2 || r.failures.Load() != 2 {
		t.Fatalf("%d pages, %d failures", r.pages.Load(), r.failures.Load())
	}
}
