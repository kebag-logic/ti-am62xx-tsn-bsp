// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// On macOS an adapter's USB IDs come from the I/O registry, through the
// system's own ioreg: linking IOKit would need cgo, and with it a Mac to
// build on.

import (
	"context"
	"net"
	"sort"
)

// usbAdapters returns every network adapter on a USB device.
func usbAdapters(ctx context.Context) ([]adapter, error) {
	tree, err := ask(ctx, "/usr/sbin/ioreg", "-a", "-l", "-r", "-c", "IOUSBHostDevice")
	if err != nil {
		return nil, err
	}
	names, err := usbInterfaces(tree)
	if err != nil {
		return nil, err
	}
	var found []adapter
	for name, usb := range names {
		i, err := net.InterfaceByName(name)
		if err != nil {
			continue // unplugged since
		}
		found = append(found, adapter{Name: name, USB: usb, Zone: zone(name, i.Index), Index: i.Index, MAC: i.HardwareAddr})
	}
	// a map has no order: the first board found takes the first alias
	sort.Slice(found, func(i, j int) bool { return found[i].Index < found[j].Index })
	return found, nil
}
