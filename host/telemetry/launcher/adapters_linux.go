// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// On Linux the adapters come from sysfs, as host/linux/check.sh reads them.

import (
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// sysfsRoot is /sys; tests point it at a tree of their own.
var sysfsRoot = "/sys"

// listAdapters returns every network adapter whose USB device has the
// board's IDs. The IDs are a generic gadget's: the probe of /metrics, not
// this list, says whether a board answers there.
func listAdapters() ([]adapter, error) {
	names, err := os.ReadDir(filepath.Join(sysfsRoot, "class/net"))
	if err != nil {
		return nil, err
	}
	var found []adapter
	for _, entry := range names {
		name := entry.Name()
		dev, ok := usbDevice(name)
		if !ok || readAttr(dev, "idVendor") != usbVendor || readAttr(dev, "idProduct") != usbProduct {
			continue
		}
		mac, err := net.ParseMAC(readAttr(filepath.Join(sysfsRoot, "class/net", name), "address"))
		if err != nil {
			continue
		}
		index, _ := strconv.Atoi(readAttr(filepath.Join(sysfsRoot, "class/net", name), "ifindex"))
		found = append(found, adapter{Name: name, Zone: zone(name, index), Index: index, MAC: mac})
	}
	return found, nil
}

// usbDevice returns the USB device of a network interface: the nearest
// parent folder with an idVendor (the interface's own device is the USB
// interface, its parent the device).
func usbDevice(iface string) (string, bool) {
	dir, err := filepath.EvalSymlinks(filepath.Join(sysfsRoot, "class/net", iface, "device"))
	if err != nil {
		return "", false
	}
	for i := 0; i < 3 && dir != "/" && dir != "."; i++ {
		if _, err := os.Stat(filepath.Join(dir, "idVendor")); err == nil {
			return dir, true
		}
		dir = filepath.Dir(dir)
	}
	return "", false
}

// readAttr returns a sysfs attribute's first line, or "".
func readAttr(dir, name string) string {
	data, err := os.ReadFile(filepath.Join(dir, name))
	if err != nil {
		return ""
	}
	line, _, _ := strings.Cut(string(data), "\n")
	return strings.TrimSpace(line)
}

// zone is the adapter's index as a scoped address's zone. Go resolves a
// zone name through a cache it refreshes at most once a minute: after a
// board's reboot remakes its adapter under the same name, the name would
// still lead to the old index. The name serves only when sysfs gives no index.
func zone(name string, index int) string {
	if index > 0 {
		return strconv.Itoa(index)
	}
	return name
}
