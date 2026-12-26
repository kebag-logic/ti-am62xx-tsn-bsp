// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// On Windows an adapter leads to its USB device through the registry: the
// adapter's GUID names a key whose PnpInstanceID holds the USB IDs. Any user
// can read it.

import (
	"context"
	"errors"
	"fmt"
	"net"
	"syscall"
	"unsafe"
)

// networkClass is the registry's key of every network adapter, by GUID.
const networkClass = `SYSTEM\CurrentControlSet\Control\Network\{4D36E972-E325-11CE-BFC1-08002BE10318}\`

var (
	ole32           = syscall.NewLazyDLL("ole32.dll")
	indexToLUID     = iphlpapi.NewProc("ConvertInterfaceIndexToLuid")
	luidToGUID      = iphlpapi.NewProc("ConvertInterfaceLuidToGuid")
	stringFromGUID2 = ole32.NewProc("StringFromGUID2")
)

// usbAdapters returns every network adapter on a USB device.
func usbAdapters(context.Context) ([]adapter, error) {
	all, err := net.Interfaces()
	if err != nil {
		return nil, err
	}
	var found []adapter
	var lookup error // why an adapter's USB device could not be read
	for _, i := range all {
		if len(i.HardwareAddr) == 0 {
			continue // loopback and tunnels
		}
		instance, err := instanceID(i.Index)
		if errors.Is(err, syscall.ERROR_FILE_NOT_FOUND) || errors.Is(err, syscall.ERROR_PATH_NOT_FOUND) {
			continue // no instance: no USB adapter
		}
		if err != nil {
			lookup = err // it may be the board's: told, not taken for no adapter
			continue
		}
		usb, ok := instanceUSB(instance)
		if !ok {
			continue
		}
		found = append(found, adapter{Name: i.Name, USB: usb, Zone: zone(i.Name, i.Index), Index: i.Index, MAC: i.HardwareAddr})
	}
	return found, lookup
}

// instanceID returns the Plug and Play instance of the adapter with this index.
func instanceID(index int) (string, error) {
	guid, err := adapterGUID(index)
	if err != nil {
		return "", err
	}
	return registryString(networkClass+guid+`\Connection`, "PnpInstanceID")
}

// adapterGUID returns "{...}", as the registry writes it.
func adapterGUID(index int) (string, error) {
	var luid uint64
	var guid syscall.GUID
	if rc, _, _ := indexToLUID.Call(uintptr(index), uintptr(unsafe.Pointer(&luid))); rc != 0 {
		return "", fmt.Errorf("adapter %d: no LUID: %w", index, syscall.Errno(rc))
	}
	if rc, _, _ := luidToGUID.Call(uintptr(unsafe.Pointer(&luid)), uintptr(unsafe.Pointer(&guid))); rc != 0 {
		return "", fmt.Errorf("adapter %d: no GUID: %w", index, syscall.Errno(rc))
	}
	var text [39]uint16 // 38 characters and the end
	if n, _, _ := stringFromGUID2.Call(uintptr(unsafe.Pointer(&guid)), uintptr(unsafe.Pointer(&text[0])), uintptr(len(text))); n == 0 {
		return "", fmt.Errorf("adapter %d: its GUID has no text", index)
	}
	return syscall.UTF16ToString(text[:]), nil
}

// registryString reads one text value under HKEY_LOCAL_MACHINE.
func registryString(path, name string) (string, error) {
	p, err := syscall.UTF16PtrFromString(path)
	if err != nil {
		return "", err
	}
	n, err := syscall.UTF16PtrFromString(name)
	if err != nil {
		return "", err
	}
	var key syscall.Handle
	if err := syscall.RegOpenKeyEx(syscall.HKEY_LOCAL_MACHINE, p, 0, syscall.KEY_QUERY_VALUE, &key); err != nil {
		return "", err
	}
	defer syscall.RegCloseKey(key)
	var kind uint32
	var text [512]uint16
	size := uint32(unsafe.Sizeof(text))
	if err := syscall.RegQueryValueEx(key, n, nil, &kind, (*byte)(unsafe.Pointer(&text[0])), &size); err != nil {
		return "", err
	}
	if kind != syscall.REG_SZ {
		return "", fmt.Errorf(`%s\%s is no text`, path, name)
	}
	return syscall.UTF16ToString(text[:]), nil
}
