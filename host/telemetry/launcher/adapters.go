// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// The computer's network adapters on USB, on every system: usbAdapters, which
// reads them with their USB IDs, is per OS.

import (
	"fmt"
	"net"
	"strconv"
)

// adapter is one of the computer's network adapters on USB. Index tells a
// replugged adapter from the old one.
type adapter struct {
	Name  string
	USB   string // its USB device's IDs, as usbID writes them
	Zone  string // what a scoped address names it by
	Index int
	MAC   net.HardwareAddr
}

// listAdapters returns every network adapter whose USB device has the
// board's IDs. The IDs are a generic gadget's: the probe of /metrics, not
// this list, says whether a board answers there.
func listAdapters() ([]adapter, error) {
	all, err := usbAdapters()
	return boardsOf(all), err
}

func boardsOf(all []adapter) []adapter {
	var found []adapter
	for _, a := range all {
		if a.USB == boardUSB {
			found = append(found, a)
		}
	}
	return found
}

// usbID writes a USB device's IDs as lsusb does: "1d6b:0104".
func usbID(vendor, product int64) string { return fmt.Sprintf("%04x:%04x", vendor, product) }

// zone is the adapter's index as a scoped address's zone. Go resolves a
// zone name through a cache it refreshes at most once a minute: after a
// board's reboot remakes its adapter under the same name, the name would
// still lead to the old index. The name serves only when the system gives no
// index.
func zone(name string, index int) string {
	if index > 0 {
		return strconv.Itoa(index)
	}
	return name
}
