// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// The user's local settings and the data folder. Every file the launcher
// writes lives in that folder; nothing goes to the kit or the repository.

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"net/netip"
	"os"
	"path/filepath"
	"runtime"
)

// settings is settings.json in the data folder; every field may be left out.
type settings struct {
	// Prometheus's retention: whichever limit comes first
	RetentionTime string `json:"retention_time"`
	RetentionSize string `json:"retention_size"`
	// the board's bearer token, when it has /data/etc/avb/telemetry.token
	Token string `json:"token"`
	// boards the search cannot find: an owner's own MACs ("fe80::1%usb1"),
	// or usb0's provisioned IPv4 address
	Boards []string `json:"boards"`
}

func defaultSettings() settings {
	return settings{RetentionTime: "30d", RetentionSize: "2GB"}
}

func loadSettings(path string) (settings, error) {
	s := defaultSettings()
	data, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return s, nil
	}
	if err != nil {
		return s, err
	}
	if err := json.Unmarshal(data, &s); err != nil {
		return s, fmt.Errorf("%s: %w", path, err)
	}
	for _, b := range s.Boards {
		if _, err := netip.ParseAddr(b); err != nil {
			return s, fmt.Errorf("%s: board %q is not an address: %w", path, b, err)
		}
	}
	return s, nil
}

// dataFolder is the launcher's folder in the user's profile.
func dataFolder() (string, error) {
	switch runtime.GOOS {
	case "windows":
		if d := os.Getenv("LOCALAPPDATA"); d != "" {
			return filepath.Join(d, "MilanTelemetry"), nil
		}
		return "", errors.New("LOCALAPPDATA is not set")
	case "darwin":
		home, err := os.UserHomeDir()
		return filepath.Join(home, "Library", "Application Support", "MilanTelemetry"), err
	default:
		if d := os.Getenv("XDG_DATA_HOME"); d != "" {
			return filepath.Join(d, "milan-telemetry"), nil
		}
		home, err := os.UserHomeDir()
		return filepath.Join(home, ".local", "share", "milan-telemetry"), err
	}
}
