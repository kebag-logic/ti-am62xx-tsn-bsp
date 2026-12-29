// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"errors"
	"net/netip"
	"os/exec"
	"slices"
	"testing"
)

// "Every address" has to come out as beyond loopback, and a line not
// understood as an error: neither may pass for a safe listener.
func TestLsofAddrs(t *testing.T) {
	tests := []struct {
		name        string
		input       string
		want        []netip.AddrPort
		wantErr     bool
		notLoopback bool
	}{
		{
			name:  "socket fields",
			input: "p4242\nf7\nn127.0.0.1:9090\nf8\nn[::1]:3000\n",
			want: []netip.AddrPort{
				netip.MustParseAddrPort("127.0.0.1:9090"),
				netip.MustParseAddrPort("[::1]:3000"),
			},
		},
		{
			name:        "wildcard address",
			input:       "n*:3000",
			want:        []netip.AddrPort{netip.MustParseAddrPort("[::]:3000")},
			notLoopback: true,
		},
		{
			name:  "empty input",
			input: "",
		},
		{
			name:    "invalid address",
			input:   "nlocalhost:http",
			wantErr: true,
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := lsofAddrs([]byte(tt.input))
			if (err != nil) != tt.wantErr {
				t.Fatalf("lsofAddrs() error = %v, wantErr %v", err, tt.wantErr)
			}
			if tt.wantErr {
				return
			}
			if !slices.Equal(got, tt.want) {
				t.Errorf("lsofAddrs() = %v, want %v", got, tt.want)
			}
			if tt.notLoopback {
				for _, addr := range got {
					if addr.Addr().IsLoopback() {
						t.Errorf("lsofAddrs() address %v is loopback, want non-loopback", addr)
					}
				}
			}
		})
	}
}

// Only lsof's own way to say "none" may read as no listener. A run that was
// killed or could not start tells nothing.
func TestLsofResultTellsNoneFromAFailure(t *testing.T) {
	if _, err := exec.LookPath("sh"); err != nil {
		t.Skip("no sh to play lsof")
	}
	for script, none := range map[string]bool{
		"exit 1": true, "exit 2": false, "kill -9 $$": false, "echo denied >&2; exit 1": false, "echo n127.0.0.1:1; exit 1": false,
	} {
		list, err := lsofResult(exec.Command("sh", "-c", script).Output())
		if (err == nil) != none || len(list) != 0 {
			t.Errorf("%q: lsofResult = %v, %v", script, list, err)
		}
	}
	if _, err := lsofResult(nil, errors.New("no such program")); err == nil {
		t.Error("a program that is missing reads as no listener")
	}
}
