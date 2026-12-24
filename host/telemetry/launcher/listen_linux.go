// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// After start, the launcher checks where each child really listens: its own
// sockets, from /proc, against the kernel's table of listening TCP sockets.

import (
	"bufio"
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"net/netip"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

// procRoot is /proc; tests point it at a tree of their own.
var procRoot = "/proc"

// tcpListen is the state column's value for a listening socket.
const tcpListen = "0A"

// listeners returns the addresses pid listens on over TCP.
func listeners(pid int) ([]netip.AddrPort, error) {
	inodes, err := socketInodes(pid)
	if err != nil {
		return nil, err
	}
	var found []netip.AddrPort
	for _, table := range []string{"tcp", "tcp6"} {
		list, err := listening(filepath.Join(procRoot, "net", table), inodes)
		if err != nil {
			return nil, err
		}
		found = append(found, list...)
	}
	return found, nil
}

// socketInodes returns the inodes of pid's open sockets ("socket:[123]").
func socketInodes(pid int) (map[string]bool, error) {
	dir := filepath.Join(procRoot, strconv.Itoa(pid), "fd")
	fds, err := os.ReadDir(dir)
	if err != nil {
		return nil, err
	}
	inodes := map[string]bool{}
	for _, fd := range fds {
		link, err := os.Readlink(filepath.Join(dir, fd.Name()))
		if err == nil && strings.HasPrefix(link, "socket:[") {
			inodes[strings.TrimSuffix(strings.TrimPrefix(link, "socket:["), "]")] = true
		}
	}
	return inodes, nil
}

// listening reads one of /proc/net/tcp{,6} for the listening sockets among
// inodes. Columns: sl, local address, remote address, state, ..., inode (10th).
func listening(table string, inodes map[string]bool) ([]netip.AddrPort, error) {
	f, err := os.Open(table)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	var found []netip.AddrPort
	lines := bufio.NewScanner(f)
	lines.Scan() // the header
	for lines.Scan() {
		col := strings.Fields(lines.Text())
		if len(col) < 10 || col[3] != tcpListen || !inodes[col[9]] {
			continue
		}
		addr, err := procAddr(col[1])
		if err != nil {
			return nil, fmt.Errorf("%s: %w", table, err)
		}
		found = append(found, addr)
	}
	return found, lines.Err()
}

// procAddr parses "0100007F:2382": the address in the kernel's byte order,
// 32-bit words in the host's byte order, then the port in hex.
func procAddr(s string) (netip.AddrPort, error) {
	hexAddr, hexPort, ok := strings.Cut(s, ":")
	raw, err := hex.DecodeString(hexAddr)
	if !ok || err != nil || (len(raw) != 4 && len(raw) != 16) {
		return netip.AddrPort{}, fmt.Errorf("bad address %q", s)
	}
	port, err := strconv.ParseUint(hexPort, 16, 16)
	if err != nil {
		return netip.AddrPort{}, fmt.Errorf("bad port %q", s)
	}
	// each 32-bit word was printed as the host's integer: read it back so,
	// and lay it out in network order
	for w := 0; w < len(raw); w += 4 {
		binary.BigEndian.PutUint32(raw[w:], binary.NativeEndian.Uint32(raw[w:]))
	}
	addr, _ := netip.AddrFromSlice(raw)
	return netip.AddrPortFrom(addr.Unmap(), uint16(port)), nil
}

// onlyLoopback says whether pid listens somewhere, and only on loopback. A
// listener elsewhere is errNotLoopback; other errors may pass (a socket
// closing while it is read).
func onlyLoopback(pid int) (bool, error) {
	list, err := listeners(pid)
	if err != nil || len(list) == 0 {
		return false, err
	}
	for _, a := range list {
		if !a.Addr().IsLoopback() {
			return false, fmt.Errorf("pid %d %w: %s", pid, errNotLoopback, a)
		}
	}
	return true, nil
}
