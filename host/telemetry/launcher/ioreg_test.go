// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"maps"
	"strconv"
	"strings"
	"testing"
)

// ioregPlist wraps device dictionaries in the property-list shape printed by ioreg -a.
func ioregPlist(elements ...string) string {
	return `<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><array>` + strings.Join(elements, "") + `</array></plist>`
}

// ioregDevice makes a USB device dictionary with the non-string plist values used by ioreg.
func ioregDevice(vendor, product int, children ...string) string {
	return `<dict><key>idVendor</key><integer>` + strconv.Itoa(vendor) +
		`</integer><key>idProduct</key><integer>` + strconv.Itoa(product) +
		`</integer><key>IOObjectClass</key><string>IOUSBDevice</string>` +
		`<key>Enabled</key><true/><key>Descriptor</key><data>AAEC</data>` +
		`<key>Scale</key><real>1.5</real>` +
		`<key>IORegistryEntryChildren</key><array>` + strings.Join(children, "") + `</array></dict>`
}

// ioregNetwork makes the network-interface dictionary used below a device.
func ioregNetwork(name string) string {
	return `<dict><key>IOObjectClass</key><string>IOEthernetInterface</string>` +
		`<key>BSD Name</key><string>` + name + `</string></dict>`
}

// ioregNested puts a network dictionary three levels below its device dictionary.
func ioregNested(network string) string {
	return `<dict><key>IOObjectClass</key><string>IOUSBInterface</string>` +
		`<key>IORegistryEntryChildren</key><array>` +
		`<dict><key>IOObjectClass</key><string>IOService</string>` +
		`<key>IORegistryEntryChildren</key><array>` + network +
		`</array></dict></array></dict>`
}

// ioregDeep nests depth arrays.
func ioregDeep(depth int) string {
	return strings.Repeat("<array>", depth) + strings.Repeat("</array>", depth)
}

// Each adapter has to come with its own device's IDs, not a hub's above it:
// the board's are what the launcher looks for.
func TestUSBInterfaces(t *testing.T) {
	boardEn7 := ioregDevice(7531, 260, ioregNested(ioregNetwork("en7")))
	boardEn9 := ioregDevice(7531, 260, ioregNested(ioregNetwork("en9")))
	hub := ioregDevice(1507, 1552, boardEn7)
	otherVendor := ioregDevice(3034, 33107, ioregNested(ioregNetwork("en5")))
	wrongProduct := ioregDevice(7531, 2, ioregNested(ioregNetwork("en6")))
	otherVendorBelowBoard := ioregDevice(7531, 260,
		ioregDevice(3034, 33107, ioregNested(ioregNetwork("en5"))),
	)

	// names and numbers that a device writes itself, and that no XML or int64 holds
	odd := `<dict><key>USB Serial Number</key><string>` + "\x01\xff\uffff\ufffe" + `</string><key>locationID</key>` +
		`<integer>18446744073709551615</integer></dict>`

	tests := []struct {
		name string
		tree string
		want map[string]string
	}{
		{name: "an odd device beside the board", tree: ioregPlist(odd, boardEn7), want: map[string]string{"en7": "1d6b:0104"}},
		{name: "empty input", tree: ``, want: nil},
		{name: "white space only", tree: " \t\r\n", want: nil},
		{name: "one board", tree: ioregPlist(boardEn7), want: map[string]string{"en7": "1d6b:0104"}},
		{name: "board behind hub", tree: ioregPlist(hub), want: map[string]string{"en7": "1d6b:0104"}},
		{
			name: "hub and board listed again",
			tree: ioregPlist(hub, boardEn7),
			want: map[string]string{"en7": "1d6b:0104"},
		},
		{name: "another vendor", tree: ioregPlist(otherVendor), want: map[string]string{"en5": "0bda:8153"}},
		{name: "board vendor with another product", tree: ioregPlist(wrongProduct), want: map[string]string{"en6": "1d6b:0002"}},
		{
			name: "other vendor adapter below board IDs",
			tree: ioregPlist(otherVendorBelowBoard),
			want: map[string]string{"en5": "0bda:8153"},
		},
		{
			name: "two boards",
			tree: ioregPlist(boardEn9, boardEn7),
			want: map[string]string{"en7": "1d6b:0104", "en9": "1d6b:0104"},
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			got, err := usbInterfaces([]byte(test.tree))
			if err != nil {
				t.Fatalf("usbInterfaces() error = %v", err)
			}
			if !maps.Equal(got, test.want) {
				t.Errorf("usbInterfaces() = %v, want %v", got, test.want)
			}
		})
	}
}

// A tree not understood must not read as "no adapter": the user would look
// for the fault in the cable.
func TestUSBInterfacesRejectsInvalidPlists(t *testing.T) {
	oneBoard := ioregPlist(ioregDevice(7531, 260, ioregNested(ioregNetwork("en7"))))
	tests := []struct {
		name string
		tree string
	}{
		{name: "cut property list", tree: oneBoard[:len(oneBoard)/2]},
		{name: "value without key", tree: `<plist><dict><integer>1</integer></dict></plist>`},
		{name: "not XML", tree: `no such class`},
		{name: "list never closed", tree: `<plist><array/>`},
		{name: "key without value", tree: `<plist><array><dict><key>idVendor</key></dict></array></plist>`},
		{name: "two keys in a row", tree: `<plist><array><dict><key>a</key><key>b</key><true/></dict></array></plist>`},
		{name: "two lists", tree: `<plist><array/><array/></plist>`},
		{name: "no list", tree: `<plist><string>none</string></plist>`},
		{name: "200 nested arrays", tree: ioregPlist(ioregDeep(200))},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			if _, err := usbInterfaces([]byte(test.tree)); err == nil {
				t.Error("usbInterfaces() error = nil, want an error")
			}
		})
	}
}
