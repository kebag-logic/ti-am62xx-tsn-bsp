// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// fakeNet adds a network interface to a sysfs tree, on a USB device with
// the given IDs, as the kernel lays it out: class/net/<if>/device links to
// the USB interface, whose parent folder is the device.
func fakeNet(t *testing.T, root, iface, vendor, product, mac string) {
	t.Helper()
	dev := filepath.Join(root, "devices/usb1/1-1-"+iface)
	usbIf := filepath.Join(dev, "1-1:1.0")
	netDir := filepath.Join(root, "class/net", iface)
	for _, d := range []string{usbIf, netDir} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	os.WriteFile(filepath.Join(dev, "idVendor"), []byte(vendor+"\n"), 0o644)
	os.WriteFile(filepath.Join(dev, "idProduct"), []byte(product+"\n"), 0o644)
	os.WriteFile(filepath.Join(netDir, "address"), []byte(mac+"\n"), 0o644)
	if err := os.Symlink(usbIf, filepath.Join(netDir, "device")); err != nil {
		t.Fatal(err)
	}
}

func TestListAdaptersKeepsTheBoardsUSBIDsOnly(t *testing.T) {
	root := t.TempDir()
	fakeNet(t, root, "usb1", "1d6b", "0104", "02:12:34:56:78:01")
	fakeNet(t, root, "usb2", "0bda", "8153", "02:aa:bb:cc:dd:01")
	// a PCI card: no USB device above it
	os.MkdirAll(filepath.Join(root, "class/net/pcinet0"), 0o755)
	old := sysfsRoot
	sysfsRoot = root
	defer func() { sysfsRoot = old }()
	found, err := listAdapters()
	if err != nil {
		t.Fatal(err)
	}
	if len(found) != 1 || found[0].Name != "usb1" || found[0].Zone != "usb1" || found[0].MAC.String() != "02:12:34:56:78:01" {
		t.Fatalf("listAdapters = %+v", found)
	}
}

// Round 2 named the zone by the adapter's name, which Go resolves through
// a cache: a board's reboot remakes its adapter under the same name.
func TestTheZoneIsTheAdaptersIndex(t *testing.T) {
	root := t.TempDir()
	fakeNet(t, root, "usb1", "1d6b", "0104", "02:12:34:56:78:01")
	os.WriteFile(filepath.Join(root, "class/net/usb1/ifindex"), []byte("17\n"), 0o644)
	old := sysfsRoot
	sysfsRoot = root
	defer func() { sysfsRoot = old }()
	found, _ := listAdapters()
	if len(found) != 1 || found[0].Index != 17 || found[0].Zone != "17" {
		t.Fatalf("listAdapters = %+v", found)
	}
}

// A board the search does not find must show in a trial's report as what it
// was: another adapter's IDs, or none. Told once, not every 5 s.
func TestTheTrialNamesEveryUSBAdapterOnce(t *testing.T) {
	root := t.TempDir()
	fakeNet(t, root, "usb1", "1d6b", "0104", "02:12:34:56:78:01")
	fakeNet(t, root, "usb2", "0bda", "8153", "02:aa:bb:cc:dd:01")
	old := sysfsRoot
	sysfsRoot = root
	defer func() { sysfsRoot = old }()
	data := t.TempDir()
	r, err := startReport(t.TempDir(), data)
	if err != nil {
		t.Fatal(err)
	}
	for scan := 0; scan < 3; scan++ {
		if found, err := r.listAdapters(); err != nil || len(found) != 1 || found[0].Name != "usb1" {
			t.Fatalf("listAdapters = %+v, %v", found, err)
		}
	}
	r.finish(nil)
	if got := readReport(t, data); strings.Count(got, "USB network adapters: 2 1d6b:0104 0bda:8153") != 1 {
		t.Fatalf("report:\n%s", got)
	}
}
