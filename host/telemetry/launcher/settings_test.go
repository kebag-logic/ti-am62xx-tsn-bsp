// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func loadText(t *testing.T, text string) (settings, error) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "settings.json")
	os.WriteFile(path, []byte(text), 0o600)
	return loadSettings(path)
}

func TestNoSettingsFileIsTheDefaults(t *testing.T) {
	s, err := loadSettings(filepath.Join(t.TempDir(), "settings.json"))
	if err != nil || s.RetentionTime != "30d" || s.RetentionSize != "2GB" {
		t.Fatalf("loadSettings = %+v, %v", s, err)
	}
}

func TestSettingsTieTokensAndBoardsToAnAdapter(t *testing.T) {
	s, err := loadText(t, `{"tokens": {"02:AA:BB:CC:DD:01": "abc.DEF-1~+/=="},
		"boards": [{"adapter": "02-AA-BB-CC-DD-01", "address": "192.0.2.7"},
		           {"adapter": "02:aa:bb:cc:dd:02", "address": "fe80::7"}]}`)
	if err != nil {
		t.Fatal(err)
	}
	// MACs are written one way, whatever way the user wrote them
	if s.Tokens["02:aa:bb:cc:dd:01"] != "abc.DEF-1~+/==" || s.Boards[0].Adapter != "02:aa:bb:cc:dd:01" {
		t.Fatalf("settings %+v", s)
	}
}

// Round 1 sent its one token to any adapter, and probed a board at any
// address through any route.
func TestSettingsRefuseWhatCouldSendATokenElsewhere(t *testing.T) {
	cases := map[string]string{
		"the old single token":   `{"token": "abc"}`,
		"a token by name":        `{"tokens": {"usb0": "abc"}}`,
		"an EUI-64 key":          `{"tokens": {"02:aa:bb:ff:fe:cc:dd:01": "abc"}}`,
		"a token with a space":   `{"tokens": {"02:aa:bb:cc:dd:01": "abc def"}}`,
		"a token with a newline": `{"tokens": {"02:aa:bb:cc:dd:01": "abc\r\nX-Other: 1"}}`,
		"an empty token":         `{"tokens": {"02:aa:bb:cc:dd:01": ""}}`,
		"a board by address":     `{"boards": ["192.0.2.7"]}`,
		"a board with no MAC":    `{"boards": [{"address": "192.0.2.7"}]}`,
		"a global IPv6 board":    `{"boards": [{"adapter": "02:aa:bb:cc:dd:01", "address": "2001:db8::7"}]}`,
		"a zoned IPv6 board":     `{"boards": [{"adapter": "02:aa:bb:cc:dd:01", "address": "fe80::7%eth0"}]}`,
		"a loopback board":       `{"boards": [{"adapter": "02:aa:bb:cc:dd:01", "address": "127.0.0.1"}]}`,
		"an unspecified board":   `{"boards": [{"adapter": "02:aa:bb:cc:dd:01", "address": "0.0.0.0"}]}`,
		"a multicast board":      `{"boards": [{"adapter": "02:aa:bb:cc:dd:01", "address": "224.0.0.1"}]}`,
		"a host name":            `{"boards": [{"adapter": "02:aa:bb:cc:dd:01", "address": "board.example"}]}`,
		"two addresses, one adapter": `{"boards": [{"adapter": "02:aa:bb:cc:dd:01", "address": "192.0.2.7"},
			{"adapter": "02-AA-BB-CC-DD-01", "address": "fe80::7"}]}`,
	}
	for name, text := range cases {
		if _, err := loadText(t, text); err == nil {
			t.Errorf("%s: taken", name)
		}
	}
}

func TestTheOldTokenSaysWhatToWriteInstead(t *testing.T) {
	_, err := loadText(t, `{"token": "abc"}`)
	if err == nil || !strings.Contains(err.Error(), `"tokens"`) {
		t.Fatalf("loadSettings = %v", err)
	}
}

func TestTokensInAFileOthersMayReadAreRefused(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("a profile's files are its user's")
	}
	path := filepath.Join(t.TempDir(), "settings.json")
	os.WriteFile(path, []byte(`{"tokens": {"02:aa:bb:cc:dd:01": "abc"}}`), 0o600)
	for _, mode := range []os.FileMode{0o640, 0o604, 0o620} {
		os.Chmod(path, mode)
		if _, err := loadSettings(path); err == nil || !strings.Contains(err.Error(), "chmod 600") {
			t.Errorf("mode %#o: loadSettings = %v", mode, err)
		}
	}
	os.Chmod(path, 0o600)
	if _, err := loadSettings(path); err != nil {
		t.Fatal(err)
	}
	// with no token, the file holds nothing secret
	os.WriteFile(path, []byte(`{"retention_time": "7d"}`), 0o644)
	os.Chmod(path, 0o644)
	if _, err := loadSettings(path); err != nil {
		t.Fatal(err)
	}
}

// The message is on the screen, and in what a user may paste somewhere.
func TestATokenInTheWrongPlaceIsNotPrinted(t *testing.T) {
	_, err := loadText(t, `{"tokens": {"S3cretToken": "02:aa:bb:cc:dd:01"}}`)
	if err == nil || strings.Contains(err.Error(), "S3cret") {
		t.Fatalf("loadSettings = %v", err)
	}
}
