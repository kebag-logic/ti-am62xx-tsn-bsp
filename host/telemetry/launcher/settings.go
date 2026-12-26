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
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
)

// settings is settings.json in the data folder; every field may be left out.
type settings struct {
	// Prometheus's retention: whichever limit comes first
	RetentionTime string `json:"retention_time"`
	RetentionSize string `json:"retention_size"`
	// each board's bearer token, when it has /data/etc/avb/telemetry.token,
	// by the MAC of the computer's adapter it is plugged into: a token goes
	// to that adapter's board only
	Tokens map[string]string `json:"tokens"`
	// boards the search cannot find, each behind an adapter with the board's
	// USB IDs: an owner's own MACs, or usb0's provisioned IPv4 address
	Boards []manualBoard `json:"boards"`
	// round 1's single token, sent to any adapter: refused, see Tokens
	OldToken *string `json:"token,omitempty"`
}

// manualBoard is a board at an address the user gives, reached through the
// adapter with this MAC only, in place of the address computed for it. An
// IPv6 address is link-local, on that adapter.
type manualBoard struct {
	Adapter string `json:"adapter"`
	Address string `json:"address"`
}

// tokenText is token68 (RFC 7235), what the board's token file holds.
var tokenText = regexp.MustCompile(`^[A-Za-z0-9._~+/-]+=*$`)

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
	if err := s.check(); err != nil {
		return s, fmt.Errorf("%s: %w", path, err)
	}
	if len(s.Tokens) > 0 {
		if err := ownerOnly(path); err != nil {
			return s, err
		}
	}
	return s, nil
}

// ownerOnly refuses a file that holds tokens and that others may read or
// change: a token there is as good as the board's diagnostics access.
// Windows gives a profile's files to their user alone.
func ownerOnly(path string) error {
	if runtime.GOOS == "windows" {
		return nil
	}
	info, err := os.Stat(path)
	if err != nil {
		return err
	}
	if info.Mode().Perm()&0o077 != 0 {
		return fmt.Errorf("%s holds tokens and is mode %#o: chmod 600 it", path, info.Mode().Perm())
	}
	return nil
}

// check refuses what could send a token or a scrape anywhere but a board's
// own adapter.
func (s *settings) check() error {
	if s.OldToken != nil {
		return errors.New(`"token" is now "tokens": {"<the adapter's MAC>": "<token>"}, so it goes to that board only`)
	}
	tokens := map[string]string{}
	for mac, token := range s.Tokens {
		m, err := net.ParseMAC(mac)
		if err != nil || len(m) != 6 {
			// the key is not told: a token in its place would be printed
			return errors.New("tokens: a key is not an adapter's MAC; each entry is \"<the adapter's MAC>\": \"<token>\"")
		}
		if !tokenText.MatchString(token) {
			return fmt.Errorf("tokens: the token for %s is not one word of token68 text", mac)
		}
		tokens[m.String()] = token
	}
	s.Tokens = tokens
	given := map[string]bool{}
	for i, b := range s.Boards {
		m, err := net.ParseMAC(b.Adapter)
		if err != nil || len(m) != 6 {
			return fmt.Errorf("boards: %q is not an adapter's MAC", b.Adapter)
		}
		// one adapter, one board: two addresses would make it two targets
		if given[m.String()] {
			return fmt.Errorf("boards: two addresses for the adapter %s: give it one", m)
		}
		given[m.String()] = true
		addr, err := netip.ParseAddr(b.Address)
		if err != nil {
			return fmt.Errorf("boards: %q is not an address: %w", b.Address, err)
		}
		if !addr.IsGlobalUnicast() && !addr.IsLinkLocalUnicast() {
			return fmt.Errorf("boards: %s is not a board's unicast address", b.Address)
		}
		if addr.Is6() && (!addr.IsLinkLocalUnicast() || addr.Zone() != "") {
			return fmt.Errorf("boards: %s: an IPv6 board is link-local, without a zone: the adapter gives it", b.Address)
		}
		s.Boards[i].Adapter = m.String()
	}
	return nil
}

// dataFolder is the launcher's folder in the user's profile, or a trial's
// own one beside it.
func dataFolder(trial bool) (string, error) {
	plain, dashed := "MilanTelemetry", "milan-telemetry"
	if trial {
		plain, dashed = "MilanTelemetryTrial", "milan-telemetry-trial"
	}
	switch runtime.GOOS {
	case "windows":
		if d := os.Getenv("LOCALAPPDATA"); d != "" {
			return filepath.Join(d, plain), nil
		}
		return "", errors.New("LOCALAPPDATA is not set")
	case "darwin":
		home, err := os.UserHomeDir()
		return filepath.Join(home, "Library", "Application Support", plain), err
	default:
		if d := os.Getenv("XDG_DATA_HOME"); d != "" {
			return filepath.Join(d, dashed), nil
		}
		home, err := os.UserHomeDir()
		return filepath.Join(home, ".local", "share", dashed), err
	}
}
