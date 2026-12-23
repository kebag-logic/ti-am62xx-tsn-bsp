// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"strings"
	"testing"
)

const page = `# TYPE board_build_info gauge
board_build_info{version="4.1.0",build="b",model="sk-am62b",kernel="7.3"} 1
# TYPE milan_exporter_build_info gauge
milan_exporter_build_info{version="4.1.0",model="sk-am62b"} 1
`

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
	r := readPage(strings.NewReader("# TYPE up gauge\nup 1\nnode_build_info{board=\"x\"} 1\n"))
	if r.Exporter {
		t.Fatal("a page without milan_exporter_build_info counted as a board")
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
	addr := netip.MustParseAddrPort(strings.TrimPrefix(srv.URL, "http://"))
	r, err := probe(context.Background(), addr, "s3cret")
	if err != nil || !r.Exporter || r.Model != "sk-am62b" {
		t.Fatalf("probe = %+v, %v", r, err)
	}
	if auth != "Bearer s3cret" {
		t.Fatalf("Authorization = %q", auth)
	}
}

func TestProbeFailsOnARefusal(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusUnauthorized)
	}))
	defer srv.Close()
	addr := netip.MustParseAddrPort(strings.TrimPrefix(srv.URL, "http://"))
	if _, err := probe(context.Background(), addr, ""); err == nil {
		t.Fatal("probe took a 401 for a board")
	}
}
