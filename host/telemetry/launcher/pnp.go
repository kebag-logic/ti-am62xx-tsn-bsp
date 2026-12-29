// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"regexp"
	"strings"
)

// usbInstance matches a function of a USB device among Windows's Plug and
// Play instances: USB\VID_1D6B&PID_0104&MI_00\6&1A2B3C4D&0&0000. Windows's
// names have no case.
var usbInstance = regexp.MustCompile(`(?i)^USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})[&\\]`)

// instanceUSB returns the IDs of the USB device an instance belongs to.
func instanceUSB(instance string) (usb string, ok bool) {
	m := usbInstance.FindStringSubmatch(instance)
	if m == nil {
		return "", false
	}
	return strings.ToLower(m[1] + ":" + m[2]), true
}
