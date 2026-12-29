// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import "testing"

// Only a USB device's own instance gives its IDs: a board's adapter is one
// function of a composite device, and Windows writes names in either case.
func TestInstanceUSB(t *testing.T) {
	for instance, want := range map[string]string{
		`USB\VID_1D6B&PID_0104\0123456789`:              "1d6b:0104",
		`USB\VID_1D6B&PID_0104&MI_00\6&1A2B3C4D&0&0000`: "1d6b:0104",
		`usb\vid_1d6b&pid_0104&mi_00\6&1a2b3c4d&0&0000`: "1d6b:0104",
		`USB\VID_0BDA&PID_8153\000001`:                  "0bda:8153",
		"":                                              "",
		`PCI\VEN_8086&DEV_15F3\3&11583659&0&FE`:         "",
		`USB\VID_1D6B&PID_01045\1`:                      "",
		`ROOT\USB\VID_1D6B&PID_0104\1`:                  "",
		`USB\VID_1D6B&PID_0104`:                         "",
	} {
		usb, ok := instanceUSB(instance)
		if usb != want || ok != (want != "") {
			t.Errorf("instanceUSB(%q) = %q, %t; want %q", instance, usb, ok, want)
		}
	}
}
