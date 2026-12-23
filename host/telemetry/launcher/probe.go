// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// A board is an adapter whose computed board address answers GET /metrics
// with the exporter's build line. That answer also names the board's model.

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"regexp"
	"strconv"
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
// Zone is what a scoped address names it by: its name on Linux and macOS,
// its index on Windows.
type adapter struct {
	Name string
	Zone string
	MAC  net.HardwareAddr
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

// probe fetches /metrics from addr and reads it for the exporter's lines.
func probe(ctx context.Context, addr netip.AddrPort, token string) (probeResult, error) {
	ctx, cancel := context.WithTimeout(ctx, probeTimeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, metricsURL(addr), nil)
	if err != nil {
		return probeResult{}, err
	}
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return probeResult{}, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return probeResult{}, fmt.Errorf("%s answered %s", addr, resp.Status)
	}
	return readPage(io.LimitReader(resp.Body, probeMaxBytes)), nil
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
