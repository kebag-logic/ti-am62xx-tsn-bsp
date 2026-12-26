// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// On Linux the adapters come from sysfs, as host/linux/check.sh reads them.

import (
	"context"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// sysfsRoot is /sys; tests point it at a tree of their own.
var sysfsRoot = "/sys"

// usbAdapters returns every network adapter on a USB device.
func usbAdapters(context.Context) ([]adapter, error) {
	names, err := os.ReadDir(filepath.Join(sysfsRoot, "class/net"))
	if err != nil {
		return nil, err
	}
	var found []adapter
	for _, entry := range names {
		name := entry.Name()
		dev, ok := usbDevice(name)
		if !ok {
			continue
		}
		mac, err := net.ParseMAC(readAttr(filepath.Join(sysfsRoot, "class/net", name), "address"))
		if err != nil {
			continue
		}
		index, _ := strconv.Atoi(readAttr(filepath.Join(sysfsRoot, "class/net", name), "ifindex"))
		found = append(found, adapter{Name: name, USB: readAttr(dev, "idVendor") + ":" + readAttr(dev, "idProduct"), Zone: zone(name, index), Index: index, MAC: mac})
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
