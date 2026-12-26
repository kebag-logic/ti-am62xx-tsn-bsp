// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"net"
	"os"
	"path/filepath"
	"testing"
)

const tcpHeader = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"

// fakeProc makes a /proc with pid 42 holding sockets 100 and 200, and the
// given tcp and tcp6 tables.
func fakeProc(t *testing.T, tcp, tcp6 string) string {
	t.Helper()
	root := t.TempDir()
	fd := filepath.Join(root, "42", "fd")
	os.MkdirAll(fd, 0o755)
	os.MkdirAll(filepath.Join(root, "net"), 0o755)
	os.Symlink("socket:[100]", filepath.Join(fd, "3"))
	os.Symlink("socket:[200]", filepath.Join(fd, "4"))
	os.Symlink("/dev/null", filepath.Join(fd, "0"))
	os.WriteFile(filepath.Join(root, "net", "tcp"), []byte(tcpHeader+tcp), 0o644)
	os.WriteFile(filepath.Join(root, "net", "tcp6"), []byte(tcpHeader+tcp6), 0o644)
	return root
}

func withProc(t *testing.T, root string) {
	old := procRoot
	procRoot = root
	t.Cleanup(func() { procRoot = old })
}

// rows: 127.0.0.1:9090 listening (ours), 0.0.0.0:22 listening (another's),
// and ::1:3000 listening (ours)
const (
	loopbackTCP = "   0: 0100007F:2382 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000 0 100\n" +
		"   1: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0 0 999\n"
	loopbackTCP6 = "   0: 00000000000000000000000001000000:0BB8 00000000000000000000000000000000:0000 0A " +
		"00000000:00000000 00:00000000 00000000  1000 0 200\n"
)

func TestOnlyLoopbackPassesAChildOn127And1(t *testing.T) {
	withProc(t, fakeProc(t, loopbackTCP, loopbackTCP6))
	list, err := listeners(context.Background(), 42)
	if err != nil || len(list) != 2 || list[0].String() != "127.0.0.1:9090" || list[1].String() != "[::1]:3000" {
		t.Fatalf("listeners = %v, %v", list, err)
	}
	if ok, err := onlyLoopback(context.Background(), 42); !ok || err != nil {
		t.Fatalf("onlyLoopback = %v, %v", ok, err)
	}
}

func TestOnlyLoopbackRefusesAWildcardListener(t *testing.T) {
	wild := "   0: 00000000:0BB8 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000 0 100\n"
	withProc(t, fakeProc(t, wild, ""))
	ok, err := onlyLoopback(context.Background(), 42)
	if ok || !errors.Is(err, errNotLoopback) {
		t.Fatalf("onlyLoopback = %v, %v", ok, err)
	}
}

func TestNoListenerYetIsNotAnError(t *testing.T) {
	withProc(t, fakeProc(t, "", ""))
	if ok, err := onlyLoopback(context.Background(), 42); ok || err != nil {
		t.Fatalf("onlyLoopback = %v, %v", ok, err)
	}
}

// the real table: this test's own listener on 127.0.0.1 is seen as such
func TestOnlyLoopbackOnThisProcess(t *testing.T) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	if ok, err := onlyLoopback(context.Background(), os.Getpid()); !ok || err != nil {
		t.Fatalf("onlyLoopback(context.Background(), self) = %v, %v", ok, err)
	}
}
