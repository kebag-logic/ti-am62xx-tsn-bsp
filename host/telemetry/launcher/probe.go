// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// A board is an adapter whose computed board address answers GET /metrics
// with the exporter's build line. That answer also names the board's model.

import (
	"bufio"
	"context"
	"errors"
	"io"
	"net"
	"net/http"
	"net/netip"
	"regexp"
	"strconv"
	"syscall"
	"time"
)

// The board's USB IDs (docs/windows-hosts.md), and the exporter's port.
const (
	usbVendor    = "1d6b"
	usbProduct   = "0104"
	exporterPort = 9101
	probeTimeout = 3 * time.Second
	// a page is about 30 kB; the build line comes near its end
	probeMaxBytes = 512 << 10
)

// adapter is one of the computer's network adapters with the board's USB IDs.
// Zone is what a scoped address names it by: its index on Linux and
// Windows, its name on macOS. Index tells a replugged adapter from the old one.
type adapter struct {
	Name  string
	Zone  string
	Index int
	MAC   net.HardwareAddr
}

// boardAt is a place a board may answer: an address behind one adapter, and
// the token that board wants, if the user gave one for that adapter.
type boardAt struct {
	Adapter string // every connection is bound to this adapter
	Addr    netip.AddrPort
	Token   string
}

var (
	buildInfoLine = regexp.MustCompile(`^milan_exporter_build_info\{`)
	// the model is "model": "board" is the alias this launcher gives the board
	modelLabel = regexp.MustCompile(`^milan_exporter_build_info\{.*\bmodel="([a-z0-9-]+)"`)
)

// probeResult is what a probe learnt: whether the exporter answered, and the
// board's model ("" when the page does not say).
type probeResult struct {
	Exporter bool
	Model    string
}

// failure is why a probe found no board, in the words the user is told.
type failure int

const (
	noAnswer       failure = iota + 1 // nothing listens, or the link is down
	tokenRefused                      // 401: no token, or the wrong one
	notABoard                         // a page without the exporter's build line
	otherStatus                       // any other status, a redirect included
	adapterChanged                    // the adapter went or was remade during the probe
)

// probeError is a probe that found no board, and why.
type probeError struct {
	kind   failure
	detail string
}

func (e *probeError) Error() string { return e.detail }

// dial is dialAdapter; tests replace it.
var dial = dialAdapter

// boardClient reaches b only: no proxy, no redirect, one connection a
// request, each bound to b's adapter whatever the URL says.
func boardClient(b boardAt, timeout time.Duration) *http.Client {
	dial := dial // taken once: a dial still running never sees a test's swap
	return &http.Client{
		Timeout: timeout,
		Transport: &http.Transport{
			Proxy: nil,
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				return dial(ctx, b.Adapter, b.Addr)
			},
			DisableKeepAlives:      true,
			MaxResponseHeaderBytes: 16 << 10,
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
}

// boardRequest is a GET of b's /metrics, with b's token if it has one.
func boardRequest(ctx context.Context, b boardAt) (*http.Request, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, metricsURL(b.Addr), nil)
	if err != nil {
		return nil, err
	}
	if b.Token != "" {
		req.Header.Set("Authorization", "Bearer "+b.Token)
	}
	return req, nil
}

// probe fetches b's /metrics and reads it for the exporter's lines.
func probe(ctx context.Context, b boardAt) (probeResult, error) {
	req, err := boardRequest(ctx, b)
	if err != nil {
		return probeResult{}, err
	}
	resp, err := boardClient(b, probeTimeout).Do(req)
	if err != nil {
		return probeResult{}, &probeError{dialFailure(err), err.Error()}
	}
	defer resp.Body.Close()
	switch {
	case resp.StatusCode == http.StatusUnauthorized:
		return probeResult{}, &probeError{tokenRefused, resp.Status}
	case resp.StatusCode != http.StatusOK:
		return probeResult{}, &probeError{otherStatus, resp.Status}
	}
	r := readPage(io.LimitReader(resp.Body, probeMaxBytes))
	if !r.Exporter {
		return r, &probeError{notABoard, "no milan_exporter_build_info"}
	}
	return r, nil
}

// dialFailure tells an adapter remade under the probe (its old index or
// name no longer leads to it) from a board that does not answer.
func dialFailure(err error) failure {
	if errors.Is(err, syscall.EINVAL) || errors.Is(err, syscall.ENODEV) || errors.Is(err, syscall.ENXIO) {
		return adapterChanged
	}
	return noAnswer
}

// readPage finds the exporter's build line and the board's model in a page.
func readPage(page io.Reader) probeResult {
	var r probeResult
	lines := bufio.NewScanner(page)
	for lines.Scan() {
		line := lines.Bytes()
		if buildInfoLine.Match(line) {
			r.Exporter = true
		}
		if m := modelLabel.FindSubmatch(line); m != nil {
			r.Model = string(m[1])
		}
	}
	return r
}

// metricsURL is the exporter's URL at addr; a zone is escaped as %25.
func metricsURL(addr netip.AddrPort) string {
	host := addr.Addr().WithZone("").String()
	if addr.Addr().Is6() {
		host = "[" + host
		if zone := addr.Addr().Zone(); zone != "" {
			host += "%25" + zone
		}
		host += "]"
	}
	return "http://" + host + ":" + strconv.Itoa(int(addr.Port())) + "/metrics"
}
