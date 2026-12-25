// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Round 1 ignored what followed a command: "setup -from DIR" was a setup
// that downloaded.
func TestCommandsRefuseWhatTheyDoNotTake(t *testing.T) {
	noFetch(t)
	k := t.TempDir()
	os.WriteFile(filepath.Join(k, "versions.txt"), nil, 0o644)
	data := t.TempDir()
	// each refusal names the command's own rule, before the command runs
	for _, c := range []struct {
		args []string
		want string
	}{
		{[]string{"run", "now"}, "run takes no arguments"},
		{[]string{"version", "x"}, "version takes no arguments"},
		{[]string{"setup", "-from", t.TempDir(), "extra"}, "setup takes only -from DIR"},
		{[]string{"setup", "-bogus"}, "-bogus"},
		{[]string{"-trial", "setup"}, "-trial goes with run"},
		{[]string{"start"}, `unknown command "start"`},
	} {
		err := launch(append([]string{"-kit", k, "-data", data}, c.args...))
		if err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("launch %q = %v, want %q", c.args, err, c.want)
		}
	}
}

func TestAKitWithoutVersionsIsRefused(t *testing.T) {
	err := launch([]string{"-kit", t.TempDir(), "-data", t.TempDir(), "version"})
	if err == nil || !strings.Contains(err.Error(), "no versions.txt") {
		t.Fatalf("launch = %v", err)
	}
}
