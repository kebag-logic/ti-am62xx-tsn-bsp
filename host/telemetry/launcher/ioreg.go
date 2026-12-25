// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// The part of macOS's I/O registry that ioreg -a prints, a property list.
// Parsed on every system, so that its tests run where the kit is built.

import (
	"bytes"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"strconv"
)

// maxDepth bounds the nesting read; a USB tree has about ten levels.
const maxDepth = 100

// usbInterfaces maps each network interface on USB ("en7") to its device's
// IDs. No USB device at all is an empty output.
func usbInterfaces(tree []byte) (map[string]string, error) {
	if len(bytes.TrimSpace(tree)) == 0 {
		return nil, nil
	}
	root, err := parsePlist(printable(tree))
	if err != nil {
		return nil, fmt.Errorf("ioreg: %w", err)
	}
	if _, ok := root.([]any); !ok {
		return nil, errors.New("ioreg: no list of devices")
	}
	found := map[string]string{}
	walkRegistry(root, "", found)
	return found, nil
}

// walkRegistry adds the interfaces at and below node. usb is the nearest USB
// device above: a device behind a hub is below the hub's entry, and its own
// IDs count.
func walkRegistry(node any, usb string, found map[string]string) {
	switch v := node.(type) {
	case []any:
		for _, child := range v {
			walkRegistry(child, usb, found)
		}
	case map[string]any:
		if vendor, ok := integer(v["idVendor"]); ok {
			product, _ := integer(v["idProduct"])
			usb = usbID(vendor, product)
		}
		if name, ok := v["BSD Name"].(string); ok && usb != "" {
			found[name] = usb
		}
		walkRegistry(v["IORegistryEntryChildren"], usb, found)
	}
}

// printable drops what XML cannot hold. A device writes its own name and
// serial number, and one odd device must not hide the others.
func printable(tree []byte) []byte {
	return bytes.Map(func(r rune) rune {
		if r < ' ' && r != '\t' && r != '\n' && r != '\r' || r == 0xFFFE || r == 0xFFFF {
			return -1
		}
		return r
	}, bytes.ToValidUTF8(tree, nil))
}

// integer reads a value that has to be a number; the tree holds others that no
// int64 can.
func integer(v any) (int64, bool) {
	text, _ := v.(string)
	n, err := strconv.ParseInt(text, 0, 64)
	return n, err == nil
}

// parsePlist reads an XML property list to its end: a dictionary is a map, an
// array a slice, anything else its text.
func parsePlist(data []byte) (any, error) {
	d := xml.NewDecoder(bytes.NewReader(data))
	for {
		t, err := d.Token()
		if err != nil {
			return nil, err
		}
		if start, ok := t.(xml.StartElement); ok && start.Name.Local != "plist" {
			root, err := plistValue(d, start, 0)
			if err != nil {
				return nil, err
			}
			return root, plistEnd(d)
		}
	}
}

// plistEnd wants nothing but the end after the root value; the decoder itself
// refuses an end with an element still open.
func plistEnd(d *xml.Decoder) error {
	for {
		t, err := d.Token()
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return err
		}
		if _, ok := t.(xml.StartElement); ok {
			return errors.New("a property list with two roots")
		}
	}
}

func plistValue(d *xml.Decoder, start xml.StartElement, depth int) (any, error) {
	if depth > maxDepth {
		return nil, errors.New("a property list nested too deep")
	}
	switch start.Name.Local {
	case "dict":
		return plistDict(d, depth)
	case "array":
		var list []any
		err := eachElement(d, func(e xml.StartElement) error {
			v, err := plistValue(d, e, depth+1)
			list = append(list, v)
			return err
		})
		return list, err
	}
	var text string
	if err := d.DecodeElement(&text, &start); err != nil {
		return nil, err
	}
	return text, nil
}

func plistDict(d *xml.Decoder, depth int) (any, error) {
	dict := map[string]any{}
	key, haveKey := "", false
	err := eachElement(d, func(e xml.StartElement) error {
		if e.Name.Local == "key" {
			if haveKey {
				return errors.New("a property list key without its value")
			}
			haveKey = true
			return d.DecodeElement(&key, &e)
		}
		if !haveKey {
			return errors.New("a property list value without its key")
		}
		haveKey = false
		v, err := plistValue(d, e, depth+1)
		dict[key] = v
		return err
	})
	if err == nil && haveKey {
		err = errors.New("a property list key without its value")
	}
	return dict, err
}

// eachElement calls f for each element up to the end of the one that is open;
// f reads the element to its end.
func eachElement(d *xml.Decoder, f func(xml.StartElement) error) error {
	for {
		t, err := d.Token()
		if err != nil {
			return err // a list cut short is a syntax error to the decoder
		}
		switch t := t.(type) {
		case xml.StartElement:
			if err := f(t); err != nil {
				return err
			}
		case xml.EndElement:
			return nil
		}
	}
}
