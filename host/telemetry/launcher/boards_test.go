// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// fakeTracker serves the adapters in *plugged; a board answers at the
// addresses in boards, with its model.
func fakeTracker(t *testing.T, plugged *[]adapter, boards map[string]string) *tracker {
	t.Helper()
	dir := t.TempDir()
	tr := newTracker(defaultSettings(), aliases{}, filepath.Join(dir, "aliases.json"), filepath.Join(dir, "targets.json"))
	tr.list = func() ([]adapter, error) { return *plugged, nil }
	tr.probe = func(_ context.Context, a netip.AddrPort, _ string) (probeResult, error) {
		if model, ok := boards[a.String()]; ok {
			return probeResult{Exporter: true, Model: model}, nil
		}
		return probeResult{}, errors.New("no answer")
	}
	tr.relay = func(port int, target netip.AddrPort) (*relay, error) { return startRelay(port, target) }
	t.Cleanup(tr.closeAll)
	return tr
}

func usbAdapter(name, mac string) adapter {
	m, _ := net.ParseMAC(mac)
	return adapter{Name: name, Zone: name, MAC: m}
}

// at is the exporter's address behind an adapter with the computer's MAC
// hostMAC, named zone (the privacy check refuses such addresses as text).
func at(hostMAC, zone string) string {
	m, _ := net.ParseMAC(hostMAC)
	board, _ := boardMAC(m)
	return netip.AddrPortFrom(linkLocal(board, zone), exporterPort).String()
}

func TestScanFindsBoardsAndDropsTheUnplugged(t *testing.T) {
	plugged := []adapter{usbAdapter("usb1", "02:12:34:56:78:01"), usbAdapter("usb2", "02:aa:bb:cc:dd:01"),
		usbAdapter("usb3", "02:00:00:00:00:05")}
	tr := fakeTracker(t, &plugged, map[string]string{
		at("02:12:34:56:78:01", "usb1"): "pocketbeagle2",
		at("02:aa:bb:cc:dd:01", "usb2"): "sk-am62b",
	})
	if !tr.scan(context.Background()) {
		t.Fatal("the first scan found no board")
	}
	ports := tr.ports()
	if len(ports) != 2 || ports["pocketbeagle2-1"] == 0 || ports["sk-am62b-1"] == 0 {
		t.Fatalf("ports %v", ports)
	}
	if tr.scan(context.Background()) {
		t.Fatal("a scan with nothing new reported a change")
	}
	plugged = plugged[1:]
	if !tr.scan(context.Background()) || len(tr.ports()) != 1 {
		t.Fatalf("after unplugging usb1: %v", tr.ports())
	}
	data, _ := os.ReadFile(tr.targetsPath)
	if strings.Contains(string(data), "pocketbeagle2-1") || !strings.Contains(string(data), "sk-am62b-1") {
		t.Fatalf("targets file %s", data)
	}
}

func TestABoardKeepsItsAliasAfterAReplug(t *testing.T) {
	plugged := []adapter{usbAdapter("usb1", "02:12:34:56:78:01")}
	tr := fakeTracker(t, &plugged, map[string]string{
		at("02:12:34:56:78:01", "usb1"): "pocketbeagle2",
		at("02:12:34:56:78:01", "usb7"): "pocketbeagle2",
	})
	tr.scan(context.Background())
	plugged = nil
	tr.scan(context.Background())
	// back on another interface name, as a replugged gadget may be
	plugged = []adapter{usbAdapter("usb7", "02:12:34:56:78:01")}
	tr.scan(context.Background())
	if _, ok := tr.ports()["pocketbeagle2-1"]; !ok || len(tr.ports()) != 1 {
		t.Fatalf("after a replug: %v", tr.ports())
	}
}

func TestASettingsBoardIsProbedAtItsAddress(t *testing.T) {
	var plugged []adapter
	tr := fakeTracker(t, &plugged, map[string]string{"192.0.2.7:9101": "sk-am62b"})
	tr.settings.Boards = []string{"192.0.2.7"}
	tr.scan(context.Background())
	if _, ok := tr.ports()["sk-am62b-1"]; !ok {
		t.Fatalf("ports %v", tr.ports())
	}
}
